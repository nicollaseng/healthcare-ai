"""Contrato do raciocinador e a implementação por regras, que dispensa LLM."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ..analytics.service import SERIES
from ..formatting import day, number
from ..governance.privacy import SealedPayload
from .tools import METRIC_GROUPS, ToolCall, ToolResult

MAX_NEWS = 8


class ReasonerError(RuntimeError):
    """O raciocinador falhou. ``code`` é seguro para auditoria."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class ToolRequests:
    """Próximo passo: consultar ferramentas."""

    calls: tuple[ToolCall, ...]


@dataclass(frozen=True, slots=True)
class Draft:
    """Próximo passo: entregar o rascunho, ainda não verificado."""

    content: Any


Step = ToolRequests | Draft
UsageObserver = Callable[[str, str, int, int], None]


class Reasoner(Protocol):
    """Decide o próximo passo. Quem executa, verifica e audita é o orquestrador."""

    mode: str
    model: str
    observer: UsageObserver | None

    def next_step(self, results: tuple[ToolResult, ...], feedback: SealedPayload | None) -> Step:
        """Recebe respostas lacradas e devolve chamadas ou um rascunho."""

    def select_news(self, news: SealedPayload, allowed: tuple[str, ...]) -> list[str]:
        """Escolhe IDs em contexto separado, sem ferramentas e sem o rascunho."""


REQUIRED_CALLS: tuple[tuple[str, dict[str, str]], ...] = (
    ("get_profile", {}),
    ("get_quality", {}),
    *(("get_metrics", {"group": group}) for group in METRIC_GROUPS),
    *(("get_series", {"series": series}) for series in SERIES),
    ("search_news", {"topic": "srag", "period": "recent"}),
)
_EXTRA_CALLS: tuple[tuple[str, dict[str, str]], ...] = (
    ("get_breakdown", {"dimension": "age_band"}),
    ("get_breakdown", {"dimension": "classification"}),
    ("search_news", {"topic": "vacinacao", "period": "recent"}),
    ("search_news", {"topic": "srag", "period": "reference"}),
)


class RuleReasoner:
    """Plano fixo e frases-modelo. Também serve de reserva quando o LLM falha."""

    mode = "regras"
    model = "nenhum"

    def __init__(self) -> None:
        self.observer: UsageObserver | None = None

    def next_step(self, results: tuple[ToolResult, ...], feedback: SealedPayload | None) -> Step:
        if feedback:
            raise ReasonerError("texto_fixo_reprovado")  # não há o que corrigir: o texto não muda
        if not results:
            calls = (*REQUIRED_CALLS, *_EXTRA_CALLS)
            return ToolRequests(tuple(ToolCall(f"r{i}", name, dict(args)) for i, (name, args) in enumerate(calls)))
        return Draft({"claims": write_claims([json.loads(r.payload.content) for r in results if not r.failed])})

    def select_news(self, news: SealedPayload, allowed: tuple[str, ...]) -> list[str]:
        """As mais recentes de cada período; se um tiver poucas, o outro completa a lista."""
        items = sorted(json.loads(news.content)["items"], key=lambda item: item["published"], reverse=True)
        groups = [[i["evidence_id"] for i in items if i["period"] == period] for period in ("recent", "reference")]
        chosen = [name for group in groups for name in group[: MAX_NEWS // 2]]
        spare = [name for group in groups for name in group[MAX_NEWS // 2 :]]
        return [*chosen, *spare][:MAX_NEWS]


def write_claims(payloads: list[Any]) -> list[dict[str, Any]]:
    """Frases-modelo preenchidas com os valores das ferramentas."""
    metrics = {item["evidence_id"]: item for payload in payloads if isinstance(payload, list) for item in payload}
    profile = next(p for p in payloads if isinstance(p, dict) and p.get("evidence_id") == "profile:base")

    def claim(section: str, content: str, *evidence: str) -> dict[str, Any]:
        return {"section": section, "kind": "fato", "text": content, "evidence": list(evidence)}

    claims = [
        claim(
            "sintese",
            f"Os dados são históricos: o último caso tem sintomas em {day(profile['reference_date'])}, e a base foi"
            f" extraída em {day(profile['snapshot_date'])}. Os valores não descrevem a situação presente.",
            "profile:base",
        )
    ]
    for name, (section, describe) in _SENTENCES.items():
        if metric := metrics.get(f"metric:{name}"):
            content = describe(metric, _period(metric)) if metric["value"] is not None else _unavailable(metric)
            claims.append(claim(section, content, f"metric:{name}"))
    claims.append(
        claim(
            "limitacoes",
            "A base reúne notificações, com campos sem resposta e possível subnotificação. As métricas descrevem os"
            " casos registrados e não permitem concluir sobre causas.",
            "profile:base", "quality:base",
        )
    )
    return claims


def _period(metric: dict[str, Any]) -> str:
    return f"de {day(metric['period_start'])} a {day(metric['period_end'])}"


def _unavailable(metric: dict[str, Any]) -> str:
    return f"{metric['label']}: indisponível no período {_period(metric)}. {metric['caveats'][-1]}"


def _growth(versus: str) -> Callable[[dict[str, Any], str], str]:
    def describe(metric: dict[str, Any], period: str) -> str:
        value = metric["value"]
        change = "não variaram (0%)" if value == 0 else f"{'subiram' if value > 0 else 'caíram'} {number(abs(value))}%"
        return f"Os casos {change} {period}, em relação {versus}."

    return describe


# Só as métricas principais ganham frase; o relatório mostra todas em cartões.
_SENTENCES: dict[str, tuple[str, Callable[[dict[str, Any], str], str]]] = {
    "case_growth_30d": ("aumento", _growth("aos 30 dias anteriores")),
    "case_growth_year": ("aumento", _growth("ao mesmo período do ano anterior")),
    "fatality_30d": ("mortalidade", lambda m, period: (
        f"Entre os casos com desfecho conhecido {period}, {number(m['value'])}% terminaram em óbito por SRAG."
    )),
    "mortality_12m": ("mortalidade", lambda m, period: (
        f"Na população, a mortalidade por SRAG foi de {number(m['value'])} {m['unit']} {period}."
    )),
    "icu_admission_30d": ("uti", lambda m, period: (
        f"Entre os hospitalizados com essa informação {period}, {number(m['value'])}% passaram por UTI."
        " Isso indica gravidade dos casos, não ocupação de leitos."
    )),
    "icu_occupancy": ("uti", lambda m, period: f"{m['label']}: {number(m['value'])}% {period}."),
    "flu_coverage_60plus": ("vacinacao", lambda m, period: (
        f"{m['label']}: {number(m['value'])}% {period}, segundo a fonte oficial. {m['caveats'][-1]}"
    )),
    "covid_coverage": ("vacinacao", lambda m, period: f"{m['label']}: {number(m['value'])}% {period}."),
}

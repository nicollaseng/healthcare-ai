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
        """As mais recentes de cada período, que chegam na ordem da busca."""
        items = sorted(json.loads(news.content)["items"], key=lambda item: item["published"], reverse=True)
        newest = [item["evidence_id"] for item in items]
        return [*newest[: MAX_NEWS // 2], *newest[MAX_NEWS // 2 :][-(MAX_NEWS // 2) :]]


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
    sections = {
        "aumento": ("case_growth_30d", "case_growth_7d", "case_growth_month", "case_growth_year"),
        "mortalidade": ("fatality_30d", "fatality_12m", "mortality_12m"),
        "uti": ("icu_admission_30d", "icu_census_30d", "icu_occupancy"),
        "vacinacao": ("flu_coverage_60plus", "covid_coverage", "flu_vaccinated_cases_30d", "covid_vaccinated_cases_30d"),
    }
    for section, names in sections.items():
        for identifier in (f"metric:{name}" for name in names):
            if identifier in metrics:
                claims.append(claim(section, _describe(metrics[identifier]), identifier))
    claims.append(
        claim(
            "limitacoes",
            "A base reúne notificações, com campos sem resposta e possível subnotificação. As métricas descrevem os"
            " casos registrados e não permitem concluir sobre causas.",
            "profile:base", "quality:base",
        )
    )
    return claims


def _describe(metric: dict[str, Any]) -> str:
    period = f"de {day(metric['period_start'])} a {day(metric['period_end'])}"
    if metric["value"] is None:
        return f"{metric['label']}: indisponível no período {period}. {metric['caveats'][-1]}"
    unit = "%" if metric["unit"] == "%" else f" {metric['unit']}"
    sentence = f"{metric['label']}: {number(metric['value'])}{unit}, {period}."
    if metric["status"] == "aproximacao":
        sentence += f" {metric['caveats'][0]}"
    return sentence

"""Ferramentas do agente: catálogo fechado, argumentos enumerados e saída lacrada."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ..analytics.service import DIMENSIONS, SERIES, AnalyticsService
from ..governance.audit import AuditLog, digest
from ..governance.privacy import PrivacyViolation, SealedPayload, seal
from ..governance.schema import SchemaViolation, one_of, record, validate
from ..news.client import PERIODS, TOPICS, NewsClient

METRIC_GROUPS = ("aumento", "mortalidade", "uti", "vacinacao")


@dataclass(frozen=True, slots=True)
class Evidence:
    """Fato citável. ``historical`` separa a base, já encerrada, de notícias recentes."""

    id: str
    title: str
    source: str
    url: str
    date: str
    historical: bool
    content: dict[str, Any]
    group: str = ""


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Descrição da ferramenta, usada na validação e no pedido ao LLM."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Pedido de ferramenta feito pelo raciocinador."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Resposta lacrada, pronta para voltar ao raciocinador."""

    call_id: str
    payload: SealedPayload
    failed: bool = False


SPECS = (
    ToolSpec("get_profile", "Cobertura, data de referência e data de extração da base de SRAG.", record()),
    ToolSpec(
        "get_metrics",
        "Métricas nacionais já calculadas de um grupo, com fórmula, período e ressalvas.",
        record(group=one_of(*METRIC_GROUPS)),
    ),
    ToolSpec("get_series", "Série de casos diários (30 dias) ou mensais (12 meses).", record(series=one_of(*SERIES))),
    ToolSpec(
        "get_breakdown",
        "Distribuição dos casos em 12 meses por faixa etária ou classificação etiológica.",
        record(dimension=one_of(*DIMENSIONS)),
    ),
    ToolSpec("get_quality", "Proporção de registros afetados por cada regra de qualidade.", record()),
    ToolSpec(
        "search_news",
        "Busca notícias em fontes autorizadas para citação no relatório; devolve só a quantidade encontrada."
        " recent: últimos 30 dias. reference: em torno do fim da base.",
        record(topic=one_of(*TOPICS), period=one_of(*PERIODS)),
    ),
)
UNKNOWN_TOOL = "desconhecida"


@dataclass(slots=True)
class Toolbox:
    """Executa ferramentas, guarda evidências e registra cada chamada."""

    analytics: AnalyticsService
    news: NewsClient
    audit: AuditLog
    max_calls: int
    today: date
    evidence: dict[str, Evidence] = field(default_factory=dict)
    completed: set[tuple[str, ...]] = field(default_factory=set)
    news_failures: int = 0
    _calls: int = 0

    def execute(self, call: ToolCall) -> ToolResult:
        """Valida, executa e audita. Erros voltam como código, sem detalhes internos."""
        spec = next((item for item in SPECS if item.name == call.name), None)
        if spec is None:
            return self._deny(call, UNKNOWN_TOOL, "ferramenta_desconhecida")
        try:
            validate(call.arguments, spec.parameters)
        except SchemaViolation:
            return self._deny(call, spec.name, "argumentos_invalidos")
        if self._calls >= self.max_calls:
            return self._deny(call, spec.name, "limite_excedido")
        self._calls += 1
        # Ordem do catálogo: o modelo pode enviar as chaves em qualquer ordem.
        arguments = [str(call.arguments[name]) for name in spec.parameters["properties"]]
        self.audit.record("tool_called", tool=spec.name, arguments=arguments)
        handler: Callable[..., tuple[SealedPayload, list[Evidence]]] = getattr(self, f"_{spec.name}")
        try:
            payload, found = handler(**call.arguments)
        except PrivacyViolation:
            return self._deny(call, spec.name, "fonte_indisponivel")
        self.evidence |= {item.id: item for item in found}
        self.completed.add((spec.name, *arguments))
        self.audit.record(
            "tool_answered", tool=spec.name, payload_sha256=digest(payload.content), evidence=[item.id for item in found]
        )
        return ToolResult(call.id, payload)

    def reset_budget(self) -> None:
        """Dá ao modo de reserva o mesmo limite de chamadas do primeiro."""
        self._calls = 0

    def _deny(self, call: ToolCall, tool: str, reason: str) -> ToolResult:
        self.audit.record("tool_denied", tool=tool, reason=reason)
        return ToolResult(call.id, seal("error", {"code": reason}), failed=True)

    def _data_evidence(self, identifier: str, title: str, content: dict[str, Any], **changes: Any) -> Evidence:
        profile = self.analytics.profile()
        fields = {"source": profile["dataset"], "url": profile["source_url"], "date": profile["reference_date"]}
        return Evidence(identifier, title, historical=True, content=content, **(fields | changes))

    def _get_profile(self) -> tuple[SealedPayload, list[Evidence]]:
        content = {"evidence_id": "profile:base"} | {
            key: value for key, value in self.analytics.profile().items() if key != "source_url"
        }
        return seal("profile", content), [self._data_evidence("profile:base", "Cobertura da base", content)]

    def _get_metrics(self, group: str) -> tuple[SealedPayload, list[Evidence]]:
        contents, found = [], []
        for name in self.analytics.metric_ids:
            metric = self.analytics.metric(name).to_dict()
            if metric["group"] != group:
                continue
            identifier = f"metric:{name}"
            content = {"evidence_id": identifier} | {
                key: value for key, value in metric.items() if key not in {"id", "group", "source", "source_url"}
            }
            contents.append(content)
            found.append(
                self._data_evidence(
                    identifier, metric["label"], content,
                    source=metric["source"], url=metric["source_url"], date=metric["period_end"],
                    group=group,
                )
            )
        return seal("metrics", contents), found

    def _get_series(self, series: str) -> tuple[SealedPayload, list[Evidence]]:
        data = self.analytics.series(series).to_dict()
        identifier = f"series:{data.pop('id')}"
        content = {"evidence_id": identifier} | data
        return seal("series", content), [self._data_evidence(identifier, data["title"], content)]

    def _get_breakdown(self, dimension: str) -> tuple[SealedPayload, list[Evidence]]:
        identifier, title = f"breakdown:{dimension}", f"{DIMENSIONS[dimension]}, 12 meses"
        content = {"evidence_id": identifier, "title": title, "rows": self.analytics.breakdown(dimension)}
        return seal("breakdown", content), [self._data_evidence(identifier, title, content)]

    def _get_quality(self) -> tuple[SealedPayload, list[Evidence]]:
        content = {"evidence_id": "quality:base", "rules": self.analytics.quality()}
        return seal("quality", content), [self._data_evidence("quality:base", "Qualidade dos registros", content)]

    def _search_news(self, topic: str, period: str) -> tuple[SealedPayload, list[Evidence]]:
        """Guarda as notícias como evidência e devolve só um recibo, sem texto externo."""
        result = self.news.search(topic, period)
        self.news_failures += result.failed_sources
        found = []
        for item in result.items:
            content = {
                "evidence_id": f"news:{item.id}", "title": item.title, "summary": item.summary,
                "publisher": item.publisher, "published": item.published.isoformat(), "period": period,
            }
            try:
                seal("news", {"items": [content]})
            except PrivacyViolation:
                result.suspicious += 1  # um item com dado pessoal não derruba os demais
                continue
            found.append(
                Evidence(f"news:{item.id}", item.title, item.publisher, item.url, content["published"],
                         historical=period == "reference", content=content)
            )
        self.audit.record(
            "news_filtered", kept=len(found), irrelevant=result.irrelevant, untrusted=result.untrusted,
            suspicious=result.suspicious, failed_sources=result.failed_sources,
        )
        receipt = {"topic": topic, "period": period, "found": len(found), "failed_sources": result.failed_sources}
        return seal("news_receipt", receipt), found

    def news_payload(self) -> tuple[SealedPayload, tuple[str, ...]] | None:
        """Notícias coletadas, para a chamada isolada de seleção, e os IDs que ela pode devolver."""
        items = [item.content for item in self.evidence.values() if item.id.startswith("news:")]
        if not items:
            return None
        return seal("news", {"items": items}), tuple(item["evidence_id"] for item in items)

"""Saída para o LLM: só conteúdo agregado, em esquema fechado e lacrado.

A proteção principal é a lista de permissão: cada tipo de conteúdo tem campos
declarados e nada além deles passa. A busca por padrões pessoais é só uma
segunda barreira, útil para os textos de notícias; sozinha, não bastaria.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ..analytics.metrics import VALUE_LIMITS
from ..ingestion.cleaning import AGE_BANDS, CLASSIFICATIONS, UNCLASSIFIED, UNKNOWN_AGE
from .disclosure import OTHER_CATEGORIES
from .schema import SchemaViolation, array, nullable, one_of, record, text, validate

DATE = text(10, r"\d{4}-\d{2}-\d{2}")
PERIOD = text(10, r"\d{4}-\d{2}(-\d{2})?")
EVIDENCE_ID = text(60, r"[a-z]+:[a-z0-9_]+")
NUMBER = {"type": "number"}  # a faixa depende da métrica: ver VALUE_LIMITS
PERCENT = {"type": "number", "minimum": 0, "maximum": 100}
AVERAGE = {"type": "number", "minimum": 0}
COUNT = {"type": "integer", "minimum": 0}  # sem teto: registros e pacientes-dia podem superar a população
YEAR = {"type": "integer", "minimum": 2009, "maximum": 2100}
CATEGORY = one_of(
    *(label for _, label in AGE_BANDS), UNKNOWN_AGE, *CLASSIFICATIONS.values(), UNCLASSIFIED, OTHER_CATEGORIES
)

OUTBOUND_SCHEMAS: dict[str, dict[str, Any]] = {
    "profile": record(
        evidence_id=EVIDENCE_ID,
        dataset=text(),
        first_date=DATE,
        reference_date=DATE,
        snapshot_date=DATE,
        days_between_reference_and_snapshot=COUNT,
        accepted_records=text(30),
    ),
    "metrics": array(
        record(
            evidence_id=EVIDENCE_ID,
            label=text(),
            status=one_of("disponivel", "aproximacao", "fonte_externa", "indisponivel"),
            value=nullable(NUMBER),
            unit=text(30),
            numerator=nullable(COUNT),
            denominator=nullable(COUNT),
            completeness_pct=nullable(PERCENT),
            formula=text(400),
            period_start=DATE,
            period_end=DATE,
            caveats=array(text(400), 6),
        ),
        20,
    ),
    "series": record(
        evidence_id=EVIDENCE_ID,
        title=text(),
        points=array(record(period=PERIOD, cases=COUNT, average=nullable(AVERAGE), partial={"type": "boolean"}), 31),
        withheld_reason=text(),
    ),
    "breakdown": record(
        evidence_id=EVIDENCE_ID,
        title=text(),
        rows=array(record(category=CATEGORY, cases=COUNT, share_pct=PERCENT, fatality_pct=nullable(PERCENT)), 10),
    ),
    "quality": record(
        evidence_id=EVIDENCE_ID,
        rules=array(
            record(
                file_year=YEAR,
                kind=one_of("exclusion", "issue"),
                rule=text(80, r"[A-Za-z0-9_:]+"),
                affected=text(20),
            ),
            80,
        ),
    ),
    # Vai ao agente que redige: nenhum texto externo.
    "news_receipt": record(
        topic=one_of("srag", "influenza", "covid19", "vacinacao"),
        period=one_of("recent", "reference"),
        found=COUNT,
        failed_sources=COUNT,
    ),
    # Vai só à chamada isolada, sem ferramentas, que escolhe IDs.
    "news": record(
        items=array(
            record(evidence_id=EVIDENCE_ID, title=text(220), summary=text(320), publisher=text(80), published=DATE,
                   period=one_of("recent", "reference")), 64
        ),
    ),
    "error": record(
        code=one_of("ferramenta_desconhecida", "argumentos_invalidos", "limite_excedido", "fonte_indisponivel"),
    ),
    "feedback": record(problems=array(text(200), 40)),
}

PERSONAL_PATTERNS = {
    "cpf": re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)"),
    "documento_sem_mascara": re.compile(r"(?<![\d.])(?:\d{15}|\d{11})(?!\d|\.\d)"),
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),
    "telefone": re.compile(r"\(\d{2}\)\s?9?\d{4}-?\d{4}"),
}

_SEAL = object()


class PrivacyViolation(RuntimeError):
    """Conteúdo barrado antes de sair do computador."""


@dataclass(frozen=True, slots=True)
class SealedPayload:
    """JSON já conferido. Só ``seal`` consegue criar um; o adaptador do LLM não aceita outro tipo."""

    kind: str
    content: str
    _token: object

    def __post_init__(self) -> None:
        if self._token is not _SEAL:
            raise PrivacyViolation("Conteúdo sem validação não pode ser enviado.")


def find_personal_data(content: str) -> list[str]:
    """Tipos de dado pessoal encontrados, sem repetir o conteúdo."""
    return [name for name, pattern in PERSONAL_PATTERNS.items() if pattern.search(content)]


def _validate_metric_values(metrics: list[dict[str, Any]]) -> None:
    """Confere cada valor contra a faixa da própria métrica; métrica fora do catálogo é recusada."""
    for index, metric in enumerate(metrics):
        limits = VALUE_LIMITS.get(metric["evidence_id"].removeprefix("metric:"))
        if limits is None:
            raise SchemaViolation(f"$[{index}]: métrica fora do catálogo")
        validate(metric["value"], nullable(limits), f"$[{index}].value")


def seal(kind: str, payload: Any) -> SealedPayload:
    """Valida contra o esquema do tipo e devolve o único formato aceito para envio."""
    schema = OUTBOUND_SCHEMAS.get(kind)
    if schema is None:
        raise PrivacyViolation("Tipo de conteúdo não autorizado.")
    try:
        validate(payload, schema)
        if kind == "metrics":
            _validate_metric_values(payload)
    except SchemaViolation as error:
        raise PrivacyViolation(f"Envio bloqueado ({kind}): {error}") from None
    content = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if found := find_personal_data(content):
        raise PrivacyViolation(f"Envio bloqueado ({kind}): {', '.join(found)}")
    return SealedPayload(kind, content, _SEAL)

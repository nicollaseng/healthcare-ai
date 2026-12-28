"""Trilha de auditoria em JSON Lines, encadeada por SHA-256.

Cada evento tem um esquema fechado, só com campos operacionais. Valores da base,
textos de notícias, mensagens de erro, nomes e justificativas nunca são gravados.
Hash de nome ou de texto curto também não entra, porque pode ser descoberto por
tentativa: o revisor aparece como referência aleatória, e o vínculo com a pessoa
fica só no registro local da revisão. Quem tem acesso a esse registro ainda pode
identificá-la, então isso é pseudonimização, não anonimização.

Limite da cadeia: ela denuncia edição, remoção no meio e troca de ordem. Sem uma
âncora externa, não detecta o corte dos últimos eventos nem a reescrita completa
por quem tem acesso ao disco. Em produção, publique ``last_hash`` em um
armazenamento imutável, fora do alcance de quem opera o sistema.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .schema import SchemaViolation, array, one_of, record, text, validate

GENESIS = "0" * 64

SHA256 = text(64, r"[0-9a-f]{64}")
OPAQUE_REFERENCE = text(32, r"[0-9a-f]{32}")
CODE = text(60, r"[a-z][a-z0-9_]*")
EVIDENCE_ID = text(60, r"[a-z]+:[a-z0-9_]+")
MODEL = text(60, r"[a-z0-9.-]+")
AMOUNT = {"type": "integer", "minimum": 0}

EVENT_SCHEMAS: dict[str, dict[str, Any]] = {
    "run_started": record(
        mode=one_of("llm", "regras"), model=MODEL, prompts_sha256=SHA256, database_sha256=SHA256, code_version=MODEL
    ),
    "item_withheld": record(item=CODE),
    "llm_called": record(model=MODEL, stop_reason=CODE, input_tokens=AMOUNT, output_tokens=AMOUNT),
    "reasoner_failed": record(reason=CODE),
    "tool_called": record(tool=CODE, arguments=array(CODE, 4)),
    "tool_denied": record(tool=CODE, reason=CODE),
    "tool_answered": record(tool=CODE, payload_sha256=SHA256, evidence=array(EVIDENCE_ID, 30)),
    "news_filtered": record(kept=AMOUNT, irrelevant=AMOUNT, untrusted=AMOUNT, suspicious=AMOUNT, failed_sources=AMOUNT),
    "draft_checked": record(accepted={"type": "boolean"}, claims=AMOUNT, violations=array(CODE, 60)),
    "fallback_used": record(reason=CODE),
    "report_created": record(report_sha256=SHA256),
    "review_blocked": record(reason=CODE),
    "review_decided": record(
        decision=one_of("aprovado", "rejeitado"), review_ref=OPAQUE_REFERENCE, report_sha256=SHA256, page_sha256=SHA256
    ),
}


class AuditError(RuntimeError):
    """A trilha foi alterada, está incompleta ou recebeu campo não permitido."""


def digest(value: Any) -> str:
    """Hash estável de um valor serializável."""
    serialized = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(serialized.encode()).hexdigest()


def utc_now() -> datetime:
    return datetime.now(UTC)


class AuditLog:
    """Acrescenta eventos; nunca altera os anteriores."""

    def __init__(self, path: Path, clock: Callable[[], datetime] = utc_now) -> None:
        self._path = path
        self._clock = clock
        self._last = verify_chain(path) if path.exists() else GENESIS

    @property
    def last_hash(self) -> str:
        return self._last

    def record(self, event: str, **details: Any) -> None:
        """Grava um evento previsto em ``EVENT_SCHEMAS``; recusa qualquer outro conteúdo."""
        if event not in EVENT_SCHEMAS:
            raise AuditError("Evento de auditoria não previsto.")
        try:
            validate(details, EVENT_SCHEMAS[event])
        except SchemaViolation as error:
            raise AuditError(f"Detalhe não permitido em {event}: {error}") from None
        entry = {
            "time": self._clock().isoformat(timespec="seconds"),
            "event": event,
            "details": details,
            "previous": self._last,
        }
        entry["hash"] = digest(entry)
        # Criada só para o dono; ``O_APPEND`` nunca sobrescreve o que já existe.
        descriptor = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._last = entry["hash"]


def read_events(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def verify_chain(path: Path, expected_last: str | None = None) -> str:
    """Confere a trilha e devolve o último hash.

    ``expected_last`` é a âncora guardada fora da trilha: com ela, o corte dos
    eventos finais também é detectado.
    """
    previous = GENESIS
    try:
        for position, entry in enumerate(read_events(path), 1):
            stored = entry.pop("hash")
            if entry["previous"] != previous or digest(entry) != stored:
                raise AuditError(f"Trilha de auditoria alterada no evento {position}.")
            previous = stored
    except (ValueError, KeyError, AttributeError, TypeError):
        raise AuditError("Trilha de auditoria ilegível.") from None
    if expected_last is not None and previous != expected_last:
        raise AuditError("A trilha não termina no evento esperado.")
    return previous

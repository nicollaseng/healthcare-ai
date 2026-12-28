"""Pasta de cada execução: gera o rascunho e confere a integridade do que está gravado.

Tudo fica fora do Git e só para o dono do arquivo. ``report.json`` é a fonte do
relatório; ``state.json`` guarda o hash dele e o último elo da auditoria.
"""

from __future__ import annotations

import json
import os
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import __version__
from .agent.orchestrator import Orchestrator
from .agent.prompts import PROMPTS_SHA256
from .agent.reasoner import Reasoner
from .agent.tools import Toolbox
from .analytics.service import AnalyticsService
from .config import Settings
from .governance.audit import AuditError, AuditLog, digest, read_events, utc_now, verify_chain
from .governance.disclosure import Release
from .ingestion.download import sha256_of
from .ingestion.manifest import Manifest
from .news.client import NewsClient
from .reporting.document import build_document
from .reporting.html import render
from .storage.repository import SragRepository

try:
    import fcntl
except ImportError:  # Windows: sem trava entre processos
    fcntl = None  # type: ignore[assignment]

DECISION_FIELDS = ("decision", "review_ref", "report_sha256", "page_sha256")
RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")


class RunError(RuntimeError):
    """A execução não existe ou foi alterada depois de gravada."""


class Run:
    """Arquivos de uma execução."""

    def __init__(self, runs_dir: Path, run_id: str) -> None:
        if not RUN_ID.fullmatch(run_id):
            raise RunError("Identificador de execução inválido.")
        self.id = run_id
        self.path = runs_dir / run_id

    def file(self, name: str) -> Path:
        return self.path / name

    @property
    def status(self) -> str:
        """``pendente``, ``aprovado``, ``rejeitado`` ou ``inconsistente``."""
        try:
            review = self.review()
        except RunError:
            return "inconsistente"
        return str(review["decision"]) if review else "pendente"

    def review(self) -> dict[str, Any] | None:
        """Decisão desta versão do relatório, ou ``None`` se ainda não houve.

        Um arquivo sozinho não prova nada: o registro precisa coincidir com a trilha de
        auditoria e com o hash do relatório atual. Escrita parcial ou sobra de outra
        execução é erro, nunca aprovação.
        """
        return self.verified()[1]

    def verified(self) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Relatório e decisão, conferidos uma única vez."""
        document = self.document()
        events = [e for e in read_events(self.file("audit.jsonl")) if e["event"] == "review_decided"]
        audited = [e["details"] | {"decided_at": e["time"]} for e in events]
        path = self.file("review.json")
        if not audited and not path.exists():
            return document, None
        try:
            review = read_json(path)
            recorded = {name: review[name] for name in (*DECISION_FIELDS, "decided_at")}
        except (OSError, ValueError, KeyError, TypeError):
            raise RunError("A decisão foi registrada só em parte. Gere um novo relatório.") from None
        if audited != [recorded] or recorded["report_sha256"] != digest(document):
            raise RunError("O registro da revisão não corresponde a este relatório.")
        return document, dict(review)

    def exposed_files(self) -> list[str]:
        """Arquivos que outros usuários do computador conseguiriam abrir."""
        paths = [self.path, *self.path.iterdir()]
        return [path.name for path in paths if path.stat().st_mode & 0o077]

    def document(self) -> dict[str, Any]:
        """Relatório, depois de conferir o hash dele, a trilha de auditoria e o registro de contagens."""
        try:
            state = read_json(self.file("state.json"))
            document = read_json(self.file("report.json"))
            verify_chain(self.file("audit.jsonl"), state["audit_last"])
        except (OSError, ValueError, KeyError, AuditError):
            raise RunError("Execução ausente, incompleta ou com trilha de auditoria alterada.") from None
        if digest(document) != state["report_sha256"]:
            raise RunError("O relatório foi alterado depois de gerado.")
        self.releases()
        return document

    def releases(self) -> list[Release]:
        """Contagens exatas que esta versão deixa visíveis. Uso interno, na comparação entre versões."""
        try:
            rows = read_json(self.file("releases.json"))
            intact = digest(rows) == read_json(self.file("state.json"))["releases_sha256"]
        except (OSError, ValueError, KeyError):
            intact = False
        if not intact:
            raise RunError("O registro de contagens está ausente ou foi alterado depois de gerado.")
        return [
            Release(r["measure"], date.fromisoformat(r["start"]), date.fromisoformat(r["end"]), r["count"]) for r in rows
        ]


@contextmanager
def exclusive(runs_dir: Path) -> Iterator[None]:
    """Uma decisão por vez, também entre processos. A trava some sozinha se o processo cair."""
    descriptor = os.open(runs_dir / ".trava", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        if fcntl:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def list_runs(runs_dir: Path) -> Iterator[Run]:
    """Execuções completas, da mais nova para a mais antiga."""
    if runs_dir.exists():
        for path in sorted(runs_dir.iterdir(), reverse=True):
            if RUN_ID.fullmatch(path.name) and (path / "state.json").exists():
                yield Run(runs_dir, path.name)


def generate(
    settings: Settings, manifest: Manifest, reasoner: Reasoner, now: datetime | None = None, news: NewsClient | None = None
) -> Run:
    """Executa o agente e grava um rascunho. Nada é liberado aqui."""
    created = now or utc_now()
    database_sha256 = sha256_of(settings.database) if settings.database.exists() else ""
    repository = SragRepository(settings.database)
    if sha256_of(settings.database) != database_sha256:
        raise RunError("A base foi trocada durante a abertura. Gere de novo.")
    analytics = AnalyticsService(repository, manifest)
    run = Run(settings.runs_dir, f"{created:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}")
    settings.runs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    run.path.mkdir(mode=0o700)

    audit = AuditLog(run.file("audit.jsonl"))
    audit.record(
        "run_started", mode=reasoner.mode, model=reasoner.model, prompts_sha256=PROMPTS_SHA256,
        database_sha256=database_sha256, code_version=__version__,
    )
    for item in analytics.withheld:
        audit.record("item_withheld", item=item)
    client = news or NewsClient(repository.reference_date, created.date())
    toolbox = Toolbox(analytics, client, audit, settings.max_tool_calls, created.date())
    outcome = Orchestrator(toolbox, reasoner, audit, settings.max_agent_steps).run()

    document = build_document(run.id, toolbox, outcome, created)
    releases = [asdict(r) | {"start": r.start.isoformat(), "end": r.end.isoformat()} for r in analytics.releases]
    write_private(run.file("report.json"), document)
    write_private(run.file("releases.json"), releases)
    write_private(run.file("rascunho.html"), render(document))
    audit.record("report_created", report_sha256=digest(document))
    save_state(run, audit, report_sha256=digest(document), releases_sha256=digest(releases))
    return run


def save_state(run: Run, audit: AuditLog, **changes: str) -> None:
    """Atualiza a âncora local da trilha. Ela não protege contra quem controla o disco."""
    path = run.file("state.json")
    current = read_json(path) if path.exists() else {}
    write_private(path, current | changes | {"audit_last": audit.last_hash})


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_private(path: Path, content: Any) -> None:
    """Grava de forma atômica, com leitura só para o dono."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=1, allow_nan=False)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as handle:
        handle.write(text)
    temporary.replace(path)

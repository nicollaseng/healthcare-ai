"""Revisão humana: nenhum relatório é liberado sem ela, e o agente não tem acesso a este módulo.

Não há autenticação. O nome é declarado por quem revisa, e qualquer pessoa com acesso à
conta do computador pode decidir. Em produção, a identidade deve vir de um login.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any

from .governance.audit import AuditLog, digest, utc_now
from .governance.disclosure import version_risks
from .reporting.html import Release, render
from .runs import Run, RunError, exclusive, list_runs, save_state, write_private

CHECKLIST = {
    "valores": "Conferi os valores e os períodos com os cartões e os gráficos.",
    "leituras": "Nenhuma leitura afirma causa, situação atual ou conduta clínica.",
    "noticias": "Abri as notícias e elas são reais, pertinentes e estão com a data certa.",
    "limitacoes": "As limitações e os itens indisponíveis estão claros para quem vai ler.",
}
MIN_NOTE = 10
RELEASED_FILE = "relatorio.html"


class ReviewError(RuntimeError):
    """A decisão não pode ser registrada ou o relatório não pode ser liberado."""


def decide(
    run: Run,
    approve: bool,
    reviewer: str,
    note: str,
    confirmed_claims: Collection[int] = (),
    checklist: Collection[str] = (),
    now: datetime | None = None,
) -> str:
    """Registra a decisão, uma única vez, e devolve a referência aleatória da revisão.

    O nome e a justificativa ficam só em ``review.json``. A auditoria e o relatório
    liberado levam apenas a referência.
    """
    with exclusive(run.path.parent):  # terminal e interface não decidem ao mesmo tempo
        return _decide(run, approve, reviewer, note, confirmed_claims, checklist, now or utc_now())


def _decide(
    run: Run, approve: bool, reviewer: str, note: str, confirmed_claims: Collection[int], checklist: Collection[str],
    moment: datetime,
) -> str:
    document = undecided(run)
    if len(reviewer.strip()) < 3 or len(note.strip()) < MIN_NOTE:
        raise ReviewError(f"Informe o nome e uma justificativa com pelo menos {MIN_NOTE} caracteres.")
    audit = AuditLog(run.file("audit.jsonl"), lambda: moment)  # a data da decisão é a do evento auditado
    if approve:
        _require_approvable(run, audit, len(document["claims"]), confirmed_claims, checklist)

    reference = secrets.token_hex(16)
    decided_at = moment.isoformat(timespec="seconds")
    page = render(document, Release(decided_at[:10], reference)) if approve else render(document, rejected=True)
    recorded = {
        "decision": "aprovado" if approve else "rejeitado", "review_ref": reference, "report_sha256": digest(document),
        # Textos fixos e estilo podem mudar com o projeto: a decisão vale só para esta página.
        "page_sha256": _sha256(page.encode()),
    }
    # Ordem segura: se algo falhar no meio, a execução fica inconsistente, nunca aprovada.
    audit.record("review_decided", **recorded)
    save_state(run, audit)
    personal = {"reviewer": reviewer.strip(), "note": note.strip(), "decided_at": decided_at}
    write_private(run.file("review.json"), recorded | personal)
    if approve:
        export(run)
    return reference


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def released_page(run: Run) -> str:
    """Exatamente a página aprovada: a gravada ou, se ela faltar ou mudar, uma refeita igual."""
    try:
        document, review = run.verified()
    except RunError as error:
        raise ReviewError(str(error)) from None
    if review is None or review["decision"] != "aprovado":
        raise ReviewError("Este relatório não foi liberado.")
    path = run.file(RELEASED_FILE)
    stored = path.read_bytes() if path.exists() else b""
    rebuilt = render(document, Release(review["decided_at"][:10], review["review_ref"])).encode()
    for content in (stored, rebuilt):
        if _sha256(content) == review["page_sha256"]:
            return content.decode()
    raise ReviewError("O projeto mudou, e a página aprovada não pode ser refeita. Gere e revise um novo relatório.")


def export(run: Run) -> None:
    """Grava ``relatorio.html``. Pode ser repetido se a gravação falhar depois da aprovação."""
    content = released_page(run)
    try:
        write_private(run.file(RELEASED_FILE), content)
    except OSError:
        raise ReviewError("A aprovação foi registrada, mas o arquivo não foi gravado. Repita com o comando export.") from None


def check_files(run: Run) -> None:
    """Confere os arquivos que as pessoas abrem, comparando com o relatório íntegro."""
    document, review = run.verified()
    if review is None and not _matches(run.file("rascunho.html"), render(document)):
        raise ReviewError("rascunho.html não corresponde ao relatório. O comando review grava o arquivo de novo.")
    if review and review["decision"] == "aprovado" and not _matches(run.file(RELEASED_FILE), released_page(run)):
        raise ReviewError(f"{RELEASED_FILE} não corresponde ao que foi liberado. O comando export grava o arquivo de novo.")


def _matches(path: Path, expected: str) -> bool:
    return path.exists() and path.read_bytes() == expected.encode()


def discard(run: Run) -> None:
    """Tira da lista uma execução inconsistente, sem apagar nada. Não serve para as íntegras."""
    with exclusive(run.path.parent):
        if not run.file("state.json").exists() or run.status != "inconsistente":
            raise ReviewError("Só execuções inconsistentes podem ser descartadas.")
        run.path.rename(run.path.with_name(f"{run.id}.descartada"))


def undecided(run: Run) -> dict[str, Any]:
    """Relatório íntegro e ainda sem decisão; remove cópia liberada que não pertença a ele."""
    try:
        document, review = run.verified()
    except RunError as error:
        raise ReviewError(str(error)) from None
    if review is not None:
        raise ReviewError("Esta execução já foi decidida. Gere um novo relatório.")
    if exposed := run.exposed_files():
        raise ReviewError(f"Restrinja o acesso ao dono antes de revisar: {', '.join(exposed)}.")
    run.file(RELEASED_FILE).unlink(missing_ok=True)
    return document


def _require_approvable(
    run: Run, audit: AuditLog, claims: int, confirmed: Collection[int], checklist: Collection[str]
) -> None:
    if set(confirmed) != set(range(claims)):
        _block(run, audit, "leitura_nao_confirmada", "Confirme cada leitura do agente ou rejeite o relatório.")
    if set(checklist) != CHECKLIST.keys():
        _block(run, audit, "checklist_incompleto", "Marque todos os itens da conferência.")
    for other in list_runs(run.path.parent):
        if other.id == run.id:
            continue
        status = other.status
        if status == "inconsistente":
            # Pode ter sido liberada antes: sem comparar as contagens, não dá para descartar o risco.
            _block(run, audit, "versao_inconsistente", f"A execução {other.id} está inconsistente. Confira-a e use o comando discard.")
        if status == "aprovado" and version_risks(other.releases(), run.releases()):
            _block(
                run, audit, "risco_entre_versoes",
                "A comparação com um relatório já liberado permitiria deduzir grupos com menos de 5 pessoas.",
            )


def _block(run: Run, audit: AuditLog, reason: str, message: str) -> None:
    audit.record("review_blocked", reason=reason)
    save_state(run, audit)
    raise ReviewError(message)

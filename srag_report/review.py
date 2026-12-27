"""Revisão humana: nenhum relatório é liberado sem ela, e o agente não tem acesso a este módulo.

Não há autenticação. O nome é declarado por quem revisa, e qualquer pessoa com acesso à
conta do computador pode decidir. Em produção, a identidade deve vir de um login.
"""

from __future__ import annotations

import secrets
from collections.abc import Collection
from datetime import datetime
from typing import Any

from .governance.audit import AuditLog, digest, utc_now
from .governance.disclosure import version_risks
from .reporting.html import Release, render
from .runs import Run, RunError, list_runs, save_state, write_private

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
    document = _undecided(run)
    if len(reviewer.strip()) < 3 or len(note.strip()) < MIN_NOTE:
        raise ReviewError(f"Informe o nome e uma justificativa com pelo menos {MIN_NOTE} caracteres.")
    audit = AuditLog(run.file("audit.jsonl"))
    if approve:
        _require_approvable(run, audit, len(document["claims"]), confirmed_claims, checklist)

    moment, reference = now or utc_now(), secrets.token_hex(16)
    recorded = {
        "decision": "aprovado" if approve else "rejeitado", "review_ref": reference, "report_sha256": digest(document),
    }
    # Ordem segura: se algo falhar no meio, a execução fica inconsistente, nunca aprovada.
    audit.record("review_decided", **recorded)
    save_state(run, audit)
    personal = {"reviewer": reviewer.strip(), "note": note.strip(), "decided_at": moment.isoformat(timespec="seconds")}
    write_private(run.file("review.json"), recorded | personal)
    if approve:
        export(run)
    return reference


def released_page(run: Run, appendix: str = "") -> str:
    """HTML da versão liberada, refeito a partir do relatório conferido. Recusa qualquer outro estado."""
    try:
        review = run.review()
        document = run.document()
    except RunError as error:
        raise ReviewError(str(error)) from None
    if review is None or review["decision"] != "aprovado":
        raise ReviewError("Este relatório não foi liberado.")
    return render(document, Release(review["decided_at"][:10], review["review_ref"]), appendix)


def export(run: Run) -> None:
    """Grava ``relatorio.html``. Pode ser repetido se a gravação falhar depois da aprovação."""
    content = released_page(run)
    try:
        write_private(run.file(RELEASED_FILE), content)
    except OSError:
        raise ReviewError("A aprovação foi registrada, mas o arquivo não foi gravado. Repita com o comando export.") from None


def _undecided(run: Run) -> dict[str, Any]:
    """Relatório íntegro e ainda sem decisão; remove cópia liberada que não pertença a ele."""
    try:
        document, review = run.document(), run.review()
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
            _block(run, audit, "versao_inconsistente", f"A execução {other.id} está inconsistente. Resolva-a antes.")
        if status == "aprovado" and version_risks(other.releases(), run.releases()):
            _block(
                run, audit, "risco_entre_versoes",
                "A comparação com um relatório já liberado permitiria deduzir grupos com menos de 5 pessoas.",
            )


def _block(run: Run, audit: AuditLog, reason: str, message: str) -> None:
    audit.record("review_blocked", reason=reason)
    save_state(run, audit)
    raise ReviewError(message)

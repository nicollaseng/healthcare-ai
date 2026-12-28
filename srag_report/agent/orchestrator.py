"""Agente orquestrador: conduz o ciclo, impõe limites e decide se o rascunho passa."""

from __future__ import annotations

from dataclasses import dataclass

from ..governance.audit import AuditLog
from ..governance.privacy import SealedPayload, seal
from .guardrails import Claim, Violation, check_claims, parse_draft
from .reasoner import MAX_NEWS, REQUIRED_CALLS, Draft, Reasoner, ReasonerError, RuleReasoner
from .tools import Toolbox, ToolResult

MAX_REVISIONS = 2


class AgentError(RuntimeError):
    """Nem o modo de reserva produziu um rascunho válido: nenhum relatório é gerado."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Nenhum relatório foi gerado: os textos não passaram nas verificações ({reason}).")


@dataclass(frozen=True, slots=True)
class Outcome:
    """Resultado aprovado pelos guardrails, ainda pendente de revisão humana."""

    claims: tuple[Claim, ...]
    news: tuple[str, ...]
    mode: str
    model: str
    fallback_reason: str | None
    news_fallback: bool = False


class Orchestrator:
    """O raciocinador propõe; esta classe executa, verifica e registra."""

    def __init__(self, toolbox: Toolbox, reasoner: Reasoner, audit: AuditLog, max_steps: int) -> None:
        self._toolbox = toolbox
        self._reasoner = reasoner
        self._audit = audit
        self._max_steps = max_steps
        reasoner.observer = self._record_usage

    def run(self) -> Outcome:
        reason = None
        reasoner = self._reasoner
        claims = self._attempt(reasoner)
        if isinstance(claims, str):
            reason = claims
            if isinstance(reasoner, RuleReasoner):
                raise AgentError(reason)
            self._audit.record("fallback_used", reason=reason)
            self._toolbox.reset_budget()
            reasoner = RuleReasoner()
            claims = self._attempt(reasoner)
            if isinstance(claims, str):
                raise AgentError(claims)
        news, news_fallback = self._select_news(reasoner)
        return Outcome(tuple(claims), news, reasoner.mode, reasoner.model, reason, news_fallback)

    def _attempt(self, reasoner: Reasoner) -> list[Claim] | str:
        """Afirmações aprovadas ou o código do motivo da falha."""
        results: tuple[ToolResult, ...] = ()
        feedback: SealedPayload | None = None
        revisions = 0
        for _ in range(self._max_steps):
            try:
                step = reasoner.next_step(results, feedback)
            except ReasonerError as error:
                self._audit.record("reasoner_failed", reason=error.code)
                return "falha_do_raciocinador"
            if not isinstance(step, Draft):
                results, feedback = tuple(self._toolbox.execute(call) for call in step.calls), None
                continue
            claims = parse_draft(step.content)
            violations = self._violations(claims)
            self._audit.record(
                "draft_checked", accepted=not violations, claims=len(claims or ()), violations=[v.code for v in violations]
            )
            if claims and not violations:
                return claims
            if revisions == MAX_REVISIONS:
                return "rascunho_reprovado"
            revisions += 1
            problems = list(dict.fromkeys(violation.describe() for violation in violations))
            results, feedback = (), seal("feedback", {"problems": problems[:40]})
        return "limite_de_passos"

    def _violations(self, claims: list[Claim] | None) -> list[Violation]:
        if claims is None:
            return [Violation("estrutura_invalida")]
        found = check_claims(claims, self._toolbox.evidence)[:59]
        done = self._toolbox.completed
        for name, arguments in REQUIRED_CALLS:
            key = (name, *arguments.values())
            satisfied = key in done or (name == "search_news" and any(c[0] == name and c[-1] == "recent" for c in done))
            if not satisfied:
                return [*found, Violation("consulta_obrigatoria_ausente")]
        return found

    def _select_news(self, reasoner: Reasoner) -> tuple[tuple[str, ...], bool]:
        """Seleção isolada e se as regras precisaram assumir. Um ID fora da lista invalida a resposta inteira."""
        prepared = self._toolbox.news_payload()
        if prepared is None:
            return (), False
        payload, allowed = prepared
        try:
            selected = reasoner.select_news(payload, allowed)
            valid = isinstance(selected, list) and all(isinstance(s, str) and s in allowed for s in selected)
            if not valid or len(selected) > MAX_NEWS or len(set(selected)) != len(selected):
                raise ReasonerError("selecao_invalida")
        except ReasonerError as error:
            self._audit.record("fallback_used", reason=error.code)
            return tuple(RuleReasoner().select_news(payload, allowed)), True
        return tuple(selected), False

    def _record_usage(self, model: str, stop_reason: str, input_tokens: int, output_tokens: int) -> None:
        self._audit.record(
            "llm_called", model=model, stop_reason=stop_reason, input_tokens=input_tokens, output_tokens=output_tokens
        )

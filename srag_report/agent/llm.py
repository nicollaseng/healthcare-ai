"""Raciocinador com Claude. O SDK ``anthropic`` é opcional e só é importado aqui.

Do computador saem apenas os textos fixos de ``prompts`` e conteúdos lacrados por
``governance.privacy.seal``. São duas conversas separadas:

- a do redator tem ferramentas só de leitura e nunca recebe texto de notícias;
- a do seletor de notícias lê o texto externo, não tem ferramentas e só pode
  devolver IDs de uma lista fechada.
"""

from __future__ import annotations

import json
from typing import Any

from ..governance.privacy import SealedPayload
from ..governance.schema import array, for_api, one_of, record
from .guardrails import DRAFT_SCHEMA
from .prompts import NEWS_SELECTOR, REVISE, START, WRITER
from .reasoner import MAX_NEWS, Draft, ReasonerError, Step, ToolRequests, UsageObserver
from .tools import SPECS, ToolCall, ToolResult

# Modelos com que o formato de pedido abaixo é compatível, segundo a documentação.
MODELS = {
    "claude-opus-5-6": "Padrão. Exige retenção de dados de 30 dias na organização.",
    "claude-opus-5-5": "Alternativa para organizações com retenção zero.",
}
MAX_TOKENS = 16_000
TIMEOUT_SECONDS = 300
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_STOP_ERRORS = {
    "refusal": "recusa",
    "max_tokens": "resposta_truncada",
    "schema_enforcement_failed": "esquema_nao_cumprido",
}
# Erros do SDK pelo nome da classe, do mais específico ao mais geral: dispensa importá-lo nos testes.
_API_ERRORS = {
    "AuthenticationError": "credencial_recusada",
    "PermissionDeniedError": "sem_permissao",
    "NotFoundError": "modelo_nao_encontrado",
    "BadRequestError": "pedido_recusado",
    "RateLimitError": "limite_de_uso",
    "APIConnectionError": "falha_de_rede",
    "APIStatusError": "erro_da_api",
}


class LlmUnavailable(RuntimeError):
    """O modo com LLM foi pedido, mas não pode ser usado neste ambiente."""


def create_client() -> Any:
    """Cliente oficial. A credencial é resolvida pelo SDK e nunca passa por este projeto."""
    try:
        import anthropic
    except ImportError:
        raise LlmUnavailable(
            "O modo com LLM precisa do pacote opcional 'anthropic'. Veja o README ou use o modo por regras."
        ) from None
    return anthropic.Anthropic(timeout=TIMEOUT_SECONDS)


class ClaudeReasoner:
    """Conversa com o modelo. Não executa ferramentas, não aprova nem publica nada."""

    mode = "llm"

    def __init__(self, model: str, client: Any = None) -> None:
        if model not in MODELS:
            raise LlmUnavailable(f"Modelo fora da lista aceita: {', '.join(MODELS)}.")
        self.model = model
        self.observer: UsageObserver | None = None
        self._client = client if client is not None else create_client()
        # O histórico só cresce: os blocos de raciocínio valem apenas na conversa original.
        self._messages: list[dict[str, Any]] = []
        self._tools = [
            {"name": s.name, "description": s.description, "strict": True, "input_schema": for_api(s.parameters)}
            for s in SPECS
        ]

    def next_step(self, results: tuple[ToolResult, ...], feedback: SealedPayload | None) -> Step:
        if results:
            self._messages.append({"role": "user", "content": [_tool_result(result) for result in results]})
        elif feedback:
            self._messages.append({"role": "user", "content": REVISE + _sealed(feedback)})
        elif not self._messages:
            self._messages.append({"role": "user", "content": START})
        response = self._ask(WRITER, self._messages, DRAFT_SCHEMA, tools=self._tools)
        self._messages.append({"role": "assistant", "content": response.content})
        if response.stop_reason == "tool_use":
            calls = tuple(ToolCall(b.id, b.name, b.input) for b in response.content if b.type == "tool_use")
            return ToolRequests(calls)
        return Draft(_last_json(response))

    def select_news(self, news: SealedPayload, allowed: tuple[str, ...]) -> list[str]:
        schema = record(ids=array(one_of(*allowed), MAX_NEWS))
        response = self._ask(NEWS_SELECTOR, [{"role": "user", "content": _sealed(news)}], schema)
        if response.stop_reason != "end_turn":
            raise ReasonerError("parada_inesperada")
        answer = _last_json(response)
        return answer.get("ids") if isinstance(answer, dict) else None  # type: ignore[return-value]

    def _ask(self, system: str, messages: list[dict[str, Any]], schema: Any, **options: Any) -> Any:
        """Um pedido, repetido uma vez se a saída não cumprir o esquema."""
        for attempt in range(2):
            try:
                response = self._client.beta.messages.create(
                    model=self.model,
                    max_tokens=MAX_TOKENS,
                    system=system,
                    messages=list(messages),
                    thinking={"type": "adaptive"},
                    output_config={"effort": "medium", "format": {"type": "json_schema", "schema": for_api(schema)}},
                    betas=[FALLBACK_BETA],
                    fallbacks="default",
                    **options,
                )
            except Exception as error:
                # A mensagem original pode repetir o pedido; só o código segue adiante.
                raise ReasonerError(_error_code(error)) from None
            if self.observer:
                usage = response.usage
                self.observer(response.model, response.stop_reason or "ausente", usage.input_tokens, usage.output_tokens)
            if response.stop_reason in {"tool_use", "end_turn"}:
                return response
            if response.stop_reason != "schema_enforcement_failed" or attempt:
                break
        raise ReasonerError(_STOP_ERRORS.get(response.stop_reason, "parada_inesperada"))


def _sealed(payload: SealedPayload) -> str:
    if not isinstance(payload, SealedPayload):
        raise TypeError("Só conteúdo lacrado pode ser enviado ao LLM.")
    return payload.content


def _tool_result(result: ToolResult) -> dict[str, Any]:
    return {
        "type": "tool_result", "tool_use_id": result.call_id, "content": _sealed(result.payload), "is_error": result.failed,
    }


def _last_json(response: Any) -> Any:
    text = next((block.text for block in reversed(response.content) if block.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError:
        return None  # o orquestrador trata como estrutura inválida


def _error_code(error: Exception) -> str:
    names = (kind.__name__ for kind in type(error).__mro__)
    return next((_API_ERRORS[name] for name in names if name in _API_ERRORS), "erro_inesperado")

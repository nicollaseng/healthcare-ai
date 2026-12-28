"""Erros previstos: a mensagem é escrita pelo projeto, sem dados da base, e pode ser mostrada."""

from .agent.llm import LlmUnavailable
from .agent.orchestrator import AgentError
from .governance.audit import AuditError
from .ingestion.download import IntegrityError
from .ingestion.pipeline import IngestionError, SchemaError
from .review import ReviewError
from .runs import RunError
from .storage.repository import DatabaseNotReady

EXPECTED_ERRORS = (
    IntegrityError, IngestionError, SchemaError, DatabaseNotReady, LlmUnavailable, AgentError, RunError, ReviewError, AuditError,
)

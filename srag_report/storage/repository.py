"""Consultas controladas: conexão só de leitura e SQL fixo, sem texto livre do agente."""

from __future__ import annotations

import sqlite3
import weakref
from datetime import date
from pathlib import Path
from typing import Any

from .writer import DAILY_COUNTERS

ALLOWED_TABLES = frozenset({"metadata", "cases_daily", "breakdown_monthly", "icu_census", "quality"})
ALLOWED_FUNCTIONS = frozenset({"sum", "substr", "coalesce"})

_TOTALS = ", ".join(f"COALESCE(SUM({name}), 0) AS {name}" for name in DAILY_COUNTERS)
QUERIES: dict[str, str] = {
    "metadata": "SELECT key, value FROM metadata",
    "totals": f"SELECT {_TOTALS} FROM cases_daily WHERE onset_date BETWEEN :start AND :end",
    "daily": "SELECT onset_date AS period, cases FROM cases_daily"
    " WHERE onset_date BETWEEN :start AND :end ORDER BY onset_date",
    "monthly": "SELECT substr(onset_date, 1, 7) AS period, SUM(cases) AS cases FROM cases_daily"
    " WHERE onset_date BETWEEN :start AND :end GROUP BY period ORDER BY period",
    "breakdown": "SELECT category, SUM(cases) AS cases, SUM(closed) AS closed, SUM(deaths) AS deaths"
    " FROM breakdown_monthly WHERE dimension = :dimension AND month BETWEEN :start AND :end"
    " GROUP BY category ORDER BY cases DESC, category",
    "icu_census": "SELECT day AS period, patients FROM icu_census WHERE day BETWEEN :start AND :end ORDER BY day",
    "quality": "SELECT file_year, kind, rule, affected, total FROM quality"
    " ORDER BY file_year, kind, affected DESC, rule",
}


class DatabaseNotReady(RuntimeError):
    """O banco agregado ainda não foi criado."""


def _authorize(action: int, first: str | None, second: str | None, _db: str | None, _trigger: str | None) -> int:
    """Defesa em profundidade: nega tudo que não seja leitura das tabelas agregadas."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and first in ALLOWED_TABLES:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (second or "").lower() in ALLOWED_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class SragRepository:
    """Acesso somente de leitura aos agregados, por consultas nomeadas.

    Devolve contagens exatas para uso interno. O controle de divulgação é
    aplicado na camada de análise, antes de qualquer saída.

    A conexão fica aberta: uma ingestão simultânea troca o arquivo, e consultas em bancos
    diferentes escapariam da retenção decidida para o primeiro.
    """

    def __init__(self, database: Path) -> None:
        if not database.exists():
            raise DatabaseNotReady("Banco agregado ausente. Execute: python3 -m srag_report ingest")
        # Usada por uma thread de cada vez, mas o descarte do objeto pode ocorrer em outra.
        uri = f"{database.resolve().as_uri()}?mode=ro"
        self._connection = sqlite3.connect(uri, uri=True, check_same_thread=False)
        weakref.finalize(self, self._connection.close)
        self._connection.row_factory = sqlite3.Row
        self._connection.set_authorizer(_authorize)
        self.metadata: dict[str, str] = {row["key"]: row["value"] for row in self._run("metadata")}

    @property
    def reference_date(self) -> date:
        return date.fromisoformat(self.metadata["reference_date"])

    @property
    def first_date(self) -> date:
        return date.fromisoformat(self.metadata["first_date"])

    @property
    def snapshot_date(self) -> date:
        return date.fromisoformat(self.metadata["snapshot_date"])

    def totals(self, start: date, end: date) -> dict[str, int]:
        """Soma de todos os contadores no período, pela data dos primeiros sintomas."""
        return self._run("totals", start=start.isoformat(), end=end.isoformat())[0]

    def daily(self, start: date, end: date) -> dict[str, int]:
        return self._series("daily", "cases", start, end)

    def monthly(self, start: date, end: date) -> dict[str, int]:
        return self._series("monthly", "cases", start, end)

    def icu_census(self, start: date, end: date) -> dict[str, int]:
        return self._series("icu_census", "patients", start, end)

    def breakdown(self, dimension: str, start: date, end: date) -> list[dict[str, Any]]:
        """Totais por categoria, de meses inteiros da base."""
        return self._run("breakdown", dimension=dimension, start=f"{start:%Y-%m}", end=f"{end:%Y-%m}")

    def quality(self) -> list[dict[str, Any]]:
        return self._run("quality")

    def _series(self, name: str, column: str, start: date, end: date) -> dict[str, int]:
        rows = self._run(name, start=start.isoformat(), end=end.isoformat())
        return {row["period"]: row[column] for row in rows}

    def _run(self, name: str, **parameters: str) -> list[dict[str, Any]]:
        return [dict(row) for row in self._connection.execute(QUERIES[name], parameters)]

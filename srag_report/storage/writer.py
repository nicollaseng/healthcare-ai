"""Gravação atômica do banco agregado. Usada só pela ingestão."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..ingestion.pipeline import Aggregates

SCHEMA = Path(__file__).with_name("schema.sql")

DAILY_COUNTERS = (
    "cases",
    "hospitalized",
    "icu_yes",
    "icu_no",
    "icu_unknown",
    "outcome_cure",
    "outcome_death_srag",
    "outcome_death_other",
    "outcome_open",
    "flu_yes",
    "flu_no",
    "flu_unknown",
    "covid_yes",
    "covid_no",
    "covid_unknown",
)


def write_database(database: Path, metadata: Mapping[str, str], data: Aggregates) -> None:
    """Cria um banco novo e só substitui o anterior se tudo for gravado."""
    database.parent.mkdir(parents=True, exist_ok=True)
    temporary = database.with_name(database.name + ".tmp")
    temporary.unlink(missing_ok=True)
    temporary.touch(mode=0o600, exist_ok=False)  # restrito antes de receber qualquer dado
    with closing(sqlite3.connect(temporary)) as connection, connection:
        connection.executescript(SCHEMA.read_text(encoding="utf-8"))
        connection.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
        marks = ", ".join("?" * (len(DAILY_COUNTERS) + 1))
        connection.executemany(
            f"INSERT INTO cases_daily VALUES ({marks})",
            ((day, *(counts[name] for name in DAILY_COUNTERS)) for day, counts in data.daily.items()),
        )
        connection.executemany(
            "INSERT INTO breakdown_monthly VALUES (?, ?, ?, ?, ?, ?)",
            ((*key, counts["cases"], counts["closed"], counts["deaths"]) for key, counts in data.breakdown.items()),
        )
        connection.executemany("INSERT INTO icu_census VALUES (?, ?)", data.census())
        connection.executemany(
            "INSERT INTO quality VALUES (?, ?, ?, ?, ?)",
            [(year, "exclusion", rule, count, data.rows[year]) for (year, rule), count in data.exclusions.items()]
            + [(year, "issue", rule, count, data.accepted[year]) for (year, rule), count in data.issues.items()],
        )
    temporary.replace(database)

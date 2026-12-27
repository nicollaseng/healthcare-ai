"""Cálculo independente: lê as linhas sintéticas direto, sem ingestão, banco ou SQL do projeto."""

from __future__ import annotations

from datetime import date, timedelta

Row = dict[str, str]


def expected_metrics(rows: dict[int, list[Row]], reference: date, residents: int) -> dict[str, float]:
    """Valor esperado das métricas calculadas da base, pela definição escrita no relatório."""
    cases = [(date.fromisoformat(row["DT_SIN_PRI"]), row) for year in rows.values() for row in year]

    def between(first: date, last: date) -> list[Row]:
        return [row for onset, row in cases if first <= onset <= last]

    def days_back(days: int, shift: int = 0) -> list[Row]:
        last = reference - timedelta(days=shift)
        return between(last - timedelta(days=days - 1), last)

    def share(selected: list[Row], column: str, yes: set[str], known: set[str]) -> float:
        values = [row[column] for row in selected]
        return 100 * sum(v in yes for v in values) / sum(v in known for v in values)

    month, year = days_back(30), between(date(reference.year, 1, 1), reference)
    return {
        "case_growth_30d": 100 * (len(month) / len(days_back(30, 30)) - 1),
        "case_growth_7d": 100 * (len(days_back(7)) / len(days_back(7, 7)) - 1),
        "case_growth_year": 100 * (len(month) / len(days_back(30, 364)) - 1),
        "fatality_30d": share(month, "EVOLUCAO", {"2"}, {"1", "2", "3"}),
        "fatality_12m": share(year, "EVOLUCAO", {"2"}, {"1", "2", "3"}),
        "mortality_12m": 100_000 * sum(row["EVOLUCAO"] == "2" for row in year) / residents,
        "icu_admission_30d": share(month, "UTI", {"1"}, {"1", "2"}),
        "flu_vaccinated_cases_30d": share(month, "VACINA", {"1"}, {"1", "2"}),
        "covid_vaccinated_cases_30d": share(month, "VACINA_COV", {"1"}, {"1", "2"}),
    }

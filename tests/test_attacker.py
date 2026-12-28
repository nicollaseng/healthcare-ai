"""Atacante independente: combina todos os campos publicados e procura grupos de 1 a 4.

Não usa ``governance.disclosure``. As bases são sintéticas, esparsas e geradas com
semente fixa, para que haja muitas células pequenas a esconder.
"""

import random
import tempfile
import unittest
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

from srag_report.analytics.service import DIMENSIONS, AnalyticsService

from .synthetic import REFERENCE, build_repository, make_row

SEEDS = range(40)
PROPORTIONS = ("fatality_30d", "icu_admission_30d", "flu_vaccinated_cases_30d", "covid_vaccinated_cases_30d")
PUBLISHED_METRIC_FIELDS = {
    "id", "group", "label", "status", "value", "unit", "numerator", "denominator", "completeness_pct",
    "formula", "period_start", "period_end", "source", "source_url", "caveats",
}


def sparse_rows(seed: int) -> dict[int, list[dict[str, str]]]:
    """Base com volume e proporções aleatórios, de muito esparsa a moderada."""
    source = random.Random(seed)
    daily_limit = source.choice((2, 6, 12, 25))
    rates = {name: source.choice((0.01, 0.1, 0.5, 0.97)) for name in ("death", "open", "icu", "unknown", "vaccine")}
    rows: dict[int, list[dict[str, str]]] = {2023: [], 2024: []}
    day = date(2023, 11, 1)
    while day <= REFERENCE:
        for _ in range(source.randint(daily_limit // 2, daily_limit)):
            unknown = source.random() < rates["unknown"]
            rows[2023 if day <= date(2023, 12, 30) else 2024].append(
                make_row(
                    day,
                    EVOLUCAO="" if source.random() < rates["open"] else "2" if source.random() < rates["death"] else "1",
                    UTI="9" if unknown else "1" if source.random() < rates["icu"] else "2",
                    VACINA="9" if unknown else "1" if source.random() < rates["vaccine"] else "2",
                    VACINA_COV="1" if source.random() < rates["vaccine"] else "2",
                    NU_IDADE_N=str(source.choice((0, 3, 10, 30, 60, 80))),
                    CLASSI_FIN=source.choices(("1", "2", "3", "4", "5"), (30, 10, 0.3, 30, 30))[0],
                )
            )
        day += timedelta(days=1)
    return rows


class Attacker:
    """Vê só o que é publicado e devolve toda contagem que consegue deduzir."""

    def __init__(self, service: AnalyticsService) -> None:
        self.metrics = {name: service.metric(name).to_dict() for name in service.metric_ids}
        self.daily = [(p.period, p.cases, p.average) for p in service.series("daily_30d").points]
        self.monthly = {p.period: p.cases for p in service.series("monthly_12m").points}
        self.breakdowns = {name: service.breakdown(name) for name in DIMENSIONS}

    def deductions(self) -> Iterator[tuple[str, int]]:
        yield from self._from_daily()
        yield from self._from_windows()
        yield from self._from_proportions()
        yield from self._from_nested_proportions()
        yield from self._from_breakdowns()

    def _pair(self, name: str) -> tuple[int, int] | None:
        metric = self.metrics[name]
        return None if metric["value"] is None else (metric["numerator"], metric["denominator"])

    def _warmup(self) -> list[int]:
        """Reconstrói os seis dias anteriores à janela a partir das médias móveis."""
        sums = [round(average * 7) for _, _, average in self.daily]
        cases = [count for _, count, _ in self.daily]
        older = [cases[i] - (sums[i] - sums[i - 1]) for i in range(1, 7)]
        return [*older]

    def _from_daily(self) -> Iterator[tuple[str, int]]:
        if self.daily:
            yield from ((f"dia {day}", count) for day, count, _ in self.daily)
            yield from ((f"aquecimento {i}", count) for i, count in enumerate(self._warmup()))

    def _from_windows(self) -> Iterator[tuple[str, int]]:
        month, week, year = (self._pair(f"case_growth_{name}") for name in ("30d", "7d", "year"))
        yield from ((f"mes {name}", count) for name, count in self.monthly.items())
        for name, pair in (("30d", month), ("7d", week), ("ano", year)):
            if pair:
                yield from ((f"{name} atual", pair[0]), (f"{name} anterior", pair[1]))
        if month and week:
            yield "30d menos 7d", month[0] - week[0]
            yield "30d menos 14d", month[0] - sum(week)
        if self.daily and self.monthly:
            in_month = {name: sum(c for d, c, _ in self.daily if d.startswith(name)) for name in self.monthly}
            yield from ((f"mes {name} menos dias", self.monthly[name] - count) for name, count in in_month.items() if count)
        complete_month = self._pair("case_growth_month")
        if complete_month and self.monthly:
            yield "mes publicado duas vezes", self.monthly["2024-11"] - complete_month[0]
            yield "mes anterior publicado duas vezes", self.monthly["2024-10"] - complete_month[1]

    def _total_30d(self) -> int | None:
        growth = self._pair("case_growth_30d")
        return growth[0] if growth else sum(c for _, c, _ in self.daily) if self.daily else None

    def _from_proportions(self) -> Iterator[tuple[str, int]]:
        for name in (*PROPORTIONS, "fatality_12m"):
            if pair := self._pair(name):
                part, known = pair
                yield f"{name} parte", part
                yield f"{name} complemento", known - part
                # Completude publicada x denominador devolve o total com boa precisão.
                total = round(100 * known / self.metrics[name]["completeness_pct"])
                if known < 1000:
                    yield f"{name} sem informacao", total - known
                if name != "fatality_12m" and self._total_30d() is not None:
                    yield f"{name} fora do denominador", self._total_30d() - known

    def _from_nested_proportions(self) -> Iterator[tuple[str, int]]:
        month, year = self._pair("fatality_30d"), self._pair("fatality_12m")
        mortality = self._pair("mortality_12m")
        if mortality:
            yield "obitos em 12 meses", mortality[0]
        if month and year:
            yield "obitos fora da janela", year[0] - month[0]
            yield "encerrados fora da janela", year[1] - month[1]
            yield "nao obitos fora da janela", (year[1] - year[0]) - (month[1] - month[0])
        if month and mortality:
            yield "mortalidade menos janela", mortality[0] - month[0]
        if mortality and self.monthly:
            yield "nao obitos em 12 meses", sum(self.monthly.values()) - mortality[0]
        if year and self.monthly:
            yield "abertos em 12 meses", sum(self.monthly.values()) - year[1]

    def _from_breakdowns(self) -> Iterator[tuple[str, int]]:
        total = sum(self.monthly.values()) if self.monthly else None
        for name, rows in self.breakdowns.items():
            yield from ((f"{name} {row['category']}", row["cases"]) for row in rows)
            if rows and total is not None:
                yield f"{name} residuo", total - sum(row["cases"] for row in rows)


class AttackTests(unittest.TestCase):
    def services(self):
        for seed in SEEDS:
            with tempfile.TemporaryDirectory() as directory:
                repository, manifest = build_repository(Path(directory), sparse_rows(seed))
                yield seed, repository, AnalyticsService(repository, manifest)

    def test_no_small_group_can_be_deduced(self):
        published = withheld = 0
        for seed, repository, service in self.services():
            leaks = [name for name, count in Attacker(service).deductions() if 0 < abs(count) < 5]
            with self.subTest(seed=seed):
                self.assertEqual(leaks, [])
                self._check_hidden_parts(repository, service)
            withheld += len(service.withheld)
            published += len(service.releases)
        # O teste só vale se as bases realmente exercitarem os dois lados do controle.
        self.assertGreater(withheld, 20)
        self.assertGreater(published, 200)

    def _check_hidden_parts(self, repository, service):
        """A letalidade por categoria permite estimar óbitos: nenhuma parte dela pode ser pequena."""
        for dimension in DIMENSIONS:
            true_rows = {
                row["category"]: row for row in repository.breakdown(dimension, date(2024, 1, 1), REFERENCE)
            }
            for row in service.breakdown(dimension):
                if truth := true_rows.get(row["category"]):
                    self.assertGreaterEqual(truth["closed"], 20)
                    parts = (truth["deaths"], truth["closed"] - truth["deaths"], truth["cases"] - truth["closed"])
                    self.assertFalse(any(0 < part < 5 for part in parts), row["category"])

    def test_withheld_metric_has_no_number_in_any_field(self):
        for _, _, service in self.services():
            for name in service.withheld:
                if name in service.metric_ids:
                    metric = service.metric(name).to_dict()
                    self.assertEqual(metric.keys(), PUBLISHED_METRIC_FIELDS)
                    for field in ("value", "numerator", "denominator", "completeness_pct"):
                        self.assertIsNone(metric[field], (name, field))


if __name__ == "__main__":
    unittest.main()

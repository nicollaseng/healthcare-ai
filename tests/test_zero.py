"""O zero como pista: um atacante exaustivo sobre bases sintéticas mínimas.

O atacante conhece o código, enumera todas as bases de um universo pequeno e guarda
as que produziriam exatamente a mesma saída, inclusive os avisos de retenção. Há
reconstrução quando todas elas concordam em uma contagem de 1 a 4 pessoas.
"""

import json
import unittest
from collections import defaultdict
from datetime import date, timedelta
from itertools import product

from srag_report.analytics.service import DIMENSIONS, SERIES, AnalyticsService
from srag_report.governance.disclosure import version_risks
from srag_report.ingestion.manifest import load_manifest

from .synthetic import REFERENCE

MANIFEST = load_manifest()
RECENT, OLDER = REFERENCE - timedelta(days=3), date(2024, 6, 10)
EMPTY = (0, 0, 0)


class Counts:
    """Repositório em memória. Cada dia tem ``(casos, encerrados, óbitos)``."""

    reference_date, snapshot_date, first_date = REFERENCE, date(2025, 6, 26), date(2023, 1, 1)
    metadata = {"dataset": "x", "source_url": "x", "first_date": "2023-01-01", "rows_accepted": "1", "rows_read": "1"}

    def __init__(self, days):
        self.days = days

    def _select(self, start, end):
        return {day: value for day, value in self.days.items() if start <= day <= end}

    def totals(self, start, end):
        cases, closed, deaths = (sum(v[i] for v in self._select(start, end).values()) for i in range(3))
        return defaultdict(int, cases=cases, hospitalized=cases, outcome_death_srag=deaths, outcome_cure=closed - deaths)

    def daily(self, start, end):
        return {day.isoformat(): v[0] for day, v in self._select(start, end).items() if v[0]}

    def monthly(self, start, end):
        months = defaultdict(int)
        for day, value in self._select(start, end).items():
            months[f"{day:%Y-%m}"] += value[0]
        return months

    def icu_census(self, start, end):
        return {}

    def breakdown(self, dimension, start, end):
        """Uma categoria por dia da base: o pior caso, em que o recorte isola cada parte."""
        rows = [{"category": f"{day:%m}", "cases": v[0], "closed": v[1], "deaths": v[2]}
                for day, v in self._select(start, end).items() if v[0]]
        return rows if dimension == "age_band" else rows and [
            {"category": "x"} | {name: sum(row[name] for row in rows) for name in ("cases", "closed", "deaths")}]


def service(days):
    return AnalyticsService(Counts(days), MANIFEST)


def output(published):
    """Tudo que o leitor vê, com textos e avisos."""
    return json.dumps([
        [published.metric(name).to_dict() for name in published.metric_ids],
        [published.series(name).to_dict() for name in SERIES],
        {name: published.breakdown(name) for name in DIMENSIONS},
    ])


def secrets(days):
    """Contagens que não podem ser descobertas quando valem de 1 a 4."""
    result = {}
    recent, older = days.get(RECENT, EMPTY), days.get(OLDER, EMPTY)
    for name, (cases, closed, deaths) in {
        "recente": recent, "antigo": older, "total": tuple(a + b for a, b in zip(recent, older)),
    }.items():
        result |= {f"{name}: casos": cases, f"{name}: obitos": deaths, f"{name}: vivos": closed - deaths,
                   f"{name}: abertos": cases - closed, f"{name}: nao obitos": cases - deaths}
    return result


def reconstructed(universe, target=lambda _: True):
    """Contagens de 1 a 4 iguais em todas as bases com a mesma saída.

    Só as bases em ``target`` são atacadas. As demais existem porque um universo sem
    folga criaria certezas falsas: o próprio limite do teste eliminaria alternativas.
    """
    possible = defaultdict(lambda: defaultdict(set))
    attacked = set()
    for seen, days in universe:
        if target(days):
            attacked.add(seen)
        for name, count in secrets(days).items():
            possible[seen][name].add(count)
    return {(name, *values) for seen in attacked for name, values in possible[seen].items()
            if len(values) == 1 and 0 < min(values) < 5}


def compositions(cases):
    return [(n, closed, deaths) for n in cases for closed in range(n + 1) for deaths in range(closed + 1)]


class ZeroTests(unittest.TestCase):
    def attack(self, bases, target=lambda _: True):
        return reconstructed([(output(service(days)), days) for days in bases], target)

    def test_minimal_base(self):
        """Até 4 casos em cada um de dois dias: total, denominadores, séries e recortes."""
        small = compositions(range(7))
        bases = [{RECENT: a, OLDER: b} for a, b in product(small, small) if a[0] + b[0]]
        self.assertEqual(self.attack(bases, lambda days: max(days[RECENT][0], days[OLDER][0]) <= 4), set())

    def test_around_the_minimum_denominator(self):
        """Perto de 20 casos, o motivo da retenção não pode revelar quantos estão sem desfecho."""
        bases = [{RECENT: value} for value in compositions((19, 20, 21, 23))]
        self.assertEqual(self.attack(bases), set())

    def test_zero_and_withheld_are_not_told_apart(self):
        """Sem óbitos ou com 1 a 4, a saída é a mesma: "retido" não significa "de 1 a 4"."""
        for cases in (3, 30, 300):
            seen = {output(service({RECENT: (cases, cases, deaths)})) for deaths in range(min(cases, 4) + 1)}
            with self.subTest(cases=cases):
                self.assertEqual(len(seen), 1)

    def test_zero_followed_by_a_new_version(self):
        """Poucos casos acrescentados entre versões; vale só para as que a revisão deixaria liberar."""
        fixed = (60, 50, 20)
        additions = compositions(range(5))
        blocked = 0
        for start in ((0, 0, 0), (30, 30, 0), (30, 25, 10)):
            first = service({RECENT: start, OLDER: fixed})
            universe = []
            for extra in additions:
                days = {RECENT: tuple(a + b for a, b in zip(start, extra)), OLDER: fixed}
                second = service(days)
                if version_risks(first.releases, second.releases):
                    blocked += 1
                    continue
                universe.append((output(second), {RECENT: extra}))
            with self.subTest(start=start):
                self.assertEqual(reconstructed(universe), set())
        self.assertGreater(blocked, 0)


if __name__ == "__main__":
    unittest.main()

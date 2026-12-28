"""Métricas e séries conferidas contra valores calculados à mão."""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from srag_report.analytics.metrics import Status, month_end, month_start
from srag_report.analytics.service import AnalyticsService

from .synthetic import build_repository, typical_day


class GoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.service = AnalyticsService(*build_repository(Path(cls.temporary.name)))

    def assert_metric(self, name, value, numerator=None, denominator=None, completeness=None):
        metric = self.service.metric(name)
        self.assertEqual(
            (metric.value, metric.numerator, metric.denominator, metric.completeness_pct),
            (value, numerator, denominator, completeness),
            name,
        )

    def test_growth(self):
        self.assert_metric("case_growth_30d", 100.0, 1200, 600)
        self.assert_metric("case_growth_7d", 0.0, 280, 280)
        self.assert_metric("case_growth_year", 100.0, 1200, 600)
        # Novembro: 28 dias x 20 + 2 dias x 40 = 640 em 30 dias; outubro: 620 em 31 dias.
        self.assert_metric("case_growth_month", 6.7, 640, 620)

    def test_fatality_uses_only_known_outcomes(self):
        self.assert_metric("fatality_30d", 16.7, 180, 1080, 90.0)

    def test_population_mortality(self):
        # 333 dias x 3 + 30 dias x 6 = 1.179 óbitos; 1.179 / 212.583.750 x 100 mil = 0,55.
        self.assert_metric("mortality_12m", 0.6, 1179, 212_583_750)

    def test_icu(self):
        self.assert_metric("icu_admission_30d", 37.5, 360, 960, 80.0)
        # 30 + 36 + 42 + 48 + 54 + 25 dias x 60 = 1.710 pacientes-dia.
        self.assert_metric("icu_census_30d", 57.0)

    def test_vaccination_among_cases(self):
        self.assert_metric("flu_vaccinated_cases_30d", 33.3, 300, 900, 75.0)
        self.assert_metric("covid_vaccinated_cases_30d", 66.7, 720, 1080, 90.0)

    def test_unsupported_metrics_are_declared_unavailable(self):
        for name in ("icu_occupancy", "covid_coverage"):
            metric = self.service.metric(name)
            self.assertEqual((metric.status, metric.value), (Status.UNAVAILABLE, None))
            self.assertTrue(metric.caveats)

    def test_external_and_proxy_metrics_are_labelled(self):
        coverage = self.service.metric("flu_coverage_60plus")
        self.assertEqual((coverage.status, coverage.value), (Status.EXTERNAL, 48.4))
        self.assertTrue(coverage.source_url.startswith("https://www2.camara.leg.br/"))
        self.assertIn("Meta: 90%. Em 2023: 63,3%.", coverage.caveats)
        for name in ("icu_admission_30d", "icu_census_30d", "flu_vaccinated_cases_30d"):
            self.assertEqual(self.service.metric(name).status, Status.PROXY)

    def test_daily_series(self):
        points = self.service.series("daily_30d").points
        self.assertEqual((len(points), points[0].period, points[-1].period), (30, "2024-11-29", "2024-12-28"))
        # Primeiro ponto: seis dias de 20 casos e um de 40.
        self.assertEqual((points[0].cases, points[0].average, points[-1].average), (40, 22.9, 40.0))

    def test_monthly_series_marks_incomplete_month(self):
        points = self.service.series("monthly_12m").points
        self.assertEqual([p.period for p in points], [f"2024-{month:02d}" for month in range(1, 13)])
        self.assertEqual([p.partial for p in points], [False] * 11 + [True])
        self.assertEqual((points[0].cases, points[-1].cases), (620, 1120))

    def test_breakdown_adds_up(self):
        rows = self.service.breakdown("age_band")
        self.assertEqual(sum(row["cases"] for row in rows), 363 * 20 + 30 * 20)
        self.assertEqual(rows[0]["category"], "65 ou mais")
        self.assertEqual(rows[0]["share_pct"], 40.0)

    def test_profile_exposes_reference_and_snapshot(self):
        profile = self.service.profile()
        self.assertEqual((profile["reference_date"], profile["snapshot_date"]), ("2024-12-28", "2025-06-26"))


class InsufficientDataTests(unittest.TestCase):
    def test_short_base_does_not_invent_growth(self):
        with tempfile.TemporaryDirectory() as directory:
            service = AnalyticsService(*build_repository(Path(directory), {2024: list(typical_day(date(2024, 5, 10)))}))
            for name in ("case_growth_30d", "case_growth_7d", "case_growth_year", "case_growth_month"):
                self.assertEqual(service.metric(name).status, Status.UNAVAILABLE, name)


class CalendarTests(unittest.TestCase):
    def test_month_limits(self):
        self.assertEqual(month_start(date(2024, 3, 31), 1), date(2024, 2, 1))
        self.assertEqual(month_start(date(2024, 1, 15), 11), date(2023, 2, 1))
        self.assertEqual(month_end(date(2024, 2, 10)), date(2024, 2, 29))
        self.assertEqual(month_end(date(2024, 12, 1)), date(2024, 12, 31))


if __name__ == "__main__":
    unittest.main()

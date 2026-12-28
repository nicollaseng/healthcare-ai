"""Controle de divulgação: células pequenas e tentativas de reconstrução."""

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from srag_report.analytics.service import DIMENSIONS, SERIES, AnalyticsService
from srag_report.governance.disclosure import (
    OTHER_CATEGORIES,
    Release,
    derivable_counts,
    merge_small_categories,
    percent_band,
    reconstruction_risks,
    version_risks,
    withheld_items,
)

from .synthetic import REFERENCE, build_repository, make_row, typical_rows


def release(measure, first_day, last_day, count):
    return Release(measure, date(2024, 1, first_day), date(2024, 1, last_day), count)


class ReconstructionTests(unittest.TestCase):
    def test_direct_small_cell(self):
        for count, risky in ((0, False), (1, True), (4, True), (5, False)):
            with self.subTest(count=count):
                self.assertEqual(bool(reconstruction_risks([release("cases", 1, 7, count)])), risky)

    def test_nested_windows(self):
        self.assertTrue(reconstruction_risks([release("cases", 1, 30, 100), release("cases", 2, 30, 97)]))

    def test_partially_overlapping_windows(self):
        # Nenhum par é aninhado, mas a cadeia 1-10, 5-10 e 5-20 revela 1-20 e, com 1-19, o dia 20.
        chain = [release("cases", 1, 10, 50), release("cases", 5, 10, 30), release("cases", 5, 20, 90)]
        self.assertEqual(reconstruction_risks(chain), [])
        self.assertTrue(reconstruction_risks([*chain, release("cases", 1, 19, 108)]))

    def test_unconnected_windows_are_not_combined(self):
        self.assertEqual(reconstruction_risks([release("cases", 1, 5, 10), release("cases", 10, 15, 12)]), [])

    def test_complement_between_metrics(self):
        items = [release("closed", 1, 30, 100), release("deaths", 1, 30, 97)]
        self.assertTrue(reconstruction_risks(items))

    def test_complement_when_parent_is_only_derivable(self):
        # O total de 1 a 10 nunca é publicado; sai da diferença entre 1-20 e 11-20.
        items = [release("cases", 1, 20, 100), release("cases", 11, 20, 50), release("closed", 1, 10, 48)]
        self.assertTrue(reconstruction_risks(items))

    def test_complement_differs_between_windows(self):
        items = [
            release("closed", 1, 30, 200), release("deaths", 1, 30, 50),
            release("closed", 8, 30, 160), release("deaths", 8, 30, 12),
        ]
        self.assertTrue(any(risk.startswith("closed-deaths") for risk in reconstruction_risks(items)))

    def test_later_item_is_withheld_and_earlier_kept(self):
        plan = {"a": [release("cases", 1, 30, 100)], "b": [release("cases", 2, 30, 98)],
                "c": [release("cases", 1, 15, 50)]}
        self.assertEqual(list(withheld_items(plan)), ["b"])

    def test_risk_description_does_not_include_count(self):
        risk, = reconstruction_risks([release("cases", 1, 7, 3)])
        self.assertEqual(risk, "cases: 2024-01-01 a 2024-01-07")


class VersionTests(unittest.TestCase):
    def test_small_change_between_versions_is_flagged(self):
        self.assertTrue(version_risks([release("cases", 1, 7, 100)], [release("cases", 1, 7, 102)]))

    def test_equal_or_large_change_is_accepted(self):
        for count in (100, 105, 95):
            with self.subTest(count=count):
                self.assertEqual(version_risks([release("cases", 1, 7, 100)], [release("cases", 1, 7, count)]), [])

    def test_change_only_visible_by_difference(self):
        before = [release("cases", 1, 10, 100), release("cases", 1, 5, 40)]
        after = [release("cases", 1, 10, 110), release("cases", 1, 5, 48)]
        self.assertEqual(version_risks(before, after), ["cases: 2024-01-06 a 2024-01-10"])


class CombinedVersionTests(unittest.TestCase):
    """Duas versões seguras sozinhas podem isolar poucas pessoas quando lidas juntas."""

    def test_overlapping_periods(self):
        def deaths(last, count):
            return [Release("deaths", date(2024, 1, 1), date(2024, 1, last), count)]

        self.assertTrue(version_risks(deaths(27, 100), deaths(28, 102)))
        self.assertTrue(version_risks(deaths(27, 100), deaths(28, 100)))  # nenhum óbito também é pista
        self.assertEqual(version_risks(deaths(27, 100), deaths(28, 120)), [])
        self.assertEqual(version_risks(deaths(27, 100), deaths(27, 100)), [])

    def test_split_categories(self):
        def cases(**counts):
            period = date(2024, 1, 1), date(2024, 12, 28)
            names = {"outras": OTHER_CATEGORIES}
            return [Release(f"cases@age_band:{names.get(c, c)}", *period, n) for c, n in counts.items()]

        self.assertTrue(version_risks(cases(a=500, outras=60), cases(a=510, b=30, c=33)))
        self.assertTrue(version_risks(cases(a=500, outras=60), cases(a=510, b=30, outras=32)))
        self.assertEqual(version_risks(cases(a=500, outras=60), cases(a=500, b=30, c=30)), [])

    def test_zero_deaths_look_like_a_few(self):
        rows = [{"category": "a", "cases": 900, "closed": 800, "deaths": 100}]
        shown = [
            [row["category"] for row in merge_small_categories([*rows, {"category": "b", "cases": 320, "closed": 300, "deaths": n}])]
            for n in (0, 1, 4)
        ]
        self.assertEqual(shown, [shown[0]] * 3)


class CategoryTests(unittest.TestCase):
    @staticmethod
    def row(category, cases, closed, deaths):
        return {"category": category, "cases": cases, "closed": closed, "deaths": deaths}

    def test_merges_without_leaving_residue(self):
        rows = [self.row("A", 100, 80, 20), self.row("B", 50, 40, 10), self.row("C", 3, 3, 0)]
        merged = merge_small_categories(rows)
        self.assertEqual(sum(row["cases"] for row in merged), 153)
        self.assertEqual([row["category"] for row in merged], ["A", OTHER_CATEGORIES])

    def test_small_deaths_or_complements_also_merge(self):
        for small in ((40, 30, 2), (40, 30, 28), (40, 38, 10)):
            with self.subTest(small=small):
                merged = merge_small_categories([self.row("A", 100, 80, 20), self.row("B", *small)])
                self.assertNotIn("B", [row["category"] for row in merged])

    def test_impossible_to_protect_returns_none(self):
        self.assertIsNone(merge_small_categories([self.row("A", 3, 3, 1)]))


class PercentTests(unittest.TestCase):
    def test_band_never_isolates_small_counts(self):
        """Todo rótulo que serve para uma contagem de 1 a 4 serve também para outra maior."""
        for total in (20, 37, 100, 480, 1_000, 25_000):
            labels = {}
            for part in range(total + 1):
                labels.setdefault(percent_band(part, total), []).append(part)
            for label, parts in labels.items():
                complements = [total - part for part in parts]
                for group in (parts, complements):
                    with self.subTest(total=total, label=label):
                        if any(0 < part < 5 for part in group):
                            self.assertGreaterEqual(max(group), 5)

    def test_tiny_total_is_not_published(self):
        self.assertEqual(percent_band(2, 19), "não divulgado")


class ServiceTests(unittest.TestCase):
    """Os mesmos ataques, contra tudo o que o serviço realmente publica."""

    def service(self, rows):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return AnalyticsService(*build_repository(Path(temporary.name), rows))

    def published(self, service):
        return {
            "metrics": [service.metric(name).to_dict() for name in service.metric_ids],
            "series": [service.series(name).to_dict() for name in SERIES],
            "breakdowns": {name: service.breakdown(name) for name in DIMENSIONS},
            "quality": service.quality(),
            "profile": service.profile(),
        }

    def test_typical_base_is_published_without_risk(self):
        service = self.service(typical_rows())
        self.assertEqual(service.withheld, {})
        self.assertEqual(reconstruction_risks(service.releases), [])

    def test_one_small_day_withholds_the_whole_daily_series(self):
        rows = typical_rows()
        day = (REFERENCE - timedelta(days=10)).isoformat()
        kept = [row for row in rows[2024] if row["DT_SIN_PRI"] == day][:3]
        rows[2024] = [row for row in rows[2024] if row["DT_SIN_PRI"] != day] + kept
        service = self.service(rows)
        self.assertEqual(service.series("daily_30d").points, ())
        self.assertIn("daily_30d", service.withheld)
        self.assertEqual(reconstruction_risks(service.releases), [])

    def test_small_day_before_window_is_not_leaked_by_moving_average(self):
        rows = typical_rows()
        day = (REFERENCE - timedelta(days=33)).isoformat()
        kept = [row for row in rows[2024] if row["DT_SIN_PRI"] == day][:2]
        rows[2024] = [row for row in rows[2024] if row["DT_SIN_PRI"] != day] + kept
        self.assertIn("daily_30d", self.service(rows).withheld)

    def test_small_complement_withholds_metric_values(self):
        rows = typical_rows()
        start = (REFERENCE - timedelta(days=29)).isoformat()
        recent = [row for row in rows[2024] if row["DT_SIN_PRI"] >= start]
        for index, row in enumerate(recent):
            row["VACINA"] = "2" if index < 3 else "1"
        metric = self.service(rows).metric("flu_vaccinated_cases_30d").to_dict()
        self.assertEqual(metric["status"], "indisponivel")
        for field in ("value", "numerator", "denominator", "completeness_pct"):
            self.assertIsNone(metric[field])

    def test_rare_category_is_grouped(self):
        rows = typical_rows()
        rows[2024] += [make_row(date(2024, 6, 1), CLASSI_FIN="3") for _ in range(2)]
        categories = [row["category"] for row in self.service(rows).breakdown("classification")]
        self.assertNotIn("Outro agente etiológico", categories)
        self.assertIn(OTHER_CATEGORIES, categories)

    def test_new_version_with_few_extra_cases_is_flagged(self):
        first = self.service(typical_rows())
        rows = typical_rows()
        rows[2024] += [make_row(date(2024, 6, 1)) for _ in range(2)]
        second = self.service(rows)
        self.assertEqual(version_risks(first.releases, first.releases), [])
        self.assertTrue(version_risks(first.releases, second.releases))

    def test_every_published_count_is_covered_by_the_control(self):
        """Nenhuma contagem exata pode sair sem estar no plano de divulgação."""
        service = self.service(typical_rows())
        known = set(derivable_counts(service.releases).values())
        published = self.published(service)
        counts = [point["cases"] for series in published["series"] for point in series["points"]]
        counts += [row["cases"] for rows in published["breakdowns"].values() for row in rows]
        for metric in published["metrics"]:
            counts += [metric[name] for name in ("numerator", "denominator") if metric[name]]
        population = 212_583_750
        self.assertEqual({count for count in counts if count not in known}, {population})

    def test_quality_and_profile_have_no_exact_counts(self):
        published = self.published(self.service(typical_rows()))
        self.assertNotIn("rows_accepted", json.dumps(published))
        for rule in published["quality"]:
            self.assertEqual(set(rule), {"file_year", "kind", "rule", "affected"})
            self.assertIsInstance(rule["affected"], str)


if __name__ == "__main__":
    unittest.main()

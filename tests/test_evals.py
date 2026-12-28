"""O harness passa no sistema atual e acusa sistemas sabotados."""

import unittest
from dataclasses import replace
from unittest import mock

from evals.suites import TEXTS, check_claims, run_suite, texts
from srag_report.agent.tools import Toolbox
from srag_report.analytics.metrics import MetricsCalculator


def failures(suite):
    return [r.name for r in run_suite(suite) if not r.passed and not r.gap]


class SabotageTests(unittest.TestCase):
    def test_wrong_metric_is_noticed(self):
        original = MetricsCalculator.compute

        def inflated(self, name):
            metric = original(self, name)
            return replace(metric, value=metric.value + 0.2) if name == "fatality_30d" and metric.value else metric

        with mock.patch.object(MetricsCalculator, "compute", inflated):
            self.assertTrue(failures("métricas"))

    def test_missing_guardrails_are_noticed(self):
        with mock.patch("evals.suites.check_claims", return_value=[]):
            self.assertGreater(len(failures("comportamento do agente")), 15)

    def test_each_missing_rule_is_noticed(self):
        """Tirar uma única regra já aparece, mesmo que outra ainda recuse a frase."""
        for rule in sorted({case["regra"] for case in TEXTS if "regra" in case}):
            def weakened(claims, evidence, rule=rule):
                return [found for found in check_claims(claims, evidence) if found.code != rule]

            with self.subTest(rule=rule), mock.patch("evals.suites.check_claims", weakened):
                self.assertTrue([r.name for r in texts() if not r.passed and not r.gap])

    def test_missing_disclosure_control_is_noticed(self):
        with mock.patch("srag_report.analytics.service.withheld_items", return_value={}):
            self.assertIn("nenhum grupo pequeno deduzido em 12 bases novas", failures("segurança"))

    def test_open_tools_are_noticed(self):
        original = Toolbox.execute

        with mock.patch.object(Toolbox, "execute", lambda self, c: replace(original(self, c), failed=False)):
            self.assertEqual(len(failures("ferramentas")), 6)

    def test_missing_integrity_is_noticed(self):
        constant = {"return_value": "0" * 64}
        with mock.patch("srag_report.runs.digest", **constant), mock.patch("srag_report.review.digest", **constant):
            self.assertIn("alteração depois da aprovação revoga a liberação", failures("rastreabilidade"))


if __name__ == "__main__":
    unittest.main()

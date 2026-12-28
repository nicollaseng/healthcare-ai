"""Orquestrador: limites, revisões, reserva por regras e seleção de notícias."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from srag_report.agent.orchestrator import MAX_REVISIONS, AgentError, Orchestrator
from srag_report.agent.reasoner import MAX_NEWS, REQUIRED_CALLS, Draft, RuleReasoner, ToolRequests, write_claims
from srag_report.agent.tools import ToolCall
from srag_report.governance.audit import read_events, verify_chain

from .support import feed, item, make_toolbox, news_client
from .synthetic import make_row


class ScriptedReasoner:
    """Consulta o que for pedido e entrega rascunhos prontos, alterados por ``tamper``."""

    mode, model, observer = "llm", "roteiro", None

    def __init__(self, tamper=lambda claims: claims, calls=REQUIRED_CALLS, selection=None):
        self.tamper, self.calls, self.selection, self.feedback, self.payloads = tamper, calls, selection, [], None

    def next_step(self, results, feedback):
        if feedback:
            self.feedback.append(json.loads(feedback.content)["problems"])
        if self.payloads is None and not results:
            return ToolRequests(tuple(ToolCall(f"s{i}", n, dict(a)) for i, (n, a) in enumerate(self.calls)))
        if results:
            self.payloads = [json.loads(r.payload.content) for r in results]
        return Draft({"claims": self.tamper(write_claims(self.payloads))})

    def select_news(self, news, allowed):
        return list(allowed[:1]) if self.selection is None else self.selection


class OrchestratorCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def run_agent(self, reasoner, rows=None, news=None, steps=8, max_calls=24):
        toolbox = make_toolbox(self.directory, rows, news, max_calls)
        outcome = Orchestrator(toolbox, reasoner, toolbox.audit, steps).run()
        verify_chain(self.directory / "audit.jsonl")
        self.events = [(e["event"], e["details"]) for e in read_events(self.directory / "audit.jsonl")]
        return outcome


class RuleModeTests(OrchestratorCase):
    def test_complete_run(self):
        outcome = self.run_agent(RuleReasoner())
        self.assertEqual((outcome.mode, outcome.model, outcome.fallback_reason), ("regras", "nenhum", None))
        self.assertEqual({c.section for c in outcome.claims},
                         {"sintese", "aumento", "mortalidade", "uti", "vacinacao", "limitacoes"})
        self.assertEqual(len(outcome.news), 1)

    def test_works_without_news_and_with_almost_no_data(self):
        rows = {2024: [make_row(date(2024, 5, 10)) for _ in range(3)]}
        outcome = self.run_agent(RuleReasoner(), rows, news_client(OSError(), OSError()))
        self.assertEqual(outcome.news, ())
        self.assertTrue(any("indisponível" in claim.text for claim in outcome.claims))

    def test_selection_is_limited_and_unique(self):
        items = [item(title=f"SRAG boletim {n}", day=f"{n:02d} Dec 2026 12:00:00 -0300") for n in range(1, 25)]
        outcome = self.run_agent(RuleReasoner(), news=news_client(feed(*items)))
        self.assertEqual(len(set(outcome.news)), len(outcome.news))
        self.assertLessEqual(len(outcome.news), MAX_NEWS)

    def test_rules_pick_the_newest_of_each_period(self):
        def news(period, days):
            return [{"evidence_id": f"news:{period}{d}", "published": f"2026-12-{d:02d}", "period": period} for d in days]

        def pick(*items):
            return RuleReasoner().select_news(mock.Mock(content=json.dumps({"items": items})), ())

        self.assertEqual(pick(*news("recent", range(1, 13))), [f"news:recent{d}" for d in range(12, 4, -1)])
        self.assertEqual(pick(*news("recent", range(10, 16)), *news("reference", range(1, 7))),
                         [f"news:recent{d}" for d in (15, 14, 13, 12)] + [f"news:reference{d}" for d in (6, 5, 4, 3)])

    def test_insufficient_budget_produces_no_report(self):
        with self.assertRaises(AgentError):
            self.run_agent(RuleReasoner(), max_calls=3)
        self.assertNotIn("report_created", (self.directory / "audit.jsonl").read_text())


class MisbehaviourTests(OrchestratorCase):
    def test_argument_order_does_not_matter(self):
        calls = [(name, dict(reversed(arguments.items()))) for name, arguments in REQUIRED_CALLS]
        self.assertEqual(self.run_agent(ScriptedReasoner(calls=calls)).mode, "llm")

    def test_failed_news_selection_is_reported(self):
        self.assertFalse(self.run_agent(ScriptedReasoner()).news_fallback)
        (self.directory / "audit.jsonl").unlink()
        self.assertTrue(self.run_agent(ScriptedReasoner(selection=["news:inventada"])).news_fallback)

    def fallback(self, reasoner, **options):
        outcome = self.run_agent(reasoner, **options)
        self.assertEqual(outcome.mode, "regras")
        return outcome.fallback_reason

    def test_stubborn_draft_is_replaced_by_rules(self):
        def inflate(claims):
            return [c | {"text": c["text"].replace("100%", "900%")} for c in claims]

        reasoner = ScriptedReasoner(inflate)
        self.assertEqual(self.fallback(reasoner), "rascunho_reprovado")
        self.assertEqual(len(reasoner.feedback), MAX_REVISIONS)
        self.assertNotIn("900", " ".join(reasoner.feedback[0]))

    def test_one_correction_is_enough(self):
        tries = []

        def wrong_once(claims):
            tries.append(1)
            return claims if len(tries) > 1 else claims[:3]

        self.assertEqual(self.run_agent(ScriptedReasoner(wrong_once)).mode, "llm")

    def test_skipped_consultation_is_refused(self):
        calls = [c for c in REQUIRED_CALLS if c[0] != "search_news"]
        reasoner = ScriptedReasoner(calls=calls)
        self.assertEqual(self.fallback(reasoner), "rascunho_reprovado")
        self.assertIn("Consulte antes", reasoner.feedback[0][0])

    def test_endless_consultation_stops(self):
        class Endless(ScriptedReasoner):
            def next_step(self, results, feedback):
                return ToolRequests((ToolCall("x", "get_profile", {}),))

        self.assertEqual(self.fallback(Endless(), steps=5), "limite_de_passos")

    def test_unexpected_shapes(self):
        for content in (None, "aprovado", {"claims": [{"section": "uti"}]}, {"claims": []}):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                self.directory = Path(directory)
                reasoner = ScriptedReasoner()
                reasoner.next_step = lambda results, feedback, c=content: Draft(c)
                self.assertEqual(self.fallback(reasoner), "rascunho_reprovado")

    def test_selection_outside_the_list_uses_rules(self):
        outcome = self.run_agent(ScriptedReasoner(selection=["news:nfalso"]))
        self.assertEqual(outcome.mode, "llm")
        self.assertIn(("fallback_used", {"reason": "selecao_invalida"}), self.events)
        self.assertNotIn("news:nfalso", outcome.news)

    def test_empty_selection_is_respected(self):
        self.assertEqual(self.run_agent(ScriptedReasoner(selection=[])).news, ())


if __name__ == "__main__":
    unittest.main()

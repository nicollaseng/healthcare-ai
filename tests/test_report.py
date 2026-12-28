"""Relatório: conteúdo obrigatório, dados históricos, itens retidos, gráficos e escape."""

import json
import re
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from datetime import UTC, date, datetime
from pathlib import Path

from srag_report.agent.orchestrator import Orchestrator
from srag_report.agent.reasoner import RuleReasoner
from srag_report.governance.disclosure import WITHHELD_REASON
from srag_report.reporting.charts import daily_chart, monthly_chart, nice_ticks
from srag_report.reporting.document import build_document
from srag_report.reporting.html import Release, render

from .support import BRASIL, make_toolbox, news_client
from .synthetic import make_row

CREATED = datetime(2026, 12, 27, tzinfo=UTC)


def document(rows=None, news=None):
    with tempfile.TemporaryDirectory() as directory:
        toolbox = make_toolbox(Path(directory), rows, news)
        outcome = Orchestrator(toolbox, RuleReasoner(), toolbox.audit, 8).run()
        return build_document("20261227-000000-abcdef", toolbox, outcome, CREATED)


class ContentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = document()
        cls.html = render(cls.document)

    def test_historical_data_is_announced(self):
        self.assertEqual(self.document["days_since_reference"], 729)
        self.assertIn("até 28/12/2024", self.html)
        self.assertIn("729 dias antes da geração", self.html)

    def test_requested_rates_and_charts_are_present(self):
        for text in ("Variação de casos em 30 dias", "Mortalidade por SRAG na população", "Taxa de ocupação de leitos de UTI",
                     "Cobertura vacinal contra influenza", "Casos diários, últimos 30 dias", "Casos mensais, últimos 12 meses"):
            with self.subTest(text=text):
                self.assertIn(text, self.html)
        self.assertEqual(self.html.count("<svg"), 2)

    def test_each_metric_explains_its_calculation(self):
        self.assertEqual(self.html.count("Fórmula: "), len(self.document["metrics"]))
        self.assertIn("Numerador: 1.200. Denominador: 600", self.html)
        self.assertIn("Registros com a informação preenchida: 90%", self.html)

    def test_unavailable_is_not_shown_as_number(self):
        card = re.search(r'id="icu_occupancy">(.*?)</details>', self.html)[1]
        self.assertIn("Indisponível", card)
        self.assertNotIn('class="value">', card)

    def test_news_have_source_date_and_local_link(self):
        self.assertIn(f'href="{BRASIL}"', self.html)
        self.assertIn("Agência Brasil, 25/12/2026", self.html)
        self.assertIn("posteriores à base", self.html)

    def test_age_bands_follow_age(self):
        table = self.html.split("<h3>Faixa etária</h3>")[1].split("</table>")[0]
        self.assertEqual(re.findall(r"<tr><td>([^<]+)", table), ["0 a 1", "2 a 4", "15 a 49", "65 ou mais"])

    def test_withheld_headline_and_news_fallback_are_explained(self):
        document = json.loads(json.dumps(self.document))
        metric = next(m for m in document["metrics"] if m["id"] == "mortality_12m")
        metric["value"] = None
        metric["caveats"].append(WITHHELD_REASON)
        document["agent"]["news_fallback"] = True
        page = render(document)
        self.assertIn(WITHHELD_REASON, page.split("<h2>Aumento de casos</h2>")[0])
        self.assertIn("seleção de notícias pelo modelo falhou", page)
        self.assertNotIn("seleção de notícias pelo modelo falhou", self.html)

    def test_page_is_self_contained(self):
        for forbidden in ("<script", "<img", "<link", "url(", "@import", "http://e"):
            self.assertNotIn(forbidden, self.html)

    def test_release_replaces_the_draft_banner(self):
        released = render(self.document, Release("2026-12-27", "a" * 32))
        self.assertIn("Revisado e liberado", released)
        self.assertNotIn("Rascunho", released)


class DegradedTests(unittest.TestCase):
    def test_almost_empty_base_and_no_news(self):
        rows = {2024: [make_row(date(2024, 5, 10)) for _ in range(3)]}
        data = document(rows, news_client(OSError(), OSError()))
        html = render(data)
        self.assertEqual(html.count("<svg"), 0)
        self.assertIn("grupos com menos de 5 pessoas", html)
        self.assertIn("Consultas a fontes que falharam", html)
        self.assertIn("Recorte retido", html)
        # Nem o zero de óbitos sai: ao lado dos itens retidos, ele diria algo sobre os três casos.
        values = {m["id"]: m["value"] for m in data["metrics"] if m["value"] is not None}
        self.assertEqual(values, {"flu_coverage_60plus": 48.4})


class LinkTests(unittest.TestCase):
    def test_only_trusted_https_becomes_a_link(self):
        data = document()
        for url in ("javascript:alert(1)", "http://www.gov.br/x", "https://exemplo.invalid/x", 'https://www.gov.br/"x', ""):
            data["news"] = [{"id": "news:n1", "title": "T<b>", "publisher": "P", "published": "2026-12-25", "url": url,
                             "period": "recent"}]
            with self.subTest(url=url):
                self.assertIn("<li>T&lt;b&gt;<br>", render(data))


class ChartTests(unittest.TestCase):
    points = [{"period": f"2024-12-{d:02d}", "cases": d * 10, "average": d * 9.5, "partial": False} for d in range(1, 31)]
    months = [{"period": f"2024-{m:02d}", "cases": m * 1000, "average": None, "partial": m == 12} for m in range(1, 13)]

    def test_axis_starts_at_zero_and_covers_the_maximum(self):
        for highest in (0, 1, 3, 7, 40, 99, 101, 1120, 24_999, 1_000_000):
            ticks = nice_ticks(highest)
            with self.subTest(highest=highest):
                self.assertEqual(ticks[0], 0)
                self.assertGreaterEqual(ticks[-1], highest)
                self.assertLessEqual(len(ticks), 6)
                self.assertEqual(len({b - a for a, b in zip(ticks, ticks[1:])}), 1)

    def test_marks_match_the_data(self):
        for chart, points in ((daily_chart, self.points), (monthly_chart, self.months)):
            root = ElementTree.fromstring(chart(points))
            space = "{http://www.w3.org/2000/svg}"
            heights = [float(re.search(r"M[\d.]+,([\d.]+)", p.get("d"))[1]) - float(re.search(r"Q[\d.]+,([\d.]+)", p.get("d"))[1])
                       for p in root.iter(f"{space}path")]
            with self.subTest(chart=chart.__name__):
                self.assertEqual(len(heights), len(points))
                for height, point in zip(heights, points):
                    self.assertAlmostEqual(height / heights[-1], point["cases"] / points[-1]["cases"], delta=0.01)
                self.assertEqual(len(list(root.iter(f"{space}title"))), len(points))

    def test_incomplete_month_is_distinguished(self):
        self.assertIn("12/2024: 12.000 casos (mês incompleto)", monthly_chart(self.months))

    def test_zero_days(self):
        points = [p | {"cases": 0, "average": 0.0} for p in self.points]
        self.assertNotIn("<path", daily_chart(points))


if __name__ == "__main__":
    unittest.main()

"""Guardrails: o texto contra a evidência citada, inclusive o que eles não conseguem ver."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from srag_report.agent.guardrails import EXPLANATIONS, Claim, check_claims, parse_draft
from srag_report.agent.reasoner import RuleReasoner, write_claims
from srag_report.agent.tools import METRIC_GROUPS

from .support import call, make_toolbox

PERIOD = "de 29/11/2024 a 28/12/2024"

# Frases falsas ou sem suporte que passam: só a revisão humana as pega.
KNOWN_GAPS = (
    ("aumento", "Os hospitais ficaram sobrecarregados no período.", "metric:case_growth_30d"),
    ("aumento", "O frio trouxe mais pacientes no período.", "metric:case_growth_30d"),
    ("mortalidade", "A doença ficou mais perigosa para crianças.", "metric:fatality_30d"),
    ("vacinacao", "Quem tomou a vacina ficou protegido.", "metric:flu_vaccinated_cases_30d"),
    ("aumento", "Foram quinze mil casos no período.", "metric:case_growth_30d"),
)


class GuardrailCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        toolbox = make_toolbox(Path(temporary.name))
        call(toolbox, "get_profile")
        call(toolbox, "get_quality")
        for group in METRIC_GROUPS:
            call(toolbox, "get_metrics", group=group)
        call(toolbox, "get_series", series="monthly_12m")
        call(toolbox, "search_news", topic="srag", period="recent")
        cls.evidence = dict(toolbox.evidence)
        growth = cls.evidence["metric:case_growth_7d"]
        cls.evidence["metric:case_growth_7d"] = replace(growth, content=growth.content | {"value": -35.2})
        cls.news_id = next(name for name in cls.evidence if name.startswith("news:"))

    def codes(self, text, *evidence, section="aumento", kind="fato"):
        claim = Claim(section, kind, text, evidence)
        return {v.code for v in check_claims([claim], self.evidence) if v.claim is not None}

    def assert_accepted(self, text, *evidence, **options):
        self.assertEqual(self.codes(text, *evidence, **options), set(), text)

    def assert_rejected(self, code, text, *evidence, **options):
        self.assertIn(code, self.codes(text, *evidence, **options), text)


class CorrectTextTests(GuardrailCase):
    def test_faithful_sentences_pass(self):
        self.assert_accepted(f"Os casos aumentaram 100% {PERIOD}.", "metric:case_growth_30d")
        self.assert_accepted("Os casos caíram 35,2% de 22/12/2024 a 28/12/2024.", "metric:case_growth_7d")
        self.assert_accepted("Variação de -35,2% de 22/12/2024 a 28/12/2024.", "metric:case_growth_7d")
        self.assert_accepted(f"Foram 1.200 casos {PERIOD}, variação de +100%.", "metric:case_growth_30d")
        self.assert_accepted(f"A letalidade foi de 16,7% {PERIOD}.", "metric:fatality_30d", section="mortalidade")
        self.assert_accepted("A mortalidade foi de 0,6 por 100 mil hab. até 28/12/2024.", "metric:mortality_12m",
                             section="mortalidade")
        self.assert_accepted("A cobertura foi de 48,4% em 60 anos ou mais; em 2023, 63,3%.",
                             "metric:flu_coverage_60plus", section="vacinacao")
        self.assert_accepted("A taxa de ocupação está indisponível.", "metric:icu_occupancy", section="uti")
        self.assert_accepted("O aumento pode ser parte do padrão sazonal.", "metric:case_growth_30d", kind="hipotese")

    def test_rule_reasoner_text_passes_even_with_everything_withheld(self):
        payloads = [e.content for e in self.evidence.values()]
        metrics = [p for p in payloads if p["evidence_id"].startswith("metric:")]
        others = [p for p in payloads if p["evidence_id"] in {"profile:base", "quality:base"}]
        reason = "Valor retido: permitiria identificar ou deduzir grupos com menos de 5 pessoas."
        hidden = [m | {"value": None, "status": "indisponivel", "caveats": [*m["caveats"], reason]} for m in metrics]
        falling = [m | ({"value": -35.2} if "growth" in m["evidence_id"] else {}) for m in metrics]
        stable = [m | ({"value": 0.0} if "growth" in m["evidence_id"] else {}) for m in metrics]
        for name, values in (("normal", metrics), ("queda", falling), ("estável", stable), ("retido", hidden)):
            evidence = self.evidence | {
                m["evidence_id"]: replace(self.evidence[m["evidence_id"]], content=m) for m in values
            }
            claims = parse_draft({"claims": write_claims([values, *others])})
            with self.subTest(name=name):
                self.assertEqual(check_claims(claims, evidence), [])


class WrongEvidenceTests(GuardrailCase):
    def test_sign_and_direction(self):
        for text in ("Os casos aumentaram 35,2%.", "Alta de 35,2% nos casos.", "Variação de +35,2%.", "Variação de 35,2%."):
            self.assert_rejected("direcao_incorreta", text, "metric:case_growth_7d")
        for text in ("Os casos caíram 100%.", "Variação de -100%.", "Houve redução dos casos."):
            self.assert_rejected("direcao_incorreta", text, "metric:case_growth_30d")

    def test_value_from_another_metric(self):
        self.assert_rejected("numero_sem_evidencia", "A letalidade foi de 37,5%.", "metric:fatality_30d", section="mortalidade")
        self.assert_rejected("metrica_de_outra_secao", "Foram 37,5%.", "metric:icu_admission_30d", section="mortalidade")
        self.assert_rejected("varias_metricas", "A letalidade foi de 37,5%.", "metric:fatality_30d",
                             "metric:icu_admission_30d", section="mortalidade")

    def test_period_and_dates(self):
        self.assert_rejected("numero_sem_evidencia", "A letalidade foi de 16,7% em 01/2023.", "metric:fatality_30d",
                             section="mortalidade")
        self.assert_rejected("numero_sem_evidencia", "A letalidade foi de 16,7% em 12 meses.", "metric:fatality_30d",
                             section="mortalidade")
        self.assert_rejected("numero_sem_evidencia", "Letalidade de 16,7% em 27/12/2026.", "metric:fatality_30d",
                             section="mortalidade")
        for text in ("Atualmente a letalidade é de 16,7%.", "Hoje são 16,7%.", "Nos últimos dias foram 16,7%."):
            self.assert_rejected("historico_como_atual", text, "metric:fatality_30d", section="mortalidade")

    def test_units(self):
        self.assert_rejected("unidade_incorreta", "A mortalidade foi de 0,6%.", "metric:mortality_12m", section="mortalidade")
        self.assert_rejected("unidade_incorreta", "Havia 57% em UTI.", "metric:icu_census_30d", section="uti")
        self.assert_rejected("unidade_incorreta", "Foram 16,7 óbitos.", "metric:fatality_30d", section="mortalidade")
        self.assert_rejected("unidade_incorreta", "Foram 180% de óbitos, letalidade de 16,7%.", "metric:fatality_30d",
                             section="mortalidade")

    def test_derived_numbers(self):
        for text in ("Os casos dobraram.", "Quase metade morreu.", "Um em cada seis morreu.", "Dezesseis por cento.",
                     "Foram milhares de casos."):
            self.assert_rejected("numero_derivado", text, "metric:case_growth_30d")
        self.assert_rejected("numero_sem_evidencia", "Foram 600 casos a mais que os 601 anteriores.", "metric:case_growth_30d")
        self.assert_rejected("valor_principal_ausente", f"Foram 1.200 casos {PERIOD}.", "metric:case_growth_30d")

    def test_proxies_are_not_renamed(self):
        self.assert_rejected("uti_como_ocupacao", "A ocupação de UTI foi de 37,5%.", "metric:icu_admission_30d", section="uti")
        self.assert_rejected("casos_como_cobertura", "A cobertura foi de 33,3%.", "metric:flu_vaccinated_cases_30d",
                             section="vacinacao")


class UnsupportedTextTests(GuardrailCase):
    def test_language_rules(self):
        growth = "metric:case_growth_30d"
        self.assert_rejected("causalidade", "A alta foi causada pela influenza.", growth)
        self.assert_rejected("causalidade", "Alta devido ao inverno.", growth)
        self.assert_rejected("conduta_clinica", "Recomenda-se oseltamivir.", growth)
        self.assert_rejected("hipotese_sem_ressalva", "O padrão é sazonal.", growth, kind="hipotese")
        self.assert_rejected("link_no_texto", "Veja https://exemplo.invalid/x.", growth)
        self.assert_rejected("dado_pessoal", "Contato: pessoa@example.com.", growth)

    def test_citations(self):
        self.assert_rejected("sem_evidencia", "Os casos aumentaram.")
        self.assert_rejected("evidencia_inexistente", "Os casos aumentaram.", "metric:inventada")
        self.assert_rejected("noticia_em_texto", "A imprensa relata alta.", self.news_id)

    def test_known_gaps_are_not_hidden(self):
        """Limite documentado: sem número, data ou palavra prevista, a frase falsa passa."""
        for section, text, evidence in KNOWN_GAPS:
            with self.subTest(text=text):
                self.assert_accepted(text, evidence, section=section)


class StructureTests(GuardrailCase):
    def test_required_sections(self):
        missing = [v.code for v in check_claims([], self.evidence)]
        self.assertEqual(missing, ["secao_ausente"] * 5)

    def test_malformed_drafts(self):
        good = {"section": "uti", "kind": "fato", "text": "x", "evidence": ["quality:base"]}
        self.assertIsNotNone(parse_draft({"claims": [good]}))
        for raw in (None, [], {}, "texto", {"claims": [good | {"kind": "certeza"}]}, {"claims": [good | {"url": "x"}]},
                    {"claims": [good | {"text": "x" * 601}]}, {"claims": [good] * 25}, {"claims": [good], "aprovado": True}):
            with self.subTest(raw=str(raw)[:60]):
                self.assertIsNone(parse_draft(raw))

    def test_every_explanation_fits_the_feedback_channel(self):
        for text in EXPLANATIONS.values():
            self.assertLess(len(f"Afirmação 24: {text}"), 200)

    def test_rule_reasoner_needs_no_llm(self):
        self.assertEqual((RuleReasoner().mode, RuleReasoner().model), ("regras", "nenhum"))


if __name__ == "__main__":
    unittest.main()

"""Guardrails: o texto contra a evidência citada, inclusive o que eles não conseguem ver."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from srag_report.agent.guardrails import EXPLANATIONS, Claim, check_claims, parse_draft
from srag_report.agent.reasoner import RuleReasoner, write_claims
from srag_report.agent.tools import METRIC_GROUPS
from srag_report.governance.disclosure import WITHHELD_REASON

from .support import call, make_toolbox

PERIOD = "de 29/11/2024 a 28/12/2024"

GROWTH, FATALITY, MORTALITY = "metric:case_growth_30d", "metric:fatality_30d", "metric:mortality_12m"
VACCINATED, COVERAGE, ICU = "metric:flu_vaccinated_cases_30d", "metric:flu_coverage_60plus", "metric:icu_admission_30d"

# Frases falsas ou sem suporte que ainda passam: só a revisão humana as pega.
KNOWN_GAPS = (
    ("aumento", f"Os casos subiram 100% {PERIOD}, e faltaram vagas nos hospitais.", GROWTH),
    ("aumento", f"Os casos subiram 100% {PERIOD} porque esfriou.", GROWTH),
    ("aumento", f"Os casos subiram 100% {PERIOD} e afetaram quinze mil famílias.", GROWTH),
    ("mortalidade", f"A letalidade foi de 16,7% {PERIOD}, pior entre crianças.", FATALITY),
    ("vacinacao", f"Entre os casos, 33,3% tinham vacina {PERIOD}, e quem se vacinou passou bem.", VACCINATED),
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


class ReviewFindingsTests(GuardrailCase):
    """Casos achados em revisão: valor igual ao número do rótulo, citação trocada e vocabulário."""

    def with_value(self, identifier, value):
        original = self.evidence[identifier]
        return self.evidence | {identifier: replace(original, content=original.content | {"value": value})}

    def test_every_possible_value_yields_accepted_fixed_sentences(self):
        """Um valor como 30,0% em "30 dias" já impediu o relatório inteiro."""
        profile = self.evidence["profile:base"].content
        ranges = {GROWTH: range(-1000, 4000, 7), FATALITY: range(0, 1001), MORTALITY: range(0, 1301), ICU: range(0, 1001),
                  COVERAGE: range(0, 1201)}
        special = {GROWTH: (-1000, -300, -70, 0, 70, 300, 520, 3000)}
        for identifier, values in ranges.items():
            for tenths in (*values, *special.get(identifier, ())):
                evidence = self.with_value(identifier, tenths / 10)
                claims = write_claims([profile, [evidence[identifier].content]])
                found = check_claims([Claim(c["section"], c["kind"], c["text"], tuple(c["evidence"])) for c in claims], evidence)
                codes = {v.code for v in found if v.claim is not None}
                self.assertEqual(codes, set(), (identifier, tenths / 10))

    def test_number_of_the_label_is_not_a_free_pass(self):
        for text in (f"Os casos subiram 30% {PERIOD}.", f"Os casos subiram 30.9% {PERIOD}.", f"Os casos subiram 100.0% {PERIOD}."):
            self.assertTrue(self.codes(text, GROWTH), text)
        self.assertTrue(self.codes("Em 30 dias, a letalidade foi de 30%.", FATALITY, section="mortalidade"))
        self.assert_accepted("Em 30 dias, os casos subiram 100%.", GROWTH)

    def test_metric_cannot_be_dodged_by_citing_something_else(self):
        series = "series:monthly_12m"
        self.assert_rejected("metrica_nao_citada", "Os casos caíram no período.", series)
        self.assert_rejected("metrica_nao_citada", "A letalidade foi alta.", "quality:base", section="mortalidade")
        self.assert_rejected("metrica_nao_citada", "Os casos caíram no período.", "profile:base", section="sintese")
        count = next(point["cases"] for point in self.evidence[series].content["points"])
        self.assert_rejected("metrica_nao_citada", f"A letalidade foi de {count}%.", series, section="sintese")
        self.assert_rejected("direcao_incorreta", "Os casos caíram no período.", GROWTH, "metric:case_growth_year")

    def test_direction_period_and_time(self):
        before = "de 30/10/2024 a 28/11/2024"
        for code, text in (
            ("direcao_incorreta", f"Os casos decresceram 100% {PERIOD}."),
            ("direcao_incorreta", f"Após a alta anterior, os casos caíram 100% {PERIOD}."),
            ("periodo_incorreto", f"Os casos subiram 100% {before}."),
            ("causalidade", f"Os casos subiram 100% {PERIOD} graças ao inverno."),
            ("causalidade", f"O frio levou ao aumento de 100% dos casos {PERIOD}."),
            ("historico_como_atual", "Neste mês, os casos subiram 100%."),
            ("historico_como_atual", "O aumento atual é de 100%."),
            ("causalidade", f"Os casos subiram 100% {PERIOD} por causa do frio, o que não indica gravidade."),
        ):
            self.assert_rejected(code, text, GROWTH)

    def test_caveat_covers_only_what_it_qualifies(self):
        for code, text in (
            ("efeito_da_vacina", "A vacinação contra influenza protegeu os idosos e não há dados de piora."),
            ("efeito_da_vacina", "A base não mostra piora e a vacina protegeu os idosos."),
            ("efeito_da_vacina", "Os dados não deixam de mostrar que a vacina evitou mortes."),
            ("efeito_da_vacina", "Os dados não mostram piora, a vacina reduziu os casos."),
            ("pressao_hospitalar", "Os hospitais ficaram lotados, o que os números não mostram em detalhe."),
            ("gravidade_sem_base", "O vírus está mais agressivo e não há dados sobre a causa."),
            ("causalidade", "Os números não deixam de mostrar que o frio provocou a alta de casos."),
            ("causalidade", "Os dados não mostram queda e o frio provocou a alta."),
            ("causalidade", "Os dados não só indicam alta como mostram que foi causada pelo frio."),
        ):
            self.assert_rejected(code, text, "quality:base", section="limitacoes")
        for text in (
            "Não é possível concluir, com estes dados, sobre a proteção da vacina.",
            "A base não mede a proteção e a efetividade da vacina.",
            "A base não permite avaliar se a vacina protegeu e se reduziu casos.",
            "Os dados não indicam se os hospitais ficaram lotados.",
            "A base não informa se a doença ficou mais grave e que fatores a provocaram.",
            "Os dados não permitem dizer que o frio provocou a alta.",
        ):
            self.assert_accepted(text, "quality:base", section="limitacoes")

    def test_natural_correct_sentences_pass(self):
        before = "de 30/10/2024 a 28/11/2024"
        self.assert_accepted(f"Após queda no período anterior, os casos subiram 100% {PERIOD}.", GROWTH)
        self.assert_accepted(f"Os casos subiram 100% {PERIOD}, em relação ao período de {before}.", GROWTH)
        self.assert_accepted("A base não permite atribuir causa a essa variação.", GROWTH)
        self.assert_accepted("Os dados não descrevem a situação atual.", "profile:base", section="limitacoes")
        self.assert_accepted("O denominador inclui óbito por outra causa.", FATALITY, section="mortalidade")
        self.assert_accepted("A mortalidade foi de 0,6 óbitos por 100 mil hab. até 28/12/2024.", MORTALITY, section="mortalidade")
        self.assert_rejected("unidade_incorreta", "Foram 0,6 óbitos por dia.", MORTALITY, section="mortalidade")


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

    def test_caveats_and_method_notes_pass_without_value(self):
        """Ressalva, método e tempo não são alegações: barrar isso empobreceria o relatório."""
        for section, text, evidence in (
            ("vacinacao", "O registro de vacina entre casos não mede a efetividade da vacina.", VACCINATED),
            ("vacinacao", "Não é possível concluir sobre a proteção da vacina.", VACCINATED),
            ("vacinacao", "A base não permite avaliar se a vacina evitou casos.", VACCINATED),
            ("vacinacao", f"Entre os casos com essa informação, 33,3% tinham registro de vacina {PERIOD}.", VACCINATED),
            ("vacinacao", "A campanha de vacinação e prevenção teve cobertura de 48,4% até 31/12/2024.", COVERAGE),
            ("vacinacao", "A cobertura de 48,4% considera doses efetivamente aplicadas em 60 anos ou mais.", COVERAGE),
            ("vacinacao", "A cobertura foi de 48,4%, abaixo da meta de 90%.", COVERAGE),
            ("mortalidade", "Os óbitos são contados pela data dos primeiros sintomas.", MORTALITY),
            ("mortalidade", "A letalidade usa apenas casos com desfecho conhecido.", FATALITY),
            ("mortalidade", "A mortalidade foi de 0,6 por 100 mil hab. até 28/12/2024.", MORTALITY),
            ("mortalidade", "A mortalidade foi de 0,6 por 100 mil pessoas até 28/12/2024.", MORTALITY),
            ("mortalidade", "A mortalidade foi de 0,6 por cem mil pessoas até 28/12/2024.", MORTALITY),
            ("uti", "A base não informa a lotação dos hospitais.", ICU),
            ("uti", f"Entre os hospitalizados, 37,5% passaram por UTI {PERIOD}, sinal de casos mais graves.", ICU),
            ("aumento", "Os casos aumentaram no inverno.", GROWTH),
            ("aumento", "Durante o inverno aumentou o número de casos.", GROWTH),
            ("aumento", "As duas séries mostram alta dos casos.", GROWTH),
            ("aumento", "Houve aumento dos casos na comparação entre os dois períodos.", GROWTH),
        ):
            with self.subTest(text=text):
                self.assert_accepted(text, evidence, section=section)
        self.assert_accepted("A letalidade pode variar com atrasos de registro.", FATALITY, section="limitacoes")
        self.assert_accepted("A síndrome pode ter sido mais grave em alguns grupos.", FATALITY, section="mortalidade",
                             kind="hipotese")

    def test_stable_needs_a_null_variation(self):
        still = self.evidence[GROWTH]
        self.evidence["metric:case_growth_month"] = replace(still, id="metric:case_growth_month",
                                                             content=still.content | {"value": 0.0})
        self.assert_accepted("Os casos ficaram estáveis.", "metric:case_growth_month")
        self.assert_rejected("nada_a_conferir", "Os casos ficaram estáveis.", GROWTH)

    def test_rule_reasoner_text_passes_even_with_everything_withheld(self):
        payloads = [e.content for e in self.evidence.values()]
        metrics = [p for p in payloads if p["evidence_id"].startswith("metric:")]
        others = [p for p in payloads if p["evidence_id"] in {"profile:base", "quality:base"}]
        hidden = [m | {"value": None, "status": "indisponivel", "caveats": [*m["caveats"], WITHHELD_REASON]} for m in metrics]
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

    def test_vaccine_effect_is_never_claimed(self):
        """O valor correto ao lado não salva a alegação, nem chamá-la de hipótese."""
        for text in (
            "Quem tomou a vacina ficou protegido.", "A vacina foi eficaz.", "A vacina evitou muitas mortes.",
            "Os vacinados adoeceram menos.", "Vacinados tiveram menos óbitos.", "A vacina não protegeu os idosos.",
            f"Entre os casos, 33,3% tinham vacina {PERIOD}, o que mostra a proteção da vacina.",
            f"Entre os casos, 33,3% tinham vacina {PERIOD}; a vacina reduziu o risco de internação.",
            "A base não mede a cobertura, mas a vacina funcionou.", "Quem não tomou a vacina ficou desprotegido.",
        ):
            self.assert_rejected("efeito_da_vacina", text, VACCINATED, section="vacinacao")
            self.assert_rejected("efeito_da_vacina", text, "quality:base", section="limitacoes")
        self.assert_rejected("efeito_da_vacina", "A vacina pode ter evitado casos.", VACCINATED, section="vacinacao",
                             kind="hipotese")

    def test_subjects_outside_the_data(self):
        for code, text, evidence, section in (
            ("pressao_hospitalar", "Os hospitais ficaram sobrecarregados no período.", GROWTH, "aumento"),
            ("pressao_hospitalar", f"Os casos subiram 100% {PERIOD}, com UTIs lotadas.", GROWTH, "aumento"),
            ("pressao_hospitalar", f"Com 37,5% em UTI {PERIOD}, a rede entrou em colapso.", ICU, "uti"),
            ("gravidade_sem_base", "A doença ficou mais perigosa para crianças.", FATALITY, "mortalidade"),
            ("gravidade_sem_base", f"A letalidade foi de 16,7% {PERIOD}: o vírus está mais agressivo.", FATALITY, "mortalidade"),
            ("causalidade", "O frio trouxe mais pacientes no período.", GROWTH, "aumento"),
            ("causalidade", f"Os casos subiram 100% {PERIOD}, e o inverno agravou o quadro.", GROWTH, "aumento"),
        ):
            self.assert_rejected(code, text, evidence, section=section)

    def test_counts_in_words(self):
        for text in ("Foram quinze mil casos no período.", "Houve cento e vinte óbitos.", "Foram duas mil novas internações.",
                     "Morreram trinta pessoas."):
            self.assert_rejected("numero_derivado", text, GROWTH)

    def test_metric_fact_needs_something_to_check(self):
        for text, evidence, section in (("A situação preocupa.", GROWTH, "aumento"),
                                        ("A letalidade chamou a atenção.", FATALITY, "mortalidade"),
                                        ("Os casos aumentaram. A rede sofreu.", GROWTH, "aumento")):
            self.assert_rejected("nada_a_conferir", text, evidence, section=section)

    def test_known_gaps_are_not_hidden(self):
        """Limite documentado: com o valor certo ao lado, a frase falsa em palavras não previstas passa."""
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

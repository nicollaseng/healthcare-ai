"""Limpeza: ausentes, domínios inválidos e datas incoerentes."""

import unittest
from datetime import date

from srag_report.ingestion.cleaning import age_band, clean_row, epidemiological_year_bounds, parse_date

from .synthetic import make_row

SNAPSHOT = date(2025, 6, 26)
DAY = date(2024, 5, 10)


def clean(**changes):
    return clean_row(make_row(DAY, **changes), 2024, SNAPSHOT)


class DateTests(unittest.TestCase):
    def test_accepts_both_published_formats(self):
        self.assertEqual(parse_date("2024-05-10"), DAY)
        self.assertEqual(parse_date("10/05/2024"), DAY)
        self.assertEqual(parse_date("2024-05-10T00:00:00.000Z"), DAY)

    def test_rejects_invalid_dates(self):
        for raw in ("", None, "31/02/2024", "2024-13-01", "10-05-24", "ontem", "0000-00-00"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_date(raw))

    def test_epidemiological_year(self):
        self.assertEqual(epidemiological_year_bounds(2024), (date(2023, 12, 31), date(2024, 12, 28)))
        self.assertEqual(epidemiological_year_bounds(2023), (date(2023, 1, 1), date(2023, 12, 30)))


class ExclusionTests(unittest.TestCase):
    def test_reasons(self):
        cases = {
            "data_sintomas_ausente_ou_invalida": {"DT_SIN_PRI": "31/02/2024"},
            "data_sintomas_fora_do_ano_epidemiologico": {"DT_SIN_PRI": "2022-05-10"},
            "data_sintomas_posterior_a_notificacao": {"DT_NOTIFIC": "2024-05-09"},
            "fora_da_definicao_de_caso": {"HOSPITAL": "2"},
        }
        for reason, changes in cases.items():
            with self.subTest(reason=reason):
                result = clean(**changes)
                self.assertIsNone(result.record)
                self.assertEqual(result.exclusion, reason)

    def test_death_without_admission_is_a_case(self):
        record = clean(HOSPITAL="2", EVOLUCAO="2").record
        self.assertIsNotNone(record)
        self.assertFalse(record.hospitalized)

    def test_missing_admission_code_uses_admission_date(self):
        self.assertTrue(clean(HOSPITAL="").record.hospitalized)
        self.assertEqual(clean(HOSPITAL="", DT_INTERNA="").exclusion, "fora_da_definicao_de_caso")


class UnknownValueTests(unittest.TestCase):
    def test_missing_and_invalid_codes_are_never_imputed(self):
        for raw, issue in (("", "UTI:ausente"), ("7", "UTI:fora_do_dominio"), ("9", "UTI:ignorado")):
            with self.subTest(raw=raw):
                result = clean(UTI=raw)
                self.assertEqual(result.record.icu, "unknown")
                self.assertIn(issue, result.issues)

    def test_missing_outcome_is_open_and_not_cure(self):
        self.assertEqual(clean(EVOLUCAO="").record.outcome, "open")

    def test_age_bands(self):
        expected = {("11", "2"): "0 a 1", ("4", "3"): "2 a 4", ("65", "3"): "65 ou mais",
                    ("121", "3"): "Ignorada", ("-1", "3"): "Ignorada", ("", "3"): "Ignorada", ("30", "8"): "Ignorada"}
        for (age, unit), band in expected.items():
            with self.subTest(age=age, unit=unit):
                self.assertEqual(age_band(age, unit), band)


class IcuIntervalTests(unittest.TestCase):
    def test_uses_outcome_date_when_discharge_is_missing(self):
        record = clean(UTI="1", DT_ENTUTI="2024-05-11", DT_EVOLUCA="2024-05-15").record
        self.assertEqual((record.icu_start, record.icu_end), (date(2024, 5, 11), date(2024, 5, 15)))

    def test_incoherent_interval_is_not_counted(self):
        for start, end in (("2024-05-11", "2024-05-09"), ("2024-05-01", "2024-05-12"), ("2024-05-11", "2025-05-11"),
                           ("2024-05-11", ""), ("", "2024-05-12")):
            with self.subTest(start=start, end=end):
                record = clean(UTI="1", DT_ENTUTI=start, DT_SAIDUTI=end).record
                self.assertEqual(record.icu, "yes")
                self.assertIsNone(record.icu_start)


if __name__ == "__main__":
    unittest.main()

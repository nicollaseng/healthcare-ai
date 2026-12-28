"""Esquema de saída para o LLM e trilha de auditoria."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from srag_report.analytics.metrics import VALUE_LIMITS, MetricsCalculator
from srag_report.governance.audit import EVENT_SCHEMAS, GENESIS, AuditError, AuditLog, read_events, verify_chain
from srag_report.governance.privacy import OUTBOUND_SCHEMAS, PrivacyViolation, SealedPayload, find_personal_data, seal
from srag_report.governance.schema import SchemaViolation, array, nullable, one_of, record, text, validate

from .synthetic import SENTINEL, build_repository, typical_day

CREDENTIAL = "sk-ant-SENTINELA-credencial"
HASH = "a" * 64

VALID_EVENTS = {
    "run_started": {
        "mode": "regras", "model": "nenhum", "prompts_sha256": HASH, "database_sha256": HASH, "code_version": "0.1.0",
    },
    "item_withheld": {"item": "daily_30d"},
    "llm_called": {"model": "claude-opus-5-6", "stop_reason": "tool_use", "input_tokens": 10, "output_tokens": 5},
    "reasoner_failed": {"reason": "indisponivel"},
    "tool_called": {"tool": "get_metrics", "arguments": ["uti"]},
    "tool_denied": {"tool": "desconhecida", "reason": "ferramenta_desconhecida"},
    "tool_answered": {"tool": "get_metrics", "payload_sha256": HASH, "evidence": ["metric:icu_occupancy"]},
    "news_filtered": {"kept": 1, "irrelevant": 2, "untrusted": 3, "suspicious": 0, "failed_sources": 0},
    "draft_checked": {"accepted": False, "claims": 3, "violations": ["numero_sem_evidencia"]},
    "fallback_used": {"reason": "rascunho_reprovado"},
    "report_created": {"report_sha256": HASH},
    "review_blocked": {"reason": "conteudo_alterado"},
    "review_decided": {"decision": "aprovado", "review_ref": "b" * 32, "report_sha256": HASH,
                       "page_sha256": HASH},
}


class SchemaTests(unittest.TestCase):
    schema = record(name=text(5), kind=one_of("a", "b"), values=array(nullable({"type": "integer"}), 2))

    def test_accepts_declared_fields(self):
        validate({"name": "abc", "kind": "a", "values": [1, None]}, self.schema)

    def test_rejects_everything_else(self):
        valid = {"name": "abc", "kind": "a", "values": []}
        for change in ({"extra": 1}, {"name": "longo demais"}, {"kind": "c"}, {"values": [1, 2, 3]},
                       {"values": [1.5]}, {"values": [True]}, {"name": None}):
            with self.subTest(change=change), self.assertRaises(SchemaViolation):
                validate(valid | change, self.schema)
        with self.assertRaises(SchemaViolation):
            validate({"name": "abc"}, self.schema)

    def test_limits_are_inclusive_and_enforced(self):
        bounded = {"type": "number", "minimum": -1, "maximum": 100}
        for value in (-1, 0, 99.9, 100):
            validate(value, bounded)
        for value in (-1.01, 100.01, 10**30, -(10**30)):
            with self.subTest(value=value), self.assertRaises(SchemaViolation):
                validate(value, bounded)
        validate("abcde", text(5))
        validate([1, 2], array({"type": "integer"}, 2))

    def test_non_finite_numbers_are_rejected_with_or_without_limits(self):
        for schema in ({"type": "number"}, {"type": "number", "minimum": 0, "maximum": 1}, nullable({"type": "number"})):
            for value in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(schema=schema, value=value), self.assertRaises(SchemaViolation):
                    validate(value, schema)

    def test_types_are_not_interchangeable(self):
        values = {"string": "a", "integer": 1, "boolean": True, "null": None}
        for expected in values:
            for actual, value in values.items():
                schema = {"type": expected, "maxLength": 5}
                with self.subTest(expected=expected, actual=actual):
                    if expected == actual:
                        validate(value, schema)
                    else:
                        with self.assertRaises(SchemaViolation):
                            validate(value, schema)
        for value in ({}, [], (1,), b"a", object()):
            with self.subTest(value=type(value)), self.assertRaises(SchemaViolation):
                validate(value, {"type": "number"})

    def test_unsupported_constraint_fails_instead_of_being_ignored(self):
        for keyword in ("exclusiveMaximum", "minLength", "format", "multipleOf"):
            with self.subTest(keyword=keyword), self.assertRaises(SchemaViolation):
                validate(1, {"type": "integer", keyword: 1})

    def test_error_does_not_repeat_content(self):
        with self.assertRaises(SchemaViolation) as caught:
            validate({"name": SENTINEL, "kind": "a", "values": []}, self.schema)
        self.assertNotIn(SENTINEL, str(caught.exception))


class OutboundTests(unittest.TestCase):
    news = {"items": [{"evidence_id": "news:n1", "title": "SRAG em alta", "summary": "Resumo",
                                           "publisher": "Fonte", "published": "2026-12-23", "period": "recent"}]}

    def test_every_object_is_closed(self):
        def visit(schema):
            if schema["type"] == "object":
                self.assertIs(schema["additionalProperties"], False)
                for child in schema["properties"].values():
                    visit(child)
            elif schema["type"] == "array":
                visit(schema["items"])

        for schema in OUTBOUND_SCHEMAS.values():
            visit(schema)

    def test_individual_record_is_blocked(self):
        individual = {"NU_NOTIFIC": "1", "DT_SIN_PRI": "2024-05-10", "NU_IDADE_N": "80"}
        for kind in OUTBOUND_SCHEMAS:
            for payload in (individual, [individual]):
                with self.subTest(kind=kind), self.assertRaises(PrivacyViolation):
                    seal(kind, payload)

    def test_extra_field_inside_valid_payload_is_blocked(self):
        tampered = json.loads(json.dumps(self.news))
        tampered["items"][0]["NM_PACIENT"] = SENTINEL
        with self.assertRaises(PrivacyViolation) as caught:
            seal("news", tampered)
        self.assertNotIn(SENTINEL, str(caught.exception))

    def test_document_number_at_the_end_of_a_sentence(self):
        self.assertEqual(find_personal_data("Paciente 12345678901."), ["documento_sem_mascara"])
        self.assertEqual(find_personal_data("Foram 12345678901.5"), [])

    def test_unknown_kind_and_forged_seal_are_blocked(self):
        with self.assertRaises(PrivacyViolation):
            seal("microdados", {})
        with self.assertRaises(PrivacyViolation):
            SealedPayload("news", "{}", object())

    def test_personal_patterns_are_a_second_barrier(self):
        for value in ("CPF 123.456.789-09", "doc 12345678909", "pessoa@example.com", "(11) 91234-5678"):
            payload = json.loads(json.dumps(self.news))
            payload["items"][0]["summary"] = value
            with self.subTest(value=value), self.assertRaises(PrivacyViolation):
                seal("news", payload)

    @staticmethod
    def metric(name, value, **changes):
        return [{
            "evidence_id": f"metric:{name}", "label": "x", "status": "disponivel", "value": value, "unit": "%",
            "numerator": 900_000_000, "denominator": 212_583_750, "completeness_pct": 100, "formula": "x",
            "period_start": "2024-01-01", "period_end": "2024-12-28", "caveats": [],
        } | changes]

    def test_limits_follow_each_metric_definition(self):
        valid = {
            "case_growth_30d": (-100, -35.2, 0, 850.0, 12_000.0),  # quedas e altas acima de 100%
            "fatality_30d": (0, 16.7, 100),
            "mortality_12m": (0, 7.5, 100_000),
            "icu_census_30d": (0, 5_000.5, 300_000_000.0),  # sem teto: conta pacientes por dia
            "flu_coverage_60plus": (48.4, 120.7),  # 120,7% foi publicado para 2020
            "icu_occupancy": (None, 115.0),
        }
        invalid = {
            "case_growth_30d": (-100.1, float("inf")),
            "fatality_30d": (-0.1, 100.1, float("nan")),
            "mortality_12m": (-1, 100_001),
            "icu_census_30d": (-1, float("inf")),
            "flu_coverage_60plus": (-1,),
        }
        for name, values in valid.items():
            for value in values:
                with self.subTest(metric=name, value=value):
                    seal("metrics", self.metric(name, value))
        for name, values in invalid.items():
            for value in values:
                with self.subTest(metric=name, value=value), self.assertRaises(PrivacyViolation):
                    seal("metrics", self.metric(name, value))

    def test_metric_outside_catalog_or_impossible_parts_are_blocked(self):
        for payload in (self.metric("inventada", 1), self.metric("fatality_30d", 1, completeness_pct=101),
                        self.metric("fatality_30d", 1, numerator=-1), self.metric("fatality_30d", 1, numerator=1.5)):
            with self.assertRaises(PrivacyViolation):
                seal("metrics", payload)

    def test_every_metric_has_declared_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            repository, manifest = build_repository(Path(directory), {2024: list(typical_day(date(2024, 5, 10)))})
            self.assertEqual(set(MetricsCalculator(repository, manifest).ids), VALUE_LIMITS.keys())

    def test_valid_payload_is_sealed(self):
        self.assertEqual(json.loads(seal("news", self.news).content), self.news)


class AuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "audit.jsonl"
        self.log = AuditLog(self.path)

    def test_all_declared_events_are_accepted(self):
        self.assertEqual(VALID_EVENTS.keys(), EVENT_SCHEMAS.keys())
        for event, details in VALID_EVENTS.items():
            self.log.record(event, **details)
        self.assertEqual(verify_chain(self.path), self.log.last_hash)

    def test_sentinels_never_reach_the_file(self):
        """Tenta gravar dado pessoal, credencial e valor suprimido em cada campo de cada evento."""
        for event, details in VALID_EVENTS.items():
            for field in details:
                for value in (SENTINEL, CREDENTIAL, [SENTINEL], {"valor_suprimido": 3}, "valor suprimido: 3"):
                    with self.subTest(event=event, field=field), self.assertRaises(AuditError) as caught:
                        self.log.record(event, **(details | {field: value}))
                    self.assertNotIn("SENTINELA", str(caught.exception))
            with self.subTest(event=event), self.assertRaises(AuditError):
                self.log.record(event, **details, suppressed_value=3)
        self.assertFalse(self.path.exists())

    def test_unknown_event_is_rejected(self):
        with self.assertRaises(AuditError):
            self.log.record("debug", message=SENTINEL)

    def _write_three(self):
        for item in ("a", "b", "c"):
            self.log.record("item_withheld", item=item)
        return self.path.read_text(encoding="utf-8").splitlines(keepends=True)

    def test_edit_removal_and_reorder_are_detected(self):
        lines = self._write_three()
        attacks = {
            "edição": [lines[0], lines[1].replace('"b"', '"x"'), lines[2]],
            "remoção": [lines[0], lines[2]],
            "ordem": [lines[1], lines[0], lines[2]],
            "lixo": [*lines, "nao-json\n"],
        }
        for name, content in attacks.items():
            self.path.write_text("".join(content), encoding="utf-8")
            with self.subTest(attack=name), self.assertRaises(AuditError):
                verify_chain(self.path)

    def test_truncation_needs_an_external_anchor(self):
        """Limite documentado: sem âncora, cortar o fim da trilha não é percebido."""
        lines = self._write_three()
        anchor = self.log.last_hash
        self.path.write_text("".join(lines[:2]), encoding="utf-8")
        self.assertNotEqual(verify_chain(self.path), GENESIS)
        with self.assertRaises(AuditError):
            verify_chain(self.path, expected_last=anchor)

    def test_unreadable_lines_are_reported(self):
        for line in ("[1]", "1", "{", '"x"', "{}"):
            self.path.write_text(line + "\n")
            with self.subTest(line=line), self.assertRaises(AuditError):
                verify_chain(self.path)

    def test_log_continues_existing_chain(self):
        self._write_three()
        AuditLog(self.path).record("item_withheld", item="d")
        self.assertEqual(len(read_events(self.path)), 4)
        verify_chain(self.path)


if __name__ == "__main__":
    unittest.main()

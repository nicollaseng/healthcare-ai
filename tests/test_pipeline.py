"""Pipeline, schema, gravação, consultas e ausência de dados individuais nas saídas."""

import contextlib
import io
import sqlite3
import ssl
import tempfile
import traceback
import unittest
import urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

from srag_report.ingestion import pipeline
from srag_report.ingestion.download import IntegrityError, download
from srag_report.storage import repository as repository_module
from srag_report.storage.repository import DatabaseNotReady, SragRepository

from .synthetic import PERSONAL_COLUMNS, SENTINEL, build_repository, make_row, synthetic_manifest, typical_day

DAY = date(2024, 5, 10)


class TemporaryDirectoryCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)


class AggregationTests(TemporaryDirectoryCase):
    def test_counts_exclusions_and_duplicates(self):
        duplicate = make_row(DAY)
        rows = [*typical_day(DAY), duplicate, dict(duplicate), make_row(DAY, DT_SIN_PRI="invalida")]
        repository, _ = build_repository(self.directory, {2024: rows})
        totals = repository.totals(DAY, DAY)
        self.assertEqual(totals["cases"], 21)
        self.assertEqual((totals["icu_yes"], totals["icu_no"], totals["icu_unknown"]), (6, 11, 4))
        self.assertEqual(totals["outcome_death_srag"], 3)
        exclusions = {row["rule"]: row["affected"] for row in repository.quality() if row["kind"] == "exclusion"}
        self.assertEqual(exclusions, {"notificacao_duplicada": 1, "data_sintomas_ausente_ou_invalida": 1})

    def test_row_with_wrong_number_of_columns_is_excluded(self):
        manifest = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))})
        path = self.directory / manifest.files[0].filename
        with path.open("a", encoding="latin-1") as handle:
            handle.write('"quebrada";"2024-05-10"\r\n')
        result = pipeline.aggregate([(2024, path)], manifest.snapshot_date)
        self.assertEqual(result.exclusions[2024, pipeline.MALFORMED], 1)
        self.assertEqual(result.accepted[2024], 20)

    def test_icu_census_counts_each_day_of_stay(self):
        rows = [*typical_day(DAY)]
        repository, _ = build_repository(self.directory, {2024: rows})
        census = repository.icu_census(date(2024, 5, 1), date(2024, 5, 31))
        self.assertEqual(census, {f"2024-05-{day}": 6 for day in range(11, 16)})

    def test_missing_column_is_reported_by_name_only(self):
        path = self.directory / "sem_coluna.csv"
        path.write_text(f"NU_NOTIFIC;DT_SIN_PRI\n{SENTINEL};2024-05-10\n", encoding="latin-1")
        with self.assertRaises(pipeline.SchemaError) as caught:
            pipeline.aggregate([(2024, path)], DAY)
        self.assertIn("EVOLUCAO", str(caught.exception))
        self.assertNotIn(SENTINEL, str(caught.exception))


class DuplicateTests(TemporaryDirectoryCase):
    def test_invalid_version_does_not_discard_the_valid_one(self):
        rows = [make_row(DAY, NU_NOTIFIC="1", DT_SIN_PRI=""), *(make_row(DAY, NU_NOTIFIC="1") for _ in range(2))]
        manifest = synthetic_manifest(self.directory, {2024: rows})
        result = pipeline.aggregate([(2024, self.directory / manifest.files[0].filename)], date(2025, 1, 1))
        self.assertEqual((result.accepted[2024], result.exclusions[2024, pipeline.DUPLICATE]), (1, 1))


class IntegrityTests(TemporaryDirectoryCase):
    def test_partial_file_is_never_ingested(self):
        manifest = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))})
        path = self.directory / manifest.files[0].filename
        path.write_bytes(path.read_bytes()[:-50])
        database = self.directory / "agregado.sqlite"
        with self.assertRaises(IntegrityError):
            pipeline.ingest(manifest, self.directory, database, log=lambda _: None)
        self.assertFalse(database.exists())

    def test_failed_ingestion_keeps_previous_database(self):
        rows = {2024: list(typical_day(DAY))}
        build_repository(self.directory, rows)
        database = self.directory / "agregado.sqlite"
        before = database.read_bytes()
        manifest = synthetic_manifest(self.directory, rows)
        with mock.patch.object(pipeline.Aggregates, "census", side_effect=OSError), self.assertRaises(OSError):
            pipeline.ingest(manifest, self.directory, database, log=lambda _: None)
        self.assertEqual(database.read_bytes(), before)


class DownloadTests(TemporaryDirectoryCase):
    def setUp(self):
        super().setUp()
        self.source, = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))}).files
        self.target = self.directory / self.source.filename
        self.content = self.target.read_bytes()
        self.target.unlink()
        self.partial = self.directory / f"{self.source.filename}.part"

    def fetch(self, status=200, content=None):
        response = mock.MagicMock(status=status)
        response.__enter__.return_value = response
        response.read = io.BytesIO(self.content if content is None else content).read
        with mock.patch("urllib.request.urlopen", return_value=response) as opened:
            download(self.source, self.directory, log=lambda _: None)
        return opened

    def test_corrupted_complete_part_does_not_block_forever(self):
        self.partial.write_bytes(b"x" * self.source.bytes)
        with self.assertRaises(IntegrityError):
            self.fetch()
        self.assertFalse(self.partial.exists())
        self.fetch()
        self.assertEqual(self.target.read_bytes(), self.content)

    def test_incomplete_part_is_kept_and_resumed(self):
        with self.assertRaises(IntegrityError):
            self.fetch(content=self.content[:100])
        self.assertEqual(self.partial.stat().st_size, 100)
        opened = self.fetch(206, self.content[100:])
        self.assertEqual(opened.call_args.args[0].headers["Range"], "bytes=100-")
        self.assertEqual(self.target.read_bytes(), self.content)

    def test_network_failure_says_what_to_do(self):
        for error in (urllib.error.URLError("x"), ssl.SSLEOFError("x"), OSError(51, "x")):
            with self.subTest(error=error), mock.patch("urllib.request.urlopen", side_effect=error):
                with self.assertRaises(IntegrityError) as caught:
                    download(self.source, self.directory, log=lambda _: None)
                self.assertIn("repita o comando", str(caught.exception))

    def test_corrupted_final_file_asks_to_delete_it(self):
        self.target.write_bytes(b"x" * self.source.bytes)
        with self.assertRaises(IntegrityError) as caught:
            self.fetch()
        self.assertIn("Apague o arquivo", str(caught.exception))
        self.assertTrue(self.target.exists())


class PermissionTests(TemporaryDirectoryCase):
    def test_database_is_private_even_while_being_written(self):
        manifest = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))})
        database = self.directory / "agregado.sqlite"
        modes = []

        def census(_):
            modes.append(database.with_name("agregado.sqlite.tmp").stat().st_mode & 0o777)
            return iter(())

        with mock.patch.object(pipeline.Aggregates, "census", census):
            pipeline.ingest(manifest, self.directory, database, log=lambda _: None)
        self.assertEqual([*modes, database.stat().st_mode & 0o777], [0o600, 0o600])


class RepositoryTests(TemporaryDirectoryCase):
    def setUp(self):
        super().setUp()
        self.repository, _ = build_repository(self.directory, {2024: list(typical_day(DAY))})

    def test_missing_database(self):
        with self.assertRaises(DatabaseNotReady):
            SragRepository(self.directory / "ausente.sqlite")

    def test_empty_period_returns_zero(self):
        self.assertEqual(self.repository.totals(date(2020, 1, 1), date(2020, 1, 2))["cases"], 0)

    def test_writes_and_other_tables_are_denied(self):
        statements = ("DELETE FROM cases_daily", "DROP TABLE quality", "ATTACH ':memory:' AS x",
                      "SELECT name FROM sqlite_master", "SELECT load_extension('x')", "PRAGMA table_info(quality)")
        for statement in statements:
            with (
                self.subTest(statement=statement),
                mock.patch.dict(repository_module.QUERIES, {"quality": statement}),
                self.assertRaises(sqlite3.DatabaseError),
            ):
                self.repository.quality()

    def test_parameters_are_not_interpreted_as_sql(self):
        self.assertEqual(self.repository.breakdown("age_band' OR '1'='1", DAY, DAY), [])


class NoIndividualDataTests(TemporaryDirectoryCase):
    def test_database_has_no_personal_columns_or_values(self):
        build_repository(self.directory, {2024: list(typical_day(DAY))})
        content = (self.directory / "agregado.sqlite").read_bytes()
        for forbidden in (SENTINEL, "SINT0", "NU_NOTIFIC", *PERSONAL_COLUMNS):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden.encode(), content)

    def test_logs_show_progress_without_metrics(self):
        manifest = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))})
        lines: list[str] = []
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            pipeline.ingest(manifest, self.directory, self.directory / "agregado.sqlite", log=lines.append)
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(lines, ["SINTETICO2024.csv: íntegro", "Banco agregado criado."])

    def test_traceback_does_not_show_row_content(self):
        manifest = synthetic_manifest(self.directory, {2024: list(typical_day(DAY))})

        def fail(row, *_):
            raise ValueError(f"valor inesperado: {row['NU_NOTIFIC']} {SENTINEL}")

        with mock.patch.object(pipeline, "clean_row", fail):
            try:
                pipeline.ingest(manifest, self.directory, self.directory / "x.sqlite", log=lambda _: None)
            except pipeline.IngestionError:
                shown = traceback.format_exc()
        self.assertIn("ValueError", shown)
        self.assertNotIn(SENTINEL, shown)
        self.assertNotIn("SINT0", shown)


if __name__ == "__main__":
    unittest.main()

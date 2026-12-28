"""Geração, integridade e revisão humana, inclusive falhas no meio da gravação."""

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from srag_report import review, runs
from srag_report.agent.reasoner import RuleReasoner
from srag_report.config import Settings
from srag_report.governance.audit import read_events
from srag_report.review import CHECKLIST, ReviewError, check_files, decide, discard, export, released_page
from srag_report.runs import Run, RunError, generate, list_runs

from .support import feed, item, news_client
from .synthetic import REFERENCE, build_repository, make_row, typical_rows

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
NAME, NOTE = "Pessoa Revisora Fictícia", "Conferido com os cartões e gráficos."


class ReviewCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.data = Path(temporary.name)
        _, cls.manifest = build_repository(cls.data)
        (cls.data / "agregado.sqlite").rename(cls.data / "srag_agregado.sqlite")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.settings = Settings(self.data, Path(temporary.name) / "runs")
        self.run_ = self.generate()

    def generate(self, data=None):
        settings = Settings(data or self.data, self.settings.runs_dir)
        return generate(settings, self.manifest, RuleReasoner(), NOW, news_client(feed(item())))

    def restart(self):
        """Nova pasta de execuções: uma execução inconsistente bloquearia as seguintes."""
        self.settings = Settings(self.data, self.settings.runs_dir.with_name(f"runs-{self.run_.id}"))
        self.run_ = self.generate()

    def approve(self, run=None, **changes):
        run = run or self.run_
        options = {"confirmed_claims": range(len(run.document()["claims"])), "checklist": CHECKLIST, "now": NOW} | changes
        return decide(run, True, NAME, NOTE, **options)

    def reject(self, run=None):
        return decide(run or self.run_, False, NAME, NOTE, now=NOW)

    def events(self, name, run=None):
        return [e["details"] for e in read_events((run or self.run_).file("audit.jsonl")) if e["event"] == name]

    def assert_not_released(self, run=None):
        run = run or self.run_
        self.assertNotEqual(run.status, "aprovado")
        with self.assertRaises(ReviewError):
            released_page(run)
        with self.assertRaises(ReviewError):
            export(run)


class DecisionTests(ReviewCase):
    def test_draft_is_never_marked_as_released(self):
        self.assertEqual(self.run_.status, "pendente")
        self.assertIn("Rascunho não liberado", self.run_.file("rascunho.html").read_text())
        self.assertFalse(self.run_.file("relatorio.html").exists())
        self.assert_not_released()

    def test_approval_releases_without_personal_data(self):
        reference = self.approve()
        content = self.run_.file("relatorio.html").read_text()
        self.assertEqual((self.run_.status, content), ("aprovado", released_page(self.run_)))
        self.assertIn(reference, content)
        self.assertNotIn("Rascunho", content)
        for text in (content, self.run_.file("audit.jsonl").read_text(), self.run_.file("report.json").read_text()):
            self.assertNotIn(NAME, text)
            self.assertNotIn(NOTE, text)
        self.assertEqual(self.run_.review()["reviewer"], NAME)

    def test_rejection_has_no_released_file(self):
        self.reject()
        self.assertEqual(self.run_.status, "rejeitado")
        self.assertFalse(self.run_.file("relatorio.html").exists())
        self.assert_not_released()

    def test_decision_is_final(self):
        for first, second in ((self.approve, self.reject), (self.reject, self.approve)):
            self.run_ = self.generate()
            first()
            status = self.run_.status
            with self.assertRaises(ReviewError):
                second()
            self.assertEqual(self.run_.status, status)
            self.assertEqual(len(self.events("review_decided")), 1)

    def test_incomplete_review_is_blocked_and_audited(self):
        for changes, reason in (({"confirmed_claims": [0]}, "leitura_nao_confirmada"),
                                ({"checklist": ["valores"]}, "checklist_incompleto")):
            with self.subTest(reason=reason), self.assertRaises(ReviewError):
                self.approve(**changes)
            self.assertEqual(self.events("review_blocked")[-1], {"reason": reason})
        for name, note in (("", NOTE), (NAME, "ok")):
            with self.assertRaises(ReviewError):
                decide(self.run_, True, name, note)
        self.assertEqual(self.run_.status, "pendente")
        self.approve()  # um bloqueio não impede a revisão correta depois


class OldReleaseTests(ReviewCase):
    """Uma liberação anterior nunca vale para outra execução."""

    def test_new_run_does_not_inherit_a_previous_approval(self):
        self.approve()
        for decision in (None, self.reject):
            newer = self.generate()
            if decision:
                decision(newer)
            self.assert_not_released(newer)
            self.assertEqual(self.run_.status, "aprovado")

    def test_files_copied_from_an_approved_run_do_not_approve_another(self):
        self.approve()
        for names in (("relatorio.html",), ("review.json",), ("review.json", "relatorio.html")):
            newer = self.generate()
            for name in names:
                newer.file(name).write_bytes(self.run_.file(name).read_bytes())
            with self.subTest(names=names):
                self.assert_not_released(newer)

    def test_stale_file_is_removed_when_the_run_is_rejected(self):
        self.approve()
        newer = self.generate()
        runs.write_private(newer.file("relatorio.html"), self.run_.file("relatorio.html").read_text())
        self.reject(newer)
        self.assertFalse(newer.file("relatorio.html").exists())

    def test_small_difference_from_a_released_version_blocks_approval(self):
        self.approve()
        with tempfile.TemporaryDirectory() as directory:
            rows = typical_rows()
            rows[2024] += [make_row("2024-06-01") for _ in range(2)]
            build_repository(Path(directory), rows)
            (Path(directory) / "agregado.sqlite").rename(Path(directory) / "srag_agregado.sqlite")
            newer = self.generate(Path(directory))
        with self.assertRaises(ReviewError):
            self.approve(newer)
        self.assertEqual(self.events("review_blocked", newer), [{"reason": "risco_entre_versoes"}])
        self.assert_not_released(newer)

    def test_inconsistent_older_run_blocks_approval(self):
        self.approve()
        self.run_.file("review.json").unlink()
        newer = self.generate()
        with self.assertRaises(ReviewError):
            self.approve(newer)
        self.assertEqual(self.events("review_blocked", newer), [{"reason": "versao_inconsistente"}])


class PartialWriteTests(ReviewCase):
    def failing(self, name):
        """Simula disco cheio ao gravar um arquivo específico."""
        original = runs.write_private

        def write(path, content):
            if path.name == name:
                raise OSError("disco cheio")
            original(path, content)

        return mock.patch.multiple(review, write_private=write), mock.patch.multiple(runs, write_private=write)

    def test_failure_before_the_record_never_approves(self):
        for name in ("state.json", "review.json"):
            for decision in (self.approve, self.reject):
                self.restart()
                first, second = self.failing(name)
                with self.subTest(name=name), first, second, self.assertRaises(OSError):
                    decision()
                self.assertEqual(self.run_.status, "inconsistente")
                self.assertFalse(self.run_.file("relatorio.html").exists())
                self.assert_not_released()
                with self.assertRaises(ReviewError):
                    decide(self.run_, False, NAME, NOTE)

    def test_audit_failure_leaves_the_run_pending(self):
        with mock.patch.object(review.AuditLog, "record", side_effect=OSError), self.assertRaises(OSError):
            self.approve()
        self.assertEqual(self.run_.status, "pendente")
        self.assert_not_released()

    def test_failed_export_can_be_repeated(self):
        first, second = self.failing("relatorio.html")
        with first, second, self.assertRaises(ReviewError) as caught:
            self.approve()
        self.assertIn("export", str(caught.exception))
        self.assertFalse(self.run_.file("relatorio.html").exists())
        export(self.run_)
        self.assertEqual(self.run_.file("relatorio.html").read_text(), released_page(self.run_))

    def test_interrupted_write_keeps_the_previous_content(self):
        path = self.run_.file("state.json")
        before = path.read_bytes()
        with mock.patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            runs.write_private(path, {"audit_last": "x"})
        self.assertEqual(path.read_bytes(), before)

    def test_failed_generation_is_not_listed(self):
        first, second = self.failing("state.json")
        known = {run.id for run in list_runs(self.settings.runs_dir)}
        with first, second, self.assertRaises(OSError):
            self.generate()
        self.assertEqual({run.id for run in list_runs(self.settings.runs_dir)}, known)


class IntegrityTests(ReviewCase):
    def test_changes_after_generation_are_detected(self):
        def edit(name, old, new):
            path = self.run_.file(name)
            content = path.read_text()
            self.assertIn(old, content)
            path.write_text(content.replace(old, new, 1))

        attacks = {
            "valor": lambda: edit("report.json", "100.0", "10.0"),
            "auditoria": lambda: edit("audit.jsonl", "get_profile", "get_quality"),
            "corte": lambda: self.run_.file("audit.jsonl").write_text(
                "".join(self.run_.file("audit.jsonl").read_text().splitlines(keepends=True)[:-1])),
        }
        for name, attack in attacks.items():
            self.run_ = self.generate()
            attack()
            with self.subTest(attack=name), self.assertRaises(ReviewError):
                decide(self.run_, False, NAME, NOTE)
            self.assertEqual(self.run_.status, "inconsistente")

    def test_changes_after_approval_revoke_the_release(self):
        for name, old, new in (("report.json", "100.0", "10.0"), ("review.json", "aprovado", "rejeitado")):
            self.restart()
            self.approve()
            path = self.run_.file(name)
            path.write_text(path.read_text().replace(old, new, 1))
            with self.subTest(name=name):
                self.assert_not_released()

    def test_rejection_edited_into_approval_is_not_accepted(self):
        self.reject()
        path = self.run_.file("review.json")
        path.write_text(json.dumps(json.loads(path.read_text()) | {"decision": "aprovado"}))
        self.assert_not_released()

    def test_run_identifier_cannot_escape_the_folder(self):
        for value in ("../x", "", "20261227-120000-zzzzzz", "20261227-120000-abcdef/..", "/etc"):
            with self.subTest(value=value), self.assertRaises(RunError):
                Run(self.settings.runs_dir, value)


class OpenedFilesTests(ReviewCase):
    """O que a pessoa abre e o que a comparação usa também são conferidos."""

    def test_changed_pages_are_noticed_and_can_be_rebuilt(self):
        check_files(self.run_)
        self.run_.file("rascunho.html").write_text("outro")
        with self.assertRaises(ReviewError):
            check_files(self.run_)
        self.approve()
        check_files(self.run_)
        page = self.run_.file("relatorio.html")
        page.write_text(page.read_text().replace("Indisponível", "12,3%", 1))
        with self.assertRaises(ReviewError):
            check_files(self.run_)
        export(self.run_)
        check_files(self.run_)

    def test_release_is_the_approved_page_even_if_the_project_changes(self):
        """Textos fixos novos não podem sair com a referência de quem aprovou os antigos."""
        self.approve()
        page = self.run_.file("relatorio.html")
        approved = page.read_text()
        with mock.patch.object(review, "render", lambda *_, **__: "<main>texto novo</main>"):
            self.assertEqual(released_page(self.run_), approved)
            check_files(self.run_)
            page.unlink()
            for action in (released_page, export, check_files):
                with self.assertRaises(ReviewError):
                    action(self.run_)
            self.assertFalse(page.exists())
        export(self.run_)
        self.assertEqual(page.read_text(), approved)

    def test_changed_counts_or_date_revoke_the_release(self):
        for name, change in (("releases.json", lambda _: []), ("review.json", lambda r: r | {"decided_at": "2020-01-01T00:00:00+00:00"})):
            self.restart()
            self.approve()
            path = self.run_.file(name)
            path.write_text(json.dumps(change(json.loads(path.read_text()))))
            with self.subTest(name=name):
                self.assertEqual(self.run_.status, "inconsistente")
                self.assert_not_released()

    def test_database_replaced_during_the_run_is_not_mixed(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repository, _ = build_repository(directory)
        before = repository.totals(REFERENCE, REFERENCE)
        rows = typical_rows()
        rows[2024] += [make_row(REFERENCE) for _ in range(30)]
        build_repository(directory, rows)
        self.assertEqual(repository.totals(REFERENCE, REFERENCE), before)


class DiscardTests(ReviewCase):
    def test_only_inconsistent_runs_can_leave_the_list(self):
        with self.assertRaises(ReviewError):
            discard(self.run_)
        self.approve()
        with self.assertRaises(ReviewError):
            discard(self.run_)
        self.run_.file("review.json").unlink()
        newer = self.generate()
        discard(self.run_)
        self.assertEqual([run.id for run in list_runs(self.settings.runs_dir)], [newer.id])
        kept = self.settings.runs_dir / f"{self.run_.id}.descartada"
        self.assertTrue((kept / "audit.jsonl").exists())
        self.approve(newer)

    def test_simultaneous_decisions_record_only_one(self):
        def attempt(decision):
            try:
                decision()
            except ReviewError:
                return False
            return True

        with ThreadPoolExecutor(4) as pool:
            done = list(pool.map(attempt, [self.approve, self.reject] * 2))
        self.assertEqual((sum(done), len(self.events("review_decided"))), (1, 1))
        self.assertIn(self.run_.status, {"aprovado", "rejeitado"})


class PermissionTests(ReviewCase):
    def test_everything_is_private_to_the_owner(self):
        previous = os.umask(0)
        self.addCleanup(os.umask, previous)
        self.run_ = self.generate()
        self.approve()
        self.assertEqual(self.run_.exposed_files(), [])
        self.assertEqual(self.run_.path.stat().st_mode & 0o777, 0o700)
        modes = {path.name: path.stat().st_mode & 0o777 for path in self.run_.path.iterdir()}
        self.assertEqual(set(modes.values()), {0o600})
        self.assertLessEqual({"review.json", "audit.jsonl", "releases.json", "relatorio.html"}, modes.keys())

    def test_exposed_record_blocks_the_review(self):
        self.run_.file("releases.json").chmod(0o644)
        with self.assertRaises(ReviewError) as caught:
            self.approve()
        self.assertIn("releases.json", str(caught.exception))
        self.assertEqual(self.run_.status, "pendente")


if __name__ == "__main__":
    unittest.main()

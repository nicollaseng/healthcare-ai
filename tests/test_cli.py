"""Linha de comando: fluxo completo, erros previstos e mensagens sem dados."""

import contextlib
import io
import os
import unittest
from unittest import mock

from srag_report import __main__ as cli

from .test_review import NAME, NOTE, ReviewCase


class CliTests(ReviewCase):
    def setUp(self):
        super().setUp()
        variables = {"SRAG_DATA_DIR": str(self.data), "SRAG_RUNS_DIR": str(self.settings.runs_dir)}
        patcher = mock.patch.dict(os.environ, variables)
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *arguments, answers=()):
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output), contextlib.redirect_stderr(output),
            mock.patch("builtins.input", side_effect=[*answers, EOFError]),
        ):
            code = cli.main(list(arguments))
        return code, output.getvalue()

    def test_review_and_verify(self):
        yes = ["s"] * (len(self.run_.document()["claims"]) + 5)
        code, output = self.cli("review", self.run_.id, answers=[*yes, NAME, NOTE])
        self.assertEqual((code, self.run_.status), (0, "aprovado"))
        self.assertNotIn(NAME, output)
        self.assertEqual(self.cli("verify", self.run_.id), (0, "Íntegro. Estado: aprovado\n"))
        self.assertEqual(self.cli("export", self.run_.id)[0], 0)
        self.assertIn("aprovado", self.cli("list")[1])

    def test_interrupted_or_refused_review_does_not_approve(self):
        self.assertEqual(self.cli("review", self.run_.id, answers=["s", "s"])[0], 1)
        self.assertEqual(self.run_.status, "pendente")
        total = len(self.run_.document()["claims"]) + 5
        code, _ = self.cli("review", self.run_.id, answers=["n", *["s"] * (total - 1), NAME, NOTE])
        self.assertEqual((code, self.run_.status), (1, "pendente"))

    def test_unclear_answer_is_asked_again(self):
        """"sim" já rejeitou um relatório de forma definitiva."""
        total = len(self.run_.document()["claims"]) + 5
        answers = ["talvez", "sim", *["S"] * (total - 2), "", "sim", NAME, NOTE]
        self.run_.file("rascunho.html").write_text("alterado")
        code, output = self.cli("review", self.run_.id, answers=answers)
        self.assertEqual((code, self.run_.status), (0, "aprovado"))
        self.assertIn("Responda s ou n.", output)
        self.assertNotEqual(self.run_.file("rascunho.html").read_text(), "alterado")

    def test_decided_run_is_refused_before_the_questions(self):
        self.reject()
        code, output = self.cli("review", self.run_.id)
        self.assertEqual(code, 1)
        self.assertIn("já foi decidida", output)
        self.assertNotIn("Confere?", output)

    def test_verify_and_discard(self):
        self.run_.file("rascunho.html").write_text("alterado")
        self.assertEqual(self.cli("verify", self.run_.id)[0], 1)
        self.assertEqual(self.cli("discard", self.run_.id, answers=["s"])[0], 1)
        self.run_.file("releases.json").write_text("[]")
        self.assertEqual(self.cli("discard", self.run_.id, answers=["n"])[0], 0)
        self.assertEqual(self.run_.status, "inconsistente")
        self.assertEqual(self.cli("discard", self.run_.id, answers=["s"])[0], 0)
        self.assertEqual(self.cli("list")[1], "")

    def test_expected_errors(self):
        self.assertEqual(self.cli("export", self.run_.id)[0], 1)
        self.assertEqual(self.cli("verify", "../x"), (1, "Erro: Identificador de execução inválido.\n"))
        with mock.patch.dict("sys.modules", {"anthropic": None}):
            code, output = self.cli("report", "--llm")
        self.assertEqual(code, 1)
        self.assertIn("modo por regras", output)
        with mock.patch.dict(os.environ, {"SRAG_DATA_DIR": "/inexistente"}):
            self.assertIn("ingest", self.cli("report")[1])

    def test_unexpected_error_hides_the_message(self):
        with mock.patch.object(cli, "generate", side_effect=ValueError("SEGREDO")):
            self.assertEqual(self.cli("report"), (2, "Erro inesperado: ValueError\n"))


if __name__ == "__main__":
    unittest.main()

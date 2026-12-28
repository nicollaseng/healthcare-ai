"""Linha de comando do projeto."""

from __future__ import annotations

import argparse
import sys

from .agent.llm import ClaudeReasoner, LlmUnavailable
from .agent.orchestrator import AgentError
from .agent.reasoner import Reasoner, RuleReasoner
from .config import Settings, load_settings
from .governance.audit import AuditError
from .ingestion.download import IntegrityError, download
from .ingestion.manifest import load_manifest
from .ingestion.pipeline import IngestionError, SchemaError, ingest
from .reporting.html import render
from .review import CHECKLIST, ReviewError, check_files, decide, discard, export
from .runs import Run, RunError, generate, list_runs, write_private
from .storage.repository import DatabaseNotReady

# Erros previstos: a mensagem é escrita pelo projeto e não contém dados da base.
EXPECTED_ERRORS = (
    IntegrityError, IngestionError, SchemaError, DatabaseNotReady, LlmUnavailable, AgentError, RunError, ReviewError, AuditError,
)


def _reasoner(settings: Settings, llm: bool) -> Reasoner:
    return ClaudeReasoner(settings.model) if llm else RuleReasoner()


def _download(_: argparse.Namespace) -> None:
    for source in load_manifest().files:
        download(source, load_settings().raw_dir)


def _ingest(_: argparse.Namespace) -> None:
    settings = load_settings()
    ingest(load_manifest(), settings.raw_dir, settings.database)


def _report(arguments: argparse.Namespace) -> None:
    settings = load_settings()
    run = generate(settings, load_manifest(), _reasoner(settings, arguments.llm))
    print(f"Rascunho gerado: {run.file('rascunho.html')}")
    print(f"Para revisar: python3 -m srag_report review {run.id}")


def _list(_: argparse.Namespace) -> None:
    for run in list_runs(load_settings().runs_dir):
        print(f"{run.id}  {run.status}")


def _find(run_id: str) -> Run:
    return Run(load_settings().runs_dir, run_id)


def _verify(arguments: argparse.Namespace) -> None:
    run = _find(arguments.run_id)
    run.review()
    check_files(run)
    if exposed := run.exposed_files():
        raise RunError(f"Arquivos abertos a outros usuários: {', '.join(exposed)}.")
    print(f"Íntegro. Estado: {run.status}")


def _export(arguments: argparse.Namespace) -> None:
    run = _find(arguments.run_id)
    export(run)
    print(f"Versão liberada: {run.file('relatorio.html')}")


def _discard(arguments: argparse.Namespace) -> None:
    run = _find(arguments.run_id)
    print("A execução sai da lista, mas os arquivos ficam na pasta.")
    print("Se ela já foi liberada, os próximos relatórios não serão mais comparados com ela.")
    try:
        if not _confirm("Descartar?"):
            return
    except EOFError:
        raise ReviewError("Nada foi descartado.") from None
    discard(run)
    print("Descartada.")


def _confirm(question: str) -> bool:
    """Repete a pergunta até entender: a decisão é definitiva."""
    while True:
        answer = input(f"{question} [s/n] ").strip().lower()
        if answer in {"s", "sim"}:
            return True
        if answer in {"n", "nao", "não"}:
            return False
        print("Responda s ou n.")


def _review(arguments: argparse.Namespace) -> None:
    """Revisão no terminal, uma leitura por vez. Não há modo sem perguntas."""
    run = _find(arguments.run_id)
    document = run.document()
    if run.status == "pendente":
        write_private(run.file("rascunho.html"), render(document))  # refeito do relatório conferido
    print(f"Abra o rascunho: {run.file('rascunho.html')}\n")
    try:
        confirmed = [i for i, claim in enumerate(document["claims"]) if _confirm(f"- {claim['text']}\n  Confere?")]
        checked = [name for name, text in CHECKLIST.items() if _confirm(text)]
        approve = _confirm("Aprovar e liberar? (n rejeita o relatório)")
        reviewer, note = input("Nome de quem revisa: "), input("Justificativa: ")
    except EOFError:
        raise ReviewError("Revisão interrompida. Nada foi decidido.") from None
    reference = decide(run, approve, reviewer, note, confirmed, checked)
    print(f"{'Liberado' if approve else 'Rejeitado'}. Referência da revisão: {reference}")


def _serve(arguments: argparse.Namespace) -> None:
    from .web.server import HOST, ReviewServer

    settings, manifest = load_settings(), load_manifest()
    writer = _reasoner(settings, arguments.llm)  # falha já aqui se o LLM não puder ser usado
    server = ReviewServer(
        arguments.port, settings.runs_dir, lambda: generate(settings, manifest, _reasoner(settings, arguments.llm)),
        f"modelo {writer.model}" if arguments.llm else "regras fixas, sem modelo de linguagem",
    )
    print(f"Interface local, sem login: http://{HOST}:{server.server_port}  (Ctrl+C encerra)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrado.")
    finally:
        server.server_close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m srag_report", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="comando")

    def command(name: str, run: object, description: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=description, description=description)
        added.set_defaults(run=run)
        return added

    command("download", _download, "baixa e verifica os arquivos oficiais")
    command("ingest", _ingest, "limpa a base e grava só agregados")
    report = command("report", _report, "executa o agente e gera um rascunho")
    command("list", _list, "lista as execuções e o estado de cada uma")
    review = command("review", _review, "revisa um rascunho no terminal")
    verify = command("verify", _verify, "confere arquivos, auditoria e permissões de uma execução")
    dropped = command("discard", _discard, "tira da lista uma execução inconsistente, sem apagar arquivos")
    released = command("export", _export, "grava de novo o HTML de um relatório já liberado")
    serve = command("serve", _serve, "abre a interface local de geração e revisão")
    for added in (review, verify, released, dropped):
        added.add_argument("run_id", metavar="execucao")
    for added in (report, serve):
        added.add_argument("--llm", action="store_true", help="usa o modelo configurado em SRAG_LLM_MODEL")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    try:
        arguments.run(arguments)
    except EXPECTED_ERRORS as error:
        print(f"Erro: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # Falha não prevista: só o tipo, porque a mensagem pode citar dados.
        print(f"Erro inesperado: {type(error).__name__}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

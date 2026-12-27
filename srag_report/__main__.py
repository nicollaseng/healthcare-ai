"""Linha de comando do projeto."""

from __future__ import annotations

import argparse
import sys

from .config import load_settings
from .ingestion.download import IntegrityError, download
from .ingestion.manifest import load_manifest
from .ingestion.pipeline import IngestionError, SchemaError, ingest

# Erros previstos: a mensagem é escrita pelo projeto e não contém dados da base.
EXPECTED_ERRORS = (IntegrityError, IngestionError, SchemaError)


def _download(_: argparse.Namespace) -> None:
    for source in load_manifest().files:
        download(source, load_settings().raw_dir)


def _ingest(_: argparse.Namespace) -> None:
    settings = load_settings()
    ingest(load_manifest(), settings.raw_dir, settings.database)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m srag_report", description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="comando")
    commands.add_parser("download", help="baixa e verifica os arquivos oficiais").set_defaults(run=_download)
    commands.add_parser("ingest", help="limpa a base e grava só agregados").set_defaults(run=_ingest)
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

"""Manifesto das fontes: única origem de URLs, tamanhos, hashes e valores externos."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

MANIFEST_PATH = Path(__file__).with_name("sources.json")


@dataclass(frozen=True, slots=True)
class SourceFile:
    """Arquivo anual publicado pela fonte oficial."""

    year: int
    url: str
    bytes: int
    sha256: str | None

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True, slots=True)
class Manifest:
    """Fontes declaradas do projeto."""

    dataset: dict[str, Any]
    files: tuple[SourceFile, ...]
    population: dict[str, Any]
    vaccination_coverage: dict[str, Any]

    @property
    def snapshot_date(self) -> date:
        return date.fromisoformat(self.dataset["snapshot_date"])


def load_manifest(path: Path = MANIFEST_PATH) -> Manifest:
    """Carrega o manifesto versionado no repositório."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Manifest(
        dataset=raw["dataset"],
        files=tuple(SourceFile(**item) for item in raw["files"]),
        population=raw["population"],
        vaccination_coverage=raw["vaccination_coverage"],
    )

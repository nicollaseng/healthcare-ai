"""Lê os CSVs em fluxo, aplica a limpeza e grava somente agregados."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from ..storage.writer import write_database
from .cleaning import SELECTED_COLUMNS, CaseRecord, clean_row
from .download import verify
from .manifest import Manifest

DUPLICATE = "notificacao_duplicada"
MALFORMED = "linha_malformada"


class SchemaError(RuntimeError):
    """O CSV não tem as colunas esperadas."""


class IngestionError(RuntimeError):
    """Falha inesperada ao processar uma linha. A mensagem nunca inclui o conteúdo dela."""


@dataclass(slots=True)
class Aggregates:
    """Acumuladores em memória; nenhum guarda registro individual."""

    daily: dict[str, Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    breakdown: dict[tuple[str, str, str], Counter[str]] = field(default_factory=lambda: defaultdict(Counter))
    census_delta: Counter[date] = field(default_factory=Counter)
    exclusions: Counter[tuple[int, str]] = field(default_factory=Counter)
    issues: Counter[tuple[int, str]] = field(default_factory=Counter)
    rows: Counter[int] = field(default_factory=Counter)
    accepted: Counter[int] = field(default_factory=Counter)

    def add(self, record: CaseRecord) -> None:
        """Soma um caso aos agregados e descarta a referência a ele."""
        day = record.onset.isoformat()
        counter = self.daily[day]
        counter["cases"] += 1
        if record.hospitalized:
            counter["hospitalized"] += 1
            counter[f"icu_{record.icu}"] += 1
        counter[f"outcome_{record.outcome}"] += 1
        counter[f"flu_{record.flu_vaccine}"] += 1
        counter[f"covid_{record.covid_vaccine}"] += 1

        for dimension, category in (
            ("age_band", record.age_band),
            ("classification", record.classification),
        ):
            part = self.breakdown[day[:7], dimension, category]
            part["cases"] += 1
            part["closed"] += record.outcome != "open"
            part["deaths"] += record.outcome == "death_srag"

        if record.icu_start and record.icu_end:
            self.census_delta[record.icu_start] += 1
            self.census_delta[record.icu_end + timedelta(days=1)] -= 1

    def census(self) -> Iterator[tuple[str, int]]:
        """Converte entradas e saídas em pacientes por dia."""
        if not self.census_delta:
            return
        patients = 0
        day, last = min(self.census_delta), max(self.census_delta)
        while day < last:
            patients += self.census_delta[day]
            yield day.isoformat(), patients
            day += timedelta(days=1)

    def reference_date(self) -> str:
        """Último dia com caso válido na base."""
        if not self.daily:
            raise ValueError("Nenhum caso válido foi encontrado na base.")
        return max(self.daily)


def read_rows(path: Path) -> Iterator[dict[str, str]]:
    """Lê somente as colunas selecionadas. As demais nem chegam às regras."""
    # As colunas usadas são ASCII; latin-1 evita falhas em textos livres não utilizados.
    with path.open(encoding="latin-1", newline="") as handle:
        reader = csv.reader(handle, delimiter=";")
        header = [name.strip().removeprefix("ï»¿").strip('"') for name in next(reader, [])]
        missing = sorted(SELECTED_COLUMNS.keys() - set(header))
        if missing:
            raise SchemaError(f"{path.name}: colunas ausentes: {', '.join(missing)}")
        positions = [(name, header.index(name)) for name in SELECTED_COLUMNS]
        width = len(header)
        for values in reader:
            # Linha com número errado de colunas não é confiável: segue vazia e é excluída.
            yield {name: values[index] for name, index in positions} if len(values) == width else {}


def aggregate(files: Iterable[tuple[int, Path]], snapshot: date) -> Aggregates:
    """Limpa e agrega os arquivos anuais."""
    result = Aggregates()
    seen: set[str] = set()
    for year, path in files:
        try:
            for row in read_rows(path):
                _process(row, year, snapshot, seen, result)
        except SchemaError:
            raise
        except Exception as error:
            # ``from None`` descarta o erro original, que poderia citar o conteúdo da linha.
            line = result.rows[year] + 1
            raise IngestionError(f"{path.name}: falha perto da linha {line} ({type(error).__name__})") from None
    return result


def _process(row: dict[str, str], year: int, snapshot: date, seen: set[str], result: Aggregates) -> None:
    """Conta uma linha: excluída, com o motivo, ou somada aos agregados."""
    result.rows[year] += 1
    if not row:
        result.exclusions[year, MALFORMED] += 1
        return
    identifier = row["NU_NOTIFIC"].strip()
    if identifier and identifier in seen:
        result.exclusions[year, DUPLICATE] += 1
        return
    cleaned = clean_row(row, year, snapshot)
    if cleaned.record is None:
        result.exclusions[year, cleaned.exclusion or "desconhecido"] += 1
        return
    seen.add(identifier)  # só depois de aceita: uma versão inválida não descarta a válida
    result.accepted[year] += 1
    result.issues.update((year, issue) for issue in cleaned.issues)
    result.add(cleaned.record)


def ingest(manifest: Manifest, raw_dir: Path, database: Path, log: Callable[[str], None] = print) -> Aggregates:
    """Verifica a integridade de todos os arquivos e só então processa a base."""
    files: list[tuple[int, Path]] = []
    hashes: dict[str, str] = {}
    for source in manifest.files:
        path = raw_dir / source.filename
        hashes[source.filename] = verify(path, source)
        files.append((source.year, path))
        log(f"{source.filename}: íntegro")

    result = aggregate(files, manifest.snapshot_date)
    metadata = {
        "reference_date": result.reference_date(),
        "first_date": min(result.daily),
        "snapshot_date": manifest.snapshot_date.isoformat(),
        "dataset": manifest.dataset["title"],
        "source_url": manifest.dataset["landing_page"],
        "file_hashes": json.dumps(hashes, sort_keys=True),
        "rows_read": str(result.rows.total()),
        "rows_accepted": str(result.accepted.total()),
    }
    write_database(database, metadata, result)
    log("Banco agregado criado.")  # sem métricas: até percentuais podem revelar contagens
    return result

"""Base inteiramente sintética, com resultados que podem ser calculados à mão.

De 01/11/2023 a 28/11/2024 há 20 casos por dia; nos 30 dias finais, até
28/12/2024, há 40. Em cada grupo de 20 casos: 6 passam por UTI, 10 não e 4 não
informam; 3 óbitos por SRAG, 1 óbito por outra causa, 14 curas e 2 sem desfecho.
Idade e classificação giram a cada dia, para que toda categoria tenha óbitos no período.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator
from datetime import date, timedelta
from itertools import count
from pathlib import Path

from srag_report.ingestion.cleaning import SELECTED_COLUMNS
from srag_report.ingestion.download import sha256_of
from srag_report.ingestion.manifest import Manifest, SourceFile, load_manifest
from srag_report.ingestion.pipeline import ingest
from srag_report.storage.repository import SragRepository

SENTINEL = "SENTINELA-DADO-PESSOAL"
PERSONAL_COLUMNS = ("NM_PACIENT", "NU_CPF", "DT_NASC", "ID_MN_RESI")
REFERENCE = date(2024, 12, 28)
SURGE_START = date(2024, 11, 29)
_ids = count(1)

Row = dict[str, str]


def make_row(onset: date | str, **changes: str) -> Row:
    """Caso válido, com alta e sem UTI; ``changes`` substitui campos."""
    day = onset.isoformat() if isinstance(onset, date) else onset
    row = dict.fromkeys(SELECTED_COLUMNS, "")
    row |= {
        "NU_NOTIFIC": f"SINT{next(_ids):09d}", "DT_NOTIFIC": day, "DT_DIGITA": day, "DT_SIN_PRI": day,
        "NU_IDADE_N": "80", "TP_IDADE": "3", "HOSPITAL": "1", "DT_INTERNA": day, "UTI": "2",
        "EVOLUCAO": "1", "CLASSI_FIN": "5", "VACINA": "2", "VACINA_COV": "2",
    }
    return row | dict.fromkeys(PERSONAL_COLUMNS, SENTINEL) | changes


def typical_day(onset: date, groups: int = 1) -> Iterator[Row]:
    """Vinte casos por grupo, sempre com a mesma composição."""
    for index in list(range(20)) * groups:
        in_icu = index < 6
        who = (index + 7 * onset.toordinal()) % 20
        yield make_row(
            onset,
            UTI="1" if in_icu else "2" if index < 16 else "",
            DT_ENTUTI=(onset + timedelta(days=1)).isoformat() if in_icu else "",
            DT_SAIDUTI=(onset + timedelta(days=5)).isoformat() if in_icu else "",
            EVOLUCAO="2" if index < 3 else "3" if index == 3 else "1" if index < 18 else "",
            NU_IDADE_N="80" if who < 8 else "30" if who < 12 else "3" if who < 16 else "0",
            CLASSI_FIN="5" if who < 10 else "4" if who < 16 else "1",
            VACINA="1" if index < 5 else "2" if index < 15 else "9",
            VACINA_COV="1" if index < 12 else "2" if index < 18 else "",
        )


def typical_rows() -> dict[int, list[Row]]:
    """Base completa, separada por ano epidemiológico como na fonte."""
    rows: dict[int, list[Row]] = {2023: [], 2024: []}
    day = date(2023, 11, 1)
    while day <= REFERENCE:
        year = 2023 if day <= date(2023, 12, 30) else 2024
        rows[year].extend(typical_day(day, 2 if day >= SURGE_START else 1))
        day += timedelta(days=1)
    return rows


def write_csv(path: Path, rows: Iterable[Row]) -> None:
    columns = [*SELECTED_COLUMNS, *PERSONAL_COLUMNS]
    with path.open("w", encoding="latin-1", newline="") as handle:
        writer = csv.DictWriter(handle, columns, delimiter=";", quoting=csv.QUOTE_ALL)
        writer.writeheader()
        writer.writerows(rows)


def synthetic_manifest(raw_dir: Path, rows: dict[int, list[Row]]) -> Manifest:
    """Grava os CSVs e devolve um manifesto com tamanhos e hashes corretos."""
    files = []
    for year, content in rows.items():
        path = raw_dir / f"SINTETICO{year}.csv"
        write_csv(path, content)
        files.append(SourceFile(year, f"https://example.invalid/{path.name}", path.stat().st_size, sha256_of(path)))
    real = load_manifest()
    dataset = real.dataset | {"title": "Base sintética para testes"}
    return Manifest(dataset, tuple(files), real.population, real.vaccination_coverage)


def build_repository(directory: Path, rows: dict[int, list[Row]] | None = None) -> tuple[SragRepository, Manifest]:
    """Executa a ingestão completa sobre a base sintética."""
    manifest = synthetic_manifest(directory, rows or typical_rows())
    database = directory / "agregado.sqlite"
    ingest(manifest, directory, database, log=lambda _: None)
    return SragRepository(database), manifest

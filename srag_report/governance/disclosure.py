"""Controle de divulgação estatística: células pequenas e reconstrução por diferença.

Toda contagem publicada é a soma de uma medida em um intervalo de datas. Se dois
intervalos compartilham um limite, a diferença entre eles também fica conhecida.
O módulo deduz todas as somas alcançáveis a partir do que foi publicado e acusa
as que revelariam de 1 a 4 pessoas.

Limites: cobre diferenças entre intervalos, medidas aninhadas e versões do
relatório. Não cobre cruzamento com outras publicações da mesma base, que é
pública, nem oferece garantia formal como a privacidade diferencial.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations
from typing import Any

from ..config import SMALL_CELL_THRESHOLD

OTHER_CATEGORIES = "Demais categorias (agrupadas)"

# Medida contida em outra: publicar as duas revela o complemento.
PARENTS = {
    "deaths": "closed",
    "closed": "cases",
    "icu_yes": "icu_known",
    "icu_known": "hospitalized",
    "hospitalized": "cases",
    "flu_yes": "flu_known",
    "flu_known": "cases",
    "covid_yes": "covid_known",
    "covid_known": "cases",
}


@dataclass(frozen=True, slots=True)
class Release:
    """Contagem exata que ficará visível, direta ou indiretamente, em uma saída."""

    measure: str
    start: date
    end: date
    count: int


def is_small(count: int) -> bool:
    """De 1 a 4 pessoas. Zero pode ser divulgado."""
    return 0 < abs(count) < SMALL_CELL_THRESHOLD


def percent_band(part: int, total: int) -> str:
    """Percentual inteiro, com extremos em faixa larga o bastante para não indicar a contagem.

    A faixa vale para qualquer valor baixo ou alto, não só para os pequenos: assim o
    próprio rótulo não denuncia que ali há de 1 a 4 registros.
    """
    if total < 4 * SMALL_CELL_THRESHOLD:
        return "não divulgado"
    margin = max(1, -(-100 * 2 * SMALL_CELL_THRESHOLD // total))
    value = round(100 * part / total)
    if 100 * part < margin * total:
        return f"menos de {margin}%"
    if 100 * (total - part) < margin * total:
        return f"mais de {100 - margin}%"
    return f"{value}%"


def _potentials(releases: Iterable[Release]) -> list[dict[date, int]]:
    """Agrupa limites de data ligados entre si e calcula o acumulado relativo de cada um."""
    links: dict[date, list[tuple[date, int]]] = defaultdict(list)
    for item in releases:
        after = item.end + timedelta(days=1)
        links[item.start].append((after, item.count))
        links[after].append((item.start, -item.count))
    components: list[dict[date, int]] = []
    visited: set[date] = set()
    for origin in links:
        if origin in visited:
            continue
        component = {origin: 0}
        stack = [origin]
        while stack:
            node = stack.pop()
            for neighbour, count in links[node]:
                if neighbour not in component:
                    component[neighbour] = component[node] + count
                    stack.append(neighbour)
        visited |= component.keys()
        components.append(component)
    return components


def derivable_counts(releases: Iterable[Release]) -> dict[tuple[str, date, date], int]:
    """Todas as somas ``(medida, início, fim)`` que um leitor consegue deduzir."""
    by_measure: dict[str, list[Release]] = defaultdict(list)
    for item in releases:
        by_measure[item.measure].append(item)
    components = {measure: _potentials(items) for measure, items in by_measure.items()}

    for child, parent in PARENTS.items():
        complement: list[Release] = []
        for item in by_measure.get(child, ()):
            after = item.end + timedelta(days=1)
            for component in components.get(parent, ()):
                if item.start in component and after in component:
                    total = component[after] - component[item.start]
                    complement.append(Release(f"{parent}-{child}", item.start, item.end, total - item.count))
        if complement:
            components[f"{parent}-{child}"] = _potentials(complement)

    return {
        (measure, first, second - timedelta(days=1)): group[second] - group[first]
        for measure, groups in components.items()
        for group in groups
        for first, second in combinations(sorted(group), 2)
    }


def reconstruction_risks(releases: Iterable[Release]) -> list[str]:
    """Descreve cada soma pequena dedutível, sem revelar o valor."""
    return [_describe(key) for key, count in derivable_counts(releases).items() if is_small(count)]


def version_risks(previous: Iterable[Release], current: Iterable[Release]) -> list[str]:
    """Somas que mudaram de 1 a 4 entre duas versões: a diferença isola poucas pessoas."""
    before, after = derivable_counts(previous), derivable_counts(current)
    return [_describe(key) for key in sorted(before.keys() & after.keys()) if is_small(after[key] - before[key])]


def _describe(key: tuple[str, date, date]) -> str:
    measure, start, end = key
    return f"{measure}: {start.isoformat()} a {end.isoformat()}"


def withheld_items(items: Mapping[str, Sequence[Release]]) -> dict[str, str]:
    """Escolhe o que reter, na ordem de prioridade recebida.

    Um item só é liberado se, somado aos já liberados, não permitir deduzir
    célula pequena. A decisão não depende da ordem das chamadas do agente.
    """
    accepted: list[Release] = []
    withheld: dict[str, str] = {}
    for name, releases in items.items():
        candidate = [*accepted, *releases]
        if reconstruction_risks(candidate):
            withheld[name] = "Valor retido: permitiria identificar ou deduzir grupos com menos de 5 pessoas."
        else:
            accepted = candidate
    return withheld


def merge_small_categories(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
    """Agrupa categorias até que nenhuma parte seja pequena; ``None`` se não for possível.

    A soma do que é publicado continua igual ao total: não sobra resíduo a deduzir.
    """

    def unsafe(row: Mapping[str, Any]) -> bool:
        parts = (row["cases"], row["deaths"], row["closed"] - row["deaths"], row["cases"] - row["closed"])
        return any(is_small(part) for part in parts)

    kept = sorted((dict(row) for row in rows), key=lambda row: (-row["cases"], row["category"]))
    merged: dict[str, Any] | None = None
    while True:
        risky = [row for row in kept if unsafe(row)]
        if not risky and (merged is None or not unsafe(merged)):
            break
        if not kept:
            return None
        chosen = risky[-1] if risky else kept[-1]
        kept.remove(chosen)
        merged = merged or {"category": OTHER_CATEGORIES, "cases": 0, "closed": 0, "deaths": 0}
        for name in ("cases", "closed", "deaths"):
            merged[name] += chosen[name]
    return [*kept, merged] if merged else kept

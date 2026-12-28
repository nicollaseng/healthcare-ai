"""Controle de divulgação estatística: células pequenas e reconstrução por diferença.

Toda contagem publicada é a soma de uma medida em um intervalo de datas. Se dois
intervalos compartilham um limite, a diferença entre eles também fica conhecida.
O módulo deduz todas as somas alcançáveis a partir do que foi publicado e acusa
as que revelariam de 1 a 4 pessoas.

O zero também é pista. Se "nenhum óbito" fosse publicado, um óbito retido passaria a
significar "de 1 a 4". Por isso, em desfechos, zero e de 1 a 4 têm a mesma saída, e
toda retenção usa o mesmo motivo.

Limites: a retenção em si indica que há algo pequeno em algum lugar. Cobre diferenças entre intervalos, medidas aninhadas e versões do
relatório. Não cobre cruzamento com outras publicações da mesma base, que é
pública, nem oferece garantia formal como a privacidade diferencial.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations
from typing import Any

from ..config import MIN_DENOMINATOR, SMALL_CELL_THRESHOLD

# Texto único: motivos diferentes diriam se o problema é o denominador ou uma parte dele.
WITHHELD_REASON = (
    f"Valor retido: base de cálculo com menos de {MIN_DENOMINATOR} casos ou risco de identificar grupos com menos de"
    f" {SMALL_CELL_THRESHOLD} pessoas."
)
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
# Medidas em que nenhum caso, ou todos, também diz algo sobre as pessoas do grupo.
OUTCOMES = frozenset({"deaths", "icu_yes", "flu_yes", "covid_yes"})


@dataclass(frozen=True, slots=True)
class Release:
    """Contagem exata que ficará visível, direta ou indiretamente, em uma saída."""

    measure: str
    start: date
    end: date
    count: int


def is_small(count: int) -> bool:
    """De 1 a 4 pessoas."""
    return 0 < abs(count) < SMALL_CELL_THRESHOLD


def is_sensitive(measure: str, count: int) -> bool:
    """Contagem pequena ou, em um desfecho ou no complemento dele, também zero."""
    return is_small(count) or (count == 0 and measure.rpartition("-")[2] in OUTCOMES)


def _ancestors(measure: str) -> Iterator[str]:
    while measure in PARENTS:
        measure = PARENTS[measure]
        yield measure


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

    # Todos os níveis: ``casos - óbitos`` sai mesmo quando os encerrados estão retidos.
    for child, parent in ((child, parent) for child in PARENTS for parent in _ancestors(child)):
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
    """Descreve cada soma sensível dedutível, sem revelar o valor."""
    return [_describe(key) for key, count in derivable_counts(releases).items() if is_sensitive(key[0], count)]


def version_risks(previous: Iterable[Release], current: Iterable[Release]) -> list[str]:
    """Grupos pequenos que só aparecem ao juntar duas versões.

    São três caminhos: a mesma soma mudou de 1 a 4; períodos diferentes se completam; ou
    categorias agrupadas em uma versão foram separadas na outra.
    """
    old, new = list(previous), list(current)
    before, after = derivable_counts(old), derivable_counts(new)
    risks = {key for key in before.keys() & after.keys() if is_small(after[key] - before[key])}
    # Onde as versões discordam vale a mais nova: o acréscimo já foi conferido acima.
    known = {(item.measure, item.start, item.end) for item in new}
    joined = derivable_counts([*new, *(item for item in old if (item.measure, item.start, item.end) not in known)])
    risks |= {key for key, count in joined.items() if key not in before and key not in after and is_sensitive(key[0], count)}
    return [_describe(key) for key in sorted(risks)] + _regrouped(old, new)


def _regrouped(old: Sequence[Release], new: Sequence[Release]) -> list[str]:
    """Categorias trocadas entre versões, comparadas como um bloco com "Demais"."""
    blocks: dict[tuple[str, date, date], list[dict[str, int]]] = defaultdict(lambda: [{}, {}])
    for side, items in enumerate((old, new)):
        for item in items:
            measure, separator, category = item.measure.partition(":")
            if separator:
                blocks[measure, item.start, item.end][side][category] = item.count
    risks = []
    for key, (before, after) in blocks.items():
        if before and after and before.keys() != after.keys():
            stable = (before.keys() & after.keys()) - {OTHER_CATEGORIES}
            change = sum(n for c, n in after.items() if c not in stable) - sum(n for c, n in before.items() if c not in stable)
            if is_small(change):
                risks.append(_describe(key))
    return risks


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
        # Item sem contagem nada acrescenta ao que já foi conferido.
        if releases and reconstruction_risks(candidate):
            withheld[name] = WITHHELD_REASON
        else:
            accepted = candidate
    return withheld


def merge_small_categories(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
    """Agrupa categorias até que nenhuma parte seja pequena; ``None`` se não for possível.

    A soma do que é publicado continua igual ao total: não sobra resíduo a deduzir.
    """

    def unsafe(row: Mapping[str, Any]) -> bool:
        # Nenhum óbito, ou só óbitos, é agrupado como de 1 a 4: do contrário, o agrupamento diria qual dos dois é.
        outcomes = (row["deaths"], row["closed"] - row["deaths"])
        return (
            row["closed"] < MIN_DENOMINATOR
            or any(is_sensitive("deaths", part) for part in outcomes)
            or any(is_small(part) for part in (row["cases"], row["cases"] - row["closed"]))
        )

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

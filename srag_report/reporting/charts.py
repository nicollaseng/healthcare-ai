"""Gráficos em SVG puro, desenhados a partir das séries já liberadas para divulgação."""

from __future__ import annotations

import math
from collections.abc import Sequence
from html import escape
from typing import Any

from ..formatting import day, month, number

WIDTH, HEIGHT = 860, 300
LEFT, RIGHT, TOP, BOTTOM = 64, 16, 28, 34
PLOT_WIDTH, PLOT_HEIGHT = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
MAX_BAR = 24
BARS, LINE, GRID, INK, MUTED = "#257de0", "#f47230", "#e4e4e4", "#191919", "#666666"
PARTIAL = "#a8cbf3"

Point = dict[str, Any]


def nice_ticks(highest: float) -> list[int]:
    """De três a seis marcas redondas, da base zero até cobrir o maior valor."""
    if highest <= 0:
        return [0, 1]
    raw = highest / 4
    scale = 10 ** math.floor(math.log10(raw))
    step = max(1, next(int(scale * factor) for factor in (1, 2, 2.5, 5, 10) if scale * factor >= raw))
    return [step * index for index in range(math.ceil(highest / step) + 1)]


def daily_chart(points: Sequence[Point]) -> str:
    """Casos por dia em barras e média móvel de 7 dias em linha."""
    scale = _Scale(points, max(max(p["cases"], p["average"] or 0) for p in points))
    line = " ".join(f"{scale.x(i):.1f},{scale.y(p['average']):.1f}" for i, p in enumerate(points) if p["average"] is not None)
    marks = [scale.bar(index, point["cases"], BARS) for index, point in enumerate(points)]
    marks.append(
        f'<polyline points="{line}" fill="none" stroke="{LINE}" stroke-width="2" stroke-linejoin="round"'
        ' stroke-linecap="round"/>'
    )
    labels = [scale.label(i, day(p["period"])[:5]) for i, p in enumerate(points) if (len(points) - 1 - i) % 7 == 0]
    tips = [
        f"{day(p['period'])}: {number(p['cases'])} casos; média de 7 dias: {number(p['average'])}" for p in points
    ]
    return _figure("Casos diários de SRAG nos últimos 30 dias da base", scale, marks, labels, tips)


def monthly_chart(points: Sequence[Point]) -> str:
    """Casos por mês; o mês ainda incompleto na data de referência fica mais claro."""
    scale = _Scale(points, max(p["cases"] for p in points))
    marks = [scale.bar(i, p["cases"], PARTIAL if p["partial"] else BARS) for i, p in enumerate(points)]
    labels = [scale.label(i, month(p["period"])) for i, p in enumerate(points)]
    peak = max(range(len(points)), key=lambda i: points[i]["cases"])
    labels += [scale.value(i, points[i]["cases"]) for i in {peak, len(points) - 1}]
    tips = [
        f"{month(p['period'])}: {number(p['cases'])} casos{' (mês incompleto)' if p['partial'] else ''}" for p in points
    ]
    return _figure("Casos mensais de SRAG nos últimos 12 meses da base", scale, marks, labels, tips)


class _Scale:
    """Posições no gráfico: um único eixo vertical, que sempre parte do zero."""

    def __init__(self, points: Sequence[Point], highest: float) -> None:
        self.ticks = nice_ticks(highest)
        self.band = PLOT_WIDTH / len(points)
        self.width = min(MAX_BAR, self.band - 2)

    def x(self, index: int) -> float:
        return LEFT + self.band * (index + 0.5)

    def y(self, value: float) -> float:
        return TOP + PLOT_HEIGHT * (1 - value / self.ticks[-1])

    def bar(self, index: int, value: float, color: str) -> str:
        """Barra com o topo arredondado e a base reta."""
        if value <= 0:
            return ""
        left, right, top, base = self.x(index) - self.width / 2, self.x(index) + self.width / 2, self.y(value), self.y(0)
        r = min(4.0, base - top, self.width / 2)
        return (
            f'<path d="M{left:.1f},{base:.1f}V{top + r:.1f}Q{left:.1f},{top:.1f} {left + r:.1f},{top:.1f}'
            f'H{right - r:.1f}Q{right:.1f},{top:.1f} {right:.1f},{top + r:.1f}V{base:.1f}Z" fill="{color}"/>'
        )

    def label(self, index: int, content: str) -> str:
        return _text(self.x(index), HEIGHT - 12, content, "middle", MUTED)

    def value(self, index: int, value: float) -> str:
        return _text(self.x(index), self.y(value) - 6, number(value), "middle", INK)

    def grid(self) -> list[str]:
        lines = []
        for tick in self.ticks:
            y = self.y(tick)
            lines.append(f'<line x1="{LEFT}" x2="{WIDTH - RIGHT}" y1="{y:.1f}" y2="{y:.1f}" stroke="{GRID}"/>')
            lines.append(_text(LEFT - 8, y + 4, number(tick), "end", MUTED))
        return lines

    def targets(self, tips: Sequence[str]) -> list[str]:
        """Áreas de toda a altura, para a dica aparecer sem precisar acertar a barra."""
        return [
            f'<rect class="alvo" x="{LEFT + self.band * i:.1f}" y="{TOP}" width="{self.band:.1f}"'
            f' height="{PLOT_HEIGHT}" fill="transparent"><title>{escape(tip)}</title></rect>'
            for i, tip in enumerate(tips)
        ]


def _text(x: float, y: float, content: str, anchor: str, color: str) -> str:
    return f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" fill="{color}">{escape(content)}</text>'


def _figure(title: str, scale: _Scale, marks: list[str], labels: list[str], tips: list[str]) -> str:
    parts = [*scale.grid(), *marks, *labels, *scale.targets(tips)]
    return (
        f'<svg viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-label="{escape(title)}"'
        f' xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'
    )

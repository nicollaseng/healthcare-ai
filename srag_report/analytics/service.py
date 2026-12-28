"""Fronteira de divulgação: tudo que sai do banco para agente ou relatório passa por aqui."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from ..governance.disclosure import Release, merge_small_categories, percent_band, withheld_items
from ..ingestion.manifest import Manifest
from ..storage.repository import SragRepository
from .metrics import Metric, MetricsCalculator, month_end, month_start, percent

DIMENSIONS = {"age_band": "Faixa etária", "classification": "Classificação etiológica"}
SERIES = {"daily_30d": "Casos diários, últimos 30 dias", "monthly_12m": "Casos mensais, últimos 12 meses"}
AVERAGE_DAYS = 7


@dataclass(frozen=True, slots=True)
class Point:
    """Ponto de uma série. ``partial`` marca mês ainda incompleto na data de referência."""

    period: str
    cases: int
    average: float | None = None
    partial: bool = False


@dataclass(frozen=True, slots=True)
class Series:
    """Série completa ou, se houver risco de identificação, sem nenhum ponto."""

    id: str
    title: str
    points: tuple[Point, ...]
    withheld_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "points": [
                {"period": p.period, "cases": p.cases, "average": p.average, "partial": p.partial}
                for p in self.points
            ],
            "withheld_reason": self.withheld_reason,
        }


class AnalyticsService:
    """Consulta o banco e só devolve o que o controle de divulgação liberou."""

    def __init__(self, repository: SragRepository, manifest: Manifest) -> None:
        self._repository = repository
        self._calculator = MetricsCalculator(repository, manifest)
        plan = self._planned_releases()
        self._withheld = withheld_items(plan)
        # Contagens que ficam visíveis nesta versão; servem para comparar com as próximas.
        self.releases = tuple(item for name, items in plan.items() if name not in self._withheld for item in items)

    @property
    def metric_ids(self) -> tuple[str, ...]:
        return self._calculator.ids

    @property
    def withheld(self) -> dict[str, str]:
        return dict(self._withheld)

    def metric(self, metric_id: str) -> Metric:
        metric = self._calculator.compute(metric_id)
        reason = self._withheld.get(metric_id)
        return metric.withheld(reason) if reason else metric

    def series(self, series_id: str) -> Series:
        if reason := self._withheld.get(series_id):
            return Series(series_id, SERIES[series_id], (), reason)
        points = self._daily_points() if series_id == "daily_30d" else self._monthly_points()
        return Series(series_id, SERIES[series_id], points)

    def breakdown(self, dimension: str) -> list[dict[str, Any]]:
        """Distribuição em 12 meses, com categorias pequenas agrupadas; vazia se retida."""
        if dimension in self._withheld:
            return []
        rows = self._breakdown_rows(dimension)
        total = sum(row["cases"] for row in rows)
        return [
            {
                "category": row["category"],
                "cases": row["cases"],
                "share_pct": percent(row["cases"], total),
                "fatality_pct": percent(row["deaths"], row["closed"]) if row["closed"] else None,
            }
            for row in rows
        ]

    def _breakdown_rows(self, dimension: str) -> list[dict[str, Any]]:
        rows = self._repository.breakdown(dimension, *self._calculator.last_12_months())
        return merge_small_categories(rows) or []

    def _breakdown_releases(self, dimension: str) -> list[Release]:
        """Partes de cada categoria e a soma delas, que coincide com os totais de 12 meses."""
        period = self._calculator.last_12_months()
        rows = self._breakdown_rows(dimension)
        parts = ("cases", "closed", "deaths")
        items = [
            Release(f"{part}@{dimension}:{row['category']}", *period, row[part]) for row in rows for part in parts
        ]
        return items + [Release(part, *period, sum(row[part] for row in rows)) for part in parts if rows]

    def profile(self) -> dict[str, Any]:
        """Cobertura e atualidade da base."""
        metadata = self._repository.metadata
        reference, snapshot = self._repository.reference_date, self._repository.snapshot_date
        return {
            "dataset": metadata["dataset"],
            "source_url": metadata["source_url"],
            "first_date": metadata["first_date"],
            "reference_date": reference.isoformat(),
            "snapshot_date": snapshot.isoformat(),
            "days_between_reference_and_snapshot": (snapshot - reference).days,
            "accepted_records": percent_band(int(metadata["rows_accepted"]), int(metadata["rows_read"])),
        }

    def quality(self) -> list[dict[str, Any]]:
        """Regras de qualidade em faixas percentuais; contagens exatas não saem do banco."""
        return [
            {
                "file_year": row["file_year"],
                "kind": row["kind"],
                "rule": row["rule"],
                "affected": percent_band(row["affected"], row["total"]),
            }
            for row in self._repository.quality()
        ]

    def _daily_points(self) -> tuple[Point, ...]:
        start, end = self._calculator.last_days(30)
        warmup = start - timedelta(days=AVERAGE_DAYS - 1)
        counts = _filled(self._repository.daily(warmup, end), warmup, end)
        days = list(counts)
        return tuple(
            Point(
                day,
                counts[day],
                round(sum(counts[d] for d in days[index - AVERAGE_DAYS + 1 : index + 1]) / AVERAGE_DAYS, 1),
            )
            for index, day in enumerate(days)
            if index >= AVERAGE_DAYS - 1
        )

    def _monthly_points(self) -> tuple[Point, ...]:
        start, end = self._calculator.last_12_months()
        counts = self._repository.monthly(start, end)
        months = [f"{month_start(end, back):%Y-%m}" for back in range(11, -1, -1)]
        incomplete = f"{end:%Y-%m}" if end != month_end(end) else ""
        return tuple(Point(month, counts.get(month, 0), partial=month == incomplete) for month in months)

    def _planned_releases(self) -> dict[str, list[Release]]:
        """Tudo que o sistema pode publicar, em ordem de prioridade: gráficos e depois métricas."""
        start, end = self._calculator.last_days(30)
        # A média móvel do primeiro dia revela a soma dos seis dias anteriores à janela.
        warmup = start - timedelta(days=AVERAGE_DAYS - 1)
        daily = _filled(self._repository.daily(warmup, end), warmup, end)
        first_month, _ = self._calculator.last_12_months()
        monthly = self._repository.monthly(first_month, end)
        plan: dict[str, list[Release]] = {
            "daily_30d": [
                Release("cases", date.fromisoformat(day), date.fromisoformat(day), count)
                for day, count in daily.items()
            ],
            "monthly_12m": [
                Release("cases", month, min(month_end(month), end), monthly.get(f"{month:%Y-%m}", 0))
                for month in (month_start(end, back) for back in range(11, -1, -1))
            ],
        }
        plan |= {name: list(self._calculator.compute(name).releases) for name in self._calculator.ids}
        plan |= {dimension: self._breakdown_releases(dimension) for dimension in DIMENSIONS}
        return plan


def _filled(counts: dict[str, int], start: date, end: date) -> dict[str, int]:
    """Dias sem casos aparecem com zero, nunca somem do gráfico."""
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return {day.isoformat(): counts.get(day.isoformat(), 0) for day in days}

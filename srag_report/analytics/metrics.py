"""Métricas determinísticas. O LLM nunca calcula nem altera estes valores."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from enum import StrEnum
from typing import Any

from ..formatting import number
from ..governance.disclosure import Release
from ..ingestion.manifest import Manifest
from ..storage.repository import SragRepository

MIN_DENOMINATOR = 20
SIVEP = "SIVEP-Gripe / OpenDataSUS"
SIVEP_URL = "https://opendatasus.saude.gov.br/dataset/srag-2021-a-2024"

Period = tuple[date, date]

# Faixas possíveis de cada valor, pela definição da métrica. Só há teto quando a
# própria fórmula o impõe.
_CHANGE = {"type": "number", "minimum": -100}  # cair a zero é -100%; crescer não tem limite
_SHARE = {"type": "number", "minimum": 0, "maximum": 100}  # o numerador está contido no denominador
_RATE = {"type": "number", "minimum": 0, "maximum": 100_000}  # óbitos da própria população, por 100 mil
_OPEN = {"type": "number", "minimum": 0}
VALUE_LIMITS: dict[str, dict[str, Any]] = {
    "case_growth_30d": _CHANGE,
    "case_growth_7d": _CHANGE,
    "case_growth_month": _CHANGE,
    "case_growth_year": _CHANGE,
    "fatality_30d": _SHARE,
    "fatality_12m": _SHARE,
    "mortality_12m": _RATE,
    "icu_admission_30d": _SHARE,
    "icu_census_30d": _OPEN,  # a mesma pessoa conta em vários dias
    "icu_occupancy": _OPEN,  # leitos extras podem levar a mais de 100%
    "flu_coverage_60plus": _OPEN,  # doses sobre população estimada: a série oficial já passou de 100%
    "covid_coverage": _OPEN,
    "flu_vaccinated_cases_30d": _SHARE,
    "covid_vaccinated_cases_30d": _SHARE,
}


class Status(StrEnum):
    """O quanto o número responde à pergunta feita."""

    AVAILABLE = "disponivel"
    PROXY = "aproximacao"
    EXTERNAL = "fonte_externa"
    UNAVAILABLE = "indisponivel"


@dataclass(frozen=True, slots=True)
class Metric:
    """Valor com tudo o que é preciso para conferi-lo."""

    id: str
    group: str
    label: str
    unit: str
    formula: str
    period: Period
    status: Status = Status.UNAVAILABLE
    value: float | None = None
    numerator: int | None = None
    denominator: int | None = None
    completeness_pct: float | None = None
    source: str = SIVEP
    source_url: str = SIVEP_URL
    caveats: tuple[str, ...] = ()
    releases: tuple[Release, ...] = field(default=(), repr=False)

    def with_caveat(self, *caveats: str) -> Metric:
        return replace(self, caveats=(*self.caveats, *caveats))

    def withheld(self, reason: str) -> Metric:
        """Versão sem nenhum valor numérico, para divulgação."""
        return replace(
            self, status=Status.UNAVAILABLE, value=None, numerator=None, denominator=None,
            completeness_pct=None, releases=(),
        ).with_caveat(reason)

    def to_dict(self) -> dict[str, Any]:
        """Campos públicos. ``releases`` é uso interno e não sai daqui."""
        return {
            "id": self.id,
            "group": self.group,
            "label": self.label,
            "status": self.status.value,
            "value": self.value,
            "unit": self.unit,
            "numerator": self.numerator,
            "denominator": self.denominator,
            "completeness_pct": self.completeness_pct,
            "formula": self.formula,
            "period_start": self.period[0].isoformat(),
            "period_end": self.period[1].isoformat(),
            "source": self.source,
            "source_url": self.source_url,
            "caveats": list(self.caveats),
        }


def percent(numerator: float, denominator: float) -> float:
    """Percentual com uma casa decimal."""
    return round(100 * numerator / denominator, 1)


def month_start(day: date, months_back: int = 0) -> date:
    """Primeiro dia do mês, ``months_back`` meses antes."""
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


def month_end(day: date) -> date:
    """Último dia do mês."""
    return month_start(day, -1) - timedelta(days=1)


class MetricsCalculator:
    """Catálogo fechado de métricas nacionais. Não aceita períodos nem filtros livres."""

    def __init__(self, repository: SragRepository, manifest: Manifest) -> None:
        self._repository = repository
        self._manifest = manifest
        self._reference = repository.reference_date
        self._catalog: dict[str, Callable[[], Metric]] = {
            "case_growth_30d": lambda: self._growth_window("case_growth_30d", 30, 30),
            "case_growth_7d": lambda: self._growth_window("case_growth_7d", 7, 7),
            "case_growth_month": self._growth_month,
            "case_growth_year": lambda: self._growth_window("case_growth_year", 30, 364),
            "fatality_30d": lambda: self._fatality("fatality_30d", self.last_days(30), "30 dias"),
            "fatality_12m": lambda: self._fatality("fatality_12m", self.last_12_months(), "12 meses"),
            "mortality_12m": self._mortality,
            "icu_admission_30d": self._icu_admission,
            "icu_census_30d": self._icu_census,
            "icu_occupancy": self._icu_occupancy,
            "flu_coverage_60plus": self._flu_coverage,
            "covid_coverage": self._covid_coverage,
            "flu_vaccinated_cases_30d": lambda: self._vaccinated("flu", "gripe (última campanha)"),
            "covid_vaccinated_cases_30d": lambda: self._vaccinated("covid", "COVID-19"),
        }

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(self._catalog)

    def compute(self, metric_id: str) -> Metric:
        """Consulta o banco e calcula uma métrica do catálogo."""
        return self._catalog[metric_id]()

    def last_days(self, days: int) -> Period:
        return self._reference - timedelta(days=days - 1), self._reference

    def last_12_months(self) -> Period:
        return month_start(self._reference, 11), self._reference

    # --- Aumento de casos -------------------------------------------------

    def _growth(self, base: Metric, before: Period) -> Metric:
        """Compara médias diárias, o que torna justos períodos de tamanhos diferentes."""
        if before[0] < self._repository.first_date:
            return base.with_caveat("A base carregada não cobre o período de comparação.")
        current = self._repository.totals(*base.period)["cases"]
        previous = self._repository.totals(*before)["cases"]
        if previous < MIN_DENOMINATOR:
            return base.with_caveat(f"Período de comparação com menos de {MIN_DENOMINATOR} casos.")
        days_now, days_before = ((end - start).days + 1 for start, end in (base.period, before))
        return replace(
            base,
            status=Status.AVAILABLE,
            value=round(100 * ((current / days_now) / (previous / days_before) - 1), 1),
            numerator=current,
            denominator=previous,
            releases=(Release("cases", *base.period, current), Release("cases", *before, previous)),
        )

    def _growth_window(self, metric_id: str, days: int, shift: int) -> Metric:
        start, end = self.last_days(days)
        before = (start - timedelta(days=shift), end - timedelta(days=shift))
        yearly = shift == 364
        versus = "o mesmo período do ano anterior" if yearly else f"os {days} dias anteriores"
        base = Metric(
            metric_id, "aumento", f"Variação de casos em {days} dias, contra {versus}", "%",
            f"(casos no período / casos de {before[0]:%d/%m/%Y} a {before[1]:%d/%m/%Y} - 1) x 100", (start, end),
        )
        if yearly:
            base = base.with_caveat("Comparação deslocada em 52 semanas, para alinhar os dias da semana.")
        return self._growth(base, before)

    def _growth_month(self) -> Metric:
        complete = self._reference == month_end(self._reference)
        start = month_start(self._reference, 0 if complete else 1)
        before = (month_start(start, 1), start - timedelta(days=1))
        base = Metric(
            "case_growth_month", "aumento", f"Variação do último mês completo ({start:%m/%Y}), contra o mês anterior",
            "%", "(média diária de casos no mês / média diária no mês anterior - 1) x 100", (start, month_end(start)),
        )
        return self._growth(base, before)

    # --- Proporções -------------------------------------------------------

    @staticmethod
    def _share(base: Metric, measures: tuple[str, str, str], counts: tuple[int, int, int], status: Status) -> Metric:
        """Proporção ``parte / conhecidos``, com a completude ``conhecidos / total``."""
        part, known, total = counts
        if known < MIN_DENOMINATOR:
            return base.with_caveat(f"Denominador menor que {MIN_DENOMINATOR}.")
        return replace(
            base, status=status, value=percent(part, known), numerator=part, denominator=known,
            completeness_pct=percent(known, total),
            releases=tuple(Release(name, *base.period, count) for name, count in zip(measures, counts, strict=True)),
        )

    def _fatality(self, metric_id: str, period: Period, window: str) -> Metric:
        base = Metric(
            metric_id, "mortalidade", f"Letalidade entre casos com desfecho conhecido, {window}", "%",
            "óbitos por SRAG / casos com cura, óbito por SRAG ou óbito por outra causa x 100", period,
            caveats=("Casos sem desfecho registrado ficam fora do denominador e podem distorcer o resultado.",),
        )
        totals = self._repository.totals(*period)
        deaths = totals["outcome_death_srag"]
        closed = deaths + totals["outcome_cure"] + totals["outcome_death_other"]
        return self._share(base, ("deaths", "closed", "cases"), (deaths, closed, totals["cases"]), Status.AVAILABLE)

    def _mortality(self) -> Metric:
        population = self._manifest.population
        period = self.last_12_months()
        base = Metric(
            "mortality_12m", "mortalidade", "Mortalidade por SRAG na população, 12 meses", "por 100 mil hab.",
            f"óbitos por SRAG de casos com sintomas no período / população residente em {population['year']} x 100.000",
            period, source=f"{SIVEP}; {population['source']}",
            caveats=("Óbitos contados pela data dos primeiros sintomas, não pela data do óbito.",),
        )
        deaths = self._repository.totals(*period)["outcome_death_srag"]
        return replace(
            base, status=Status.AVAILABLE, value=round(100_000 * deaths / population["residents"], 1),
            numerator=deaths, denominator=population["residents"], releases=(Release("deaths", *period, deaths),),
        )

    def _icu_admission(self) -> Metric:
        period = self.last_days(30)
        base = Metric(
            "icu_admission_30d", "uti", "Casos hospitalizados que passaram por UTI, 30 dias", "%",
            "hospitalizados com UTI = sim / hospitalizados com UTI = sim ou não x 100", period,
            caveats=("Indica gravidade dos casos de SRAG. Não é ocupação de leitos.",),
        )
        totals = self._repository.totals(*period)
        counts = (totals["icu_yes"], totals["icu_yes"] + totals["icu_no"], totals["hospitalized"])
        return self._share(base, ("icu_yes", "icu_known", "hospitalized"), counts, Status.PROXY)

    def _icu_census(self) -> Metric:
        period = self.last_days(30)
        base = Metric(
            "icu_census_30d", "uti", "Pacientes com SRAG em UTI por dia (média estimada), 30 dias", "pacientes/dia",
            "soma diária de pacientes com entrada <= dia <= saída da UTI / 30", period,
            caveats=(
                "Subestima o total: exige datas de entrada e de saída (ou de desfecho) coerentes.",
                "Conta só casos de SRAG notificados. A base não informa o total de leitos.",
            ),
        )
        total = sum(self._repository.icu_census(*period).values())
        if total / 30 < MIN_DENOMINATOR:
            return base.with_caveat("Média diária pequena demais para divulgação.")
        return replace(
            base, status=Status.PROXY, value=round(total / 30, 1),
            releases=(Release("icu_patient_days", *period, total),),
        )

    def _icu_occupancy(self) -> Metric:
        return Metric(
            "icu_occupancy", "uti", "Taxa de ocupação de leitos de UTI", "%",
            "leitos de UTI ocupados por qualquer causa / leitos de UTI operacionais x 100", self.last_days(30),
            source="Sem fonte nacional verificada para o período", source_url="",
            caveats=(
                "A base tem apenas casos de SRAG: faltam os leitos existentes e os ocupados por outras causas.",
                "Consulte a regulação de leitos local para decisões sobre capacidade.",
            ),
        )

    # --- Vacinação --------------------------------------------------------

    def _flu_coverage(self) -> Metric:
        data = self._manifest.vaccination_coverage
        return Metric(
            "flu_coverage_60plus", "vacinacao", data["indicator"], "%",
            "valor publicado pela fonte: doses aplicadas no grupo / população-alvo do grupo x 100",
            (date(data["year"], 1, 1), date(data["year"], 12, 31)),
            status=Status.EXTERNAL, value=data["value_pct"], source=data["source"], source_url=data["url"],
            caveats=(
                data["notes"],
                f"Meta: {number(data['target_pct'])}%. Em {data['previous_year']}: {number(data['previous_value_pct'])}%.",
            ),
        )

    def _covid_coverage(self) -> Metric:
        return Metric(
            "covid_coverage", "vacinacao", "Cobertura vacinal contra COVID-19 na população", "%",
            "pessoas com esquema em dia / população-alvo x 100", self.last_12_months(),
            source="Sem fonte verificada para o período", source_url="",
            caveats=("A base de internações não mede a cobertura da população.",),
        )

    def _vaccinated(self, vaccine: str, name: str) -> Metric:
        period = self.last_days(30)
        base = Metric(
            f"{vaccine}_vaccinated_cases_30d", "vacinacao",
            f"Casos de SRAG com registro de vacina contra {name}, 30 dias", "%",
            "casos com vacina = sim / casos com vacina = sim ou não x 100", period,
            caveats=("Descreve só os casos notificados: não é cobertura populacional nem mede efetividade da vacina.",),
        )
        totals = self._repository.totals(*period)
        yes = totals[f"{vaccine}_yes"]
        counts = (yes, yes + totals[f"{vaccine}_no"], totals["cases"])
        return self._share(base, (f"{vaccine}_yes", f"{vaccine}_known", "cases"), counts, Status.PROXY)

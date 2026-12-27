"""Regras de limpeza, linha a linha, segundo o dicionário do SIVEP-Gripe.

O módulo lê apenas as colunas de ``SELECTED_COLUMNS``. Identificadores e campos
livres (nascimento, município, unidade, ocupação, lotes de vacina) são ignorados.
A UF também fica de fora: um recorte por UF permitiria reconstruir células pequenas
subtraindo as demais UFs do total nacional.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta

SELECTED_COLUMNS: dict[str, str] = {
    "NU_NOTIFIC": "Remoção de duplicidades em memória; nunca é gravado",
    "DT_NOTIFIC": "Consistência da data de sintomas",
    "DT_DIGITA": "Consistência da data de sintomas",
    "DT_SIN_PRI": "Data do caso (eixo temporal)",
    "NU_IDADE_N": "Faixa etária",
    "TP_IDADE": "Unidade da idade (dia, mês, ano)",
    "HOSPITAL": "Definição de caso e denominador de UTI",
    "DT_INTERNA": "Definição de caso",
    "UTI": "Internação em UTI",
    "DT_ENTUTI": "Censo estimado em UTI",
    "DT_SAIDUTI": "Censo estimado em UTI",
    "EVOLUCAO": "Letalidade e mortalidade",
    "DT_EVOLUCA": "Fim da permanência em UTI quando falta a data de saída",
    "CLASSI_FIN": "Classificação etiológica",
    "VACINA": "Vacina contra gripe entre os casos",
    "VACINA_COV": "Vacina contra COVID-19 entre os casos",
}

YES_NO = {"1": "yes", "2": "no", "9": "unknown"}
OUTCOMES = {"1": "cure", "2": "death_srag", "3": "death_other", "9": "open"}
UNCLASSIFIED = "Em investigação ou sem registro"
CLASSIFICATIONS = {
    "1": "Influenza",
    "2": "Outro vírus respiratório",
    "3": "Outro agente etiológico",
    "4": "Não especificado",
    "5": "COVID-19",
}
UNKNOWN_AGE = "Ignorada"
AGE_BANDS = ((2, "0 a 1"), (5, "2 a 4"), (15, "5 a 14"), (50, "15 a 49"), (65, "50 a 64"), (121, "65 ou mais"))
MAX_ICU_STAY_DAYS = 180


@dataclass(frozen=True, slots=True)
class CaseRecord:
    """Caso limpo, mantido só em memória enquanto é agregado."""

    onset: date
    age_band: str
    classification: str
    hospitalized: bool
    icu: str
    icu_start: date | None
    icu_end: date | None
    outcome: str
    flu_vaccine: str
    covid_vaccine: str


@dataclass(frozen=True, slots=True)
class CleaningResult:
    """Registro aceito, ou ``None`` com o motivo da exclusão, e os avisos de qualidade."""

    record: CaseRecord | None
    exclusion: str | None = None
    issues: tuple[str, ...] = ()


def parse_date(raw: str | None) -> date | None:
    """Aceita os formatos já publicados pela fonte: AAAA-MM-DD e DD/MM/AAAA."""
    text = (raw or "").strip()[:10]
    if len(text) != 10:
        return None
    try:
        if text[4] == "-":
            return date.fromisoformat(text)
        if text[2] == "/" and text[5] == "/":
            return date(int(text[6:]), int(text[3:5]), int(text[:2]))
    except ValueError:
        return None
    return None


def epidemiological_year_bounds(year: int) -> tuple[date, date]:
    """Primeiro e último dia do ano epidemiológico (semanas de domingo a sábado)."""

    def first_day(value: int) -> date:
        january_4 = date(value, 1, 4)  # sempre pertence à semana epidemiológica 1
        return january_4 - timedelta(days=(january_4.weekday() + 1) % 7)

    return first_day(year), first_day(year + 1) - timedelta(days=1)


def age_band(age: str | None, unit: str | None) -> str:
    """Converte idade e unidade em faixa etária; valores implausíveis viram ``Ignorada``."""
    try:
        value = int((age or "").strip())
    except ValueError:
        return UNKNOWN_AGE
    code = (unit or "").strip()
    if value < 0 or code not in {"1", "2", "3"}:
        return UNKNOWN_AGE
    years = value if code == "3" else 0
    return next((label for limit, label in AGE_BANDS if years < limit), UNKNOWN_AGE)


def clean_row(row: Mapping[str, str], file_year: int, snapshot: date) -> CleaningResult:
    """Valida uma linha. Valores inválidos viram desconhecidos, nunca são imputados."""
    onset = parse_date(row.get("DT_SIN_PRI"))
    if onset is None:
        return CleaningResult(None, "data_sintomas_ausente_ou_invalida")
    start, end = epidemiological_year_bounds(file_year)
    if not start <= onset <= end:
        return CleaningResult(None, "data_sintomas_fora_do_ano_epidemiologico")
    limits = (parse_date(row.get("DT_NOTIFIC")), parse_date(row.get("DT_DIGITA")), snapshot)
    if any(limit and onset > limit for limit in limits):
        return CleaningResult(None, "data_sintomas_posterior_a_notificacao")

    issues: list[str] = []
    hospital = _coded(row, "HOSPITAL", YES_NO, "unknown", issues)
    outcome = _coded(row, "EVOLUCAO", OUTCOMES, "open", issues)
    admitted = parse_date(row.get("DT_INTERNA")) is not None
    hospitalized = hospital == "yes" or (hospital == "unknown" and admitted)
    if not hospitalized and outcome != "death_srag":
        return CleaningResult(None, "fora_da_definicao_de_caso")

    band = age_band(row.get("NU_IDADE_N"), row.get("TP_IDADE"))
    if band == UNKNOWN_AGE:
        issues.append("NU_IDADE_N:ausente_ou_invalida")
    icu = _coded(row, "UTI", YES_NO, "unknown", issues)
    icu_start, icu_end = _icu_interval(row, onset, snapshot, issues) if icu == "yes" else (None, None)

    record = CaseRecord(
        onset=onset,
        age_band=band,
        classification=_coded(row, "CLASSI_FIN", CLASSIFICATIONS, UNCLASSIFIED, issues),
        hospitalized=hospitalized,
        icu=icu,
        icu_start=icu_start,
        icu_end=icu_end,
        outcome=outcome,
        flu_vaccine=_coded(row, "VACINA", YES_NO, "unknown", issues),
        covid_vaccine=_coded(row, "VACINA_COV", YES_NO, "unknown", issues),
    )
    return CleaningResult(record, None, tuple(issues))


def _coded(
    row: Mapping[str, str], column: str, domain: Mapping[str, str], default: str, issues: list[str]
) -> str:
    raw = (row.get(column) or "").strip()
    if not raw:
        issues.append(f"{column}:ausente")
        return default
    if raw not in domain:
        issues.append(f"{column}:fora_do_dominio")
        return default
    if raw == "9":
        issues.append(f"{column}:ignorado")
    return domain[raw]


def _icu_interval(
    row: Mapping[str, str], onset: date, snapshot: date, issues: list[str]
) -> tuple[date | None, date | None]:
    """Intervalo em UTI; devolve vazio se não for possível datá-lo com coerência."""
    start = parse_date(row.get("DT_ENTUTI"))
    if start is None:
        issues.append("DT_ENTUTI:ausente_ou_invalida")
        return None, None
    end = parse_date(row.get("DT_SAIDUTI")) or parse_date(row.get("DT_EVOLUCA"))
    if end is None:
        issues.append("DT_SAIDUTI:sem_data_de_saida")
        return None, None
    if start < onset or end < start or end > snapshot or (end - start).days > MAX_ICU_STAY_DAYS:
        issues.append("DT_ENTUTI:intervalo_incoerente")
        return None, None
    return start, end

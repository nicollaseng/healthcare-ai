-- Só contagens nacionais agregadas. Nenhuma tabela guarda uma linha por paciente
-- nem recorte geográfico.

CREATE TABLE metadata (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

-- Casos por data dos primeiros sintomas.
CREATE TABLE cases_daily (
    onset_date          TEXT PRIMARY KEY,
    cases               INTEGER NOT NULL,
    hospitalized        INTEGER NOT NULL,
    icu_yes             INTEGER NOT NULL,
    icu_no              INTEGER NOT NULL,
    icu_unknown         INTEGER NOT NULL,
    outcome_cure        INTEGER NOT NULL,
    outcome_death_srag  INTEGER NOT NULL,
    outcome_death_other INTEGER NOT NULL,
    outcome_open        INTEGER NOT NULL,
    flu_yes             INTEGER NOT NULL,
    flu_no              INTEGER NOT NULL,
    flu_unknown         INTEGER NOT NULL,
    covid_yes           INTEGER NOT NULL,
    covid_no            INTEGER NOT NULL,
    covid_unknown       INTEGER NOT NULL
) WITHOUT ROWID;

-- Um recorte por vez, por mês, para não criar cruzamentos identificáveis.
CREATE TABLE breakdown_monthly (
    month     TEXT NOT NULL,
    dimension TEXT NOT NULL CHECK (dimension IN ('age_band', 'classification')),
    category  TEXT NOT NULL,
    cases     INTEGER NOT NULL,
    closed    INTEGER NOT NULL,
    deaths    INTEGER NOT NULL,
    PRIMARY KEY (month, dimension, category)
) WITHOUT ROWID;

-- Pacientes com SRAG em UTI por dia, só com intervalo datado e coerente.
CREATE TABLE icu_census (
    day      TEXT PRIMARY KEY,
    patients INTEGER NOT NULL
) WITHOUT ROWID;

-- Resultado das regras de limpeza.
CREATE TABLE quality (
    file_year INTEGER NOT NULL,
    kind      TEXT NOT NULL CHECK (kind IN ('exclusion', 'issue')),
    rule      TEXT NOT NULL,
    affected  INTEGER NOT NULL,
    total     INTEGER NOT NULL,
    PRIMARY KEY (file_year, kind, rule)
) WITHOUT ROWID;

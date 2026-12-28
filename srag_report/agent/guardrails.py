"""Verificações determinísticas do rascunho, iguais para LLM e para o modo por regras.

Conferem estrutura, citações, valores, unidades, sinais e datas. Nada disso prova
que a frase é verdadeira: um número correto pode estar em uma afirmação errada, e
uma alegação sem suporte pode ser escrita com palavras que as listas não preveem.
Por isso o relatório mostra o valor oficial ao lado de cada leitura do agente, e a
revisão humana de cada afirmação é obrigatória.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from ..governance.privacy import EVIDENCE_ID, find_personal_data
from ..governance.schema import SchemaViolation, array, one_of, record, text, validate
from .tools import METRIC_GROUPS, Evidence

SECTIONS = ("sintese", *METRIC_GROUPS, "limitacoes")
DRAFT_SCHEMA = record(
    claims=array(
        record(
            section=one_of(*SECTIONS),
            kind=one_of("fato", "hipotese"),
            text=text(600),
            evidence=array(EVIDENCE_ID, 6),
        ),
        24,
    )
)

EXPLANATIONS = {
    "estrutura_invalida": "O rascunho não segue o esquema pedido.",
    "secao_ausente": "Falta afirmação em uma das seções obrigatórias.",
    "sem_evidencia": "Toda afirmação precisa citar ao menos uma evidência.",
    "evidencia_inexistente": "Cite apenas evidence_id recebido das ferramentas.",
    "noticia_em_texto": "Notícias são listadas à parte; não as cite em afirmações.",
    "numero_sem_evidencia": "Há número ou data que não consta nas evidências citadas. Copie o valor exato.",
    "numero_derivado": "Não calcule nem escreva quantidades ou proporções por extenso (metade, quinze mil casos). Use o valor"
    " da métrica.",
    "varias_metricas": "Com números, cite uma só métrica por afirmação.",
    "metrica_nao_citada": "Fato sobre aumento, mortalidade, UTI ou vacinação precisa citar a métrica (metric:...).",
    "periodo_incorreto": "O período escrito não é o da métrica citada.",
    "metrica_de_outra_secao": "A métrica citada pertence a outra seção.",
    "unidade_incorreta": "O número foi usado com a unidade errada.",
    "valor_principal_ausente": "Se citar números de uma métrica, inclua o valor principal dela.",
    "nada_a_conferir": "Afirmação sobre métrica precisa trazer o valor oficial dela, o sentido da variação ou uma ressalva.",
    "direcao_incorreta": "O sinal ou a palavra de alta ou queda contradiz a métrica.",
    "causalidade": "Não atribua causa: a base não permite.",
    "historico_como_atual": "Os dados são históricos: use a data de referência e evite termos como hoje ou atualmente.",
    "uti_como_ocupacao": "Internação de SRAG em UTI não é ocupação de leitos.",
    "casos_como_cobertura": "Vacinação entre casos não é cobertura populacional.",
    "efeito_da_vacina": "A base não mede proteção nem efeito da vacina. Descreva só o registro ou a cobertura.",
    "pressao_hospitalar": "A base não mede lotação nem sobrecarga de hospitais.",
    "gravidade_sem_base": "Não diga que a doença ficou mais ou menos grave. Use a letalidade com o valor oficial.",
    "conduta_clinica": "Não recomende tratamento, dose ou conduta clínica.",
    "hipotese_sem_ressalva": "Hipótese precisa ser apresentada como possibilidade.",
    "link_no_texto": "Não inclua links; as fontes são listadas pelo sistema.",
    "dado_pessoal": "O texto parece conter dado pessoal.",
    "consulta_obrigatoria_ausente": "Consulte antes o perfil, a qualidade, os quatro grupos de métricas, as duas séries"
    " e notícias recentes.",
}

_CAUSAL = re.compile(
    r"\b(?:caus(?:ou|aram|ad[oa]s?|a|am|ando)|provoc\w+|devido|por causa|em raz[ãa]o|em decorr[êe]ncia|gra[çc]as (?:ao?s?|[àa]s?)"
    r"|lev(?:ou|aram) (?:ao?s?|[àa]s?)|result(?:ou|aram|a) (?:em|de|n[oa]s?)|por conta d\w+|explica(?:m|do|da)? (?:o|a|pel[oa])|gerou"
    r"|consequ[êe]ncia|impuls\w+|reflexo d\w+|atribu[ií]\w+)\b"
    # Clima ou evento como sujeito da mudança; "no inverno" e "durante o inverno" só situam no tempo.
    r"|(?<!durante )(?<!desde )\b(?:o|a|os|as) (?:frio|inverno|calor|clima|chuvas?|seca|temperaturas?|carnaval|f[ée]rias"
    r"|aglomera\w+|variantes?) (?:\w+ )?(?:trouxe|fez|aument|elev|agrav|pior|favorec|espalh)\w*\b",
    re.IGNORECASE,
)
_OTHER_CAUSES = re.compile(r"\b(?:outras?|qualquer) causas?\b", re.IGNORECASE)  # nome de desfecho, não alegação
_PRESENT = re.compile(
    r"\b(?:atualmente|atua(?:l|is)|hoje|agora|neste m[êe]s|neste momento|no momento|em curso|recentemente|n?esta semana)\b", re.I
)
_RELATIVE = re.compile(r"\b[úu]ltim[oa]s?\b", re.IGNORECASE)
_CLINICAL = re.compile(
    r"\b(?:administr\w+|prescrev\w+|tomar|tome|dosagem|posologia|mg|antiviral|oseltamivir|corticoide|intub\w+)\b", re.I
)
_HEDGE = re.compile(r"\b(?:pode[m]?|poderia[m]?|poss[ií]ve(?:l|is)|hip[óo]tese|talvez|sugere[m]?)\b", re.IGNORECASE)
_NEGATION = re.compile(r"\b(?:n[ãa]o|nem|indispon[ií]vel|sem)\b", re.IGNORECASE)
_LINK = re.compile(r"https?:|www\.|\]\(|<[a-z/]", re.IGNORECASE)
_UP = re.compile(r"\b(?:aument\w+|subi\w+|cresc\w+|alta|elev\w+|maior|dispar\w+|salt(?:ou|aram))\b", re.IGNORECASE)
_DOWN = re.compile(r"\b(?:queda|ca[ií]\w*|redu\w+|diminu\w+|recu\w+|menor|decresc\w+|baix(?:ou|aram)|encolh\w+|despenc\w+)\b", re.IGNORECASE)
_DERIVED = re.compile(
    r"\b(?:dobr\w+|triplic\w+|quadruplic\w+|metade|vezes|(?:um|dois|tr[êe]s) (?:ter[çc]os?|quartos?|quintos?|d[ée]cimos?)"
    r"|(?:um|uma) em cada|por cento|pontos? percentua\w+|maioria|dezenas?|centenas?|milhares|milh[ãõ]\w+)\b",
    re.IGNORECASE,
)
_WORD_NUMBER = (
    r"(?:zero|dois|duas|tr[êe]s|quatro|cinco|seis|sete|oito|nove|dez|onze|doze|treze|quatorze|catorze|quinze|dezesseis"
    r"|dezessete|dezoito|dezenove|vinte|trinta|quarenta|cinquenta|sessenta|setenta|oitenta|noventa|cem|cento"
    r"|(?:duz|trez|quatroc|quinh|seisc|setec|oitoc|novec)ent[oa]s|mil)"
)
# Só quantidades de pessoas ou registros: "as duas séries" e "por cem mil habitantes" são legítimos.
_WORD_COUNT = re.compile(
    rf"\b(?<!por )(?<!por cem )(?<!\d ){_WORD_NUMBER}(?: e {_WORD_NUMBER}| {_WORD_NUMBER})* (?:nov[oa]s )?"
    r"(?:casos|[óo]bitos|mortes|mort[oa]s|pessoas|pacientes|interna\w+|hospitaliza\w+|notifica[çc][õo]es|vacinad[oa]s)\b",
    re.IGNORECASE,
)
_DATE = re.compile(r"\b(?:\d{2}/\d{2}/\d{4}|\d{2}/\d{4}|\d{4}-\d{2}-\d{2})\b")
_RANGE = re.compile(rf"\bde ({_DATE.pattern}) (?:a|at[ée]) ({_DATE.pattern})")
_NUMBER = re.compile(r"(?<![\w.,])(?<!\w-)[-−+]?(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?")
_WINDOW = re.compile(r"\b(\d+) (?:dias|meses|anos)\b", re.IGNORECASE)
_BROKEN_NUMBER = re.compile(r"(?:^|\s)[.,]?\d")  # resto de "30.9" ou "1.2005", que não seguem a grafia brasileira

# Assuntos que a base não mede. Valem por oração, e dizer que algo não foi medido é permitido.
_VACCINE = re.compile(r"\b(?:vacin\w+|imunizad\w+|dose[s]?)\b", re.IGNORECASE)
_VACCINE_EFFECT = re.compile(
    r"\b(?:des)?prote(?:g\w+|[çc][ãa]o)|\befic(?:az|azes|[áa]cia)\b|\befetiv(?:[ao]s?|idade)\b|\bimun(?:e|es|idade)\b"
    r"|\bpreven(?:iu|iram|ir)\b|\bprevin\w+|\bfuncion(?:a|am|ou|aram)\b|\bsalv(?:a|am|ou|aram)\b"
    r"|\b(?:evit|reduz|diminu)\w+ (?:\w+ ){0,2}(?:risco|casos|mortes?|[óo]bitos?|interna\w+|formas?|gravidade)\b"
    r"|\b(?:adoec|morr|intern)\w+ (?:bem )?menos\b|\bmenos (?:mortes|[óo]bitos|interna[çc][õo]es|graves?)\b|\bmais leves?\b",
    re.IGNORECASE,
)
_PRESSURE = re.compile(r"\b(?:sobrecarreg\w+|sobrecarga|superlot\w+|lotad[oa]s?|lota[çc][ãa]o|colaps\w+)\b", re.IGNORECASE)
_SEVERITY = re.compile(
    r"\b(?:doen[çc]a|v[íi]rus|s[íi]ndrome|srag|gripe|influenza|covid(?:-19)?)\b (?:\w+ ){0,3}(?:mais|menos)"
    r" (?:perigos|letal|letais|agressiv|grave|sever|mortal|mortais|virulent)\w*",
    re.IGNORECASE,
)
_NOT_MEASURED = re.compile(
    # "não deixa de mostrar" e "não só indica" afirmam, em vez de ressalvar.
    r"\b(?:n[ãa]o|nem|sem) (?!(?:\w+ ){0,2}(?:deix\w*|s[óo]|apenas|somente|d[úu]vidas?|neg\w+)\b)(?:\w+ ){0,3}(?:med|permit|indic|comprov|prov|mostr|avali|demonstr|signific|inform|estim|conclu"
    r"|afirm|trat|traz|equival|descrev|represent|reflet|retrat|h[áa] dados)\w*",
    re.IGNORECASE,
)
# Depois de "e", um novo verbo no passado sai do alcance da ressalva: "não mostra piora e a vacina protegeu".
_NEW_CLAIM = re.compile(r"\be (?!(?:se|que|nem)\b)(?:\w+ ){0,6}?(?:\w+(?:ou|eu|iu|aram|eram|iram)|trouxe|fez|foi)\b", re.IGNORECASE)
_ASIDE = re.compile(
    r",\s(?:com (?:os|as|est[ea]s|ess[ea]s) dados|nest[ae]s? \w+|por si s[óo]|sozinh[oa]s?|isoladamente),", re.IGNORECASE
)
_STABLE = re.compile(r"\best(?:[áa]ve(?:l|is)|abil\w+)\b", re.IGNORECASE)
_METHOD = re.compile(
    r"\b(?:contad[oa]s?|calculad[oa]s?|consider\w+|inclu\w+|exclu\w+|denominador|f[óo]rmula|fonte|aproxima\w+"
    r"|estimativas?|estimad[oa]s?|descrev\w+|med(?:e|em|ida|ido)|refere\w*|usa|usam|compar\w+)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Claim:
    """Afirmação do relatório, sempre com tipo e evidências."""

    section: str
    kind: str
    text: str
    evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Violation:
    """Problema encontrado. ``claim`` é a posição da afirmação, ou ``None`` para o rascunho todo."""

    code: str
    claim: int | None = None

    def describe(self) -> str:
        where = "Rascunho" if self.claim is None else f"Afirmação {self.claim + 1}"
        return f"{where}: {EXPLANATIONS[self.code]}"


def parse_draft(raw: Any) -> list[Claim] | None:
    """Converte o rascunho se a estrutura for exatamente a esperada."""
    try:
        validate(raw, DRAFT_SCHEMA)
    except SchemaViolation:
        return None
    return [Claim(c["section"], c["kind"], c["text"], tuple(c["evidence"])) for c in raw["claims"]]


def check_claims(claims: Sequence[Claim], evidence: Mapping[str, Evidence]) -> list[Violation]:
    """Todas as violações do rascunho; lista vazia significa aprovado nesta etapa."""
    present = {claim.section for claim in claims}
    found = [Violation("secao_ausente") for name in (*METRIC_GROUPS, "limitacoes") if name not in present]
    for index, claim in enumerate(claims):
        found += [Violation(code, index) for code in _check_claim(claim, evidence)]
    return found


def _check_claim(claim: Claim, evidence: Mapping[str, Evidence]) -> Iterator[str]:
    if not claim.evidence:
        yield "sem_evidencia"
    if any(identifier not in evidence for identifier in claim.evidence):
        yield "evidencia_inexistente"
        return
    if any(identifier.startswith("news:") for identifier in claim.evidence):
        yield "noticia_em_texto"
    cited = [evidence[identifier] for identifier in claim.evidence]

    if not _numbers_supported(claim.text, cited):
        yield "numero_sem_evidencia"
    if _DERIVED.search(claim.text) or _WORD_COUNT.search(claim.text):
        yield "numero_derivado"
    yield from _check_metrics(claim, [item for item in cited if item.id.startswith("metric:")])
    if _asserted(_CAUSAL, _OTHER_CAUSES.sub(" ", claim.text)):
        yield "causalidade"
    if _asserted(_PRESENT, claim.text) or (_RELATIVE.search(claim.text) and not _DATE.search(claim.text)):
        yield "historico_como_atual"
    if _CLINICAL.search(claim.text):
        yield "conduta_clinica"
    yield from _unmeasured_subjects(claim)
    if claim.kind == "hipotese" and not _HEDGE.search(claim.text):
        yield "hipotese_sem_ressalva"
    if _LINK.search(claim.text):
        yield "link_no_texto"
    if find_personal_data(claim.text):
        yield "dado_pessoal"
    if claim.section == "uti" or any(item.startswith("metric:icu") for item in claim.evidence):
        if any("ocupa" in part.lower() and not _NEGATION.search(part) for part in _sentences(claim.text)):
            yield "uti_como_ocupacao"
    if any(item.endswith("_vaccinated_cases_30d") for item in claim.evidence):
        if any("cobertura" in part.lower() and not _NEGATION.search(part) for part in _sentences(claim.text)):
            yield "casos_como_cobertura"


def _asserted(pattern: re.Pattern[str], content: str) -> bool:
    """O termo aparece sem uma ressalva que o alcance ("não permite atribuir causa")."""
    for clause in re.split(r"[,.;:!?]\s+|\b(?:mas|por[ée]m|contudo)\b", _ASIDE.sub(" ", content)):
        caveat = _NOT_MEASURED.search(clause)
        for found in pattern.finditer(clause):
            if caveat is None or found.start() < caveat.start() or _NEW_CLAIM.search(clause[caveat.end() : found.end()]):
                return True
    return False


def _unmeasured_subjects(claim: Claim) -> Iterator[str]:
    """Temas que a base não mede. Efeito de vacina não passa nem como hipótese, pelo risco à saúde."""
    sentences = re.split(r"[.;!?]\s+", claim.text)
    if any(_VACCINE.search(sentence) and _asserted(_VACCINE_EFFECT, sentence) for sentence in sentences):
        yield "efeito_da_vacina"
    if claim.kind == "fato":
        if _asserted(_PRESSURE, claim.text):
            yield "pressao_hospitalar"
        if _asserted(_SEVERITY, claim.text):
            yield "gravidade_sem_base"


def _nothing_to_check(claim: Claim, value: float) -> bool:
    """Fato sobre uma métrica sem número, sentido, ressalva ou nota de método que se possa conferir."""
    if claim.kind != "fato" or claim.section == "limitacoes":
        return False
    is_growth = any(item.startswith("metric:case_growth") for item in claim.evidence)

    def checkable(sentence: str) -> bool:
        moved = is_growth and (_UP.search(sentence) or _DOWN.search(sentence) or (value == 0 and _STABLE.search(sentence)))
        return bool(moved or _NEGATION.search(sentence) or _METHOD.search(sentence))

    return not all(checkable(sentence) for sentence in _sentences(claim.text))


def _sentences(content: str) -> list[str]:
    return re.split(r"(?<=[.;!?])\s+", content)


def _check_metrics(claim: Claim, metrics: Sequence[Evidence]) -> Iterator[str]:
    """Liga o texto a uma única métrica: seção, valor, unidade, período e sentido."""
    if not metrics:
        # Sem a métrica não há o que conferir: uma contagem da série passaria por percentual.
        if claim.kind == "fato" and (claim.section in METRIC_GROUPS or _reads_like_metric(claim)):
            yield "metrica_nao_citada"
        return
    if claim.section in METRIC_GROUPS and any(item.group != claim.section for item in metrics):
        yield "metrica_de_outra_secao"
    growth = [item for item in metrics if item.id.startswith("metric:case_growth")]
    if growth and all(_wrong_direction(claim.text, item.content["value"]) for item in growth):
        yield "direcao_incorreta"
    if not _numbers(_without_windows(claim.text, metrics)):
        # Com várias métricas não se exige valor: citar números de mais de uma já é proibido.
        value = metrics[0].content["value"]
        if len(metrics) == 1 and value is not None and _nothing_to_check(claim, value):
            yield "nada_a_conferir"
        return
    if len(metrics) > 1:
        yield "varias_metricas"
        return
    content = metrics[0].content
    if content["value"] is None:
        return
    plain = _without_windows(claim.text, metrics)
    if abs(content["value"]) not in {abs(_to_float(raw)) for raw in _numbers(plain)}:
        yield "valor_principal_ausente"
    if _wrong_unit(plain, content):
        yield "unidade_incorreta"
    if _wrong_period(claim.text, content):
        yield "periodo_incorreto"


def _reads_like_metric(claim: Claim) -> bool:
    """Na síntese: percentual ou variação de casos sem citar métrica nem recorte."""
    if claim.section != "sintese" or any(item.startswith("breakdown:") for item in claim.evidence):
        return False
    moved = "casos" in claim.text.lower() and (_UP.search(claim.text) or _DOWN.search(claim.text))
    return bool(moved or re.search(r"\d\s?%", claim.text))


def _without_windows(content: str, metrics: Sequence[Evidence]) -> str:
    """Tira só "30 dias", "12 meses" ou "60 anos" do rótulo; o mesmo número em outro uso é conferido."""
    windows = {found.lower() for item in metrics for found in _WINDOW.findall(item.content["label"])}
    return _WINDOW.sub(lambda match: " " if match[1] in windows else match[0], content)


def _wrong_period(content: str, metric: Mapping[str, Any]) -> bool:
    """Se há "de X a Y", ao menos um intervalo é o da métrica; os outros podem ser a comparação."""
    ranges = _RANGE.findall(content)
    start, end = set[str](), set[str]()
    _add_date(metric["period_start"], start)
    _add_date(metric["period_end"], end)
    return bool(ranges) and not any(first in start and last in end for first, last in ranges)


def _wrong_unit(content: str, metric: Mapping[str, Any]) -> bool:
    """``%`` só acompanha percentuais, e o valor principal só aparece com a própria unidade."""
    plain = _DATE.sub(" ", content)
    percents = {abs(metric["completeness_pct"])} if metric["completeness_pct"] is not None else set()
    for caveat in metric["caveats"]:
        percents |= {_to_float(match[0]) for match in _NUMBER.finditer(caveat) if caveat[match.end() :].startswith("%")}
    value, is_percent = abs(metric["value"]), metric["unit"] == "%"
    if is_percent:
        percents.add(value)
    counts = {metric["numerator"], metric["denominator"]}
    for match in _NUMBER.finditer(plain):
        found, after = abs(_to_float(match[0])), plain[match.end() :].lstrip()
        if after.startswith("%"):
            if found not in percents:
                return True
        elif found == value and found not in counts and not plain[: match.start()].endswith("por "):
            if is_percent or not _has_unit(after, metric["unit"]):
                return True
    return False


def _has_unit(after: str, unit: str) -> bool:
    if unit.startswith("por "):
        return bool(re.match(r"(?:(?:[óo]bitos?|mortes?) (?:por srag )?)?por (?:100|cem) mil\b", after, re.IGNORECASE))
    return after.lower().startswith(unit.split("/")[0].lower())


def _wrong_direction(content: str, value: float | None) -> bool:
    if not value:
        return False
    words = sorted([(m.start(), True) for m in _UP.finditer(content)] + [(m.start(), False) for m in _DOWN.finditer(content)])
    if len({up for _, up in words}) == 1 and words[0][1] != (value > 0):
        return True
    plain = _DATE.sub(lambda match: " " * len(match[0]), content)
    for match in _NUMBER.finditer(plain):
        if abs(_to_float(match[0])) != abs(value):
            continue
        before = [up for position, up in words if position < match.start()]
        if before and before[-1] != (value > 0):
            return True  # vale a palavra mais próxima: "após a alta, caíram 100%"
        if match[0][0] in "-−+":
            if (match[0][0] == "+") != (value > 0):
                return True
        elif value < 0 and all(up for _, up in words):
            return True  # queda escrita como número positivo, sem dizer que é queda
    return False


def _numbers(content: str) -> list[str]:
    return _NUMBER.findall(_DATE.sub(" ", content))


def _numbers_supported(content: str, cited: Sequence[Evidence]) -> bool:
    """Todo número e toda data do texto precisam constar nas evidências citadas."""
    dates: set[str] = set()
    numbers: set[float] = set()
    for item in cited:
        _collect(item.content, dates, numbers)
    if any(found not in dates for found in _DATE.findall(content)):
        return False
    if _BROKEN_NUMBER.search(_NUMBER.sub("", _DATE.sub(" ", content))):
        return False
    return all(abs(_to_float(found)) in numbers for found in _numbers(content))


def _to_float(raw: str) -> float:
    return float(raw.replace("−", "-").replace(".", "").replace(",", "."))


def _collect(value: Any, dates: set[str], numbers: set[float]) -> None:
    """Reúne números e datas de uma evidência, nas grafias aceitas no texto."""
    if isinstance(value, Mapping):
        for item in value.values():
            _collect(item, dates, numbers)
    elif isinstance(value, list):
        for item in value:
            _collect(item, dates, numbers)
    elif isinstance(value, str):
        for raw in _DATE.findall(value):
            _add_date(raw, dates)
        if re.fullmatch(r"\d{4}-\d{2}", value):
            dates.add(f"{value[5:]}/{value[:4]}")
        numbers.update(abs(_to_float(raw)) for raw in _numbers(value))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        numbers.add(abs(float(value)))


def _add_date(raw: str, dates: set[str]) -> None:
    dates.add(raw)
    if "-" in raw:
        moment = date.fromisoformat(raw)
        dates.update((f"{moment:%d/%m/%Y}", f"{moment:%m/%Y}"))

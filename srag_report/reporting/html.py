"""HTML autocontido do relatório: sem scripts, sem recursos externos e com todo texto escapado."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from ..formatting import day, month, number
from ..governance.disclosure import WITHHELD_REASON
from ..news.client import is_citable
from .charts import BARS, LINE, PARTIAL, daily_chart, monthly_chart

STYLE = Path(__file__).with_name("style.css").read_text(encoding="utf-8")

GROUPS = {
    "aumento": "Aumento de casos",
    "mortalidade": "Mortalidade",
    "uti": "UTI",
    "vacinacao": "Vacinação",
}
# Uma métrica por pergunta principal, na ordem do relatório.
HEADLINES = ("case_growth_30d", "mortality_12m", "icu_occupancy", "flu_coverage_60plus")
STATUS = {
    "disponivel": "Calculada da base",
    "aproximacao": "Aproximação",
    "fonte_externa": "Fonte externa",
    "indisponivel": "Indisponível",
}
KINDS = {"fato": "Fato", "hipotese": "Hipótese"}
EXCLUSIONS = {
    "data_sintomas_ausente_ou_invalida": "Data dos sintomas ausente ou inválida",
    "data_sintomas_fora_do_ano_epidemiologico": "Data dos sintomas fora do ano do arquivo",
    "data_sintomas_posterior_a_notificacao": "Sintomas depois da notificação ou da extração",
    "fora_da_definicao_de_caso": "Sem internação e sem óbito por SRAG",
    "notificacao_duplicada": "Notificação duplicada",
    "linha_malformada": "Linha com número errado de colunas",
}
COLUMNS = {
    "HOSPITAL": "Internação", "EVOLUCAO": "Desfecho", "NU_IDADE_N": "Idade", "UTI": "Passagem por UTI",
    "CLASSI_FIN": "Classificação final", "VACINA": "Vacina contra gripe", "VACINA_COV": "Vacina contra COVID-19",
    "DT_ENTUTI": "Entrada na UTI", "DT_SAIDUTI": "Saída da UTI",
}


@dataclass(frozen=True, slots=True)
class Release:
    """Dados da liberação que podem ir a público. O nome de quem revisou não entra."""

    date: str
    reference: str


def render(document: dict[str, Any], release: Release | None = None, appendix: str = "", rejected: bool = False) -> str:
    """Página completa. Sem ``release``, sai marcada como rascunho.

    ``appendix`` é HTML do próprio projeto, usado pela interface para o formulário de revisão.
    """
    reference = day(document["profile"]["reference_date"])
    body = "".join((
        "<h1>SRAG no Brasil: severidade e avanço dos casos</h1>",
        f'<p class="muted">Síndrome respiratória aguda grave. Dados nacionais do SIVEP-Gripe até {reference}.'
        f' Gerado em {day(document["created_at"][:10])} (UTC).</p>',
        _status(release, rejected),
        f'<div class="banner history"><p><strong>Dados históricos.</strong> O caso mais recente tem sintomas em'
        f" {reference}, {number(document['days_since_reference'])} dias antes da geração deste relatório."
        " Não use estes números como situação atual.</p></div>",
        _headlines(document),
        "".join(_group(document, group) for group in GROUPS),
        _breakdowns(document),
        _news(document),
        _limits(document),
        _quality(document),
        _trace(document),
        appendix,
    ))
    return page(f"SRAG no Brasil, dados até {reference}", body)


def page(title: str, body: str) -> str:
    """Moldura comum do relatório e da interface."""
    return (
        '<!DOCTYPE html>\n<html lang="pt-BR"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f"<body><main>{body}</main></body></html>\n"
    )


def _status(release: Release | None, rejected: bool) -> str:
    if rejected:
        return '<div class="banner draft"><p><strong>Rejeitado na revisão.</strong> Não use este relatório.</p></div>'
    if release is None:
        return '<div class="banner draft"><p><strong>Rascunho não liberado.</strong> Aguarda revisão humana.</p></div>'
    return (
        f'<div class="banner released"><p><strong>Revisado e liberado</strong> em {day(release.date)}.'
        f" Referência da revisão: <code>{escape(release.reference)}</code></p></div>"
    )


def _headlines(document: dict[str, Any]) -> str:
    metrics = {metric["id"]: metric for metric in document["metrics"]}
    cards = "".join(_card(metrics[name], brief=True) for name in HEADLINES)
    return f'<h2>Resumo</h2><div class="cards">{cards}</div>{_reading(document, "sintese")}'


def _group(document: dict[str, Any], group: str) -> str:
    cards = "".join(_card(metric) for metric in document["metrics"] if metric["group"] == group)
    charts = _charts(document) if group == "aumento" else ""
    return f'<h2>{GROUPS[group]}</h2><div class="cards">{cards}</div>{_reading(document, group)}{charts}'


def _card(metric: dict[str, Any], brief: bool = False) -> str:
    if metric["value"] is None:
        value = '<span class="value none">Indisponível</span>'
    else:
        signed = "+" if metric["group"] == "aumento" and metric["value"] > 0 else ""
        separator = "" if metric["unit"] == "%" else " "
        value = (
            f'<span class="value">{signed}{number(metric["value"])}<span class="unit">{separator}{escape(metric["unit"])}'
            "</span></span>"
        )
    period = f"{day(metric['period_start'])} a {day(metric['period_end'])}"
    head = f"<b>{escape(metric['label'])}</b>{value}<small>{period}</small>"
    if brief:
        caveats = metric["caveats"]
        note = "" if metric["value"] is not None else WITHHELD_REASON if WITHHELD_REASON in caveats else caveats[0]
        return f'<div class="card">{head}{f"<small>{escape(note)}</small>" if note else ""}</div>'
    return (
        f'<div class="card" id="{escape(metric["id"])}">{head}<span class="tag">{STATUS[metric["status"]]}</span>'
        f"<details><summary>Como foi calculado</summary><ul>{_calculation(metric)}</ul></details></div>"
    )


def _calculation(metric: dict[str, Any]) -> str:
    items = [f"Fórmula: {escape(metric['formula'])}"]
    if metric["numerator"] is not None:
        items.append(f"Numerador: {number(metric['numerator'])}. Denominador: {number(metric['denominator'])}")
    if metric["completeness_pct"] is not None:
        items.append(f"Registros com a informação preenchida: {number(metric['completeness_pct'])}%")
    items += [escape(caveat) for caveat in metric["caveats"]]
    items.append(f"Fonte: {_link(metric['source_url'], metric['source'])}")
    return "".join(f"<li>{item}</li>" for item in items)


def _reading(document: dict[str, Any], section: str) -> str:
    """Texto do agente, sempre separado dos valores oficiais e com as evidências."""
    claims = [claim for claim in document["claims"] if claim["section"] == section]
    if not claims:
        return ""
    items = "".join(
        f'<li><span class="tag">{KINDS[claim["kind"]]}</span> {escape(claim["text"])}'
        f' <span class="muted">[{escape("; ".join(document["evidence"][name]["title"] for name in claim["evidence"]))}]'
        "</span></li>"
        for claim in claims
    )
    return f'<div class="reading"><h3>Leitura do agente</h3><ul>{items}</ul></div>'


def _charts(document: dict[str, Any]) -> str:
    until = f", até {day(document['profile']['reference_date'])}"
    daily, monthly = (
        series | {"title": series["title"] + until} for series in (document["series"][n] for n in ("daily_30d", "monthly_12m"))
    )
    legend = _legend((BARS, "Casos por dia"), (LINE, "Média de 7 dias"))
    first = _figure(daily, daily_chart, legend, "Pela data dos primeiros sintomas.", ("Dia", "Casos", "Média de 7 dias"),
                    lambda p: (day(p["period"]), number(p["cases"]), number(p["average"])))
    legend = _legend((BARS, "Mês completo"), (PARTIAL, "Mês incompleto"))
    second = _figure(monthly, monthly_chart, legend if any(p["partial"] for p in monthly["points"]) else "",
                     "Pela data dos primeiros sintomas. O mês incompleto não deve ser comparado com os demais.",
                     ("Mês", "Casos", "Situação"),
                     lambda p: (month(p["period"]), number(p["cases"]), "incompleto" if p["partial"] else "completo"))
    return first + second


def _legend(*entries: tuple[str, str]) -> str:
    return '<div class="legend">' + "".join(
        f'<span><i style="background:{color}"></i>{name}</span>' for color, name in entries
    ) + "</div>"


def _figure(series: dict[str, Any], chart: Any, legend: str, note: str, header: tuple[str, ...], row: Any) -> str:
    title = f"<h3>{escape(series['title'])}</h3>"
    if not series["points"]:
        return f'<figure>{title}<p class="muted">{escape(series["withheld_reason"])}</p></figure>'
    table = _table(header, (row(point) for point in series["points"]), numeric=(1, 2) if chart is daily_chart else (1,))
    return (
        f"<figure>{title}{legend}{chart(series['points'])}<figcaption>{note}</figcaption>"
        f"<details><summary>Ver em tabela</summary>{table}</details></figure>"
    )


def _table(header: Iterable[str], rows: Iterable[Iterable[str]], numeric: tuple[int, ...] = ()) -> str:
    def cells(tag: str, values: Iterable[str]) -> str:
        return "".join(
            f'<{tag}{" class=n" if index in numeric else ""}>{escape(value)}</{tag}>' for index, value in enumerate(values)
        )

    body = "".join(f"<tr>{cells('td', row)}</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{cells("th", header)}</tr></thead><tbody>{body}</tbody></table></div>'


def _breakdowns(document: dict[str, Any]) -> str:
    parts = ["<h2>Quem adoeceu, em 12 meses</h2>"]
    for name, data in document["breakdowns"].items():
        parts.append(f"<h3>{escape(data['title'])}</h3>")
        if not data["rows"]:
            parts.append('<p class="muted">Recorte retido pelo controle de divulgação.</p>')
            continue
        rows = (
            (r["category"], number(r["cases"]), f"{number(r['share_pct'])}%",
             "sem dados" if r["fatality_pct"] is None else f"{number(r['fatality_pct'])}%")
            for r in (sorted(data["rows"], key=_age) if name == "age_band" else data["rows"])
        )
        parts.append(_table(("Categoria", "Casos", "Parte do total", "Letalidade"), rows, numeric=(1, 2, 3)))
    parts.append('<p class="muted">Letalidade entre casos com desfecho conhecido. Não ajustada por idade ou comorbidade.</p>')
    return "".join(parts)


def _age(row: dict[str, Any]) -> tuple[bool, int]:
    """Faixas em ordem de idade; categorias sem número, como as agrupadas, ficam no fim."""
    first = row["category"].split()[0]
    return not first.isdigit(), int(first) if first.isdigit() else 0


def _news(document: dict[str, Any]) -> str:
    titles = {
        "recent": "Últimos 30 dias (posteriores à base; não explicam os números acima)",
        "reference": "Em torno do fim da base",
    }
    parts = [
        "<h2>Notícias para contexto</h2>",
        "<p>Seleção automática de fontes autorizadas. Os títulos são dos veículos e não foram verificados por este relatório.</p>",
    ]
    for period, title in titles.items():
        items = "".join(
            f"<li>{_link(item['url'], item['title'])}<br><span class=\"muted\">{escape(item['publisher'])},"
            f" {day(item['published'])}</span></li>"
            for item in document["news"] if item["period"] == period
        )
        parts.append(f"<h3>{title}</h3>" + (f'<ul class="news">{items}</ul>' if items else '<p class="muted">Nenhuma.</p>'))
    if document["news_failures"]:
        parts.append(f'<p class="muted">Consultas a fontes que falharam: {document["news_failures"]}. A lista pode estar incompleta.</p>')
    return "".join(parts)


def _limits(document: dict[str, Any]) -> str:
    fixed = (
        "Conta casos notificados de SRAG hospitalizados ou que terminaram em óbito, não todas as infecções.",
        "A ocupação de leitos de UTI e a cobertura contra COVID-19 não têm fonte verificada para o período.",
        "A cobertura contra influenza é um valor publicado para pessoas de 60 anos ou mais, não para toda a população.",
        "Contagens que permitiriam deduzir grupos de 1 a 4 pessoas são retidas ou agrupadas. O controle reduz o risco,"
        " sem garantia absoluta.",
        "Não há recorte por estado ou município, e nada aqui estabelece causa ou orienta conduta clínica.",
    )
    items = "".join(f"<li>{item}</li>" for item in fixed)
    return f"<h2>Limitações</h2><ul>{items}</ul>{_reading(document, 'limitacoes')}"


def _quality(document: dict[str, Any]) -> str:
    profile = document["profile"]

    def describe(rule: dict[str, Any]) -> str:
        if rule["kind"] == "exclusion":
            return f"Excluído: {EXCLUSIONS.get(rule['rule'], rule['rule'])}"
        column, _, problem = rule["rule"].partition(":")
        return f"{COLUMNS.get(column, column)}: {problem.replace('_', ' ')}"

    rows = ((str(rule["file_year"]), describe(rule), rule["affected"]) for rule in document["quality"])
    return (
        "<h2>Qualidade dos dados</h2>"
        f"<p>Casos de {day(profile['first_date'])} a {day(profile['reference_date'])}, extraídos em"
        f" {day(profile['snapshot_date'])}. Registros aceitos após a limpeza: {escape(profile['accepted_records'])}."
        " Valores inválidos viram “sem informação”; nada é estimado para preencher lacunas.</p>"
        f"<details><summary>Ver regras e proporção afetada</summary>"
        f"{_table(('Arquivo', 'Regra', 'Registros afetados'), rows, numeric=(2,))}</details>"
    )


def _trace(document: dict[str, Any]) -> str:
    agent = document["agent"]
    writer = f"modelo {agent['model']}" if agent["mode"] == "llm" else "regras fixas, sem modelo de linguagem"
    reserve = " O modelo falhou ou teve o texto reprovado, e as regras assumiram." if agent["fallback_reason"] else ""
    if agent.get("news_fallback"):
        reserve += " A seleção de notícias pelo modelo falhou e também foi feita por regras."
    return (
        "<h2>Rastreabilidade</h2><ul>"
        f"<li>Execução: <code>{escape(document['run_id'])}</code>, versão {escape(agent['code_version'])}</li>"
        f"<li>Leituras escritas por: {escape(writer)}.{reserve}</li>"
        "<li>Valores, gráficos e tabelas: calculados por código, sem participação do agente</li>"
        f"<li>Base: {_link(document['profile']['source_url'], document['profile']['dataset'])}</li></ul>"
    )


def _link(url: str, label: str) -> str:
    """Só vira link o endereço HTTPS de domínio autorizado."""
    if not is_source(url):
        return escape(label)
    return f'<a href="{escape(url)}" rel="noopener noreferrer">{escape(label)}</a>'


def is_source(url: str) -> bool:
    return is_citable(url) or url.startswith("https://www2.camara.leg.br/")

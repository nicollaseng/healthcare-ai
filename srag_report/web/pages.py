"""Páginas da interface. Todo texto variável é escapado."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape
from typing import Any

from ..formatting import day, number
from ..reporting.html import GROUPS, page
from ..review import CHECKLIST, MIN_NOTE
from ..runs import Run

LABELS = {
    "pendente": "Aguarda revisão",
    "aprovado": "Liberado",
    "rejeitado": "Rejeitado",
    "inconsistente": "Inconsistente: não use",
}
SECTIONS = {"sintese": "Resumo", **GROUPS, "limitacoes": "Limitações"}


def _token(value: str) -> str:
    return f'<input type="hidden" name="token" value="{escape(value)}">'


def home(runs: Sequence[Run], token: str, writer: str) -> str:
    """Lista de execuções. Cada uma mostra o próprio estado; nenhuma herda o de outra."""
    rows = []
    for run in runs:
        status = run.status
        link = f'<a href="/execucoes/{run.id}">Abrir</a>' if status != "inconsistente" else ""
        rows.append(f"<tr><td><code>{run.id}</code></td><td>{LABELS[status]}</td><td>{link}</td></tr>")
    table = (
        '<div class="scroll"><table><thead><tr><th>Execução</th><th>Estado</th><th></th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
        if rows else '<p class="muted">Nenhum relatório ainda.</p>'
    )
    body = (
        "<h1>Relatórios de SRAG</h1>"
        "<p>Cada relatório nasce como rascunho e só é liberado depois da revisão de uma pessoa.</p>"
        f'<form method="post" action="/execucoes">{_token(token)}<button>Gerar relatório</button>'
        f' <span class="muted">Textos escritos por {escape(writer)}. Consulta notícias na internet; pode levar um minuto.'
        "</span></form>"
        f"<h2>Execuções</h2>{table}"
        '<p class="muted">Uso local e sem login: quem tem acesso a este computador pode ver e decidir.</p>'
    )
    return page("Relatórios de SRAG", body)


def message(title: str, text: str, back: str = "/") -> str:
    return page(title, f'<h1>{escape(title)}</h1><p>{escape(text)}</p><p><a href="{escape(back)}">Voltar</a></p>')


def review_form(run_id: str, document: dict[str, Any], token: str) -> str:
    """Conferência afirmação por afirmação, com o valor oficial ao lado."""
    values = {f"metric:{metric['id']}": metric for metric in document["metrics"]}
    claims = "".join(
        f'<li><label><input type="checkbox" name="leitura" value="{index}"> <strong>{SECTIONS[claim["section"]]}:</strong>'
        f" {escape(claim['text'])}</label><br><span class=\"muted\">Valor oficial: {_official(claim, values)}</span></li>"
        for index, claim in enumerate(document["claims"])
    )
    checks = "".join(
        f'<li><label><input type="checkbox" name="item" value="{name}"> {text}</label></li>'
        for name, text in CHECKLIST.items()
    )
    return (
        f'<h2 id="revisao">Revisão</h2><form class="review" method="post" action="/execucoes/{run_id}/decisao">{_token(token)}'
        "<p>As verificações automáticas não provam que uma frase é verdadeira. Confira cada uma com o valor oficial.</p>"
        f"<h3>Leituras do agente</h3><ul>{claims}</ul><h3>Conferência geral</h3><ul>{checks}</ul>"
        '<p><label>Nome de quem revisa<br><input name="nome" maxlength="120" autocomplete="off" required></label></p>'
        f'<p><label>Justificativa<br><textarea name="justificativa" rows="3" minlength="{MIN_NOTE}" maxlength="2000"'
        " required></textarea></label></p>"
        '<p class="muted">O nome não é verificado. Ele e a justificativa ficam só neste computador; o relatório liberado'
        " leva apenas um código aleatório.</p>"
        '<button name="decisao" value="aprovar">Aprovar e liberar</button>'
        ' <button name="decisao" value="rejeitar">Rejeitar</button></form>'
    )


def decided(run_id: str, review: dict[str, Any]) -> str:
    """Resultado da revisão. O nome aparece porque esta página é local."""
    link = (
        f'<p><a href="/execucoes/{run_id}/relatorio.html">Abrir a versão liberada</a></p>'
        if review["decision"] == "aprovado" else ""
    )
    return (
        f'<h2 id="revisao">Revisão</h2><p>{LABELS[review["decision"]]} em {day(review["decided_at"][:10])} por'
        f" {escape(review['reviewer'])}.</p><p>{escape(review['note'])}</p>{link}"
    )


def _official(claim: dict[str, Any], values: dict[str, dict[str, Any]]) -> str:
    found = [values[name] for name in claim["evidence"] if name in values]
    if not found:
        return "sem métrica associada; confira nas seções do relatório"
    return "; ".join(
        f"{escape(m['label'])} = {number(m['value'])}{'' if m['value'] is None else ' ' + escape(m['unit'])}" for m in found
    )

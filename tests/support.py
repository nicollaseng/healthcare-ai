"""Montagem do agente completo sobre a base sintética, sem rede e sem LLM."""

from datetime import date
from pathlib import Path

from srag_report.agent.tools import Toolbox, ToolCall
from srag_report.analytics.service import AnalyticsService
from srag_report.governance.audit import AuditLog
from srag_report.news.client import GOOGLE_NEWS, NewsClient

from .synthetic import REFERENCE, build_repository

TODAY = date(2026, 12, 27)
BRASIL = "https://agenciabrasil.ebc.com.br/saude/noticia/exemplo"


def item(title="SRAG em alta", link=BRASIL, day="Fri, 25 Dec 2026 12:00:00 -0300", description="Resumo", extra=""):
    return (f"<item><title>{title}</title><link>{link}</link><pubDate>{day}</pubDate>"
            f"<description>{description}</description>{extra}</item>")


def feed(*items):
    return f'<?xml version="1.0" encoding="utf-8"?><rss><channel>{"".join(items)}</channel></rss>'.encode()


EMPTY = feed()


def news_client(direct=EMPTY, google=EMPTY):
    """Responde com conteúdo fixo; exceções são levantadas como falha da fonte."""

    def fetcher(url):
        content = google if GOOGLE_NEWS in url else direct if "agenciabrasil" in url else EMPTY
        if isinstance(content, Exception):
            raise content
        return content

    return NewsClient(REFERENCE, TODAY, fetcher)


def make_toolbox(directory: Path, rows=None, news=None, max_calls=24) -> Toolbox:
    analytics = AnalyticsService(*build_repository(directory, rows))
    audit = AuditLog(directory / "audit.jsonl")
    return Toolbox(analytics, news or news_client(feed(item())), audit, max_calls, TODAY)


def call(toolbox: Toolbox, name: str, **arguments):
    return toolbox.execute(ToolCall("c1", name, arguments))

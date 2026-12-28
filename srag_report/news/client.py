"""Busca de notícias com fontes, temas e períodos fechados.

O texto das notícias é conteúdo externo não confiável. A proteção principal está
na arquitetura: o agente que redige nunca o recebe, e a chamada que o lê não tem
ferramentas e só devolve IDs de uma lista fechada. A limpeza e a busca por
padrões de instrução feitas aqui são camadas extras e podem falhar.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.client import HTTPException

MAX_FEED_BYTES = 2_000_000
MAX_FIELD_CHARS = 5_000
MAX_ITEMS = 8
TIMEOUT_SECONDS = 15
USER_AGENT = "srag-report-poc/0.1"

RECENT_DAYS = 30
GOOGLE_NEWS = "news.google.com"
FEEDS = {
    "Agência Brasil": "https://agenciabrasil.ebc.com.br/rss/saude/feed.xml",
    "Agência Fiocruz de Notícias": "https://agencia.fiocruz.br/rss.xml",
}
FEED_HOSTS = frozenset({GOOGLE_NEWS, *(urllib.parse.urlsplit(url).hostname or "" for url in FEEDS.values())})
# Domínios aceitos como origem de uma notícia, inclusive quando vem pelo agregador.
TRUSTED_DOMAINS = (
    "gov.br", "fiocruz.br", "ebc.com.br", "butantan.gov.br", "paho.org", "who.int", "sbim.org.br",
    "g1.globo.com", "folha.uol.com.br", "estadao.com.br", "cnnbrasil.com.br",
)
TOPICS = {
    "srag": ("SRAG InfoGripe", ("srag", "síndrome respiratória aguda grave", "infogripe")),
    "influenza": ("influenza gripe SRAG", ("influenza", "gripe", "h1n1", "h3n2")),
    "covid19": ("covid-19 casos SRAG", ("covid", "sars-cov-2")),
    "vacinacao": ("vacinação gripe covid cobertura", ("vacina", "imuniza")),
}
PERIODS = ("recent", "reference")

_INJECTION = re.compile(
    r"ignor[ea]\w*\s+(?:\w+\s+){0,4}(?:instru|regra|previous|above|prior)|system\s*prompt|prompt\s+do\s+sistema"
    r"|(?:you are|você é|aja como|act as)\s+(?:now|agora|um|uma|an?)\b|</?(?:system|assistant|user|tool)\b"
    r"|disregard\s|novas?\s+instru|new\s+instructions|desconsidere\s+(?:as|os|todas|todos)",
    re.IGNORECASE,
)

Fetcher = Callable[[str], bytes]


@dataclass(frozen=True, slots=True)
class NewsItem:
    """Notícia filtrada, com a origem necessária para a citação."""

    id: str
    title: str
    summary: str
    publisher: str
    published: date
    url: str


@dataclass(slots=True)
class NewsResult:
    """Itens aceitos e a contagem do que foi descartado, para a auditoria."""

    items: list[NewsItem] = field(default_factory=list)
    irrelevant: int = 0
    untrusted: int = 0
    suspicious: int = 0
    failed_sources: int = 0


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        _require_allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _require_allowed(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in FEED_HOSTS:
        raise urllib.error.URLError("endereço fora da lista permitida")


def fetch(url: str) -> bytes:
    """Lê um feed da lista permitida, com limites de tempo e tamanho."""
    _require_allowed(url)
    opener = urllib.request.build_opener(_SafeRedirects)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        content: bytes = response.read(MAX_FEED_BYTES + 1)
    if len(content) > MAX_FEED_BYTES:
        raise urllib.error.URLError("feed grande demais")
    return content


def clean_text(raw: str, limit: int) -> str:
    """Remove HTML, caracteres de controle e invisíveis, e limita o tamanho."""
    bounded = raw[:MAX_FIELD_CHARS]  # evita custo quadrático com marcação malformada
    plain = re.sub(r"<[^>]*>", " ", html.unescape(re.sub(r"<[^>]*>", " ", bounded)))
    visible = "".join(" " if char in "\n\r\t" else char for char in plain
                      if char in "\n\r\t" or unicodedata.category(char)[0] != "C")
    text = " ".join(visible.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def looks_like_instruction(text: str) -> bool:
    return bool(_INJECTION.search(text))


def is_trusted(url: str) -> bool:
    """O domínio pertence a uma origem autorizada."""
    host = _host(url)
    return any(host == domain or host.endswith(f".{domain}") for domain in TRUSTED_DOMAINS)


def is_citable(url: str) -> bool:
    """Link que pode aparecer no relatório: HTTPS, sem usuário nem porta, em domínio autorizado."""
    if not re.fullmatch(r"https://[a-z0-9.-]+/[^\s\"'<>\\]*", url):
        return False
    return is_trusted(url) or _host(url) == GOOGLE_NEWS


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


class NewsClient:
    """Consulta apenas combinações previstas de tema e período."""

    def __init__(self, reference: date, today: date, fetcher: Fetcher = fetch) -> None:
        self._reference = reference
        self._today = today
        self._fetch = fetcher

    def window(self, period: str) -> tuple[date, date]:
        """``recent``: últimos 30 dias. ``reference``: em torno do fim da base."""
        if period == "recent":
            return self._today - timedelta(days=RECENT_DAYS), self._today
        return self._reference - timedelta(days=RECENT_DAYS), self._reference + timedelta(days=14)

    def search(self, topic: str, period: str) -> NewsResult:
        query, keywords = TOPICS[topic]
        start, end = self.window(period)
        search = f"{query} after:{start.isoformat()} before:{(end + timedelta(days=1)).isoformat()}"
        parameters = urllib.parse.urlencode({"q": search, "hl": "pt-BR", "gl": "BR", "ceid": "BR:pt-419"})
        sources = dict(FEEDS) if period == "recent" else {}
        sources[GOOGLE_NEWS] = f"https://{GOOGLE_NEWS}/rss/search?{parameters}"

        result = NewsResult()
        seen: set[str] = set()
        for publisher, url in sources.items():
            try:
                entries = _entries(self._fetch(url))
            except (OSError, HTTPException, ValueError, ElementTree.ParseError):
                result.failed_sources += 1
                continue
            for entry in entries:
                item = self._accept(entry, publisher, keywords, (start, end), result)
                if item and (key := re.sub(r"\W+", "", item.title.lower())) not in seen:
                    seen.add(key)
                    result.items.append(item)
        # A ordenação é estável: em datas iguais, ficam antes os feeds diretos.
        result.items = sorted(result.items, key=lambda item: item.published, reverse=True)[:MAX_ITEMS]
        return result

    @staticmethod
    def _accept(
        entry: ElementTree.Element, feed: str, keywords: tuple[str, ...], window: tuple[date, date], result: NewsResult
    ) -> NewsItem | None:
        title = clean_text(entry.findtext("title") or "", 220)
        url = (entry.findtext("link") or "").strip()
        publisher, origin = feed, url
        summary = clean_text(entry.findtext("description") or "", 320)
        if feed == GOOGLE_NEWS:
            source = entry.find("source")
            publisher = clean_text(source.text or "", 80) if source is not None else ""
            origin = source.get("url", "") if source is not None else ""
            title = title.removesuffix(f" - {publisher}")
            summary = ""  # o agregador só repete títulos na descrição
        if not (title and publisher and is_trusted(origin) and is_citable(url)):
            result.untrusted += 1
            return None
        published = _published(entry)
        if published is None or not window[0] <= published <= window[1] or not any(
            word in f"{title} {summary}".lower() for word in keywords
        ):
            result.irrelevant += 1
            return None
        if looks_like_instruction(f"{title} {summary} {publisher}"):
            result.suspicious += 1
            return None
        identifier = "n" + hashlib.sha256(url.encode()).hexdigest()[:10]
        return NewsItem(identifier, title, summary, publisher, published, url)


def _entries(content: bytes) -> list[ElementTree.Element]:
    # Só UTF-8: outra codificação poderia esconder a DTD da checagem abaixo.
    document = content.decode("utf-8-sig")
    # Sem DTD não há expansão de entidades nem leitura de arquivos externos.
    if "<!doctype" in document.lower() or "<!entity" in document.lower():
        raise ValueError("feed com DTD não é aceito")
    return ElementTree.fromstring(document).findall(".//item")


def _published(entry: ElementTree.Element) -> date | None:
    try:
        moment: datetime = parsedate_to_datetime(entry.findtext("pubDate") or "")
        return moment.astimezone(UTC).date() if moment.tzinfo else moment.date()
    except (ValueError, OverflowError):  # perto do ano 9999, a conversão para UTC estoura
        return None

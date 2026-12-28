"""Interface local de geração e revisão.

Escuta só em 127.0.0.1, e não há opção para mudar isso. Não existe login: a proteção
contra páginas de outras origens vem da checagem de Host e Origin e do token de
formulário, mas quem usa o mesmo computador consegue acessar e decidir.
"""

from __future__ import annotations

import re
import secrets
import threading
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ..reporting.html import render
from ..review import ReviewError, decide, released_page
from ..runs import Run, RunError, list_runs
from ..storage.repository import DatabaseNotReady
from . import pages

HOST = "127.0.0.1"
MAX_BODY = 64_000
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none';"
    " frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    # ``no-referrer`` faria o navegador enviar "Origin: null" nos nossos próprios formulários.
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}
_RUN = re.compile(r"/execucoes/(\d{8}-\d{6}-[0-9a-f]{6})(/relatorio\.html|/decisao)?")


class ReviewServer(ThreadingHTTPServer):
    """Servidor de uma pessoa. ``generate`` cria um rascunho e devolve a execução."""

    daemon_threads = True

    def __init__(self, port: int, runs_dir: Path, generate: Callable[[], Run], writer: str) -> None:
        super().__init__((HOST, port), Handler)
        self.runs_dir = runs_dir
        self.generate = generate
        self.writer = writer
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.Lock()  # uma geração ou decisão por vez
        self.hosts = {f"{HOST}:{self.server_port}", f"localhost:{self.server_port}"}


class Handler(BaseHTTPRequestHandler):
    """Rotas exatas; qualquer outro caminho é 404."""

    server: ReviewServer
    server_version, sys_version = "srag-report", ""
    timeout = 30

    def do_GET(self) -> None:
        self._handle(self._get)

    def do_POST(self) -> None:
        self._handle(self._post)

    def _handle(self, action: Callable[[], None]) -> None:
        if self.headers.get("Host") not in self.server.hosts:
            # Um domínio externo apontado para 127.0.0.1 chega com o próprio nome aqui.
            return self._message(403, "Acesso recusado", "Use o endereço local mostrado no terminal.")
        try:
            action()
        except (RunError, ReviewError, DatabaseNotReady) as error:
            self._message(409, "Não foi possível concluir", str(error))
        except Exception as error:
            self._message(500, "Erro inesperado", f"Tipo: {type(error).__name__}.")

    def _get(self) -> None:
        if self.path == "/":
            runs = list(list_runs(self.server.runs_dir))
            return self._page(200, pages.home(runs, self.server.token, self.server.writer))
        match = _RUN.fullmatch(self.path)
        if not match or match[2] == "/decisao":
            return self._not_found()
        run = self._run(match[1])
        if run is None:
            return self._not_found()
        if match[2]:
            return self._page(200, released_page(run))
        document, review = run.document(), run.review()
        if review is None:
            return self._page(200, render(document, appendix=pages.review_form(run.id, document, self.server.token)))
        if review["decision"] == "aprovado":
            return self._page(200, released_page(run, pages.decided(run.id, review)))
        self._page(200, render(document, appendix=pages.decided(run.id, review), rejected=True))

    def _post(self) -> None:
        form = self._form()
        if form is None:
            return
        if self.path == "/execucoes":
            with self.server.lock:
                run = self.server.generate()
            return self._redirect(f"/execucoes/{run.id}")
        match = _RUN.fullmatch(self.path)
        found = self._run(match[1]) if match and match[2] == "/decisao" else None
        if found is None:
            return self._not_found()
        decision = form.get("decisao", [""])[0]
        if decision not in {"aprovar", "rejeitar"}:
            return self._message(400, "Pedido inválido", "Escolha aprovar ou rejeitar.")
        with self.server.lock:
            decide(
                found, decision == "aprovar", form.get("nome", [""])[0], form.get("justificativa", [""])[0],
                {int(value) for value in form.get("leitura", []) if re.fullmatch(r"[0-9]{1,3}", value)},
                form.get("item", []),
            )
        self._redirect(f"/execucoes/{found.id}#revisao")

    def _form(self) -> dict[str, list[str]] | None:
        """Corpo do formulário, só se vier desta interface."""
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{host}" for host in self.server.hosts}:
            return self._message(403, "Acesso recusado", "O pedido veio de outra origem.")
        if self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            return self._message(403, "Acesso recusado", "O pedido veio de outra origem.")
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > MAX_BODY:
            return self._message(413, "Pedido inválido", "Tamanho ausente ou acima do limite.")
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            return self._message(415, "Pedido inválido", "Formato não aceito.")
        form = urllib.parse.parse_qs(self.rfile.read(int(length)).decode("utf-8", "replace"), max_num_fields=200)
        if not secrets.compare_digest(form.get("token", [""])[0].encode(), self.server.token.encode()):
            return self._message(403, "Acesso recusado", "Formulário vencido. Recarregue a página.")
        return form

    def _run(self, run_id: str) -> Run | None:
        run = Run(self.server.runs_dir, run_id)
        return run if run.file("state.json").exists() else None

    def _not_found(self) -> None:
        self._message(404, "Página não encontrada", "O endereço não existe.")

    def _message(self, status: int, title: str, text: str) -> None:
        self._page(status, pages.message(title, text))

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _page(self, status: int, content: str) -> None:
        body = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self) -> None:
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.close_connection = True  # um corpo recusado não pode virar outro pedido
        super().end_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Sem registro de acesso: o endereço e o formulário não vão para o terminal."""

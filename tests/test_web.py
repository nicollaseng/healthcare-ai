"""Interface local por HTTP de verdade: rede, outras origens, caminhos e escape."""

import http.client
import re
import socket
import threading
import unittest
import urllib.parse
from html.parser import HTMLParser
from unittest import mock

from srag_report.agent.orchestrator import AgentError
from srag_report.agent.reasoner import RuleReasoner
from srag_report.review import CHECKLIST
from srag_report.runs import generate
from srag_report.storage.repository import DatabaseNotReady
from srag_report.web.server import HOST, MAX_BODY, ReviewServer

from .support import feed, item, news_client
from .test_review import NAME, NOTE, NOW, ReviewCase

HOSTILE = "SRAG &lt;b&gt; \" onmouseover=alert(1) &amp;amp;lt;script&amp;amp;gt;alert(1)&amp;amp;lt;/script&amp;amp;gt;"


class Tags(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.found, self.attributes, self.links = set(), set(), []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        self.found.add(tag)
        self.attributes |= {name for name, _ in attrs}
        self.links += [value for name, value in attrs if name in {"href", "src", "action"}]


class WebCase(ReviewCase):
    def setUp(self):
        super().setUp()
        self.server = ReviewServer(0, self.settings.runs_dir, self.generate, "teste")
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.host = f"{HOST}:{self.server.server_port}"
        self.page = f"/execucoes/{self.run_.id}"

    def request(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection(HOST, self.server.server_port, timeout=10)
        self.addCleanup(connection.close)
        names = {name.replace("_", "-"): value for name, value in headers.items()}
        connection.request(method, path, body, {"Host": self.host} | names)
        response = connection.getresponse()
        return response, response.read().decode()

    def post(self, path, fields, **headers):
        body = urllib.parse.urlencode(fields, doseq=True)
        options = {"Content_Type": "application/x-www-form-urlencoded", "Origin": f"http://{self.host}"} | headers
        return self.request("POST", path, body, **options)

    def approval(self, **changes):
        return {"token": self.server.token, "decisao": "aprovar", "nome": NAME, "justificativa": NOTE,
                "leitura": list(range(len(self.run_.document()["claims"]))), "item": list(CHECKLIST)} | changes


class FlowTests(WebCase):
    def test_generate_review_and_release(self):
        response, content = self.request("GET", "/")
        token = re.search(r'name="token" value="([^"]+)"', content)[1]
        response, _ = self.post("/execucoes", {"token": token})
        self.assertEqual(response.status, 303)
        response, content = self.request("GET", self.page)
        self.assertIn("Rascunho não liberado", content)
        self.assertEqual(self.request("GET", f"{self.page}/relatorio.html")[0].status, 409)

        self.assertEqual(self.post(f"{self.page}/decisao", self.approval())[0].status, 303)
        response, released = self.request("GET", f"{self.page}/relatorio.html")
        self.assertIn("Revisado e liberado", released)
        self.assertNotIn(NAME, released)
        self.assertIn(NAME, self.request("GET", self.page)[1])

    def test_expected_errors_say_what_happened(self):
        for error, text in ((DatabaseNotReady("Execute: ingest"), "ingest"), (AgentError("limite_de_passos"), "Nenhum relatório")):
            with self.subTest(text=text), mock.patch.object(self.server, "generate", side_effect=error):
                response, content = self.post("/execucoes", {"token": self.server.token})
                self.assertEqual(response.status, 409)
                self.assertIn(text, content)

    def test_incomplete_approval_is_refused(self):
        response, content = self.post(f"{self.page}/decisao", self.approval(leitura=[0]))
        self.assertEqual((response.status, self.run_.status), (409, "pendente"))
        self.assertIn("Confirme cada leitura", content)
        self.assertEqual(self.post(f"{self.page}/decisao", self.approval(decisao="publicar"))[0].status, 400)

    def test_rejected_and_inconsistent_runs(self):
        self.post(f"{self.page}/decisao", self.approval(decisao="rejeitar"))
        self.assertIn("Rejeitado", self.request("GET", "/")[1])
        page = self.request("GET", self.page)[1]
        self.assertIn("Rejeitado na revisão", page)
        self.assertNotIn("Aguarda revisão humana", page)
        self.assertEqual(self.request("GET", f"{self.page}/relatorio.html")[0].status, 409)
        self.run_.file("review.json").unlink()
        self.assertIn("Inconsistente", self.request("GET", "/")[1])
        self.assertEqual(self.request("GET", self.page)[0].status, 409)


class NetworkTests(WebCase):
    def test_listens_only_on_loopback(self):
        self.assertEqual((HOST, self.server.server_address[0]), ("127.0.0.1", "127.0.0.1"))
        for address in {info[4][0] for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}:
            if not address.startswith("127."):
                with self.subTest(kind="endereço de rede"), self.assertRaises(OSError):
                    socket.create_connection((address, self.server.server_port), timeout=2).close()

    def test_other_hosts_are_refused(self):
        for host in ("exemplo.invalid", f"exemplo.invalid:{self.server.server_port}", HOST, "", f"{self.host}.exemplo.invalid"):
            for method, path in (("GET", "/"), ("GET", self.page), ("POST", "/execucoes")):
                with self.subTest(host=host, method=method):
                    response, content = self.request(method, path, b"" if method == "POST" else None, Host=host)
                    self.assertEqual(response.status, 403)
                    self.assertNotIn(self.server.token, content)

    def test_security_headers(self):
        for path in ("/", self.page, "/nada"):
            response, _ = self.request("GET", path)
            policy = response.getheader("Content-Security-Policy")
            self.assertIn("default-src 'none'", policy)
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")


class CrossOriginTests(WebCase):
    def test_review_actions_from_other_origins_are_refused(self):
        attempts = {
            "outra origem": {"Origin": "https://exemplo.invalid"},
            "origem nula": {"Origin": "null"},
            "outra porta": {"Origin": f"http://{HOST}:1"},
            "https": {"Origin": f"https://{self.host}"},
            "entre sites": {"Sec_Fetch_Site": "cross-site"},
            "mesmo site": {"Sec_Fetch_Site": "same-site"},
        }
        for name, headers in attempts.items():
            for path in (f"{self.page}/decisao", "/execucoes"):
                with self.subTest(name=name, path=path):
                    self.assertEqual(self.post(path, self.approval(), **headers)[0].status, 403)
        self.assert_untouched()

    def test_token_is_required_even_from_the_same_origin(self):
        for token in ("", "errado", self.server.token[:-1], "é"):
            with self.subTest(token=token):
                self.assertEqual(self.post(f"{self.page}/decisao", self.approval(token=token))[0].status, 403)
        fields = self.approval()
        del fields["token"]
        self.assertEqual(self.post(f"{self.page}/decisao", fields)[0].status, 403)
        self.assert_untouched()

    def test_get_and_other_formats_change_nothing(self):
        query = urllib.parse.urlencode(self.approval(), doseq=True)
        self.assertEqual(self.request("GET", f"{self.page}/decisao?{query}")[0].status, 404)
        self.assertEqual(self.post(f"{self.page}/decisao", self.approval(), Content_Type="text/plain")[0].status, 415)
        self.assertEqual(self.post("/execucoes", {}, Content_Length=str(MAX_BODY + 1))[0].status, 413)
        for method in ("PUT", "DELETE", "OPTIONS"):
            self.assertEqual(self.request(method, self.page)[0].status, 501)
        self.assert_untouched()

    def assert_untouched(self):
        self.assertEqual(self.run_.status, "pendente")
        self.assertEqual(len(list(self.settings.runs_dir.iterdir())), 1)


class PathTests(WebCase):
    def test_invalid_paths(self):
        run = self.run_.id
        paths = (
            "/execucoes", "/execucoes/", f"{self.page}/", f"{self.page}/review.json", f"{self.page}/audit.jsonl",
            f"{self.page}/../{run}", f"/execucoes/{run}%2f..%2f{run}", "/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd",
            "//etc/passwd", f"{self.page}?x=1", f"{self.page}%00", "/execucoes/20260101-000000-abcdef",
            "/execucoes/20260101-000000-abcdef/relatorio.html", "http://exemplo.invalid/", "/style.css",
        )
        for path in paths:
            with self.subTest(path=path):
                response, content = self.request("GET", path)
                self.assertEqual(response.status, 404)
                self.assertNotIn("passwd", content)
        self.assertEqual(self.post("/execucoes/20260101-000000-abcdef/decisao", self.approval())[0].status, 404)

    def test_unexpected_error_shows_only_the_type(self):
        def fail():
            raise ValueError("SEGREDO interno")

        self.server.generate = fail
        response, content = self.post("/execucoes", {"token": self.server.token})
        self.assertEqual(response.status, 500)
        self.assertIn("ValueError", content)
        self.assertNotIn("SEGREDO", content)


class EscapeTests(WebCase):
    def test_hostile_news_and_reviewer_text_stay_as_text(self):
        news = news_client(feed(item(title=HOSTILE, description="SRAG")))
        self.run_ = generate(self.settings, self.manifest, RuleReasoner(), NOW, news)
        self.page = f"/execucoes/{self.run_.id}"
        self.assertTrue(self.run_.document()["news"])
        attack = '"><script>alert(1)</script><img src=x onerror=alert(1)>'
        pages = [self.request("GET", self.page)[1]]
        fields = self.approval(nome=attack, justificativa=attack)
        self.assertEqual(self.post(f"{self.page}/decisao", fields)[0].status, 303)
        pages += [self.request("GET", path)[1] for path in (self.page, f"{self.page}/relatorio.html")]
        self.assertIn("&lt;script&gt;alert(1)", pages[1])
        for content in pages:
            tags = Tags(content)
            self.assertFalse({"script", "img", "iframe", "object", "link"} & tags.found)
            self.assertFalse([name for name in tags.attributes if name.startswith("on")])
            self.assertTrue(all(link.startswith(("https://", "/")) for link in tags.links))


if __name__ == "__main__":
    unittest.main()

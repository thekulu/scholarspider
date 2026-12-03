"""Local stand-ins for the three credential-gated sites.

WoS and Scopus need an institutional subscription, and Semantic Scholar
answers 429 without a key.  With no entitlement on this machine there is no way
to answer "would the crawling code work if the credentials were there?" against
the real services -- so these fixtures answer it locally: a real HTTP server
serving real HTML and real JSON, reached through the same code path a real run
uses.

What a green run here does and does not prove
---------------------------------------------
It proves the API-key header, the login gate, the result-link readiness test,
the JSON-LD extraction, the citation parsing and the PDF download wiring all do
the right thing against a page shaped like the real one.

It does **not** prove the real sites are reachable, that today's markup still
matches the selectors, or that any particular account has access.  A fixture
that agrees with the parser is evidence about the parser, not about the site.

The session sites are driven by a cookie on purpose: that is the mechanism the
real thing uses, and it lets one test cover "no cookie -> login page" and
"cookie present -> result page" without going near a real credential.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# A tiny but structurally real PDF.  ``download_pdf`` only insists the bytes
# start with ``%PDF``, so this is enough to exercise the write-and-name path.
MINIMAL_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)

WOS_RECORD = "/wos/woscc/full-record/WOS:0000000001"
SCOPUS_RECORD = "/scopus/record/display.uri?eid=2-s2.0-0000000001"

WOS_TITLE = "Deep learning for remote sensing"
SCOPUS_TITLE = "A survey of graph neural networks"
S2_TITLE = "Attention is all you need"

SESSION_COOKIE = "fake_session=ok"

# Anti-bot and error pages, as the sites actually serve them.  Each one is a
# real page on the fixture server so the classification runs against real DOM
# instead of a mock whose body attribute was set by hand.
#
# ``error`` is the marker ``browser_page_error`` must find (truthy, not an
# exact string -- the list order decides which marker wins when a page carries
# two).  ``gate`` is the label ``browser_access_gate`` must return.
WALL_KINDS = {
    # cqvip answers its own search URL with this, 178 bytes of it.
    "waf-412": {
        "title": "412 Precondition Failed",
        "body": "412 Precondition Failed",
        "status": 412,
        "error": "412 Precondition Failed",
        "gate": "",
    },
    # scopus behind Cloudflare.
    "cloudflare": {
        "title": "Attention Required! | Cloudflare",
        "body": ("Sorry, you have been blocked\n"
                 "You are unable to access scopus.com\n"
                 "Cloudflare Ray ID: a401d51c0a5604df"),
        "status": 403,
        "error": True,
        "gate": "",
    },
    # A Chromium network error page: the body is short and names the code.
    "net-error": {
        "title": "This site can't be reached",
        "body": "This site can't be reached\nERR_CONNECTION_TIMED_OUT",
        "status": 200,
        "error": "ERR_CONNECTION_TIMED_OUT",
        "gate": "",
    },
    "login": {
        "title": "Sign in",
        "body": "登录以继续使用 Web of Science",
        "status": 200,
        "error": "",
        "gate": "login",
    },
    "captcha": {
        "title": "验证",
        "body": "请完成验证后继续",
        "status": 200,
        "error": "",
        # The URL check runs before the body check, and this route is named
        # /wall/captcha, so "captcha" wins over the body wording.
        "gate": "captcha",
    },
    "slider": {
        "title": "验证",
        "body": "滑动验证",
        "status": 200,
        "error": "",
        "gate": "verification",
    },
}


def _results_page(title: str, url_path: str, authors, date: str,
                  abstract: str, venue: str, citation: int) -> str:
    payload = json.dumps({"@graph": [{
        "@type": "ScholarlyArticle",
        "headline": title,
        "url": url_path,
        "author": [{"name": name} for name in authors],
        "datePublished": date,
        "description": abstract,
        "keywords": venue,
        "citationCount": citation,
    }]}, ensure_ascii=False)
    return (
        "<!doctype html>\n<html><head><title>%s</title></head><body>\n"
        '<a href="%s">%s</a>\n'
        '<script type="application/ld+json">%s</script>\n'
        "</body></html>\n"
    ) % (title, url_path, title, payload)


def _login_page(product: str) -> str:
    # Carries a password field and the word 登录, which is what
    # browser_access_gate looks for; the path also contains /login.
    return (
        "<!doctype html>\n<html><head><title>Sign in</title></head><body>\n"
        "<p>登录以继续使用 %s</p>\n"
        '<form><input type="password" name="pw"></form>\n'
        "</body></html>\n"
    ) % product


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep pytest output readable
        pass

    # -- helpers ---------------------------------------------------------
    def _record(self) -> None:
        self.server.requests.append({
            "path": self.path,
            "cookie": self.headers.get("Cookie") or "",
            "api_key": self.headers.get("x-api-key") or "",
            "user_agent": self.headers.get("User-Agent") or "",
        })

    def _send(self, body, status: int = 200,
              ctype: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _signed_in(self) -> bool:
        return SESSION_COOKIE in (self.headers.get("Cookie") or "")

    # -- routes ----------------------------------------------------------
    def do_GET(self):
        self._record()
        route = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if route == "/s2/graph/v1/paper/search":
            # An API key is optional in reality; when one is sent the fixture
            # echoes back what it saw so a test can assert on the header.
            limit = int((query.get("limit") or ["1"])[0])
            data = [{
                "title": f"{S2_TITLE} {index + 1}" if limit > 1 else S2_TITLE,
                "url": f"https://www.semanticscholar.org/paper/{index}",
                "authors": [{"name": "Vaswani, Ashish"}],
                "year": 2017,
                "abstract": "The dominant sequence transduction models.",
                "citationCount": 100000 + index,
                "venue": "NeurIPS",
                "openAccessPdf": {"url": f"https://example.test/s2-{index}.pdf"},
            } for index in range(limit)]
            self._send(json.dumps({"total": len(data), "data": data}),
                       ctype="application/json")
            return

        if route == "/wos/woscc/basic-search":
            if not self._signed_in():
                self._redirect("/wos/login")
                return
            self._send(_results_page(
                WOS_TITLE, WOS_RECORD, ["Zhang, Wei", "Li, Ming"], "2024",
                "Remote sensing with deep networks.", "Nature", 42))
            return
        if route == "/wos/login":
            self._send(_login_page("Web of Science"))
            return

        if route.startswith("/scopus/results"):
            if not self._signed_in():
                self._redirect("/scopus/login")
                return
            self._send(_results_page(
                SCOPUS_TITLE, SCOPUS_RECORD, ["Kipf, Thomas"], "2023",
                "Graph neural networks, surveyed.", "JMLR", 7))
            return
        if route == "/scopus/login":
            self._send(_login_page("Scopus"))
            return

        if route.startswith("/pdf/"):
            self._send(MINIMAL_PDF, ctype="application/pdf")
            return

        if route.startswith("/wall/"):
            kind = route[len("/wall/"):]
            spec = WALL_KINDS.get(kind)
            if spec is None:
                self._send("unknown wall", status=404)
                return
            # The slider and captcha pages carry the wording the gate looks for
            # even though the product name in the text is generic.
            self._send(
                "<!doctype html>\n<html><head><title>%s</title></head><body>\n"
                "<p>%s</p>\n</body></html>\n" % (spec["title"], spec["body"]),
                status=spec["status"])
            return

        self._send("not found", status=404)

    # No POST handler: nothing in the crawl needs one, and a route that
    # silently accepts a body would hide that.


class FakeSites:
    """A running fixture server.  Use as a context manager.

    ``base`` is the root URL; ``server.requests`` lists every request seen, so
    a test can assert on the ``x-api-key`` header the client actually sent
    rather than on the client's own report of it.
    """

    def __init__(self):
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.requests = []
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        daemon=True)

    @property
    def base(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    @property
    def requests(self) -> list[dict]:
        return self._httpd.requests

    def api_key_headers(self) -> list[str]:
        """Every ``x-api-key`` value the server was sent, in order."""
        return [item["api_key"] for item in self.requests
                if item["path"].startswith("/s2/")]

    def url(self, path: str) -> str:
        return self.base + path

    def __enter__(self) -> "FakeSites":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)

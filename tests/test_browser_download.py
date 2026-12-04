import os
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from patch_helpers import patched

from spider import academic_spider as spider


class BrowserPdfDownloadTests(unittest.TestCase):
    """真实 Edge 会话。默认套件里跳过——它一个文件就要十几秒。

    ``SPIDER_BROWSER_TESTS=1`` 才跑（``run-tests.ps1 -WithBrowser`` 会设）。
    这个类和文件里其它几个纯逻辑的类不同：它在 setUp 里真的开浏览器，
    所以必须门住，否则「默认套件很快」这句话就是假的。
    """

    def setUp(self):
        if not os.environ.get("SPIDER_BROWSER_TESTS"):
            raise unittest.SkipTest("设 SPIDER_BROWSER_TESTS=1 才跑（要开浏览器）")
        pass  # selenium 现为必备依赖，不再跳过
        self.tmp = tempfile.TemporaryDirectory()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler_self):
                if handler_self.path == "/detail":
                    body = b'<button onclick="location.href=\'/demo.pdf\'">PDF&#x4e0b;&#x8f7d;</button>'
                    content_type = "text/html; charset=utf-8"
                elif handler_self.path == "/demo.pdf":
                    body = b"%PDF-1.4\n% browser test\n%%EOF\n"
                    content_type = "application/pdf"
                else:
                    handler_self.send_response(404)
                    handler_self.end_headers()
                    return
                handler_self.send_response(200)
                handler_self.send_header("Content-Type", content_type)
                handler_self.send_header("Content-Length", str(len(body)))
                handler_self.end_headers()
                handler_self.wfile.write(body)

            def log_message(self, *_args):
                return

            def handle_error(self, _request, _client_address):
                return

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, _request, _client_address):
                # Edge may close a keep-alive socket after the PDF download.
                pass

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        self.server_thread = Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.driver = spider.make_driver(Path(self.tmp.name), headless=True, attach=None)

    def tearDown(self):
        try:
            self.driver.quit()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.tmp.cleanup()

    def test_real_button_downloads_pdf_and_returns_to_results(self):
        base = f"http://127.0.0.1:{self.server.server_port}/detail"
        self.driver.get(base)
        main = self.driver.current_window_handle
        row = {"title": "demo", "url": base}
        args = type("Args", (), {"verify_timeout": 1, "headless": True})()
        before = set(Path(self.tmp.name).glob("*.pdf"))
        handle, mode, detail = spider.open_detail_and_click_pdf(self.driver, row, args)
        downloaded = spider.wait_for_browser_pdf(self.driver, Path(self.tmp.name), row["title"], before, 5)
        recovered = spider.close_detail_tabs(self.driver, handle, base, return_handle=True,
                                             detail_handle=detail)
        self.assertEqual(handle, main)
        self.assertEqual(mode, "__BROWSER_PDF_DOWNLOAD__")
        self.assertIsNotNone(downloaded)
        self.assertEqual(Path(downloaded).read_bytes()[:5], b"%PDF-")
        self.assertTrue(recovered)
        self.assertEqual(self.driver.current_window_handle, main)

    def test_browser_pdf_is_accepted_even_if_partial_download_marker_remains(self):
        pdf = Path(self.tmp.name) / "browser.pdf"
        pdf.write_bytes(b"%PDF-1.4\nvalid")
        partial = Path(self.tmp.name) / "browser.pdf.crdownload"
        partial.write_bytes(b"incomplete")
        found = spider.wait_for_browser_pdf(self.driver, Path(self.tmp.name), "browser", set(), 1)
        self.assertIsNotNone(found)
        self.assertTrue(Path(found).read_bytes().startswith(b"%PDF-"))
        self.assertFalse(partial.exists())


class DownloadNameTests(unittest.TestCase):
    """The wait must not accept a file that belongs to a different paper."""

    def test_the_sites_own_file_name_is_recognised(self):
        self.assertTrue(spider._download_name_matches(
            Path("卷积神经网络研究综述_周飞燕.pdf"), "卷积神经网络研究综述"))
        self.assertTrue(spider._download_name_matches(
            Path("Generative_Adversarial_Networks.pdf"), "Generative Adversarial Networks"))
        self.assertTrue(spider._download_name_matches(Path("demo.pdf"), "demo"))

    def test_a_late_file_from_another_paper_is_refused(self):
        previous = Path("企业数字化转型与资本市场表现——来自股票流动性的经验证据_吴非.pdf")
        self.assertFalse(spider._download_name_matches(previous, "卷积神经网络研究综述"))
        self.assertFalse(spider._download_name_matches(Path("other.pdf"), "Generative Adversarial Networks"))

    def test_a_short_title_is_not_judged(self):
        self.assertTrue(spider._download_name_matches(Path("anything.pdf"), "综述"))
        self.assertTrue(spider._download_name_matches(Path("anything.pdf"), ""))


class SlowTransferTests(unittest.TestCase):
    """The wait follows bytes, not the clock.

    ``--download-timeout`` is a stall tolerance: CNKI takes ~105 seconds over a
    1.7 MB office PDF, so a total-budget reading of it cuts a download off in
    the middle. A transfer whose partial file is still growing must survive a
    timeout shorter than the transfer, and one that stops moving must not.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_throttled_transfer_is_not_abandoned_while_bytes_keep_arriving(self):
        partial = self.output / "slowpaper.pdf.crdownload"
        target = self.output / "slowpaper.pdf"
        payload = b"%PDF-1.4\n" + b"x" * 900

        def feed():
            # 1.25 s of steady growth under a 0.5 s stall budget. Read as a total
            # budget the wait would give up at 0.5 s and lose the file.
            for step in range(1, 11):
                time.sleep(0.125)
                partial.write_bytes(payload[: step * 80])
            partial.replace(target)

        Thread(target=feed, daemon=True).start()
        found = spider.wait_for_browser_pdf(None, self.output, "slowpaper", set(), 0.5)
        self.assertEqual(found, target)
        self.assertEqual(target.read_bytes()[:5], b"%PDF-")

    def test_a_stalled_transfer_is_given_up_on(self):
        partial = self.output / "stalled.pdf.crdownload"
        partial.write_bytes(b"x" * 100)
        started = time.monotonic()
        found = spider.wait_for_browser_pdf(None, self.output, "stalled", set(), 0.5)
        self.assertIsNone(found)
        self.assertGreaterEqual(time.monotonic() - started, 0.5)
        # The half-written file belongs to Edge, which still holds it open;
        # deleting it here would fight the browser for its own download.
        self.assertTrue(partial.exists())

    def test_a_silent_download_spends_the_whole_budget(self):
        # Ten seconds used to be the cutoff for "no bytes yet", on the theory
        # that only a refusal writes nothing. Measured on mededu.jmir.org, the
        # first byte of an accepted 3 MB download can take eleven seconds, and
        # the file landed one second after that window had already reported the
        # paper unobtainable. Silence now spends the same budget as a stall, and
        # either way nothing is left on disk.
        started = time.monotonic()
        found = spider.wait_for_browser_pdf(None, self.output, "silent", set(), 0.6)
        elapsed = time.monotonic() - started
        self.assertIsNone(found)
        self.assertGreaterEqual(elapsed, 0.6)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_a_transfer_that_starts_late_is_still_caught(self):
        # The JMIR shape in miniature: not one byte for the first fifth of the
        # budget, then an ordinary transfer that finishes.
        partial = self.output / "late.pdf.crdownload"
        target = self.output / "late.pdf"
        payload = b"%PDF-1.4\n" + b"y" * 400

        def feed():
            time.sleep(0.6)
            for step in range(1, 9):
                time.sleep(0.1)
                partial.write_bytes(payload[: step * 60])
            partial.replace(target)

        Thread(target=feed, daemon=True).start()
        found = spider.wait_for_browser_pdf(None, self.output, "late", set(), 3)
        self.assertEqual(found, target)
        self.assertEqual(target.read_bytes()[:5], b"%PDF-")


class PublisherFileNameTests(unittest.TestCase):
    """Abroad, the file is named after the article id, not after the paper.

    The open-access route gets its URL from the page itself, so it knows the
    download is the one it asked for and turns the title test off.  Measured
    against mededu.jmir.org: the landing page names its file
    ``mededu-2026-1-e84266.pdf``, which shares nothing with the 180-character
    title, and the default guard would reject the very file requested.
    """

    TITLE = ("Performance of Cloud-Hosted Large Vision-Language Models on the "
             "Japanese National Examination for Clinical Laboratory Technicians: "
             "Comparative Benchmarking Study.")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_guard_would_reject_the_publishers_own_name(self):
        self.assertFalse(spider._download_name_matches(
            Path("mededu-2026-1-e84266.pdf"), self.TITLE))

    def test_matching_can_be_switched_off_for_a_known_url(self):
        target = self.output / "mededu-2026-1-e84266.pdf"
        target.write_bytes(b"%PDF-1.7\n% real article\n%%EOF\n")
        found = spider.wait_for_browser_pdf(None, self.output, self.TITLE, set(),
                                            0.5, match_name=False)
        self.assertIsNotNone(found)
        self.assertEqual(Path(found).read_bytes()[:5], b"%PDF-")

    def test_a_non_title_partial_still_counts_as_a_live_transfer(self):
        # Under match_name=False the partial cannot be found by title prefix --
        # the publisher's name for it shares nothing with the paper.
        partial = self.output / "mededu-2026-1-e84266.pdf.crdownload"
        target = self.output / "mededu-2026-1-e84266.pdf"
        payload = b"%PDF-1.7\n" + b"y" * 900

        def feed():
            for step in range(1, 11):
                time.sleep(0.125)
                partial.write_bytes(payload[: step * 80])
            partial.replace(target)

        Thread(target=feed, daemon=True).start()
        found = spider.wait_for_browser_pdf(None, self.output, self.TITLE, set(),
                                            0.5, match_name=False)
        # The adopted file is renamed to this paper's title, so what proves the
        # capture is the bytes, not the name the publisher gave it.
        self.assertIsNotNone(found)
        self.assertEqual(Path(found).read_bytes()[:5], b"%PDF-")
        self.assertFalse(target.exists())


class OpenAccessBrowserLegTests(unittest.TestCase):
    """The page names the file; the browser fetches it.

    A publisher that answers every plain request with 202 and an empty body is
    refusing a script, not an entitled reader, so the open-access route reads the
    rendered page and downloads what it advertises.
    """

    class FakeDriver:
        def __init__(self, state, pdf_url, on_get=None):
            self.state = state
            self.pdf_url = pdf_url
            self.on_get = on_get
            self.visited = []
            self.scripts = 0

        def get(self, url):
            self.visited.append(url)
            if self.on_get and url == self.pdf_url:
                self.on_get()

        def get_cookies(self):
            # browser_session() copies these into a requests session for the
            # last-resort leg; this page keeps none.
            return []

        def execute_script(self, script):
            self.scripts += 1
            if "citation_pdf_url" in script:
                return self.pdf_url
            return self.state

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.output = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_page_is_read_for_its_file_link(self):
        driver = self.FakeDriver({"ready": "interactive", "htmlLen": 512125},
                                 "https://host.example/article/1/PDF")
        found = spider._pdf_url_from_page(driver, "https://doi.org/10.1/x", 5)
        self.assertEqual(found, "https://host.example/article/1/PDF")
        self.assertEqual(driver.visited, ["https://doi.org/10.1/x"])

    def test_a_page_that_never_renders_names_no_file(self):
        # The DOI redirect reports 1317 characters while loading; scraping that
        # husk would hand the caller a link that is not on the article.
        driver = self.FakeDriver({"ready": "loading", "htmlLen": 1317},
                                 "https://host.example/article/1/PDF")
        original = spider._PAGE_MIN_HTML
        found = spider._pdf_url_from_page(driver, "https://doi.org/10.1/x", 0.6)
        self.assertEqual(found, "")
        self.assertGreaterEqual(original, 5000)
        self.assertNotIn("https://host.example/article/1/PDF", driver.visited)

    def test_the_browser_downloads_the_link_the_page_named(self):
        class Args:
            download_timeout = 0.5

        def drop_the_file():
            # Edge writes the publisher's own name for it; the wait adopts the
            # file and renames it to this paper's title.  It lands in the shared
            # output folder, because Edge refuses to be pointed anywhere else.
            (self.output / "mededu-2026-1-e84266.pdf").write_bytes(
                b"%PDF-1.7\n% article\n")

        driver = self.FakeDriver({"ready": "complete", "htmlLen": 90000},
                                 "https://host.example/article/1/PDF",
                                 on_get=drop_the_file)
        probe = {"title": "A Very Long Title That The File Name Does Not Share"}
        result = spider._open_access_via_browser(
            driver, self.output, probe, "https://doi.org/10.1/x", Args())
        self.assertTrue(spider._pdf_ok(result))
        # The file URL had to come from the page: the reference OpenAlex handed
        # over was the DOI, which is a page, not a file.
        self.assertEqual(driver.visited, ["https://doi.org/10.1/x",
                                          "https://host.example/article/1/PDF"])
        self.assertEqual(Path(result["pdf_path"]).read_bytes()[:5], b"%PDF-")

    def test_a_page_without_a_file_link_falls_back_to_the_cookie_request(self):
        class Args:
            download_timeout = 0.5

        driver = self.FakeDriver({"ready": "complete", "htmlLen": 90000}, "")
        # download_pdf 住在 spider.download，而这里走的是 spider.fallback 里的
        # _open_access_via_browser——手工赋值给门面那份不起作用，于是它去发了真
        # 请求、拿到 404。用 patched() 按名字补到所有持有它的模块上。
        with patched("download_pdf", side_effect=lambda row, out, session, timeout=30: {
                "status": "downloaded", "pdf_path": "x.pdf"}) as download:
            result = spider._open_access_via_browser(
                driver, self.output, {"title": "t", "pdf_url": "https://doi.org/10.1/x"},
                "https://doi.org/10.1/x", Args())
        self.assertTrue(spider._pdf_ok(result))
        self.assertEqual([call.args[0]["pdf_url"] for call in download.call_args_list],
                         ["https://doi.org/10.1/x"])


if __name__ == "__main__":
    unittest.main()

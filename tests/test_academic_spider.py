import ast
import io
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

from patch_helpers import patched

from spider import academic_spider as spider


class FacadeReexportTests(unittest.TestCase):
    """主程序是把 spider/ 再导出的门面，少导一个名字就是一个难查的坑。

    实测踩过：切出 spider/parsers.py 和 spider/exporter.py 时只导出了「自己觉
    得会被用到的」几个名字，漏了 ``_year_of``、``_CQVIP_SORT_SELECTOR``、
    ``_bibtex_key``、``_cqvip_clean_authors``。当时的表现是 py_compile 通过、
    import 通过、ruff 只报 3 条 F821，而测试炸 22 条——因为模块内的引用 ruff 看
    得到，tests/ 里 ``spider._bibtex_key`` 这种它看不到。

    所以这条不变量必须机械检查，而不是靠人记得同步维护导入清单。
    """

    PACKAGE = Path(__file__).resolve().parent.parent / "spider"

    def _names_defined_in(self, path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = set()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        names.add(target.id)
        return names

    def test_every_name_moved_into_the_package_is_still_on_the_entry_point(self):
        # The SQLite index has always been exposed as a module, via spider_index.
        modules = sorted(p for p in self.PACKAGE.glob("*.py")
                         if p.name not in {"__init__.py", "academic_spider.py", "index.py"})
        self.assertTrue(modules, "spider/ 里应当有模块")
        missing = {}
        for module in modules:
            absent = sorted(n for n in self._names_defined_in(module) if not hasattr(spider, n))
            if absent:
                missing[module.name] = absent
        self.assertEqual(missing, {}, f"这些名字搬走了但没再导出: {missing}")

    def test_the_entry_point_still_looks_like_the_way_callers_use_it(self):
        # probes/ 用 spider.X，web/server.py 起的子进程用命令行，测试两者都用。
        for name in ("SITES", "LOG", "canonical_url", "main", "crawl_one",
                     "extract_wanfang", "extract_cqvip", "extract_structured_rows",
                     "export_records", "export_existing", "collect_run_rows"):
            self.assertTrue(hasattr(spider, name), name)

    def test_logger_identity_survived_the_split(self):
        # 日志名必须是 academic_spider：拆分后若换了名字，级别与 assertLogs 都变。
        self.assertEqual(spider.LOG.name, "academic_spider")


class OptionalSeleniumTests(unittest.TestCase):
    """无 Selenium 时仍可导入入口，启动浏览器时才提示安装。"""

    def _run_without_selenium(self, body):
        script = "import sys\nsys.modules['selenium'] = None\n" + body
        return subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True, encoding="utf-8")

    def test_missing_selenium_allows_importing_the_entry_point(self):
        result = self._run_without_selenium(
            "from spider import academic_spider\nassert academic_spider.webdriver is None\n")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_starting_a_browser_without_selenium_gives_install_instructions(self):
        result = self._run_without_selenium(
            "from pathlib import Path\n"
            "from spider.academic_spider import make_driver\n"
            "make_driver(Path('.'), True, None)\n"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pip install selenium", result.stderr)


class AcademicSpiderTests(unittest.TestCase):
    def test_cli_run_summary_distinguishes_empty_results_and_api_failure(self):
        import json

        for failed in (False, True):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as folder:
                web_error = spider._ApiQueryError("HTTP 429") if failed else None
                with patch.object(spider, "api_search", return_value=[], side_effect=web_error):
                    result = spider.main(["--keyword", "trial", "--sites", "pubmed",
                                          "--no-pdf", "--output", folder])
                summary = json.loads((Path(folder) / "run-summary.json").read_text(encoding="utf-8"))
                self.assertEqual(summary["outcomes"], [{
                    "site": "pubmed", "query": "trial", "count": None if failed else 0,
                    "error": "HTTP 429" if failed else "",
                }])
                self.assertEqual(result, 1 if failed else None)

    def test_has_eleven_default_sites(self):
        self.assertEqual(len(spider.SITES), 11)

    def test_select_sites_and_reject_unknown(self):
        self.assertEqual([name for name, _ in spider.selected_sites("cnki,pubmed")], ["cnki", "pubmed"])
        with self.assertRaises(SystemExit):
            spider.selected_sites("does-not-exist")

    def test_select_sites_accepts_cnki_host_alias_and_url(self):
        self.assertEqual(
            spider.selected_sites("kns.cnki.net"),
            [("cnki", spider.SITES["cnki"])],
        )
        template = "https://kns.cnki.net/kns8/defaultresult/index?kw={query}"
        self.assertEqual(spider.selected_sites(template), [("cnki", template)])

    @patch.dict("os.environ", {"SCHOLARSPIDER_LANG": "en"})
    def test_all_excludes_institutional_sites(self):
        self.assertEqual(dict(spider.selected_sites("all")), {
            name: url for name, url in spider.SITES.items()
            if name not in {"web-of-science", "scopus"}
        })
        for name in ("Scopus", "web-of-science", "https://www.scopus.com/results"):
            with self.subTest(name=name), self.assertRaisesRegex(SystemExit, "Subscription-only"):
                spider.selected_sites(name)

    def test_opencv_adapter_is_localhost_only(self):
        self.assertTrue(spider.is_local_lab_url("http://127.0.0.1:8765/verify/slider"))
        self.assertTrue(spider.is_local_lab_url("http://localhost:8765/verify/slider"))
        self.assertFalse(spider.is_local_lab_url("https://kns.cnki.net/verify/slider"))

    def test_local_lab_site_uses_opencv_adapter_without_webdriver(self):
        with tempfile.TemporaryDirectory() as tmp, patched("solve_local_lab", return_value=True) as solve:
            args = type("Args", (), {})()
            self.assertEqual(
                spider.crawl_one("local-lab", "http://127.0.0.1:8765/verify/slider", "demo", args, Path(tmp)),
                1,
            )
            solve.assert_called_once_with("http://127.0.0.1:8765/verify/slider")

    def test_cli_accepts_multiple_keywords_without_csv_output(self):
        # make_driver 必须一起 patch。`--sites cnki` 会触发「CNKI 不向无头浏览器
        # 返回结果表」的自动切有头，于是 main() 走有头分支并**真的开一个浏览器**：
        # 只 patch crawl_one 不够。这条在装了 Edge 的 Windows 上看不出问题，在
        # ubuntu CI 和容器里直接 SessionNotCreatedException——实测就是容器里炸的。
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            driver = MagicMock()
            with patched("make_driver", return_value=driver), \
                    patch.object(spider, "crawl_one", return_value=2) as crawl:
                spider.main(["--keyword", "one", "--keyword", "two", "--sites", "cnki",
                             "--output", str(output), "--no-pdf"])
            self.assertEqual(crawl.call_count, 2)
            self.assertFalse((output / "papers.csv").exists())
            driver.quit.assert_called_once()

    def test_blank_keywords_are_rejected_instead_of_becoming_a_full_crawl(self):
        # `--keyword ""` used to pass the "at least one keyword" check and then
        # search every site with nothing, which looks like a very slow crawl
        # rather than a usage error.  Whitespace-only values are the same bug.
        for argv in (["--keyword", ""], ["--keyword", "   "],
                     ["--keyword", "", "--keywords", " "]):
            with self.assertRaises(SystemExit) as caught, \
                    redirect_stderr(io.StringIO()):
                spider.main(argv + ["--sites", "arxiv", "--no-pdf"])
            self.assertEqual(caught.exception.code, 2, argv)

    def test_interactive_keyword_uses_the_normal_crawl(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("builtins.input", return_value=" transformer ") as prompt, \
                patch.object(spider, "crawl_one", return_value=0) as crawl:
            spider.main(["--interactive", "--sites", "arxiv", "--no-pdf",
                         "--output", tmp])
        prompt.assert_called_once()
        self.assertEqual(crawl.call_args.args[2], "transformer")

    def test_cnki_metadata_run_honors_limit_when_extra_candidates_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = MagicMock()
            driver.current_url = "https://example.test/results"
            args = type("Args", (), {
                "headless": True, "headed": False, "attach": None,
                "verify_timeout": 1, "limit": 2, "no_pdf": True,
            })()
            rows = [{"title": str(i), "url": f"https://example.test/{i}"} for i in range(6)]
            with patched("wait_for_verification", return_value=True), \
                 patched("wait_for_cnki_results", return_value=True), \
                 patched("apply_cnki_ranking", return_value=True), \
                 patch.object(spider, "extract", return_value=rows):
                self.assertEqual(
                    spider.crawl_one("cnki", "https://example.test/?q={query}", "test", args, Path(tmp), driver),
                    2,
                )

    def test_cnki_metadata_run_indexes_the_titles_it_read(self):
        # The browser branch has its own --no-pdf return; if only the API
        # branch indexed, Chinese metadata-only crawling would still lose
        # --skip-seen without a word.
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.db"
            driver = MagicMock()
            driver.current_url = "https://example.test/results"
            args = type("Args", (), {
                "headless": True, "headed": False, "attach": None,
                "verify_timeout": 1, "limit": 2, "no_pdf": True,
            })()
            rows = [{"title": "中文论文", "url": "https://example.test/1"}]
            with patched("wait_for_verification", return_value=True), \
                 patched("wait_for_cnki_results", return_value=True), \
                 patched("apply_cnki_ranking", return_value=True), \
                 patch.object(spider, "INDEX_PATH", index), \
                 patch.object(spider, "extract", return_value=rows):
                self.assertEqual(
                    spider.crawl_one("cnki", "https://example.test/?q={query}",
                                     "test", args, Path(tmp), driver),
                    1,
                )
            conn = spider.spider_index.connect(index)
            try:
                self.assertEqual(
                    spider.spider_index.seen_fingerprints(conn),
                    {spider.spider_index.fingerprint("中文论文")})
            finally:
                conn.close()

    def test_verification_page_stops_headless_mode(self):
        driver = MagicMock()
        driver.current_url = "https://example.test/verify/slider"
        self.assertFalse(spider.wait_for_verification(driver, timeout=1, headed=False))

    def test_cnki_slider_solver_ignores_non_cnki_verification_pages(self):
        driver = MagicMock()
        driver.current_url = "https://example.test/verify/slider"
        self.assertFalse(spider.solve_cnki_slider(driver, timeout=1))

    def test_in_place_cnki_verification_overlay_is_detected(self):
        driver = MagicMock()
        driver.current_url = "https://kns.cnki.net/kns8s/defaultresult/index?kw=test"
        driver.find_elements.return_value = [MagicMock()]
        with patched("solve_cnki_slider", return_value=True) as solve:
            self.assertTrue(spider.wait_for_verification(driver, timeout=1, headed=True))
        solve.assert_called_once_with(driver, timeout=1)

    def test_arxiv_api_parser_normalizes_metadata(self):
        class Response:
            status_code = 200
            text = """<feed xmlns='http://www.w3.org/2005/Atom' xmlns:arxiv='http://arxiv.org/schemas/atom'>
              <entry><id>https://arxiv.org/abs/1234.5678</id>
              <title> A paper </title><summary> Abstract text </summary>
              <published>2026-01-02T00:00:00Z</published>
              <author><name>Alice</name></author>
              <arxiv:doi>10.1234/published</arxiv:doi>
              <link title='pdf' href='https://arxiv.org/pdf/1234.5678.pdf'/></entry>
            </feed>"""
            def raise_for_status(self):
                return None

        session = MagicMock()
        session.get.return_value = Response()
        with patch.object(spider.requests, "Session", return_value=session):
            rows = spider.api_search("arxiv", "artificial intelligence", 5)
            spider.api_search("arxiv", "A paper", 1, title_only=True)
        self.assertEqual(rows[0]["title"], "A paper")
        self.assertEqual(rows[0]["authors"], "Alice")
        self.assertEqual(rows[0]["doi"], "https://doi.org/10.48550/arXiv.1234.5678")
        self.assertEqual(rows[0]["related_dois"], ["10.1234/published"])
        self.assertEqual(rows[0]["pdf_url"], "https://arxiv.org/pdf/1234.5678.pdf")
        self.assertEqual(session.get.call_args.kwargs["params"]["search_query"], 'ti:"A paper"')

    def test_pubmed_api_parser_reads_abstract_and_pmc_pdf(self):
        class Response:
            def __init__(self, text=None, payload=None):
                self.status_code = 200
                self.text = text or ""
                self.payload = payload
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload

        xml = """<PubmedArticleSet><PubmedArticle><MedlineCitation>
          <PMID>42</PMID><Article><ArticleTitle>AI study</ArticleTitle>
          <Abstract><AbstractText Label='BACKGROUND'>Context</AbstractText></Abstract>
          <AuthorList><Author><ForeName>Alice</ForeName><LastName>Lee</LastName></Author></AuthorList>
          <Journal><JournalIssue><PubDate><Year>2025</Year></PubDate></JournalIssue></Journal>
        </Article></MedlineCitation><PubmedData><ArticleIdList>
          <ArticleId IdType='pmc'>PMC123</ArticleId></ArticleIdList></PubmedData>
        </PubmedArticle></PubmedArticleSet>"""
        session = MagicMock()
        session.get.side_effect = [
            Response(payload={"esearchresult": {"idlist": ["42"]}}),
            Response(text=xml),
        ]
        with patch.object(spider.requests, "Session", return_value=session):
            rows = spider.api_search("pubmed", "artificial intelligence", 5)
        self.assertEqual(rows[0]["title"], "AI study")
        self.assertIn("BACKGROUND: Context", rows[0]["abstract"])
        self.assertIn("PMC123", rows[0]["pdf_url"])

    def test_semantic_scholar_api_parser_reads_open_access_and_citations(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"data": [{
            "title": "Semantic paper", "url": "https://www.semanticscholar.org/paper/x",
            "authors": [{"name": "Alice"}], "year": 2024,
            "abstract": "A useful abstract", "citationCount": 12,
            "venue": "Journal", "openAccessPdf": {"url": "https://example.test/x.pdf"},
        }]}
        session = MagicMock()
        session.get.return_value = response
        with patch.object(spider.requests, "Session", return_value=session):
            rows = spider.api_search("semantic-scholar", "artificial intelligence", 5)
        self.assertEqual(rows[0]["citation_count"], 12)
        self.assertEqual(rows[0]["pdf_url"], "https://example.test/x.pdf")

    def test_a_throttled_request_waits_as_long_as_the_service_asked(self):
        # Retry-After is the service naming the interval it wants.  Sleeping
        # less just spends another request against the same limit, which is how
        # one keyword burned three 429s in eight seconds.
        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {"Retry-After": "7"}
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status.return_value = None
        session = MagicMock()
        session.get.side_effect = [throttled, ok]
        with patch.object(spider.time, "sleep") as sleep:
            self.assertIs(spider._api_get(session, "https://api.test/x", {}), ok)
        sleep.assert_called_once_with(7.0)

    def test_a_retry_after_that_is_not_a_number_falls_back_to_backoff(self):
        # The header may be an HTTP date; anything unparseable uses the
        # doubling delay rather than waiting zero seconds.
        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status.return_value = None
        session = MagicMock()
        session.get.side_effect = [throttled, ok]
        with patch.object(spider.time, "sleep") as sleep:
            spider._api_get(session, "https://api.test/x", {})
        sleep.assert_called_once_with(2.0)

    def test_the_service_retry_after_wins_over_the_local_backoff(self):
        # A service that names 30 seconds does not want 30, then 60, then 120.
        # Honouring the header on every answer is the point of reading it; the
        # doubling delay only governs answers that arrive without one.
        throttled = MagicMock()
        throttled.status_code = 503
        throttled.headers = {"Retry-After": "30"}
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status.return_value = None
        session = MagicMock()
        session.get.side_effect = [throttled, throttled, ok]
        with patch.object(spider.time, "sleep") as sleep:
            spider._api_get(session, "https://api.test/x", {})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [30.0, 30.0])

    def test_a_bare_throttle_backs_off_by_doubling(self):
        # No Retry-After means nothing to honour, so the local delay governs.
        throttled = MagicMock()
        throttled.status_code = 429
        throttled.headers = {}
        ok = MagicMock()
        ok.status_code = 200
        ok.raise_for_status.return_value = None
        session = MagicMock()
        session.get.side_effect = [throttled, throttled, ok]
        with patch.object(spider.time, "sleep") as sleep:
            spider._api_get(session, "https://api.test/x", {})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2.0, 4.0])

    @unittest.skipIf(spider.requests is None, "requests 未安装")
    def test_a_key_rides_on_every_request_once_it_is_configured(self):
        session = MagicMock()
        with patch.object(spider.requests, "Session", return_value=session), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", "s2-key"):
            spider._api_session()
        session.headers.__setitem__.assert_any_call("x-api-key", "s2-key")

    @unittest.skipIf(spider.requests is None, "requests 未安装")
    def test_no_key_means_no_key_header(self):
        # Anonymous access is still allowed, so an empty key must not send an
        # empty header -- the service would reject it as malformed.
        session = MagicMock()
        with patch.object(spider.requests, "Session", return_value=session), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", ""):
            spider._api_session()
        session.headers.__setitem__.assert_not_called()

    def test_a_rejected_key_is_not_reported_as_working(self):
        # A 403 means the service refused the key; reporting that as usable
        # would send the user looking for a fault on the site's side.
        response = MagicMock()
        response.status_code = 403
        session = MagicMock()
        session.get.return_value = response
        with patched("_api_session", return_value=session), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", "bad-key"):
            ok, detail = spider._check_semantic_scholar_credentials()
        self.assertFalse(ok)
        self.assertIn("key 无效", detail)

    def test_the_credential_check_exits_nonzero_when_a_route_is_blocked(self):
        args = type("Args", (), {"profile": None, "attach": None})()
        with patch.object(spider, "_check_semantic_scholar_credentials",
                          return_value=(False, "匿名被限流")), \
                patch.object(spider, "_check_session_site_credentials",
                             side_effect=AssertionError("不访问机构库")):
            self.assertEqual(spider.check_credentials(args), 1)

    def test_the_credential_check_exits_zero_when_every_route_works(self):
        args = type("Args", (), {"profile": "somewhere", "attach": None})()
        with patch.object(spider, "_check_semantic_scholar_credentials",
                          return_value=(True, "API key 请求成功")), \
                patch.object(spider, "_check_session_site_credentials",
                             side_effect=AssertionError("不访问机构库")):
            self.assertEqual(spider.check_credentials(args), 0)

    def test_the_credential_check_does_not_demand_a_keyword(self):
        # It answers a question about the account, so requiring --keyword first
        # would make the mode look like it needed one.
        with patch.object(spider, "check_credentials", return_value=0) as check:
            self.assertEqual(spider.main(["--check-credentials"]), 0)
        self.assertEqual(check.call_count, 1)

    def test_extract_does_not_emit_pdf_attachment_as_a_separate_paper(self):
        driver = MagicMock()
        driver.current_url = "https://example.test/search"
        link = MagicMock()
        link.get_attribute.return_value = "https://example.test/file.pdf"
        link.text = "PDF"
        driver.find_elements.side_effect = lambda _by, selector: [link] if selector == "a[href*='.pdf']" else []
        self.assertEqual(spider.extract(driver, "google-scholar", 5), [])

    @unittest.skipIf(spider.cv2 is None or spider.np is None, "opencv/numpy 未安装")
    def test_estimate_slider_offset_uses_alpha_mask(self):
        background = spider.np.zeros((40, 100, 3), dtype=spider.np.uint8)
        background[:, :, :] = (30, 40, 50)
        piece = spider.np.zeros((20, 20, 4), dtype=spider.np.uint8)
        piece[:, :, :3] = (180, 90, 40)
        piece[:, :, 3] = 255
        background[10:30, 57:77] = piece[:, :, :3]
        self.assertEqual(spider.estimate_slider_offset(background, piece)[0], 57)

    def test_the_same_title_is_claimed_once_per_run(self):
        # Two sites in one run share an output directory, and the disk check
        # cannot see a fetch that is still in flight: both threads used to get
        # "nothing on disk" and both downloaded the same paper.
        with patch.dict(spider._CLAIMED_TITLES, {}, clear=True):
            self.assertTrue(spider._claim_title("Deep Learning for Remote Sensing"))
            self.assertFalse(spider._claim_title("Deep Learning for Remote Sensing"))
            # Punctuation and case are the same paper.
            self.assertFalse(spider._claim_title("deep learning, for remote-sensing!"))
            self.assertTrue(spider._claim_title("A Different Paper"))

    def test_an_empty_title_is_never_treated_as_claimed(self):
        # A blank title cannot be recognised, so it must not block anything.
        with patch.dict(spider._CLAIMED_TITLES, {}, clear=True):
            self.assertTrue(spider._claim_title(""))
            self.assertTrue(spider._claim_title(""))

    def test_a_login_page_ends_the_search_box_wait_at_once(self):
        # WoS spent 44 seconds looking for a search box on a Clarivate login
        # page.  The gate check at the top of submit_search_form reads a page
        # that page_load_strategy="none" has not drawn yet, so it passed with an
        # empty body and the form wait then burned its whole budget.  The
        # classification has to happen once the page settles instead.
        driver = MagicMock()
        body = MagicMock()
        body.text = "登录以继续使用 Web of Science"
        driver.find_element.return_value = body
        driver.find_elements.return_value = []
        driver.execute_script.return_value = "complete"
        driver.current_url = "https://access.clarivate.com/login?app=wos"
        # First call is the pre-wait check (blank page), later ones are the poll.
        with patched("browser_access_gate",
                          side_effect=["", "login"]):
            started = time.monotonic()
            self.assertFalse(spider.submit_search_form(
                driver, "web-of-science", "deep learning", timeout=30))
            self.assertLess(time.monotonic() - started, 10)

    def test_verification_page_waits_for_visible_browser(self):
        driver = MagicMock()
        driver.current_url = "https://example.test/verify/slider"
        waiter = MagicMock()
        # WebDriverWait 也要按名字到处补：wait_for_verification 现在住在
        # spider.download，而它用的是 download.WebDriverWait。只补门面的话真
        # WebDriverWait 会跑起来并等满 1 秒——测试还是「过」，但什么都没验到。
        with patched("WebDriverWait", return_value=waiter):
            self.assertTrue(spider.wait_for_verification(driver, timeout=1, headed=True))
        waiter.until.assert_called_once()

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_extract_resolves_relative_result_links(self):
        driver = MagicMock()
        driver.current_url = "https://example.test/search?q=test"
        link = MagicMock()
        link.get_attribute.return_value = "/paper/42"
        link.text = "Relative paper"
        driver.find_elements.side_effect = lambda _by, selector: [link] if selector == "a.result-title" else []
        rows = spider.extract(driver, "custom", 1)
        self.assertEqual(rows[0]["url"], "https://example.test/paper/42")

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_browser_page_error_reports_chromium_network_failure(self):
        driver = MagicMock()
        body = MagicMock()
        body.text = "s.wanfangdata.cn ERR_CONNECTION_CLOSED"
        driver.find_element.return_value = body
        self.assertEqual(spider.browser_page_error(driver), "ERR_CONNECTION_CLOSED")

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_browser_page_error_knows_the_code_google_scholar_actually_gives(self):
        # ERR_TIMED_OUT was on the list; ERR_CONNECTION_TIMED_OUT, which is what
        # the browser really prints, was not -- so the error page counted as a
        # loaded page and the site was reported as not having the paper.
        driver = MagicMock()
        body = MagicMock()
        body.text = ("嗯… 无法访问此页面\nscholar.google.com 响应时间太长\n"
                     "请尝试：\n检查连接\n检查代理和防火墙\nERR_CONNECTION_TIMED_OUT")
        driver.find_element.return_value = body
        self.assertTrue(spider.browser_page_error(driver))

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_a_code_never_seen_before_is_still_recognised(self):
        driver = MagicMock()
        body = MagicMock()
        body.text = "ERR_QUIC_PROTOCOL_ERROR"
        driver.find_element.return_value = body
        self.assertEqual(spider.browser_page_error(driver), "ERR_QUIC_PROTOCOL_ERROR")

    def test_a_login_wall_never_counts_as_a_rendered_result_page(self):
        # Measured with a profile that was not signed in: scopus stops on
        # id.elsevier.com/authorization.oauth2 and web-of-science on
        # access.clarivate.com/login.  Both settle to readyState "complete"
        # with no result link at all, so the settle branch called them a hit
        # and the caller then blamed the site for having no results.
        driver = MagicMock()
        body = MagicMock()
        body.text = "登录以继续使用 Web of Science"
        driver.find_element.return_value = body
        driver.find_elements.return_value = []
        driver.execute_script.return_value = "complete"
        driver.current_url = "https://access.clarivate.com/login?app=wos"
        self.assertFalse(spider.wait_for_site_results(driver, "web-of-science", timeout=3))

    def test_an_empty_result_page_is_still_a_result_page(self):
        # The other side of the same coin: a site that genuinely found nothing
        # must keep returning True, or every empty search turns into a login wall.
        driver = MagicMock()
        body = MagicMock()
        body.text = "0 results found for deep learning"
        driver.find_element.return_value = body
        driver.find_elements.return_value = []
        driver.execute_script.return_value = "complete"
        driver.current_url = "https://example.test/search?q=deep+learning"
        self.assertTrue(spider.wait_for_site_results(driver, "web-of-science", timeout=3))

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_a_waf_page_is_not_a_rendered_result_page(self):
        # Measured against a headless run: cqvip answers its search URL with 412
        # and 178 characters of text, scopus with a Cloudflare interstitial.
        # Neither carries an ERR_ code, so both were read as loaded pages.
        driver = MagicMock()
        body = MagicMock()
        body.text = "412 Precondition Failed"
        driver.find_element.return_value = body
        self.assertEqual(spider.browser_page_error(driver), "412 Precondition Failed")
        body.text = ("Sorry, you have been blocked\n"
                     "You are unable to access scopus.com\n"
                     "Cloudflare Ray ID: a401d51c0a5604df")
        self.assertTrue(spider.browser_page_error(driver))

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_a_debug_dump_is_written_under_its_own_directory(self):
        # The CNKI failure snapshots used to be written to the bare filename,
        # which put them in the current directory -- the workspace root.  Every
        # failing run scattered cnki_debug_*.html and cnki_debug_*.txt there.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "debug"
            with patched("_DEBUG_DIR", target):
                spider.debug_dump("cnki_debug_source.html", "<html>")
            self.assertEqual(
                (target / "cnki_debug_source.html").read_text(encoding="utf-8"),
                "<html>",
            )
            self.assertFalse((Path(tmp) / "cnki_debug_source.html").exists())

    def test_a_debug_dump_never_breaks_the_run(self):
        # It only ever runs on a failure path, so it must not raise on its own.
        with patched("_DEBUG_DIR") as directory:
            directory.mkdir.side_effect = OSError("no such place")
            spider.debug_dump("cnki_debug_source.html", "<html>")

    def test_a_blocked_page_never_counts_as_ready(self):
        # The settle branch only asked for readyState, and a WAF page reaches
        # "complete" like any other: the caller then reported "the site has no
        # more results" for a site that had answered 178 bytes of 412.
        driver = MagicMock()
        body = MagicMock()
        body.text = "412 Precondition Failed"
        driver.find_element.return_value = body
        driver.find_elements.return_value = []
        driver.execute_script.return_value = "complete"
        self.assertFalse(spider.wait_for_site_results(driver, "cqvip", timeout=1))

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_an_article_about_network_errors_is_not_an_error_page(self):
        # The shape match only runs on a short page: a real article that happens
        # to mention ERR_ codes must not be written off as unreachable.
        driver = MagicMock()
        body = MagicMock()
        body.text = "引言 " + "本文讨论 ERR_CONNECTION_RESET 的成因。" * 200
        driver.find_element.return_value = body
        self.assertEqual(spider.browser_page_error(driver), "ERR_CONNECTION_RESET")
        body.text = "引言 " + "本文讨论 E R R 的成因。" * 400
        self.assertEqual(spider.browser_page_error(driver), "")

    @unittest.skipIf(False, "")  # selenium 现为必备依赖，Mock 测试不再跳过
    def test_attach_failure_explains_how_to_start_edge_debugging(self):
        with patch.object(spider.webdriver, "Edge", side_effect=spider.WebDriverException("not reachable")):
            with self.assertRaisesRegex(RuntimeError, "无法连接 Edge 调试端口"):
                spider.make_driver(Path("."), headless=False, attach="127.0.0.1:9222")


if __name__ == "__main__":
    unittest.main()

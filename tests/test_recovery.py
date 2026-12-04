"""A site that will not hand over a file must not end the run.

Recovery has two independent routes -- re-find the paper on a fallback site,
then try a legal open-access copy -- and both are title-checked, because a
wrong full text is worse than none.
"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from patch_helpers import patched

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


from spider import academic_spider as spider


def _args(**overrides):
    """A stand-in for the parsed CLI args, carrying only what recovery reads."""
    base = {
        "fallback_sites": ("cnki", "google-scholar"),
        "fallback_limit": 3,
        "oa_fallback": True,
        "verify_timeout": 1,
        "result_timeout": 1,
        "download_timeout": 1,
        "headless": True,
    }
    base.update(overrides)
    return type("Args", (), base)()


def _row(title, **extra):
    row = {
        "title": title,
        "url": "https://s.wanfangdata.com.cn/paper?q=x",
        "status": "found",
        "site": "wanfang",
    }
    row.update(extra)
    return row


class _FakeElement:
    """Stands in for a located element whose text is read for error markers."""

    text = ""


class _FakeDriver:
    """Records the URLs fallback_download navigates to."""

    def __init__(self):
        self.visited = []
        self.window_handles = ["handle"]

    def get(self, url):
        self.visited.append(url)

    def find_element(self, by, value):
        # browser_page_error() reads the body text to spot a Chromium network
        # error page.  This fake is a page that loaded.
        return _FakeElement()


class TitleMatchTests(unittest.TestCase):
    def test_same_latin_title_matches(self):
        self.assertTrue(spider._title_matches("Deep Learning", "Deep learning"))

    def test_different_latin_title_does_not_match(self):
        self.assertFalse(spider._title_matches(
            "Deep Learning", "Deep Reinforcement Learning for Robots"))

    def test_chinese_titles_are_compared_as_bigrams(self):
        self.assertTrue(spider._title_matches("卷积神经网络研究综述", "卷积神经网络研究综述"))

    def test_neighbouring_chinese_titles_stay_apart(self):
        self.assertFalse(spider._title_matches(
            "卷积神经网络研究综述", "图像分类的深度卷积神经网络模型综述"))

    def test_empty_input_never_matches(self):
        self.assertFalse(spider._title_matches("", "Deep Learning"))
        self.assertFalse(spider._title_matches("Deep Learning", ""))


class FallbackTargetTests(unittest.TestCase):
    def test_chinese_title_leads_with_cnki(self):
        self.assertEqual(spider._fallback_targets("人工智能综述", ("cnki", "google-scholar")),
                         ("cnki", "google-scholar"))

    def test_latin_title_skips_cnki(self):
        self.assertEqual(spider._fallback_targets("Deep Learning", ("cnki", "google-scholar")),
                         ("google-scholar",))

    def test_unknown_sites_are_dropped(self):
        self.assertEqual(spider._fallback_targets("Deep Learning", ("cnki", "nowhere")), ())

    def test_the_site_that_just_failed_is_dropped(self):
        self.assertEqual(
            spider._fallback_targets("人工智能综述", ("cnki", "google-scholar"), "cnki"),
            ("google-scholar",))

    def test_origin_does_not_put_cnki_back_for_a_latin_title(self):
        self.assertEqual(
            spider._fallback_targets("Deep Learning", ("cnki", "google-scholar"), "wanfang"),
            ("google-scholar",))


class FallbackDownloadTests(unittest.TestCase):
    def setUp(self):
        # 这一组测的是**浏览器回退腿**。它上游还有两条真发 HTTP 的路：
        #   openalex_recover    —— OpenAlex 的 API 腿，排在浏览器腿之前
        #   open_access_download —— 开放获取腿
        # 两条都按 oa_fallback / _api_session 的默认值真的会跑，而 `_args()` 的
        # oa_fallback 默认 True。不 stub 的话每个英文标题都真去问一次，实测一条
        # 用例 482 秒、整个类 963 秒，且随网络状况时快时慢。
        #
        # 这个洞一直存在，只是先前被「patched 给每个模块各建一个 mock」的 bug 盖住
        # 了——那个 bug 让代码拿到一个没配置的 MagicMock，于是提前走了不可达分支。
        # 修好 mock 之后它才露出来。测这两条路的是 OpenAccessTests 与 test_expansion。
        self.enterContext(patched("openalex_recover", return_value=None))
        self.enterContext(patched("open_access_download", return_value=[]))

    def test_disabled_when_no_sites_are_configured(self):
        driver = _FakeDriver()
        self.assertEqual(spider.fallback_download(driver, [_row("x")],
                                                  _args(fallback_sites=()), Path(".")), [])
        self.assertEqual(driver.visited, [])

    def test_a_site_that_never_loads_is_not_retried_for_every_later_paper(self):
        # Measured live: google-scholar answered every title with
        # ERR_CONNECTION_TIMED_OUT after 21 seconds.  A network failure is not a
        # statement about the paper, so it is remembered for the rest of the run
        # -- otherwise the next papers pay the same 21 seconds for the same
        # answer.
        driver = _FakeDriver()
        args = _args(fallback_sites=("google-scholar",))
        with patched("wait_for_verification", return_value=True), \
                mock.patch.object(spider, "wait_for_site_results", return_value=False), \
                patched("browser_page_error",
                                  return_value="ERR_CONNECTION_TIMED_OUT"):
            rows = [_row("Deep Learning"), _row("Neural Networks")]
            self.assertEqual(spider.fallback_download(driver, rows, args, Path(".")), [])
        # One navigation for the first paper, none for the second.
        self.assertEqual(len(driver.visited), 1)
        self.assertIn("google-scholar", args.unreachable_sites)

    def test_a_site_without_the_paper_is_still_asked_for_the_next_title(self):
        # An empty result page may simply mean this site does not carry the
        # paper, so it must NOT trip the run-long skip.
        driver = _FakeDriver()
        args = _args(fallback_sites=("google-scholar",))
        with patched("wait_for_verification", return_value=True), \
                mock.patch.object(spider, "wait_for_site_results", return_value=False), \
                patched("browser_page_error", return_value=""):
            rows = [_row("Deep Learning"), _row("Neural Networks")]
            self.assertEqual(spider.fallback_download(driver, rows, args, Path(".")), [])
        self.assertEqual(len(driver.visited), 2)
        self.assertEqual(getattr(args, "unreachable_sites", None), set())

    def test_a_different_paper_is_not_downloaded(self):
        driver = _FakeDriver()
        args = _args()
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=True), \
                patched("apply_cnki_ranking", return_value=True), \
                patched("apply_cnki_search_type", return_value=True), \
                mock.patch.object(spider, "wait_for_site_results", return_value=True), \
                mock.patch.object(spider, "extract",
                                  return_value=[{"title": "图像分类的深度卷积神经网络模型综述",
                                                 "url": "u", "site": "cnki"}]), \
                patched("download_cnki_rows") as clicked:
            row = _row("卷积神经网络研究综述")
            self.assertEqual(spider.fallback_download(driver, [row], args, Path(".")), [])
            clicked.assert_not_called()
        self.assertNotIn("fallback_site", row)

    def test_a_cnki_table_that_never_renders_is_not_read(self):
        # CNKI's result table is the only evidence that the search finished, so a
        # table that never appears must end the attempt instead of being parsed
        # as an empty result set.  Fallback is pinned to cnki here so that the
        # assertion is about cnki and not about the next site in the order.
        driver = _FakeDriver()
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=False), \
                mock.patch.object(spider, "wait_for_site_results", return_value=True), \
                mock.patch.object(spider, "extract") as parsed, \
                patched("download_cnki_rows") as clicked:
            row = _row("卷积神经网络研究综述")
            self.assertEqual(
                spider.fallback_download(driver, [row], _args(fallback_sites=("cnki",)),
                                         Path(".")), [])
            parsed.assert_not_called()
            clicked.assert_not_called()

    def test_a_matching_paper_is_downloaded_and_recorded(self):
        driver = _FakeDriver()
        args = _args()
        match = {"title": "卷积神经网络研究综述", "url": "https://kns.cnki.net/x",
                 "pdf_path": "papers/x.pdf"}
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=True), \
                patched("apply_cnki_ranking", return_value=True), \
                patched("apply_cnki_search_type", return_value=True), \
                mock.patch.object(spider, "wait_for_site_results", return_value=True), \
                mock.patch.object(spider, "extract", return_value=[match]), \
                patched("download_cnki_rows", return_value=1):
            row = _row("卷积神经网络研究综述")
            recovered = spider.fallback_download(driver, [row], args, Path("."))
        self.assertEqual(len(recovered), 1)
        self.assertEqual(row["status"], "fallback")
        self.assertEqual(row["fallback_site"], "cnki")
        self.assertEqual(row["fallback_path"], "papers/x.pdf")
        self.assertIn("cnki.net", driver.visited[0])

    def test_the_paywalled_site_is_not_asked_again(self):
        # Wanfang paywalls the paper; a fallback to cnki may help, but cnki
        # paywalling it must not send the search back to cnki for a second slider.
        driver = _FakeDriver()
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=True), \
                patched("apply_cnki_ranking", return_value=True), \
                patched("apply_cnki_search_type", return_value=True), \
                mock.patch.object(spider, "extract", return_value=[]):
            spider.fallback_download(driver, [_row("卷积神经网络研究综述", site="cnki")],
                                     _args(), Path("."))
        self.assertEqual(len(driver.visited), 1)
        self.assertIn("scholar.google", driver.visited[0])

    def test_already_downloaded_rows_are_left_alone(self):
        driver = _FakeDriver()
        row = _row("卷积神经网络研究综述", status="downloaded")
        self.assertEqual(spider.fallback_download(driver, [row], _args(), Path(".")), [])
        self.assertEqual(driver.visited, [])

    def test_a_zero_limit_means_every_unfinished_paper(self):
        # The default has to cover a whole batch: a cap that silently drops most
        # of it looks like the recovery route simply does not work.
        driver = _FakeDriver()
        rows = [_row(f"人工智能综述{index}", url=f"u{index}") for index in range(4)]
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=True), \
                patched("apply_cnki_ranking", return_value=True), \
                patched("apply_cnki_search_type", return_value=True), \
                mock.patch.object(spider, "wait_for_site_results", return_value=True), \
                mock.patch.object(spider, "extract", return_value=[]):
            spider.fallback_download(driver, rows, _args(fallback_limit=0), Path("."))
        # Two sites per row: cnki first, then google-scholar after the miss.
        self.assertEqual(len(driver.visited), 8)

    def test_a_closed_browser_stops_the_fallback(self):
        # A dead session answers every call with the same stack trace, so the
        # liveness probe catches it before the first navigation, not after
        # repeating it once per paper per site.
        class _DeadDriver:
            def __init__(self):
                self.calls = 0

            @property
            def window_handles(self):
                self.calls += 1
                raise spider.WebDriverException(
                    "Message: invalid session id: session deleted")

            def get(self, url):
                self.calls += 1
                raise spider.WebDriverException(
                    "Message: no such window: target window already closed")

        driver = _DeadDriver()
        rows = [_row(f"人工智能综述{index}", url=f"u{index}") for index in range(3)]
        with patched("wait_for_verification", return_value=True):
            recovered = spider.fallback_download(driver, rows, _args(), Path("."))
        self.assertEqual(recovered, [])
        self.assertEqual(driver.calls, 1)

    def test_a_window_that_dies_mid_fallback_stops_the_rest(self):
        # The probe said yes and the window closed anyway: the navigation fails
        # once and the remaining papers are skipped rather than all retried.
        class _DyingDriver:
            def __init__(self):
                self.calls = 0

            @property
            def window_handles(self):
                return ["handle"]

            def get(self, url):
                self.calls += 1
                raise spider.WebDriverException(
                    "Message: no such window: target window already closed")

        driver = _DyingDriver()
        rows = [_row(f"人工智能综述{index}", url=f"u{index}") for index in range(3)]
        with patched("wait_for_verification", return_value=True):
            recovered = spider.fallback_download(driver, rows, _args(), Path("."))
        self.assertEqual(recovered, [])
        self.assertEqual(driver.calls, 1)


class OpenAccessTests(unittest.TestCase):
    def test_disabled_by_flag(self):
        self.assertEqual(spider.open_access_download([_row("Deep Learning")],
                                                     _args(oa_fallback=False), Path(".")), [])

    def test_chinese_titles_are_skipped_without_a_request(self):
        with patched("_api_session") as session:
            self.assertEqual(spider.resolve_open_access("人工智能综述"), "")
            session.assert_not_called()

    def test_a_hit_whose_title_differs_is_refused(self):
        session = object()
        with patched("_api_get") as get:
            get.return_value.json.return_value = {
                "title": "Deep Reinforcement Learning for Robots",
                "open_access": {"is_oa": True, "oa_url": "https://example.org/wrong.pdf"},
            }
            self.assertEqual(spider.resolve_open_access("Deep Learning", "10.1/x", session), "")

    def test_a_matching_open_access_hit_is_used(self):
        session = object()
        with patched("_api_get") as get:
            get.return_value.json.return_value = {
                "title": "Deep Learning",
                "open_access": {"is_oa": True, "oa_url": "https://example.org/right.pdf"},
            }
            self.assertEqual(spider.resolve_open_access("Deep Learning", "10.1/x", session),
                             "https://example.org/right.pdf")

    def test_a_closed_access_hit_is_refused(self):
        session = object()
        with patched("_api_get") as get:
            get.return_value.json.return_value = {
                "title": "Deep Learning",
                "open_access": {"is_oa": False, "oa_url": ""},
            }
            self.assertEqual(spider.resolve_open_access("Deep Learning", "10.1/x", session), "")

    def test_a_saved_copy_is_recorded_on_the_row(self):
        row = _row("Deep Learning")
        args = _args()
        with patched("_api_session", return_value=object()), \
                patched("resolve_open_access",
                                  return_value="https://example.org/oa.pdf"), \
                patched("download_pdf",
                                  return_value={"status": "downloaded",
                                                "pdf_path": "papers/oa.pdf"}):
            recovered = spider.open_access_download([row], args, Path("."))
        self.assertEqual(len(recovered), 1)
        self.assertEqual(row["status"], "open-access")
        self.assertEqual(row["open_access_url"], "https://example.org/oa.pdf")
        self.assertEqual(row["open_access_path"], "papers/oa.pdf")

    def test_the_fallback_budget_does_not_cap_open_access(self):
        # One API lookup per paper is cheap next to a browser round trip, so every
        # unfinished row gets a chance even when the site fallback is capped.
        rows = [_row(f"Deep Learning {index}") for index in range(5)]
        with patched("_api_session", return_value=object()), \
                patched("resolve_open_access", return_value="") as looked:
            spider.open_access_download(rows, _args(fallback_limit=1), Path("."))
        self.assertEqual(looked.call_count, 5)

    def test_a_failed_download_leaves_the_row_unfinished(self):
        row = _row("Deep Learning")
        with patched("_api_session", return_value=object()), \
                patched("resolve_open_access",
                                  return_value="https://example.org/oa.pdf"), \
                patched("download_pdf",
                                  return_value={"status": "failed", "pdf_path": ""}):
            recovered = spider.open_access_download([row], _args(), Path("."))
        self.assertEqual(recovered, [])
        self.assertNotEqual(row["status"], "open-access")


class RecoverUnfinishedTests(unittest.TestCase):
    def test_counts_nothing_when_both_routes_come_up_empty(self):
        with mock.patch.object(spider, "fallback_download", return_value=[]), \
                patched("open_access_download", return_value=[]):
            self.assertEqual(
                spider.recover_unfinished(_FakeDriver(), [_row("x")], _args(), Path("."),
                                          "wanfang", "人工智能"), 0)

    def test_persists_and_counts_the_recovered_rows(self):
        found = [{"title": "Deep Learning", "site": "google-scholar"}]
        with mock.patch.object(spider, "fallback_download", return_value=[]), \
                patched("open_access_download", return_value=found), \
                mock.patch.object(spider, "persist_rows") as persisted:
            count = spider.recover_unfinished(_FakeDriver(), [_row("Deep Learning")], _args(),
                                              Path("."), "wanfang", "人工智能")
        self.assertEqual(count, 1)
        persisted.assert_called_once()
        self.assertEqual(persisted.call_args[0][0], found)


class RescueIsNotAMissingPaperTests(unittest.TestCase):
    """A paper the recovery routes saved is not an unfinished paper."""

    def test_a_rescued_paper_is_not_reported_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            rows = [_row("回退救回的论文", status="fallback"),
                    _row("开放获取救回的论文", status="open-access"),
                    _row("真的没拿到", status="found")]
            missing = spider.record_outcomes(rows, output, "wanfang", "人工智能")
            written = (output / spider.UNFINISHED_FILE).read_text(
                encoding="utf-8").splitlines()
        self.assertEqual(missing, 1)
        self.assertEqual(len(written), 1)
        self.assertIn("真的没拿到", written[0])

    def test_a_rescued_paper_is_not_looked_up_again(self):
        rows = [_row("回退救回的论文", status="fallback"),
                _row("开放获取救回的论文", status="open-access")]

        class _Driver:
            def __init__(self):
                self.visited = []

            def get(self, url):
                self.visited.append(url)

        driver = _Driver()
        self.assertEqual(spider.fallback_download(driver, rows, _args(), Path(".")), [])
        self.assertEqual(driver.visited, [])
        with patched("resolve_open_access") as called:
            self.assertEqual(spider.open_access_download(rows, _args(), Path(".")), [])
        called.assert_not_called()


class CnkiSearchTypeTests(unittest.TestCase):
    """A title lookup must not be answered by CNKI's topic default."""

    def _pair(self):
        trigger = mock.MagicMock()
        trigger.text = "主题"
        trigger.is_displayed.return_value = True
        option = mock.MagicMock()
        option.text = "篇名"
        option.is_displayed.return_value = True
        return trigger, option

    def test_the_title_field_is_selected_with_real_clicks(self):
        # A .click() from JS reports success and changes nothing on this control.
        trigger, option = self._pair()
        driver = mock.MagicMock()

        def find(by, selector):
            return [trigger] if selector == "div.sort-default" else [option]

        driver.find_elements.side_effect = find
        with patched("wait_for_cnki_results", return_value=True):
            self.assertTrue(spider.apply_cnki_search_type(driver))
        trigger.click.assert_called_once_with()
        option.click.assert_called_once_with()

    def test_a_page_without_the_dropdown_is_left_alone(self):
        driver = mock.MagicMock()
        driver.find_elements.return_value = []
        self.assertFalse(spider.apply_cnki_search_type(driver))

    def test_the_fallback_switches_the_search_type(self):
        driver = mock.MagicMock()
        with patched("wait_for_verification", return_value=True), \
                patched("wait_for_cnki_results", return_value=True), \
                patched("apply_cnki_ranking", return_value=True), \
                mock.patch.object(spider, "extract", return_value=[]), \
                patched("apply_cnki_search_type") as switched:
            spider.fallback_download(driver, [_row("卷积神经网络研究综述")], _args(), Path("."))
        switched.assert_called_once()


class CnkiOrderTests(unittest.TestCase):
    """extract_cnki re-ranks by citations; the fallback lookup must opt out."""

    def _driver(self):
        driver = mock.MagicMock()
        driver.find_elements.return_value = [object()]
        return driver

    def _rows(self):
        # A page-ordered pair whose citation order is the reverse: exactly the
        # shape that hides a plain paper behind a highly cited neighbour.
        return [{"url": "page-first", "_rank": 1, "title": "卷积神经网络研究综述",
                 "citation_count": 3},
                {"url": "page-second", "_rank": 900, "title": "基于卷积神经网络的图像分类深度学习模型综述",
                 "citation_count": 208}]

    def _extract(self, sort):
        def fill(table_rows, rows):
            rows.extend(dict(row) for row in self._rows())
            return True
        with patched("_read_cnki_rows", side_effect=fill):
            return spider.extract_cnki(self._driver(), 5, sort)

    def test_the_main_crawl_gets_citation_order(self):
        self.assertEqual([row["title"] for row in self._extract(True)],
                         ["基于卷积神经网络的图像分类深度学习模型综述", "卷积神经网络研究综述"])

    def test_the_fallback_lookup_keeps_the_page_order(self):
        self.assertEqual([row["title"] for row in self._extract(False)],
                         ["卷积神经网络研究综述", "基于卷积神经网络的图像分类深度学习模型综述"])

    def test_extract_passes_the_flag_through_to_cnki(self):
        driver = self._driver()
        found = [{"url": "https://kns.cnki.net/x", "title": "卷积神经网络研究综述"}]
        with patched("extract_cnki", return_value=found) as called:
            self.assertEqual(spider.extract(driver, "cnki", 5, False), found)
        called.assert_called_once_with(driver, 5, False)


if __name__ == "__main__":
    unittest.main()

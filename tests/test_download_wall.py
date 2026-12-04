"""The download wall probe must name a paywall instead of hiding it."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from spider import academic_spider as spider


class _SwitchTo:
    def __init__(self, driver):
        self._driver = driver

    def window(self, handle):
        self._driver.current_url = self._driver.urls[handle]


class _FakeDriver:
    """Minimal stand-in exposing only what download_wall() touches."""

    def __init__(self, urls):
        self.urls = urls
        self.window_handles = list(urls)
        self.switch_to = _SwitchTo(self)
        self.current_url = urls[self.window_handles[0]]


class DownloadWallTests(unittest.TestCase):
    def test_names_the_transaction_page(self):
        driver = _FakeDriver({
            "main": "https://s.wanfangdata.com.cn/paper?q=x",
            "detail": "https://d.wanfangdata.com.cn/periodical/dqwlxb202607001",
            "pay": "https://my.wanfangdata.com.cn/user/transaction?webTransactionRequest=abc",
        })
        self.assertIn("付费", spider.download_wall(driver, "main"))

    def test_names_the_institution_login(self):
        driver = _FakeDriver({
            "main": "https://www.scopus.com/results",
            "auth": "https://id.elsevier.com/as/authorization.oauth2?state=forceLogin",
        })
        self.assertIn("登录", spider.download_wall(driver, "main"))

    def test_returns_empty_when_no_wall_is_present(self):
        driver = _FakeDriver({
            "main": "https://s.wanfangdata.com.cn/paper?q=x",
            "detail": "https://d.wanfangdata.com.cn/periodical/dqwlxb202607001",
        })
        self.assertEqual(spider.download_wall(driver, "main"), "")

    def test_restores_the_result_tab(self):
        driver = _FakeDriver({
            "main": "https://s.wanfangdata.com.cn/paper?q=x",
            "pay": "https://my.wanfangdata.com.cn/user/transaction?x=1",
        })
        spider.download_wall(driver, "main")
        self.assertEqual(driver.current_url, driver.urls["main"])


class SiteDownloadSelectorTests(unittest.TestCase):
    """Every detail-page site must declare the control it will click."""

    def test_every_detail_site_has_a_selector(self):
        for site in sorted(spider.DETAIL_DOWNLOAD_SITES - {"cnki"}):
            with self.subTest(site=site):
                self.assertTrue(spider.SITE_DOWNLOAD_SELECTORS.get(site))

    def test_unknown_site_falls_back_to_the_generic_probe(self):
        self.assertEqual(spider.SITE_DOWNLOAD_SELECTORS.get("arxiv", ()), ())


if __name__ == "__main__":
    unittest.main()

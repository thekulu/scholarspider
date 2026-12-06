"""Exercise the two institutional browser fixtures with local test data."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_sites import SCOPUS_TITLE, SESSION_COOKIE, WOS_TITLE, FakeSites

from spider import academic_spider as spider


class _BrowserCase(unittest.TestCase):
    """Shared setup for the two sites that need a real browser."""

    site = ""
    result_title = ""

    @classmethod
    def setUpClass(cls):
        if not os.environ.get("SPIDER_BROWSER_TESTS"):
            raise unittest.SkipTest("设 SPIDER_BROWSER_TESTS=1 才跑（要开浏览器）")

    def _driver(self, tmp, fake):
        driver = spider.make_driver(Path(tmp), headless=True, attach=None)
        self.addCleanup(driver.quit)
        # Land on the fixture host first: a cookie can only be set for a
        # domain the browser has already visited.
        driver.get(fake.base + "/login")
        return driver

    def _sign_in(self, driver, fake):
        driver.get(fake.base + "/login")
        driver.add_cookie({"name": SESSION_COOKIE.split("=")[0],
                           "value": SESSION_COOKIE.split("=")[1],
                           "domain": "127.0.0.1"})
        return driver


class WebOfScienceFixtureTests(_BrowserCase):
    site = "web-of-science"
    result_title = WOS_TITLE

    def test_the_login_page_is_reported_as_a_login_page(self):
        with FakeSites() as fake, tempfile.TemporaryDirectory() as tmp:
            with patch.dict(spider.SITES,
                            {self.site: fake.url("/wos/woscc/basic-search")}):
                driver = self._driver(tmp, fake)
                driver.get(spider.SITES[self.site])
                self.assertFalse(spider.wait_for_site_results(
                    driver, self.site, timeout=6))
                self.assertEqual(spider.browser_access_gate(driver, self.site), "login")

    def test_a_signed_in_page_yields_a_row(self):
        with FakeSites() as fake, tempfile.TemporaryDirectory() as tmp:
            with patch.dict(spider.SITES,
                            {self.site: fake.url("/wos/woscc/basic-search")}):
                driver = self._sign_in(self._driver(tmp, fake), fake)
                driver.get(spider.SITES[self.site])
                self.assertTrue(spider.wait_for_site_results(
                    driver, self.site, timeout=6))
                self.assertEqual(spider.browser_access_gate(driver, self.site), "")
                rows = spider.extract(driver, self.site, 5, sort=False)
        self.assertEqual([row["title"] for row in rows], [self.result_title])
        self.assertIn("Zhang", rows[0]["authors"])
        self.assertEqual(rows[0]["citation_count"], 42)


class ScopusFixtureTests(_BrowserCase):
    site = "scopus"
    result_title = SCOPUS_TITLE

    def test_the_login_page_is_reported_as_a_login_page(self):
        with FakeSites() as fake, tempfile.TemporaryDirectory() as tmp:
            with patch.dict(spider.SITES,
                            {self.site: fake.url("/scopus/results")}):
                driver = self._driver(tmp, fake)
                driver.get(spider.SITES[self.site])
                self.assertFalse(spider.wait_for_site_results(
                    driver, self.site, timeout=6))
                self.assertEqual(spider.browser_access_gate(driver, self.site), "login")

    def test_a_signed_in_page_yields_a_row(self):
        with FakeSites() as fake, tempfile.TemporaryDirectory() as tmp:
            with patch.dict(spider.SITES,
                            {self.site: fake.url("/scopus/results")}):
                driver = self._sign_in(self._driver(tmp, fake), fake)
                driver.get(spider.SITES[self.site])
                self.assertTrue(spider.wait_for_site_results(
                    driver, self.site, timeout=6))
                rows = spider.extract(driver, self.site, 5, sort=False)
        self.assertEqual([row["title"] for row in rows], [self.result_title])
        self.assertEqual(rows[0]["citation_count"], 7)


if __name__ == "__main__":
    unittest.main()

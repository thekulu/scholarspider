"""What the crawling code does once the credentials are actually in place.

The three credential-gated sites answer "0 条候选结果" on a machine without an
entitlement, whichever side is at fault, so none of this could previously be
exercised at all.  These tests put a local server in their place and drive the
same functions a real run drives -- see ``tests/fake_sites.py`` for what such a
run does and does not prove.

The Semantic Scholar leg is plain HTTP and always runs.  The two session sites
genuinely need a browser to render and read a page, so those are opt-in: set
``SPIDER_BROWSER_TESTS=1`` (they open a headless Edge; a few seconds each).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_sites import S2_TITLE, SCOPUS_TITLE, SESSION_COOKIE, WOS_TITLE, FakeSites
from patch_helpers import patched

from spider import academic_spider as spider


class SemanticScholarLegTests(unittest.TestCase):
    """No browser: this leg is one HTTP request."""

    def test_a_configured_key_reaches_the_service_and_rows_come_back(self):
        with FakeSites() as fake, \
                patched("SEMANTIC_SCHOLAR_SEARCH_URL",
                             fake.url("/s2/graph/v1/paper/search")), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", "s2-secret"):
            rows = spider._parse_semantic_scholar_rows("attention", 1)
        # Assert on the header the server actually received, not on the
        # client's own account of what it sent.
        self.assertEqual(fake.api_key_headers(), ["s2-secret"])
        self.assertEqual(rows[0]["title"], S2_TITLE)
        self.assertEqual(rows[0]["authors"], "Vaswani, Ashish")
        self.assertEqual(rows[0]["citation_count"], 100000)

    def test_without_a_key_no_key_header_is_sent(self):
        with FakeSites() as fake, \
                patched("SEMANTIC_SCHOLAR_SEARCH_URL",
                             fake.url("/s2/graph/v1/paper/search")), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", ""):
            rows = spider._parse_semantic_scholar_rows("attention", 1)
        self.assertEqual(fake.api_key_headers(), [""])
        self.assertEqual(rows[0]["title"], S2_TITLE)

    def test_the_key_also_rides_on_the_credential_self_check(self):
        with FakeSites() as fake, \
                patched("SEMANTIC_SCHOLAR_SEARCH_URL",
                             fake.url("/s2/graph/v1/paper/search")), \
                patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", "s2-secret"):
            ok, detail = spider._check_semantic_scholar_credentials()
        self.assertTrue(ok, detail)
        self.assertIn("API key", detail)
        self.assertEqual(fake.api_key_headers(), ["s2-secret"])

    def test_a_429_is_reported_rather_than_swallowed(self):
        # The fixture never throttles, so this drives the checker against a
        # response the service really does send to anonymous bursts.
        with patch.object(spider.runtime, "SEMANTIC_SCHOLAR_API_KEY", ""):
            with patch.object(spider.requests.Session, "get") as get:
                response = get.return_value
                response.status_code = 429
                ok, detail = spider._check_semantic_scholar_credentials()
        self.assertFalse(ok)
        self.assertIn("429", detail)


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

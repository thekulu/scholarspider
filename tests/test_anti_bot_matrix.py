"""Every anti-bot and error page, classified against real rendered DOM.

The existing unit tests set a ``MagicMock``'s ``body.text`` by hand, which
proves the matching logic and nothing else.  These serve the same pages over
HTTP and let Edge render them, which proves the same conclusion about markup a
browser actually produced -- a page whose wording only appears after
JavaScript runs, or that sits in an attribute rather than in text, would pass
the mock and fail here.

The three classifications under test are the ones the crawl's decisions are
built on:

  * ``browser_page_error`` -- the browser never reached the site, so the run
    must not report "the site has no such paper";
  * ``browser_access_gate`` -- the site is reachable but gated, so the run must
    say which gate rather than printing "0 rows";
  * ``wait_for_site_results`` -- neither of the above is a rendered result page.

Requires a browser: set ``SPIDER_BROWSER_TESTS=1``.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_sites import WALL_KINDS, FakeSites

from spider import academic_spider as spider


@unittest.skipUnless(os.environ.get("SPIDER_BROWSER_TESTS"),
                     "设 SPIDER_BROWSER_TESTS=1 才跑（要开浏览器）")
@unittest.skipIf(False, "")  # selenium 现为必备依赖
class AntiBotPageTests(unittest.TestCase):
    """One case per page shape, driven through a real browser."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.driver = spider.make_driver(Path(cls._tmp.name), headless=True,
                                        attach=None)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.driver.quit()
        finally:
            cls._tmp.cleanup()

    def _load(self, fake, kind):
        self.driver.get(fake.url(f"/wall/{kind}"))
        # 必须显式等渲染完。`make_driver` 设了 page_load_strategy="none"，`get`
        # 在页面存在之前就返回——不等就是在赌渲染速度。实测在容器里稳定读到空
        # body，于是 browser_page_error 和 browser_access_gate 双双返回 ''。
        #
        # 生产代码里没有这个竞态：gate 是在轮询内部被调用的，那时页面早就画好了。
        # 所以这是测试的锅，不是被它测的那两个函数的锅。
        spider.WebDriverWait(self.driver, 10, poll_frequency=0.1).until(
            lambda d: d.execute_script("return document.readyState") == "complete"
            and (d.execute_script(
                "return document.body ? document.body.innerText.length : 0") or 0) > 0)

    def test_every_page_is_classified_the_way_the_crawl_assumes(self):
        with FakeSites() as fake:
            for kind, spec in WALL_KINDS.items():
                with self.subTest(kind=kind):
                    self._load(fake, kind)
                    error = spider.browser_page_error(self.driver)
                    gate = spider.browser_access_gate(self.driver, "web-of-science")
                    if spec["error"] is True:
                        self.assertTrue(error, f"{kind} 应被认成错误页")
                    elif spec["error"]:
                        self.assertEqual(error, spec["error"], kind)
                    else:
                        self.assertEqual(error, "", f"{kind} 不是错误页")
                    self.assertEqual(gate, spec["gate"], kind)

    def test_no_wall_page_is_ever_read_as_a_rendered_result_page(self):
        # This is the bug the whole classification exists for: a page that
        # loads fine, has no results, and used to be reported as "the site has
        # no more results".
        with FakeSites() as fake:
            for kind in WALL_KINDS:
                with self.subTest(kind=kind):
                    self._load(fake, kind)
                    self.assertFalse(
                        spider.wait_for_site_results(self.driver, "web-of-science",
                                                     timeout=3),
                        f"{kind} 不能被当成结果页")

    def test_the_walls_are_told_apart_from_each_other(self):
        # A single "something is wrong" verdict would not be actionable: the
        # three families need three different responses from the operator.
        with FakeSites() as fake:
            self._load(fake, "waf-412")
            self.assertEqual(spider.browser_access_gate(self.driver, "cqvip"), "")
            self.assertTrue(spider.browser_page_error(self.driver))
            self._load(fake, "cloudflare")
            self.assertEqual(spider.browser_access_gate(self.driver, "scopus"), "")
            self.assertTrue(spider.browser_page_error(self.driver))
            self._load(fake, "login")
            self.assertEqual(spider.browser_page_error(self.driver), "")
            self.assertEqual(
                spider.browser_access_gate(self.driver, "scopus"), "login")


if __name__ == "__main__":
    unittest.main()

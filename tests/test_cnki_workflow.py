import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import quote

from patch_helpers import patched

from spider import academic_spider as spider


class CnkiBrowserWorkflowTests(unittest.TestCase):
    """每一步都在真 Edge 里跑一个 data: 页面——写真实的 DOM，读真实的结果。

    也正因为是真浏览器，这一个文件原来占了默认套件 96 秒里的 97 秒。它必须
    门在 ``SPIDER_BROWSER_TESTS`` 后面，和 test_anti_bot_matrix.py 一样；
    `run-tests.ps1 -WithBrowser` 会设这个变量。
    """

    def setUp(self):
        if not os.environ.get("SPIDER_BROWSER_TESTS"):
            raise unittest.SkipTest("设 SPIDER_BROWSER_TESTS=1 才跑（要开浏览器）")
        pass  # selenium 现为必备依赖，不再跳过
        self.tmp = tempfile.TemporaryDirectory()
        self.driver = spider.make_driver(Path(self.tmp.name), headless=True, attach=None)

    def tearDown(self):
        try:
            self.driver.quit()
        finally:
            self.tmp.cleanup()

    def test_checks_source_categories_and_selects_citation_descending(self):
        categories = ["北大核心", "CSSCI", "CSCD", "WJCI", "AMI", "EI", "SCI"]
        items = "".join(
            f"<li><label><input id='c{i}' type='checkbox'><span>{name}(1.00万)</span></label></li>"
            for i, name in enumerate(categories)
        )
        html = f"""<html><body><ul>{items}</ul>
        <a id='citation'>被引</a>
        <script>document.getElementById('citation').onclick=function(){{this.textContent='被引↓';}};</script>
        </body></html>"""
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        spider.apply_cnki_ranking(self.driver)
        checked = self.driver.execute_script(
            "return [...document.querySelectorAll('input[type=checkbox]')].map(x => x.checked)"
        )
        self.assertEqual(checked, [True] * len(categories))
        self.assertEqual(self.driver.find_element(spider.By.ID, "citation").text, "被引↓")

    def test_prefers_result_order_control_over_filter_radio(self):
        html = """
        <dl groupid='LYBSM'><dd field='LYBSM'><input type='checkbox' checked></dd></dl>
        <ul id='orderList'><li id='CF'>被引</li></ul>
        <input id='filter-cf' type='radio' name='order' value='CF'>筛选
        <script>document.getElementById('CF').onclick=function(){setTimeout(()=>{this.textContent='被引↓'; this.className='DESC cur';},300);};</script>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        self.assertTrue(spider.apply_cnki_ranking(self.driver))
        self.assertEqual(self.driver.find_element(spider.By.ID, "CF").text, "被引↓")

    def test_clicks_again_when_first_citation_sort_is_ascending(self):
        html = """
        <dl groupid='LYBSM'><dd field='LYBSM'><input type='checkbox' checked></dd></dl>
        <ul id='orderList'><li id='CF'>被引</li></ul>
        <script>
        let clicks=0; document.getElementById('CF').onclick=function(){
          clicks++; this.className=clicks === 1 ? 'ASC cur' : 'DESC cur';
          this.textContent=clicks === 1 ? '被引↑' : '被引↓';
        };
        </script>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        self.assertTrue(spider.apply_cnki_ranking(self.driver))
        self.assertEqual(self.driver.find_element(spider.By.ID, "CF").text, "被引↓")

    def test_extract_cnki_sorts_by_citation_count_stably(self):
        html = """
        <div id='gridTable'><table><tbody>
          <tr><td></td><td><a href='https://example.test/a'>A</a></td><td></td><td></td><td></td><td></td><td>2</td></tr>
          <tr><td></td><td><a href='https://example.test/b'>B</a></td><td></td><td></td><td></td><td></td><td>9</td></tr>
          <tr><td></td><td><a href='https://example.test/c'>C</a></td><td></td><td></td><td></td><td></td><td>9</td></tr>
        </tbody></table></div>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        rows = spider.extract_cnki(self.driver, 3)
        self.assertEqual([row["title"] for row in rows], ["B", "C", "A"])

    def test_extract_cnki_does_not_claim_numeric_sort_when_citations_are_missing(self):
        html = """
        <div id='gridTable'><table><tbody>
          <tr><td></td><td><a href='https://example.test/a'>A</a></td><td></td><td></td><td></td><td>期刊</td><td></td></tr>
          <tr><td></td><td><a href='https://example.test/b'>B</a></td><td></td><td></td><td></td><td>期刊</td><td></td></tr>
        </tbody></table></div>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        with patch.object(spider.LOG, "info") as log_info:
            rows = spider.extract_cnki(self.driver, 2)
        self.assertEqual([row["title"] for row in rows], ["A", "B"])
        self.assertTrue(any("未提供被引数字" in str(call) for call in log_info.call_args_list))

    def test_extract_cnki_reads_citation_from_explicit_data_attribute(self):
        html = """
        <div id='gridTable'><table><tbody>
          <tr><td></td><td><a href='https://example.test/a'>A</a></td><td></td><td></td><td></td><td>期刊</td><td data-citation='37'></td></tr>
          <tr><td></td><td><a href='https://example.test/b'>B</a></td><td></td><td></td><td></td><td>期刊</td><td data-citation='12'></td></tr>
        </tbody></table></div>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        rows = spider.extract_cnki(self.driver, 2)
        self.assertEqual([row["citation_count"] for row in rows], [37, 12])

    def test_extract_cnki_excludes_newspaper_and_book_records(self):
        html = """
        <div id='gridTable'><table><tbody>
          <tr><td></td><td><a href='https://example.test/news'>News</a></td><td></td><td></td><td></td><td>报纸</td><td>99</td></tr>
          <tr><td></td><td><a href='https://example.test/paper'>Paper</a></td><td></td><td></td><td></td><td>期刊</td><td>1</td></tr>
        </tbody></table></div>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        rows = spider.extract_cnki(self.driver, 10)
        self.assertEqual([row["title"] for row in rows], ["Paper"])

    def test_opens_collapsed_source_panel_and_selects_all(self):
        html = """
        <button id='source'>来源类别</button>
        <div id='panel' style='display:none'>
          <label><input type='checkbox'><span>北大核心</span></label>
          <label><input type='checkbox'><span>CSSCI</span></label>
          <label><input type='checkbox'><span>CSCD</span></label>
        </div>
        <a id='citation'>被引</a>
        <script>source.onclick=()=>panel.style.display='block';</script>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        spider.apply_cnki_ranking(self.driver)
        checked = self.driver.execute_script(
            "return [...document.querySelectorAll('#panel input')].map(x => x.checked)"
        )
        self.assertEqual(checked, [True, True, True])

    def test_selects_cnki_lybsm_source_panel(self):
        html = """
        <dl groupid='LYBSM'><dt><b>来源类别</b></dt><dd field='LYBSM'>
          <input type='checkbox' value='P01'><a>北大核心</a>
          <input type='checkbox' value='P0209'><a>CSSCI</a>
          <input type='checkbox' value='P13'><a>AMI</a>
        </dd></dl>
        <input id='CF' type='radio' name='order' value='CF'>被引
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        self.assertTrue(spider.apply_cnki_ranking(self.driver))
        checked = self.driver.execute_script(
            "return [...document.querySelectorAll('dl[groupid=LYBSM] input')].map(x => x.checked)"
        )
        self.assertEqual(checked, [True, True, True])
        self.assertTrue(self.driver.find_element(spider.By.ID, "CF").is_selected())

    def test_missing_source_panel_does_not_treat_result_checkboxes_as_filters(self):
        html = """
        <div id='gridTable'>
          <input class='cbItem' type='checkbox'><input class='cbItem' type='checkbox'>
        </div>
        <input id='CF' type='radio' name='order' value='CF'>被引
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        self.assertTrue(spider.apply_cnki_ranking(self.driver))

    def test_the_post_sort_scripts_are_valid_javascript(self):
        """The two waits after the sort click must actually run.

        Both scripts asked for the first result row with a selector written across
        two source lines.  A newline inside a single-quoted JavaScript string is a
        syntax error, so ``execute_script`` threw every single time -- and the
        surrounding ``except Exception`` swallowed it.  ``previous_first`` came
        back as ``""`` on every run, which made the citation wait pass instantly
        via its own ``!arguments[0]`` clause, and the stability wait never ran at
        all.  The whole post-sort confirmation was decorative.

        Asserting on "javascript error" rather than on behaviour is deliberate:
        an exception from the browser is the one thing that distinguishes "the
        script ran and the table is fine" from "the script never ran".
        """
        html = """
        <dl groupid='LYBSM'><dd field='LYBSM'><input type='checkbox' checked></dd></dl>
        <ul id='orderList'><li id='CF'>被引</li></ul>
        <table id='gridTable'><tbody>
          <tr><td></td><td><a href='/kns8/defaultresult/detail?dbcode=X&filename=ONE'>A</a></td>
              <td></td><td></td><td></td><td></td><td class='quote'><a class='quoteCnt'>12</a></td></tr>
        </tbody></table>
        <script>
          document.getElementById('CF').onclick = function(){
            this.textContent = '被引↓'; this.className = 'DESC cur';
          };
        </script>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        with patched("CNKI_CITATION_TIMEOUT", 2), \
                patched("CNKI_STABLE_TIMEOUT", 2):
            with self.assertLogs("academic_spider", level="DEBUG") as captured:
                spider.apply_cnki_ranking(self.driver)
        joined = "\n".join(captured.output)
        self.assertNotIn("javascript error", joined, joined)
        self.assertNotIn("未稳定", joined, joined)
        self.assertIn("已确认 CNKI 被引降序刷新完成", joined)

    def test_does_not_claim_the_citation_refresh_was_confirmed_when_it_was_not(self):
        """A timed-out verification must not print the confirmation line.

        This is the same anti-pattern as Wanfang's "勾选超时" sitting next to
        "已应用筛选": the code printed 「已确认 CNKI 被引降序刷新完成」 from a
        bare ``except Exception: pass`` that had just failed, so the log said
        success while the table was still in an unknown order -- and citation
        order is what decides which papers get downloaded.

        The page has a sort control that flips to DESC (so the earlier waits
        pass) but no result table at all, so both waits here time out.
        """
        html = """
        <dl groupid='LYBSM'><dd field='LYBSM'><input type='checkbox' checked></dd></dl>
        <ul id='orderList'><li id='CF'>被引</li></ul>
        <script>
          document.getElementById('CF').onclick = function(){
            this.textContent = '被引↓'; this.className = 'DESC cur';
          };
        </script>
        """
        self.driver.get("data:text/html;charset=utf-8," + quote(html))
        with patched("CNKI_CITATION_TIMEOUT", 0.3), \
                patched("CNKI_STABLE_TIMEOUT", 0.3):
            with self.assertLogs("academic_spider", level="INFO") as captured:
                spider.apply_cnki_ranking(self.driver)
        joined = "\n".join(captured.output)
        self.assertNotIn("已确认 CNKI 被引降序刷新完成", joined)
        # 但不能什么都不说：失败必须是可见的，否则又回到「这一步从没执行过」。
        self.assertIn("未稳定", joined)

    def test_background_detail_tab_closes_and_returns_to_main(self):
        self.driver.get("data:text/html,<title>main</title>")
        main = self.driver.current_window_handle
        detail = spider.open_background_tab(self.driver)
        self.assertNotEqual(main, detail)
        self.assertEqual(len(self.driver.window_handles), 2)
        self.assertTrue(spider.close_detail_tabs(self.driver, main, detail_handle=detail))
        self.assertEqual(self.driver.current_window_handle, main)
        self.assertEqual(len(self.driver.window_handles), 1)

    def test_detail_pdf_button_then_close_returns_to_results(self):
        self.driver.get("data:text/html,<title>results</title>")
        main = self.driver.current_window_handle
        detail_html = "<button id='pdf' onclick=\"document.body.dataset.clicked='yes'\">PDF下载</button>"
        row = {"title": "demo", "url": "data:text/html;charset=utf-8," + quote(detail_html)}
        args = type("Args", (), {"detail_settle": 0, "verify_timeout": 1, "headless": True})()
        handle, href, detail = spider.open_detail_and_click_pdf(self.driver, row, args)
        self.assertEqual(handle, main)
        self.assertEqual(href, "__BROWSER_PDF_DOWNLOAD__")
        self.assertEqual(self.driver.execute_script("return document.body.dataset.clicked"), "yes")
        self.assertTrue(spider.close_detail_tabs(self.driver, main, detail_handle=detail))
        self.assertEqual(self.driver.current_window_handle, main)
        self.assertEqual(len(self.driver.window_handles), 1)

    def test_a_tab_the_spider_did_not_open_survives_cleanup(self):
        """Under --attach the browser also holds the user's own tabs."""
        self.driver.get("data:text/html,<title>results</title>")
        main = self.driver.current_window_handle
        detail = spider.open_background_tab(self.driver)
        user_tab = spider.open_background_tab(self.driver)
        self.driver.switch_to.window(main)
        self.assertTrue(spider.close_detail_tabs(self.driver, main, detail_handle=detail))
        self.assertEqual(self.driver.current_window_handle, main)
        self.assertNotIn(detail, self.driver.window_handles)
        self.assertIn(user_tab, self.driver.window_handles)

    def test_reopens_result_page_if_original_handle_was_closed(self):
        result_url = "data:text/html;charset=utf-8,<title>results</title>"
        self.driver.get(result_url)
        main = self.driver.current_window_handle
        child = spider.open_background_tab(self.driver)
        self.driver.switch_to.window(main)
        self.driver.close()
        self.driver.switch_to.window(child)
        recovered = spider.close_detail_tabs(self.driver, main, result_url, return_handle=True,
                                             detail_handle=child)
        self.assertTrue(recovered)
        self.assertEqual(len(self.driver.window_handles), 1)
        spider.WebDriverWait(self.driver, 5).until(lambda driver: "results" in driver.title)

    def test_pdf_button_keeps_authenticated_fallback_url(self):
        self.driver.get("data:text/html,<title>results</title>")
        main = self.driver.current_window_handle
        detail_html = "<button data-url='https://example.test/files/demo.pdf'>PDF下载</button>"
        row = {"title": "demo", "url": "data:text/html;charset=utf-8," + quote(detail_html)}
        args = type("Args", (), {"verify_timeout": 1, "headless": True})()
        handle, href, detail = spider.open_detail_and_click_pdf(self.driver, row, args)
        self.assertEqual(handle, main)
        self.assertEqual(href, "__BROWSER_PDF_DOWNLOAD__")
        self.assertEqual(row.get("_fallback_pdf_url"), "https://example.test/files/demo.pdf")
        self.assertTrue(spider.close_detail_tabs(self.driver, main, detail_handle=detail))

    def test_crawl_waits_for_results_before_source_selection(self):
        events = []
        driver = MagicMock()
        driver.current_url = "https://kns.cnki.net/kns8s/defaultresult/index?kw=test"
        driver.current_window_handle = "main"
        args = type("Args", (), {
            "headed": False, "headless": True, "attach": None,
            "verify_timeout": 1, "limit": 1, "no_pdf": True,
        })()
        with patched("wait_for_verification", return_value=True), \
             patched("wait_for_cnki_results", side_effect=lambda *a, **k: events.append("wait") or True), \
             patched("apply_cnki_ranking", side_effect=lambda *_: events.append("rank") or True), \
             patch.object(spider, "extract", side_effect=lambda *a, **k: events.append("extract") or []):
            spider.crawl_one("cnki", "https://example.test/?kw={query}", "test", args,
                             Path(self.tmp.name), driver)
        self.assertGreaterEqual(len(events), 3)
        self.assertLess(events.index("wait"), events.index("rank"))


if __name__ == "__main__":
    unittest.main()

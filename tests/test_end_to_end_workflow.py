import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from patch_helpers import patched

from spider import academic_spider as spider


class EndToEndWorkflowTests(unittest.TestCase):
    def make_args(self, limit=10):
        return type("Args", (), {
            "limit": limit, "download_timeout": 1, "verify_timeout": 1,
            "headless": True, "headed": False, "attach": None,
            "detail_settle": 0,
        })()

    def test_download_workflow_returns_exactly_requested_successes_and_skips_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            driver = MagicMock()
            driver.current_window_handle = "main"
            driver.current_url = "https://kns.cnki.net/results"
            rows = [{"title": f"Paper {i}", "url": f"https://kns.cnki.net/p/{i}"} for i in range(12)]
            # One candidate is already present; ten of the remaining rows
            # produce valid browser downloads, so the result must be exactly 10.
            (output / "Paper 0.pdf").write_bytes(b"%PDF-1.4\nexisting")

            def fake_open(_driver, row, _args):
                return "main", "__BROWSER_PDF_DOWNLOAD__", "detail"

            created = []

            def fake_wait(_driver, folder, title, _before, _timeout):
                path = folder / f"{title}.pdf"
                path.write_bytes(b"%PDF-1.7\nvalid")
                created.append(path)
                return path

            args = self.make_args()
            with patched("open_detail_and_click_pdf", side_effect=fake_open), \
                 patched("wait_for_browser_pdf", side_effect=fake_wait), \
                 patched("close_detail_tabs", return_value="main"), \
                 patched("browser_session", return_value=None):
                count = spider.download_cnki_rows(driver, rows, output, args)
            self.assertEqual(count, 10)
            self.assertEqual(len(created), 10)
            self.assertTrue(all(path.read_bytes().startswith(b"%PDF-") for path in created))
            # A browser download must be recorded on its row. Without this the
            # paper looks unfinished to _pdf_ok(), so it is written to
            # unfinished.jsonl and the fallback sites chase a file already saved.
            for row in rows[1:11]:
                self.assertEqual(row.get("status"), "downloaded", row["title"])
                self.assertTrue(row.get("pdf_path"), row["title"])
            self.assertTrue(all(not row.get("status") for row in rows[11:]))

    def test_main_runs_each_keyword_in_order_with_one_visible_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            driver = MagicMock()
            calls = []

            def fake_crawl(site, template, keyword, args, folder, shared):
                calls.append((site, keyword, shared is driver))
                return args.limit

            argv = ["--keyword", "哲学", "--keyword", "历史学", "--sites", "cnki",
                    "--limit", "10", "--headed", "--output", str(output)]
            with patched("make_driver", return_value=driver), \
                 patch.object(spider, "crawl_one", side_effect=fake_crawl):
                spider.main(argv)
            self.assertEqual(calls, [("cnki", "哲学", True), ("cnki", "历史学", True)])
            driver.quit.assert_called_once()

    @patch.dict("os.environ", {"SCHOLARSPIDER_LANG": "en"})
    def test_no_pdf_mode_reports_reading_instead_of_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            driver = MagicMock()
            argv = ["--keyword", "哲学", "--sites", "cnki", "--limit", "10",
                    "--no-pdf", "--headed", "--output", tmp]
            with patched("make_driver", return_value=driver), \
                 patch.object(spider, "crawl_one", return_value=7), \
                 patch("builtins.print") as output:
                spider.main(argv)
            messages = "\n".join(str(call.args[0]) for call in output.call_args_list if call.args)
            self.assertIn("7 records (metadata only)", messages)

    def test_first_download_is_highest_citation_after_extraction_sort(self):
        rows = [
            {"title": "highest", "url": "https://example.test/high", "citation_count": 30},
            {"title": "middle", "url": "https://example.test/mid", "citation_count": 20},
            {"title": "lowest", "url": "https://example.test/low", "citation_count": 10},
        ]
        # This is the contract between extract_cnki (sorted output) and the
        # downloader: the first detail-page request must use the first row.
        opened = []
        driver = MagicMock()
        driver.current_window_handle = "main"
        driver.current_url = "https://kns.cnki.net/results"
        args = self.make_args(limit=3)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            def fake_open(_driver, row, _args):
                opened.append(row["title"])
                return "main", "__BROWSER_PDF_DOWNLOAD__", "detail"

            def fake_wait(_driver, folder, title, _before, _timeout):
                path = folder / f"{title}.pdf"
                path.write_bytes(b"%PDF-1.7\nvalid")
                return path

            with patched("open_detail_and_click_pdf", side_effect=fake_open), \
                 patched("wait_for_browser_pdf", side_effect=fake_wait), \
                 patched("close_detail_tabs", return_value="main"), \
                 patched("browser_session", return_value=None):
                self.assertEqual(spider.download_cnki_rows(driver, rows, output, args), 3)
        self.assertEqual(opened, ["highest", "middle", "lowest"])

    def test_download_mode_stops_when_citation_numbers_are_unavailable(self):
        driver = MagicMock()
        driver.current_url = "https://kns.cnki.net/results"
        driver.current_window_handle = "main"
        args = self.make_args(limit=3)
        args.no_pdf = False
        with tempfile.TemporaryDirectory() as tmp:
            with patched("wait_for_verification", return_value=True), \
                 patched("wait_for_cnki_results", return_value=True), \
                 patched("apply_cnki_ranking", return_value=True), \
                 patch.object(spider, "extract", return_value=[
                     {"title": "A", "url": "https://example.test/a", "citation_count": 0}
                 ]), \
                 patched("download_cnki_rows") as download:
                self.assertEqual(
                    spider.crawl_one("cnki", "https://example.test/?q={query}", "culture", args, Path(tmp), driver),
                    0,
                )
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()

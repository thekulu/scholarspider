"""The capabilities added on top of the crawl: index, expansion, ordering, text.

Each of these is optional in a real run, which is exactly why they need tests:
an optional path is the one nobody exercises until it breaks.  The rule they all
share is that none of them may turn a run that already has its PDFs into a
failure.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from patch_helpers import patched

from spider import academic_spider as spider


class FallbackOrderingTests(unittest.TestCase):
    def test_measured_success_decides_the_order(self):
        rates = {"cnki": 0.2, "google-scholar": 0.8}
        self.assertEqual(
            spider._rate_ordered_sites(("cnki", "google-scholar"), rates),
            ("google-scholar", "cnki"))

    def test_a_site_with_no_history_is_neutral_not_last(self):
        # "Not measured yet" is not "known broken"; scoring it zero would bury
        # a newly added site permanently.
        rates = {"cnki": 0.9}
        self.assertEqual(
            spider._rate_ordered_sites(("cnki", "google-scholar"), rates),
            ("cnki", "google-scholar"))

    def test_no_history_at_all_keeps_the_configured_order(self):
        self.assertEqual(
            spider._rate_ordered_sites(("cnki", "google-scholar"), {}),
            ("cnki", "google-scholar"))

    def test_sites_that_are_equally_good_keep_their_relative_order(self):
        rates = {"cnki": 0.5, "google-scholar": 0.5}
        self.assertEqual(
            spider._rate_ordered_sites(("cnki", "google-scholar"), rates),
            ("cnki", "google-scholar"))

    def test_reordering_is_off_unless_asked_for(self):
        with patch.object(spider, "historical_success_rates",
                          return_value={"cnki": 0.1, "google-scholar": 0.9}):
            with patch.object(spider, "_HISTORY_CACHE", None):
                self.assertEqual(
                    spider._maybe_reorder(("cnki", "google-scholar"), False),
                    ("cnki", "google-scholar"))

    def test_reordering_uses_history_when_asked_for(self):
        # enabled=True 这一支此前只有 enabled=False 被锁着；把开关接反了也不会
        # 有任何测试变红。
        with patch.object(spider, "historical_success_rates",
                          return_value={"cnki": 0.1, "google-scholar": 0.9}):
            with patch.object(spider, "_HISTORY_CACHE", None):
                self.assertEqual(
                    spider._maybe_reorder(("cnki", "google-scholar"), True),
                    ("google-scholar", "cnki"))

    def test_history_is_read_once_per_process(self):
        with patch.object(spider, "historical_success_rates",
                          return_value={"cnki": 0.1, "google-scholar": 0.9}) as rates:
            with patch.object(spider, "_HISTORY_CACHE", None):
                spider._maybe_reorder(("cnki", "google-scholar"), True)
                spider._maybe_reorder(("cnki", "google-scholar"), True)
        rates.assert_called_once()


class DoiExtractionTests(unittest.TestCase):
    def test_a_doi_in_the_url_is_found(self):
        self.assertEqual(
            spider._openalex_doi({"url": "https://doi.org/10.1038/nature12373"}),
            "10.1038/nature12373")

    def test_a_doi_field_wins_when_present(self):
        self.assertEqual(
            spider._openalex_doi({"doi": "10.2196/84266", "url": "https://x.test"}),
            "10.2196/84266")

    def test_trailing_punctuation_is_not_part_of_the_doi(self):
        self.assertEqual(
            spider._openalex_doi({"url": "See 10.1038/nature12373."}),
            "10.1038/nature12373")

    def test_a_row_without_a_doi_yields_nothing(self):
        # Resolving by title would cost a request and could return a different
        # work, poisoning every step of the citation walk.
        self.assertEqual(spider._openalex_doi({"title": "No identifier here"}), "")


class OpenAlexRecoveryTests(unittest.TestCase):
    def test_a_chinese_title_is_skipped_without_a_call(self):
        with patched("_api_get") as get:
            self.assertIsNone(spider.openalex_recover(
                "企业数字化转型与资本市场表现", Path("."), MagicMock()))
        get.assert_not_called()

    def test_a_relevance_hit_that_is_not_the_same_paper_is_rejected(self):
        # Measured: searching for one specific paper returns a different one as
        # the top hit, so the similarity gate is what keeps a wrong full text
        # from being filed under the requested title.
        response = MagicMock()
        response.json.return_value = {"results": [
            {"display_name": "Identification of molecular apocrine breast tumours",
             "locations": [], "open_access": {"oa_url": "https://example.test/wrong.pdf"}},
        ]}
        with patched("_api_get", return_value=response), \
                patched("download_pdf") as download:
            result = spider.openalex_recover(
                "Multi-class Identification of Breast Implant Complications",
                Path("."), MagicMock())
        self.assertIsNone(result)
        download.assert_not_called()

    def test_a_matching_open_access_work_is_downloaded(self):
        title = "A survey of graph neural networks"
        response = MagicMock()
        response.json.return_value = {"results": [{
            "display_name": title,
            "doi": "https://doi.org/10.5555/gnn",
            "open_access": {"oa_url": "https://example.test/gnn.pdf"},
            "locations": [{"is_oa": True, "pdf_url": "https://example.test/gnn.pdf",
                           "source": {"type": "repository"}}],
        }]}
        saved = {"site": "openalex", "title": title, "status": "fallback",
                 "pdf_path": "/tmp/gnn.pdf"}
        with patched("_api_get", return_value=response), \
                patched("download_pdf", return_value=saved) as download:
            result = spider.openalex_recover(title, Path("."), MagicMock())
        self.assertEqual(result, saved)
        download.assert_called_once()

    def test_a_matching_work_without_an_open_access_copy_gives_up_cleanly(self):
        title = "A survey of graph neural networks"
        response = MagicMock()
        response.json.return_value = {"results": [
            {"display_name": title, "locations": [], "open_access": {}},
        ]}
        with patched("_api_get", return_value=response), \
                patched("download_pdf") as download:
            self.assertIsNone(spider.openalex_recover(title, Path("."), MagicMock()))
        download.assert_not_called()

    def test_no_session_means_no_call(self):
        self.assertIsNone(spider.openalex_recover("A title", Path("."), None))


class CitationExpansionTests(unittest.TestCase):
    def test_a_non_positive_limit_does_nothing(self):
        with patched("_api_get") as get:
            self.assertEqual(spider.expand_citations([], Path("."), MagicMock(), 0), [])
        get.assert_not_called()

    def test_rows_without_dois_do_not_reach_the_network(self):
        with patched("_api_get") as get:
            result = spider.expand_citations(
                [{"title": "No DOI", "url": "https://example.test/paper"}],
                Path("."), MagicMock(), 3)
        self.assertEqual(result, [])
        get.assert_not_called()


class TextExtractionTests(unittest.TestCase):
    def test_a_file_that_is_not_a_pdf_yields_empty_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            bogus = Path(tmp) / "not-really.pdf"
            bogus.write_bytes(b"this is not a pdf at all")
            self.assertEqual(spider.extract_pdf_text(bogus), "")

    @unittest.skipIf(spider.pypdf is None, "pypdf 未安装")
    def test_a_text_file_beside_a_broken_pdf_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = Path(tmp) / "broken.pdf"
            broken.write_bytes(b"%PDF-1.4 but truncated")
            written = spider.write_pdf_text(Path(tmp))
            self.assertEqual(written, 0)

    @unittest.skipIf(spider.pypdf is None, "pypdf 未安装")
    def test_an_existing_text_file_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.4 truncated")
            text = Path(tmp) / "paper.txt"
            text.write_text("already here", encoding="utf-8")
            spider.write_pdf_text(Path(tmp))
            self.assertEqual(text.read_text(encoding="utf-8"), "already here")


class RunRowCollectionTests(unittest.TestCase):
    def test_rows_from_several_files_are_merged_and_de_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            (output / "results.jsonl").write_text(
                json.dumps({"title": "One"}) + "\n" + json.dumps({"title": "Two"}) + "\n",
                encoding="utf-8")
            (output / "unfinished.jsonl").write_text(
                json.dumps({"title": "Two"}) + "\n" + json.dumps({"title": "Three"}) + "\n",
                encoding="utf-8")
            titles = [row["title"] for row in spider.collect_run_rows(output)]
        self.assertEqual(titles, ["One", "Two", "Three"])

    def test_a_broken_line_does_not_lose_the_good_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            (output / "results.jsonl").write_text(
                '{"title": "Good"}\nnot json\n{"title": "Also good"}\n',
                encoding="utf-8")
            self.assertEqual(len(spider.collect_run_rows(output)), 2)

    def test_an_empty_output_directory_yields_no_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(spider.collect_run_rows(Path(tmp)), [])


class ConfigDefaultsTests(unittest.TestCase):
    """--config sets defaults; the command line still wins over it."""

    def _parser(self):
        parser = argparse.ArgumentParser()
        parser.add_argument("--config", default="")
        parser.add_argument("--output", default="out")
        parser.add_argument("--limit", type=int, default=3)
        parser.add_argument("--min-interval", type=float, default=0.0)
        return parser

    def _write(self, tmp, body):
        target = Path(tmp) / "spider.toml"
        target.write_text(body, encoding="utf-8")
        return str(target)

    def test_a_top_level_key_becomes_a_default(self):
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, 'limit = 9\noutput = "papers"\n')
            spider.apply_config_defaults(parser, ["--config", path])
            args = parser.parse_args(["--config", path])
        self.assertEqual(args.limit, 9)
        self.assertEqual(args.output, "papers")

    def test_a_defaults_table_works_too(self):
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, '[defaults]\nlimit = 7\n')
            spider.apply_config_defaults(parser, ["--config", path])
            args = parser.parse_args(["--config", path])
        self.assertEqual(args.limit, 7)

    def test_the_command_line_overrides_the_file(self):
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "limit = 9\n")
            spider.apply_config_defaults(parser, ["--config", path, "--limit", "1"])
            args = parser.parse_args(["--config", path, "--limit", "1"])
        self.assertEqual(args.limit, 1)

    def test_hyphens_and_underscores_are_the_same_key(self):
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "min-interval = 2.5\n")
            spider.apply_config_defaults(parser, ["--config", path])
            args = parser.parse_args(["--config", path])
        self.assertEqual(args.min_interval, 2.5)

    def test_an_unknown_key_is_ignored_rather_than_fatal(self):
        # A typo in a defaults file should not stop a crawl.
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "limit = 4\nno-such-flag = true\n")
            spider.apply_config_defaults(parser, ["--config", path])
            args = parser.parse_args(["--config", path])
        self.assertEqual(args.limit, 4)

    def test_a_missing_file_is_reported_not_ignored(self):
        # Unlike the optional features, a config the user named but that does
        # not exist is a mistake worth stopping for.
        parser = self._parser()
        with self.assertRaises(SystemExit):
            spider.apply_config_defaults(parser, ["--config", "no-such-file.toml"])

    def test_malformed_toml_is_reported(self):
        parser = self._parser()
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write(tmp, "limit = = 4\n")
            with self.assertRaises(SystemExit):
                spider.apply_config_defaults(parser, ["--config", path])

    def test_no_config_flag_changes_nothing(self):
        parser = self._parser()
        spider.apply_config_defaults(parser, [])
        self.assertEqual(parser.parse_args([]).limit, 3)


if __name__ == "__main__":
    unittest.main()

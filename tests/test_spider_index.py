"""The local index: what it stores, what it must tolerate, and what it refuses.

The index is a cache of the run outputs, never the source of truth, so the
tests that matter most are the ones about failure: a locked or unreadable
database must not fail a crawl that has already downloaded its PDFs.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from spider import index as spider_index


class FingerprintTests(unittest.TestCase):
    def test_punctuation_case_and_spacing_do_not_change_the_key(self):
        # The same paper is titled differently on different sites, and the key
        # has to see through all three or it indexes as two papers.
        variants = [
            "Deep Learning for Remote Sensing",
            "deep learning for remote sensing",
            "Deep  Learning, for Remote-Sensing!",
            "《Deep Learning for Remote Sensing》",
        ]
        keys = {spider_index.fingerprint(value) for value in variants}
        self.assertEqual(len(keys), 1)

    def test_different_titles_get_different_keys(self):
        self.assertNotEqual(spider_index.fingerprint("Paper A"),
                            spider_index.fingerprint("Paper B"))

    def test_a_chinese_title_still_works(self):
        self.assertTrue(spider_index.fingerprint("企业数字化转型与资本市场表现"))

    def test_an_empty_title_has_no_key(self):
        self.assertEqual(spider_index.fingerprint(""), "")
        self.assertEqual(spider_index.fingerprint("———"), "")


class IndexTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "index.db"
        self.conn = spider_index.connect(self.path)

    def tearDown(self):
        if self.conn is not None:
            self.conn.close()
        self._tmp.cleanup()

    def test_the_same_paper_twice_is_one_row(self):
        row = {"title": "Deep Learning for Remote Sensing", "site": "arxiv",
               "status": "downloaded", "citation_count": 5}
        spider_index.record_papers(self.conn, [row], "arxiv")
        spider_index.record_papers(self.conn, [dict(row, site="scopus")], "scopus")
        total = self.conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        self.assertEqual(total, 1)
        self.assertEqual(self.conn.execute(
            "SELECT site FROM papers").fetchone()[0], "scopus")

    def test_first_seen_is_preserved_and_last_seen_moves(self):
        row = {"title": "A Paper", "status": "found"}
        spider_index.record_papers(self.conn, [row], "arxiv")
        first = self.conn.execute("SELECT first_seen FROM papers").fetchone()[0]
        spider_index.record_papers(self.conn, [row], "arxiv")
        again_first, last = self.conn.execute(
            "SELECT first_seen, last_seen FROM papers").fetchone()
        self.assertEqual(again_first, first)
        self.assertTrue(last >= first)

    def test_a_higher_citation_count_wins_but_a_lower_one_does_not_erase_it(self):
        # A site that does not report citations must not reset a known count.
        base = {"title": "Cited Paper", "status": "found"}
        spider_index.record_papers(self.conn, [dict(base, citation_count=42)], "arxiv")
        spider_index.record_papers(self.conn, [dict(base, citation_count=0)], "scopus")
        self.assertEqual(self.conn.execute(
            "SELECT citation_count FROM papers").fetchone()[0], 42)

    def test_seen_fingerprints_lists_what_was_recorded(self):
        spider_index.record_papers(
            self.conn, [{"title": "One"}, {"title": "Two"}], "arxiv")
        self.assertEqual(len(spider_index.seen_fingerprints(self.conn)), 2)

    def test_rows_without_a_title_are_skipped(self):
        written = spider_index.record_papers(
            self.conn, [{"url": "https://example.test"}, {"title": "Real"}], "arxiv")
        self.assertEqual(written, 1)

    def test_success_rate_counts_only_papers_whose_pdf_landed(self):
        spider_index.record_papers(self.conn, [
            {"title": "Got it", "status": "downloaded"},
            {"title": "Also got it", "status": "open-access"},
            {"title": "Missed", "status": "found"},
            {"title": "Missed too", "status": "http_error: 403"},
        ], "scopus")
        rates = spider_index.site_success_rates(self.conn)
        self.assertEqual(rates["scopus"], 0.5)

    def test_a_site_with_no_history_is_absent_rather_than_guessed(self):
        self.assertEqual(spider_index.site_success_rates(self.conn), {})

    def test_metadata_only_rows_are_seen_but_not_scored_as_failures(self):
        # A --no-pdf run never asked for the file; the site did not fail.
        spider_index.record_seen(
            self.conn, [{"title": "Surveyed only", "site": "scopus"}], "scopus")
        self.assertEqual(spider_index.seen_fingerprints(self.conn),
                         {spider_index.fingerprint("Surveyed only")})
        self.assertEqual(spider_index.site_success_rates(self.conn), {})

    def test_record_seen_does_not_overwrite_a_download_status(self):
        spider_index.record_papers(
            self.conn, [{"title": "Already fetched", "status": "downloaded"}], "arxiv")
        spider_index.record_seen(
            self.conn, [{"title": "Already fetched", "status": "found"}], "arxiv")
        status = self.conn.execute("SELECT status FROM papers").fetchone()[0]
        self.assertEqual(status, "downloaded")
        self.assertEqual(spider_index.site_success_rates(self.conn), {"arxiv": 1.0})

    def test_record_seen_is_idempotent_and_tolerates_a_missing_connection(self):
        rows = [{"title": "New"}]
        self.assertEqual(spider_index.record_seen(self.conn, rows, "arxiv"), 1)
        self.assertEqual(spider_index.record_seen(self.conn, rows, "arxiv"), 0)
        self.assertEqual(spider_index.record_seen(None, rows, "arxiv"), 0)

    def test_a_broken_path_returns_none_instead_of_raising(self):
        # A crawl that already has its PDFs must not die because the cache is
        # unopenable.
        blocked = Path(self._tmp.name) / "a-directory"
        blocked.mkdir()
        self.assertIsNone(spider_index.connect(blocked / "NUL" / "index.db"))

    def test_every_helper_tolerates_a_missing_connection(self):
        self.assertEqual(spider_index.record_papers(None, [{"title": "x"}], "s"), 0)
        self.assertEqual(spider_index.seen_fingerprints(None), set())
        self.assertEqual(spider_index.site_success_rates(None), {})
        self.assertIsNone(spider_index.record_site_run(None, "s", "k", "", 1.0))


class LoadRowsTests(unittest.TestCase):
    def test_a_partly_broken_jsonl_still_yields_its_good_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "rows.jsonl"
            target.write_text('{"title": "ok"}\nnot json\n\n{"title": "also ok"}\n',
                              encoding="utf-8")
            rows = spider_index.load_rows(target)
        self.assertEqual([row["title"] for row in rows], ["ok", "also ok"])

    def test_a_missing_file_is_an_empty_list(self):
        self.assertEqual(spider_index.load_rows(Path("does-not-exist.jsonl")), [])


if __name__ == "__main__":
    unittest.main()

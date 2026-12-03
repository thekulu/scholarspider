import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from web import venue_index


class ParserTests(unittest.TestCase):
    def test_parse_bib_compact_entry(self):
        text = '''@inproceedings{x,
 title = "Deep Learning for Testing",
 author = "Alice and Bob",
 booktitle = "ACL 2024",
 year = "2024",
 url = "https://aclanthology.org/x"
}'''
        rows = venue_index.parse_bib(text)
        self.assertEqual(rows[0]["title"], "Deep Learning for Testing")
        self.assertEqual(rows[0]["authors"], "Alice; Bob")
        self.assertEqual(rows[0]["venue"], "ACL 2024")

    def test_parse_pmlr(self):
        html = '''<div class="paper">
  <p class="title">A Test Paper</p>
  <p class="details"><span class="authors">A, B</span>; <span class="info">ICML 2024</span></p>
  <p class="links">[<a href="https://proceedings.mlr.press/v235/a.html">abs</a>]
  [<a href="https://proceedings.mlr.press/v235/a/a.pdf">pdf</a>]</p>
</div>'''
        rows = venue_index.parse_pmlr(html, "ICML 2024")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "A Test Paper")
        self.assertTrue(rows[0]["pdf_url"].endswith(".pdf"))

    def test_parse_cvf(self):
        html = '''<dt class="ptitle"><br><a href="/content/CVPR2024/html/X_paper.html">A CVF Paper</a></dt>
<dd><form><input type="hidden" name="query_author" value="Alice"></form></dd>'''
        rows = venue_index.parse_cvf(html, "CVPR 2024")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "A CVF Paper")
        self.assertEqual(rows[0]["pdf_url"],
                         "https://openaccess.thecvf.com/content/CVPR2024/papers/X_paper.pdf")

    def test_discovers_main_conference_editions(self):
        pages = venue_index._cvf_pages('''
          <a href="CVPR2026">Main Conference</a>
          <a href="/ICCV2025">Main Conference</a>
          <a href="CVPR2026_findings">Findings</a>
          <a href="CVPR2026_workshops">Workshops</a>
        ''')
        self.assertEqual(set(pages), {"CVPR 2026", "ICCV 2025"})
        volumes = venue_index._pmlr_volumes({"items": [
            {"name": "v306", "description": "Proceedings of ICML 2026"},
            {"name": "v251", "description": "Proceedings of GRaM at ICML 2024"},
        ]})
        self.assertEqual(volumes["v306"], "ICML 2026")
        self.assertNotIn("v251", volumes)

    def test_pmlr_falls_back_to_official_source_archive(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("v306-gh-pages/_posts/2026-10-01-paper26.md", """
---
title: An Official
  Conference Paper
bibtex_author: Alice and Bob
id: paper26
pdf: https://example.org/paper26.pdf
---
""")
        with mock.patch.object(venue_index, "_fetch", side_effect=TimeoutError), \
                mock.patch.object(venue_index, "_fetch_bytes", return_value=data.getvalue()):
            rows = venue_index._fetch_pmlr_volume("v306", "ICML 2026")
        self.assertEqual(rows[0]["title"], "An Official Conference Paper")
        self.assertEqual(rows[0]["url"], "https://proceedings.mlr.press/v306/paper26.html")
        self.assertEqual(rows[0]["pdf_url"], "https://example.org/paper26.pdf")


class SearchIndexTests(unittest.TestCase):
    def test_refresh_keeps_old_rows_until_all_new_editions_are_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "test.sqlite3"
            venue_index._write_db(db, [{"title": "Existing", "venue": "CVPR 2024"}])
            catalog = ('<a href="CVPR2024">Main Conference</a>'
                       '<a href="CVPR2025">Main Conference</a>'
                       '<a href="CVPR2026">Main Conference</a>')
            paper = ('<dt class="ptitle"><br><a href="/content/new_paper.html">'
                     'New work</a></dt><dd></dd>')
            with mock.patch.object(venue_index, "CVF_DB", db):
                with mock.patch.object(venue_index, "_fetch", side_effect=[catalog, paper, ""]):
                    with self.assertRaisesRegex(RuntimeError, "CVPR 2026"):
                        venue_index.build_cvf()
                self.assertEqual(venue_index.search_index(db, "new", "test"), [])
                self.assertEqual(len(venue_index.search_index(db, "existing", "test")), 1)
                with mock.patch.object(venue_index, "_fetch", side_effect=[catalog, paper, paper]):
                    self.assertEqual(venue_index.build_cvf(), 2)
                with mock.patch.object(venue_index, "_fetch", return_value=catalog) as fetch:
                    self.assertEqual(venue_index.build_cvf(), 0)
                    fetch.assert_called_once()
                self.assertEqual(len(venue_index.search_index(db, "new", "test")), 2)

    def test_write_and_search(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "test.sqlite3"
            count = venue_index._write_db(db, [{
                "key": "x", "title": "Deep Learning for Robots",
                "authors": "Alice; Bob", "venue": "Test Venue",
                "year": "2024", "url": "https://example.test/x",
                "pdf_url": "https://example.test/x.pdf", "doi": "",
            }])
            self.assertEqual(count, 1)
            rows = venue_index.search_index(db, "deep learning", "test", 5)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["site"], "test")
            self.assertIn("Robots", rows[0]["title"])

    def test_missing_index_raises(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                venue_index.search_index(
                    Path(directory) / "missing.sqlite3", "x", "test", 5)

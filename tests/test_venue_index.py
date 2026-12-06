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
        volumes = venue_index._pmlr_catalog_volumes("""
          <ul class="proceedings-list">
          <li><a href="/v306"><b>Volume 306</b></a> Proceedings of ICML 2026</li>
          <li><a href="/v251"><b>Volume 251</b></a> Proceedings of GRaM at ICML 2024</li>
          </ul>
        """)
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
        with mock.patch.object(venue_index, "_fetch_bytes", return_value=data.getvalue()) as fetch:
            rows = venue_index._fetch_pmlr_volume("v306", "ICML 2026")
        fetch.assert_called_once_with("https://api.github.com/repos/mlresearch/v306/zipball/gh-pages", 30)
        self.assertEqual(rows[0]["title"], "An Official Conference Paper")
        self.assertEqual(rows[0]["url"], "https://proceedings.mlr.press/v306/paper26.html")
        self.assertEqual(rows[0]["pdf_url"], "https://example.org/paper26.pdf")


class SearchIndexTests(unittest.TestCase):
    def test_acl_conference_excludes_other_anthology_venues(self):
        bib = '''@inproceedings{acl,
 title = "Translation at ACL",
 booktitle = "Proceedings of the 62nd Annual Meeting of the Association for Computational Linguistics",
}
@inproceedings{emnlp,
 title = "Translation at EMNLP",
 booktitle = "Proceedings of the 2024 Conference on Empirical Methods in Natural Language Processing",
}
@inproceedings{workshop,
 title = "Translation at a workshop",
 booktitle = "Proceedings of a Workshop at the Annual Meeting of the Association for Computational Linguistics",
}
'''
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            bib_path = path / "anthology.bib"
            bib_path.write_text(bib, encoding="utf-8")
            with mock.patch.multiple(venue_index, INDEX_DIR=path, BIB_PATH=bib_path, DB_PATH=path / "acl.sqlite3"):
                venue_index.build_acl()
                all_rows = venue_index.search_acl("translation")
                conference_rows = venue_index.search_acl("translation", main_conference=True)
        self.assertEqual(len(all_rows), 3)
        self.assertEqual([row["title"] for row in conference_rows], ["Translation at ACL"])

    def test_refresh_keeps_old_rows_and_commits_successful_new_editions(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "test.sqlite3"
            venue_index._write_db(db, [{"title": "Existing", "venue": "ICML 2024"}])
            editions = {"ICML 2024": "v235", "ICML 2025": "v267", "ICML 2026": "v306"}
            paper_2025 = [{"title": "New work", "venue": "ICML 2025"}]
            paper_2026 = [{"title": "New work", "venue": "ICML 2026"}]
            fetch = mock.Mock(side_effect=[paper_2025, [], paper_2026])
            with self.assertRaisesRegex(RuntimeError, "ICML 2026"):
                venue_index._build_editions(db, editions, fetch)
            self.assertEqual(len(venue_index.search_index(db, "new", "test")), 1)
            self.assertEqual(len(venue_index.search_index(db, "existing", "test")), 1)
            self.assertEqual(venue_index._build_editions(db, editions, fetch), 1)
            self.assertEqual(venue_index._build_editions(db, editions, fetch), 0)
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

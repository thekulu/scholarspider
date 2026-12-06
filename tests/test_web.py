"""The web layer: the merging rules, the path guards, and the HTTP surface.

The page is a thin shell over `academic_spider.py`; almost everything that can
be wrong is in this module's translation between the two.  The tests that matter
most are the ones about *silent* mistakes -- a run that downloaded everything
but reports unfinished papers, a file request that walks out of the runs
directory -- because those do not raise anywhere.
"""
from __future__ import annotations

import io
import json
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import web.server as web  # noqa: E402
from spider import academic_spider as spider  # noqa: E402
from spider.search.results import merge_batches, merge_rows  # noqa: E402


class ServerBindingTests(unittest.TestCase):
    """The launcher must survive "port already in use" without a traceback."""

    def test_an_explicit_port_is_not_silently_moved(self):
        # 脚本或书签依赖固定端口；默认端口的自动跳号不能泄漏到显式 --port。
        server = web._bind_server("127.0.0.1", 0)
        self.assertIsNotNone(server)
        try:
            self.assertNotEqual(server.server_address[1], 0)
        finally:
            server.server_close()

    def test_a_busy_explicit_port_is_reported_as_a_sentence(self):
        holder = socket.socket()
        try:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            port = holder.getsockname()[1]
            with self.assertLogs("web", level="ERROR") as logs:
                self.assertIsNone(web._bind_server("127.0.0.1", port))
            self.assertIn("无法监听", "\n".join(logs.output))
        finally:
            holder.close()

    def test_the_default_port_scans_past_a_busy_one(self):
        fake = object()
        with mock.patch.object(web, "_Server",
                               side_effect=[OSError("busy"), fake]) as ctor:
            self.assertIs(web._bind_server("127.0.0.1", None), fake)
        self.assertEqual([call.args[0][1] for call in ctor.call_args_list],
                         [web.DEFAULT_PORT, web.DEFAULT_PORT + 1])

    def test_every_port_busy_returns_none_with_one_message(self):
        errors = [OSError("busy")] * web.PORT_SCAN
        with mock.patch.object(web, "_Server", side_effect=errors):
            with self.assertLogs("web", level="ERROR") as logs:
                self.assertIsNone(web._bind_server("127.0.0.1", None))
        self.assertIn("都被占用", "\n".join(logs.output))

    def test_windows_does_not_share_the_port(self):
        # SO_REUSEADDR 在 Windows 上表示"允许别人共用这个端口"；开着它时
        # 第二个实例会绑定成功，端口扫描永远看不到占用。POSIX 保留它以便重启。
        import os
        self.assertEqual(web._Server.allow_reuse_address, os.name != "nt")


class ShutdownTests(unittest.TestCase):
    """The windowless launcher has no tray, so the page must be able to quit."""

    def _start(self):
        server = web._Server(("127.0.0.1", 0), web.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def cleanup():
            server.shutdown()
            server.server_close()
            thread.join(2)

        self.addCleanup(cleanup)
        return server, thread

    def _post_shutdown(self, port):
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/shutdown", data=b"{}",
            headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def test_shutdown_answers_and_stops_the_loop(self):
        server, thread = self._start()
        with mock.patch.object(web, "_current_job", return_value=None):
            self.assertTrue(self._post_shutdown(server.server_address[1])["ok"])
        thread.join(3)
        self.assertFalse(thread.is_alive())

    def test_page_close_does_not_shorten_another_pages_reconnect_window(self):
        server, _ = self._start()
        server.close_with_page = True
        server.page_open_deadline = 0
        closing_page, reconnecting_page = "closing", "reconnecting"
        server.pages = {closing_page: (queue.Queue(), float("inf")),
                        reconnecting_page: (queue.Queue(), 130)}
        url = f"http://127.0.0.1:{server.server_address[1]}/api/page/close"
        request = urllib.request.Request(
            url, data=json.dumps({"page": closing_page}).encode(),
            headers={"Content-Type": "application/json"})
        with mock.patch.object(web, "time") as clock:
            clock.monotonic.return_value = 100
            with urlopen(request, timeout=5) as response:
                self.assertEqual(response.status, 200)
        self.assertTrue(server._active_pages(104))
        self.assertNotIn(closing_page, server.pages)
        self.assertIn(reconnecting_page, server.pages)
        self.assertFalse(server._active_pages(130))

    def test_launcher_can_reserve_time_for_the_first_page(self):
        server, _ = self._start()
        server.close_with_page = True
        server.page_open_deadline = 0
        url = f"http://127.0.0.1:{server.server_address[1]}/api/launcher/open"
        request = urllib.request.Request(url, data=b"")
        with mock.patch.object(web, "time") as clock:
            clock.monotonic.return_value = 100
            with urlopen(request, timeout=5) as response:
                self.assertTrue(json.load(response)["ready"])
        self.assertTrue(server._active_pages(104))
        self.assertFalse(server._active_pages(100 + web.PAGE_OPEN_TIMEOUT))

    def test_shutdown_is_refused_while_a_crawl_is_running(self):
        server, thread = self._start()
        running = type("Job", (), {"status": "running"})()
        with mock.patch.object(web, "_current_job", return_value=running):
            with self.assertRaises(HTTPError) as caught:
                self._post_shutdown(server.server_address[1])
        self.assertEqual(caught.exception.code, 409)
        self.assertIn("等待完成", caught.exception.read().decode("utf-8"))
        self.assertTrue(thread.is_alive())

    def test_a_plain_html_form_cannot_shut_the_app_down(self):
        # 跨站表单可以不带预检地 POST；只接受 JSON 就把这条路堵上。
        server, thread = self._start()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/api/shutdown",
            data=b"x=1",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST")
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 415)
        self.assertTrue(thread.is_alive())

    def test_a_foreign_origin_cannot_shut_the_app_down(self):
        server, thread = self._start()
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_address[1]}/api/shutdown",
            data=b"{}",
            headers={"Content-Type": "application/json",
                     "Origin": "https://evil.test"},
            method="POST")
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 403)
        self.assertTrue(thread.is_alive())


class SafeNameTests(unittest.TestCase):
    def test_the_rule_matches_the_spider_so_file_lookup_works(self):
        # The web layer duplicates this rule rather than importing Selenium.
        # If they ever drift, "is this paper on disk" silently starts answering
        # no for every paper.
        for title in ("Deep Learning: A Survey", "企业数字化转型", "a/b\\c?d",
                      "  spaced  ", "", "x" * 300):
            self.assertEqual(web._safe_name(title), spider.safe_name(title),
                             f"safe_name 不一致: {title!r}")


class RunRecordTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, rows):
        (self.out / name).write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
            encoding="utf-8")

    def test_a_pdf_on_disk_settles_the_status(self):
        # results.jsonl is written before any download, so it always says
        # "found".  Measured: a run whose PDF was sitting right there still
        # reported one 未取得全文 until this checked the disk.
        title = "Learn to Accumulate Evidence"
        (self.out / f"{spider.safe_name(title)}.pdf").write_bytes(b"%PDF-1.4")
        self._write("results.jsonl", [{"title": title, "status": "found"}])
        records = web.run_records(self.out)
        self.assertEqual(records["counts"]["pdf"], 1)
        self.assertEqual(records["counts"]["unfinished"], 0)
        self.assertEqual(records["rows"][0]["status"], "downloaded")

    def test_a_missing_pdf_stays_unfinished(self):
        self._write("results.jsonl", [{"title": "Nowhere Paper", "status": "found"}])
        records = web.run_records(self.out)
        self.assertEqual(records["counts"]["unfinished"], 1)

    def test_unfinished_lines_override_results_lines(self):
        title = "Same Paper"
        self._write("results.jsonl", [{"title": title, "status": "found",
                                       "citation_count": 5}])
        self._write("unfinished.jsonl", [{"title": title, "status": "not_a_pdf"}])
        records = web.run_records(self.out)
        # 合并成一条，且最终状态来自后写的 unfinished.jsonl
        self.assertEqual(len(records["rows"]), 1)
        self.assertEqual(records["rows"][0]["status"], "not_a_pdf")
        # 元数据没丢
        self.assertEqual(records["rows"][0]["citation_count"], 5)

    def test_a_publisher_filename_is_shown_with_its_real_title(self):
        # PubMed hands back "2153-8174-27-9-49404"; the list is unreadable
        # without the metadata saying which paper that was.
        title = "Prolonging breath-hold duration"
        (self.out / "2153-8174-27-9-49404.pdf").write_bytes(b"%PDF-1.4")
        self._write("results.jsonl", [{"title": title, "status": "found"}])
        records = web.run_records(self.out)
        self.assertNotIn("title", records["pdfs"][0])

        (self.out / f"{spider.safe_name(title)}.pdf").write_bytes(b"%PDF-1.4")
        records = web.run_records(self.out)
        named = [p for p in records["pdfs"] if p["name"].startswith("Prolonging")]
        self.assertEqual(named[0]["title"], title)

    def test_private_scratch_keys_never_reach_the_page(self):
        self._write("results.jsonl", [{"title": "T", "status": "found",
                                       "_fallback_tried": True}])
        records = web.run_records(self.out)
        self.assertNotIn("_fallback_tried", records["rows"][0])

    def test_a_list_only_run_is_marked_instead_of_looking_like_failures(self):
        (self.out / "run-mode.json").write_text('{"no_pdf": true}', encoding="utf-8")
        self._write("results.jsonl", [
            {"title": "One", "status": "found"},
            {"title": "Two", "status": "found"},
        ])
        records = web.run_records(self.out)
        self.assertTrue(records["no_pdf"])
        self.assertEqual(len(records["rows"]), 2)

    def test_an_empty_directory_is_an_empty_record_not_an_error(self):
        records = web.run_records(self.out)
        self.assertEqual(records["pdfs"], [])
        self.assertEqual(records["rows"], [])
        self.assertEqual(records["counts"]["unfinished"], 0)


class TopicSearchTests(unittest.TestCase):
    def test_copied_doi_is_resolved_as_a_single_identifier(self):
        for topic, doi in (
            ("（DOI：10.2307/2118030）。", "10.2307/2118030"),
            ("doi: 10.1038/nature14539.", "10.1038/nature14539"),
            ("https://doi.org/10.1038/NATURE14539?utm_source=clipboard#abstract", "10.1038/nature14539"),
            ("Card & Krueger (1994). Minimum wages and employment. doi:10.2307/2118030.",
             "10.2307/2118030"),
            ("(https://doi.org/10.1234/part%28a%29).", "10.1234/part(a)"),
            ("「10.1086/225469」", "10.1086/225469"),
            ("{10.1126/science.1060391}", "10.1126/science.1060391"),
            ("https://doi.org/10.1016%2Fj.jeconom.2020.12.001?ref=sample", "10.1016/j.jeconom.2020.12.001"),
            ("10.1234/{part}", "10.1234/{part}"),
            ("10.1234/(SICI)<44:5>tail", "10.1234/(sici)<44:5>tail"),
            ("doi:10.1234/a and doi:10.1234/b", ""),
            ("distribution of 10.1234/a observations", ""),
        ):
            with self.subTest(topic=topic):
                self.assertEqual(web.query_doi(topic), doi)

    def test_crossref_title_decodes_escaped_markup_without_eating_comparisons(self):
        row = web._crossref_item_row({"title": ["&lt;i&gt;Shakespeare&lt;/i&gt; &amp; Politics (x &lt; 2)"]})
        self.assertEqual(row["title"], "Shakespeare & Politics (x < 2)")

    def test_crossref_original_title_counts_in_chinese_topic_ranking(self):
        query = "「唐代边塞诗」＋ 生态翻译学"
        records = [
            {"DOI": "10.1234/poetry", "title": ["Eco-Translatology and Frontier Poems of the Tang Dynasty"],
             "original-title": ["生态翻译学视角下的唐代边塞诗英译"]},
            {"DOI": "10.1234/heritage", "title": ["生态翻译学视角下的非遗外宣英译"]},
        ]
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": records}}) as fetch:
            rows = web.topic_search(query, ["crossref"])["rows"]
        fields = urllib.parse.parse_qs(urllib.parse.urlparse(fetch.call_args.args[0]).query)["select"][0]
        self.assertIn("original-title", fields.split(","))
        self.assertEqual(rows[0]["original_title"], records[0]["original-title"][0])
        self.assertGreater(rows[0]["relevance"], rows[1]["relevance"])

    def test_shared_merge_keeps_the_published_record_and_open_preprint(self):
        edition = {"title": "A shared study", "type": "journal-article", "authors": "A. Smith",
                   "doi": "10.1234/published", "date": "2023", "relevance": 12}
        preprint = {**edition, "type": "preprint", "date": "2022", "doi": "10.1234/preprint",
                    "related_dois": [edition["doi"]], "pdf_url": "https://example.org/open.pdf",
                    "relevance": 17}
        for batches in ([[preprint], [edition]], [[edition], [preprint]]):
            row, = merge_batches(batches)
            self.assertEqual((row["doi"], row["date"], row["relevance"]), (edition["doi"], "2023", 17))
            self.assertEqual(row["pdf_url"], preprint["pdf_url"])
            self.assertEqual({version["doi"] for version in row["versions"]}, {edition["doi"], preprint["doi"]})
            merged_again, = merge_batches([[row], [preprint]])
            self.assertEqual(merged_again["versions"], row["versions"])

    def test_topic_discards_identifier_noise_and_preserves_partial_openalex_results(self):
        query = "zvxxiv9123不存在零候选 𠮷"
        with mock.patch.object(web, "_source_rows", return_value=[
            {"title": "不存在者之歌", "site": "crossref", "doi": "10.1234/unrelated"},
        ]):
            self.assertEqual(web.topic_search(query, ["crossref"])["rows"], [])
        first = {"title": "A relevant study", "site": "openalex", "doi": "10.1234/relevant"}
        with mock.patch.object(web, "_openalex_page", side_effect=[([first], True), TimeoutError("later page")]):
            result = web.topic_search("relevant study", ["openalex"])
        self.assertEqual([row["doi"] for row in result["rows"]], [first["doi"]])
        self.assertEqual(result["source_status"], {"openalex": "partial"})
        self.assertIn("timed out", result["source_errors_en"]["openalex"])

    def test_misspelled_citation_prefers_the_study_to_a_reply_or_replication(self):
        query = "minimun wages employement Card Krueger 1994"
        study = {"title": "Minimum Wages and Employment: A Case Study",
                 "authors": "David Card; Alan Krueger", "date": "1993",
                 "doi": "10.1234/study", "source_rank": 5}
        reply = {**study, "title": "Comment on Employment Effects of Minimum and Subminimum Wages",
                 "date": "1994", "doi": "10.1234/comment", "source_rank": 0}
        replication = {**study, "title": "Minimum Wages and Employment: Replication of Card and Krueger (1994)",
                       "authors": "Other Author", "doi": "10.1234/replication", "source_rank": 1}
        for candidate in (reply, replication):
            self.assertGreater(web._relevance_score(query, study), web._relevance_score(query, candidate))
        explicit = f"{query} comment"
        self.assertGreater(web._relevance_score(explicit, reply), web._relevance_score(explicit, study))

    def test_doi_search_uses_the_exact_record_and_skips_keyword_sources(self):
        doi = "10.1038/nature14539"
        with mock.patch.object(web, "_http_json", return_value={"message": {
            "DOI": doi, "title": ["Deep learning"], "author": [
                {"given": "Yann", "family": "LeCun"}],
        }}) as get:
            result = web.topic_search("https://doi.org/10.1038/NATURE14539",
                                      sources=["crossref", "arxiv"])
        get.assert_called_once_with(f"https://api.crossref.org/works/{doi}")
        self.assertEqual(result["skipped_sources"], ["arxiv"])
        self.assertEqual([(row["title"], row["authors"]) for row in result["rows"]],
                         [("Deep learning", "Yann LeCun")])

    def test_mixed_queries_expand_known_terms_and_keep_other_chinese_words(self):
        for original, expected in (
            ("双重差分 DID 多期处理 Callaway", "difference in differences multiple time periods Callaway"),
            ("Transformer 自注意力 Vaswani 2017", "Transformer self attention Vaswani 2017"),
            ("自注意力 古汉语 Transformer", "自注意力 古汉语 Transformer"),
            ("双重差分 多期处理", "双重差分 多期处理"),
        ):
            with self.subTest(topic=original), mock.patch.object(web, "_source_rows", return_value=[]) as source:
                web.topic_search(original, ["crossref"])
                source.assert_called_once_with("crossref", expected)

    def test_named_author_and_year_favor_the_original_paper(self):
        topic = "Transformer self attention Vaswani 2017"
        original = {"title": "Attention Is All You Need", "authors": "Ashish Vaswani",
                    "date": "2017", "source_rank": 5}
        later = {"title": "Music Transformer", "authors": "Other Author",
                 "date": "2018", "source_rank": 0}
        self.assertGreater(web._relevance_score(topic, original), web._relevance_score(topic, later))

    def test_chinese_segmentation_ranks_above_generic_imaging(self):
        query = "医学影像分割"
        segmentation = {"title": "基于ViT的医学图像分割", "source_rank": 7}
        imaging = {"title": "医学影像技术在医学影像诊断中的临床应用分析", "source_rank": 0}
        self.assertGreater(web._relevance_score(query, segmentation),
                           web._relevance_score(query, imaging))

    def test_study_number_distinguishes_related_trials(self):
        query = "semaglutide obesity randomized trial STEP 1"
        exact = {"title": "Once-Weekly Semaglutide in Adults with Overweight or Obesity",
                 "abstract": "In the STEP 1 randomized trial", "source_rank": 4,
                 "citation_count": 6586}
        other = {"title": "Semaglutide with Obesity: The STEP 3 Randomized Clinical Trial",
                 "source_rank": 0, "citation_count": 1000}
        self.assertGreater(web._relevance_score(query, exact), web._relevance_score(query, other))

    def test_method_alias_matches_the_original_residual_learning_title(self):
        query = "residual networks for image recognition"
        original = {"title": "Deep Residual Learning for Image Recognition",
                    "citation_count": 100000, "source_rank": 65, "doi": "10.1/original"}
        derivative = {"title": "Study of Residual Networks for Image Recognition",
                      "citation_count": 172, "source_rank": 0, "doi": "10.1/derivative"}
        self.assertGreater(web._relevance_score(query, original),
                           web._relevance_score(query, derivative))

    def test_first_gravitational_wave_discovery_bonus_applies_only_to_its_event(self):
        paper = {"title": "Observation of Gravitational Waves from a Binary Black Hole Merger",
                 "abstract": "This is the first direct detection of gravitational waves."}
        topic = "binary black hole gravitational wave detection"
        self.assertGreater(web._relevance_score(f"GW150914 {topic}", paper),
                           web._relevance_score(f"GW190521 {topic}", paper))

    def test_openalex_landing_page_does_not_enable_the_pdf_control(self):
        row = web._openalex_item_row({"title": "Paper", "open_access": {
            "oa_url": "https://example.test/article",
        }, "primary_location": {"pdf_url": "https://example.test/article.pdf", "is_oa": False}})
        self.assertFalse(row["pdf_url"])

    def test_same_doi_uses_crossref_journal_year_in_either_merge_order(self):
        openalex = {"title": "Paper", "site": "openalex", "date": "2022",
                    "doi": "https://doi.org/10.1/A"}
        crossref = {"title": "Paper", "site": "crossref", "date": "2023",
                    "type": "journal-article", "doi": "10.1/a"}
        for first, second in ((openalex, crossref), (crossref, openalex)):
            with self.subTest(first=first["site"]):
                merged = {}
                merge_rows(merged, [first.copy(), second.copy()])
                self.assertEqual(merged["doi:10.1/a"]["date"], "2023")
        merged = {}
        merge_rows(merged, [openalex.copy(), {**crossref, "doi": "10.1/b"}])
        self.assertEqual({key: row["date"] for key, row in merged.items()},
                         {"doi:10.1/a": "2022", "doi:10.1/b": "2023"})

    def test_openalex_page_uses_absolute_ranks_and_continues_past_blank_titles(self):
        items = [{"title": ""}] + [{"title": f"Paper {i}"} for i in range(1, 200)]
        with mock.patch.object(web, "_http_json", return_value={"results": items}) as get:
            result = web.topic_search("Paper", ["openalex"], openalex_page=2)
        get.assert_called_once()
        self.assertIn("page=2", get.call_args.args[0])
        self.assertEqual(result["next_page"], 3)
        self.assertEqual(result["source_counts"], {"openalex": 199})
        self.assertEqual(result["rows"][0]["source_rank"], 201)

    def test_openalex_stops_at_last_page_or_short_page(self):
        items = [{"title": f"Paper {i}"} for i in range(200)]
        for page, results in ((1, items[:1]), (5, items)):
            with self.subTest(page=page), mock.patch.object(
                    web, "_http_json", return_value={"results": results}):
                result = web.topic_search("Paper", ["openalex"], openalex_page=page)
            self.assertIsNone(result["next_page"])

    def test_source_budget_keeps_completed_openalex_pages(self):
        now = 0.0

        def source_read(_request, timeout, _check_cancelled):
            nonlocal now
            if not now:
                self.assertEqual(timeout, 12)
                now = 35
                return json.dumps({"results": [{"title": f"Paper {i}"} for i in range(200)]}).encode()
            self.assertEqual(timeout, 5)
            now += timeout
            raise TimeoutError("Later page did not finish")

        with mock.patch.object(web.time, "monotonic", side_effect=lambda: now), mock.patch.object(
            web, "read_response", side_effect=source_read,
        ) as read:
            result = web.topic_search("Paper", ["openalex"])
        self.assertEqual(read.call_count, 2)
        self.assertEqual(len(result["rows"]), 200)
        self.assertEqual(result["source_status"], {"openalex": "partial"})
        self.assertIn("timed out", result["source_errors_en"]["openalex"])

    def test_broad_query_adds_core_concept_candidates_on_second_openalex_page(self):
        first = {"title": "Grassland biodiversity productivity", "source_rank": 0}
        second = {"title": "Plant Diversity and Productivity Experiments in European Grasslands",
                  "source_rank": 0}
        noise = {"title": "Ocean diversity and productivity", "source_rank": 1}
        query = "grassland biodiversity productivity long term experiment"
        with mock.patch.object(web, "_openalex_page", side_effect=[
            ([first], True), ([second, noise], False),
        ]) as page:
            result = web.topic_search(query, ["openalex"], openalex_page=2)
        self.assertEqual({row["title"] for row in result["rows"]}, {first["title"], second["title"]})
        page.assert_called_with("grassland diversity productivity", 1, ("", ""))
        self.assertEqual(result["next_page"], 3)

    def test_recall_timeout_preserves_completed_primary_results(self):
        primary = {"title": "Grassland biodiversity productivity", "source_rank": 0}
        with mock.patch.object(web, "_openalex_page",
                               side_effect=[([primary], False), TimeoutError("slow")]):
            result = web.topic_search("grassland biodiversity productivity long term experiment",
                                      ["openalex"], openalex_page=1)
        self.assertEqual(result["source_status"], {"openalex": "partial"})
        self.assertEqual(len(result["rows"]), 1)

    def test_crossref_prefers_print_year_for_a_journal_article(self):
        row = web._crossref_item_row({
            "title": ["Paper"], "type": "journal-article",
            "issued": {"date-parts": [[2022]]}, "published-print": {"date-parts": [[2023, 5]]},
        })
        self.assertEqual(row["date"], "2023")

    def test_crossref_chinese_synonym_retains_original_query_and_matching_titles(self):
        first = {"title": ["医学影像的临床应用"], "doi": "10.1234/clinical"}
        wanted = {"title": ["一种医学图像分割算法"], "doi": "10.1234/segmentation"}
        noise = {"title": ["新型医疗器械"], "doi": "10.1234/noise"}
        with mock.patch.object(web, "_crossref_rows", side_effect=[[first], [wanted, noise]]) as fetch:
            rows = web.topic_search("医学影像分割", ["crossref"])["rows"]
        self.assertEqual(fetch.call_args_list, [
            mock.call("医学影像分割", ("", ""), title_lookup=True),
            mock.call("医学图像分割", ("", ""), title_lookup=True),
        ])
        self.assertEqual([row["doi"] for row in rows], [wanted["doi"]])

    def test_crossref_chinese_title_lookup_falls_back_to_bibliographic_search(self):
        years = ("2022", "2025")
        row = {"title": "翻译策略", "abstract": "文化传播与翻译学"}
        with mock.patch.object(web, "_crossref_rows", side_effect=[[], [row]]) as fetch:
            self.assertEqual(web._crossref_search("文化传播与翻译学", years), [row])
        self.assertEqual(fetch.call_args_list, [
            mock.call("文化传播与翻译学", years, title_lookup=True),
            mock.call("文化传播与翻译学", years),
        ])

    def test_date_filters_are_sent_to_openalex_and_crossref_before_pagination(self):
        years = ("2023", "2023")
        with mock.patch.object(web, "_http_json", return_value={}) as get:
            web._openalex_page("segmentation", 1, years)
            web._crossref_rows("segmentation", years)
        openalex, crossref = [
            urllib.parse.parse_qs(urllib.parse.urlsplit(call.args[0]).query)["filter"][0]
            for call in get.call_args_list
        ]
        self.assertEqual(openalex, "from_publication_date:2023-01-01,to_publication_date:2023-12-31")
        self.assertEqual(crossref, "from-pub-date:2023-01-01,until-pub-date:2023-12-31")

    def test_news_like_rows_rank_below_academic_ones(self):
        academic = {"title": "大语言模型在医学中的应用", "type": "article",
                    "venue": "中华医学杂志", "citation_count": 80, "doi": "10.1/a"}
        news = {"title": "大语言模型新闻资讯：今天发生了什么", "type": "article",
                "venue": "某某新闻", "citation_count": 0, "doi": ""}
        self.assertGreater(web._relevance_score("大语言模型", academic),
                           web._relevance_score("大语言模型", news))

    def test_trial_query_prefers_primary_report_over_pooled_outcomes(self):
        query = "treatment obesity randomized trial ABC 1"
        primary = {"title": "Treatment in Adults with Obesity", "citation_count": 5000,
                   "source_rank": 215, "doi": "10.1234/trial"}
        pooled = {"title": "Treatment in adults with obesity: Patient-reported outcomes in ABC 1–4 trials",
                  "abstract": "The randomized trial ABC 1 enrolled adults with obesity.",
                  "citation_count": 60, "source_rank": 5, "doi": "10.1234/pooled"}
        self.assertGreater(web._relevance_score(query, primary), web._relevance_score(query, pooled))
        self.assertGreater(web._relevance_score("patient-reported outcomes ABC 1", pooled),
                           web._relevance_score("patient-reported outcomes ABC 1", primary))

    def _openalex(self):
        return {"results": [
            {"title": "A paper", "publication_year": 2025, "cited_by_count": 7,
             "doi": "https://doi.org/10.1/a",
             "primary_location": {"landing_page_url": "https://a",
                                  "pdf_url": "https://a.pdf", "is_oa": True},
             "open_access": {"oa_url": "https://a.oa"},
             "abstract_inverted_index": {"Hello": [1], "world": [0]}},
            {"title": "Shared title", "publication_year": 2024,
             "cited_by_count": 1,
             "primary_location": {"landing_page_url": "https://s"}},
        ]}

    def _crossref(self):
        return {"message": {"items": [
            {"title": ["B paper"], "issued": {"date-parts": [[2023]]},
             "is-referenced-by-count": 2, "URL": "https://b",
             "license": [{"URL": "https://creativecommons.org/licenses/by/4.0"}],
             "link": [{"content-type": "application/pdf", "URL": "https://b.pdf"}],
             "abstract": "<jats:p>An abstract</jats:p>"},
            {"title": ["Shared title"], "issued": {"date-parts": [[2022]]},
             "is-referenced-by-count": 9, "URL": "https://s2"},
        ]}}

    def test_merges_both_sources_and_fills_missing_pdf_links(self):
        def response(url, **_):
            return self._openalex() if "openalex.org" in url else self._crossref()

        with mock.patch.object(web, "_http_json", side_effect=response):
            result = web.topic_search(
                "大语言模型", sources=["openalex", "crossref"])
        by_title = {row["title"]: row for row in result["rows"]}
        self.assertEqual(by_title["A paper"]["pdf_url"], "https://a.pdf")
        self.assertEqual(by_title["A paper"]["abstract"], "world Hello")
        self.assertEqual(by_title["B paper"]["abstract"], "An abstract")
        self.assertEqual(by_title["B paper"]["pdf_url"], "https://b.pdf")
        self.assertEqual(by_title["Shared title"]["url"], "https://s")
        self.assertEqual(by_title["Shared title"]["citation_count"], 9)
        self.assertTrue(result["no_pdf"])

    def test_language_routing_skips_sources_that_cannot_answer(self):
        calls = []

        def fake(source, query):
            calls.append((source, query))
            return [{"title": f"{source}-{query}", "status": "found"}]

        with mock.patch.object(web, "_source_rows", side_effect=fake):
            result = web.topic_search("大语言模型",
                                      sources=["openalex", "arxiv"])
        self.assertEqual(calls, [("openalex", "大语言模型")])
        self.assertEqual(result["language"], "zh")
        self.assertEqual(result["skipped_sources"], ["arxiv"])
        self.assertNotIn("arxiv", result["source_counts"])

    def test_english_routing_uses_all_latin_sources(self):
        calls = []

        def fake(source, query):
            calls.append((source, query))
            return [{"title": f"{source}-{query}", "status": "found"}]

        with mock.patch.object(web, "_source_rows", side_effect=fake):
            result = web.topic_search("large language model",
                                      sources=["openalex", "arxiv"])
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["language"], "en")
        self.assertFalse(result["skipped_sources"])


    def test_one_source_down_still_returns_the_other(self):
        with mock.patch.object(
                web, "_http_json", side_effect=[OSError("down"), self._crossref()]):
            result = web.topic_search(
                "topic", sources=["openalex", "crossref"])
        self.assertEqual(len(result["rows"]), 2)

    def test_both_sources_down_preserves_each_outcome(self):
        def response(url, **_):
            if "openalex.org" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            raise urllib.error.URLError(TimeoutError())

        with mock.patch.object(web, "_http_json", side_effect=response), mock.patch.object(web, "_topic_pause"):
            result = web.topic_search("topic", sources=["openalex", "crossref"])
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["source_status"], {"openalex": "failed", "crossref": "failed"})
        self.assertIn("HTTP 429", result["source_errors_en"]["openalex"])
        self.assertIn("timed out", result["source_errors_en"]["crossref"])


class SuggestTests(unittest.TestCase):
    def test_chinese_query_returns_local_research_terms(self):
        items = web.suggest_topics("大语言")
        self.assertTrue(items)
        self.assertTrue(any("大语言模型" in item["text"] for item in items))

    def test_english_query_merges_openalex_topics(self):
        with mock.patch.object(web, "_http_json", return_value={"results": [
                {"display_name": "Quantum Computing", "works_count": 123}]}):
            items = web.suggest_topics("quantum")
        self.assertEqual(items[0]["text"], "Quantum Computing")

    def test_remote_failure_falls_back_to_local(self):
        with mock.patch.object(web, "_http_json", side_effect=OSError("down")):
            items = web.suggest_topics("deep")
        self.assertTrue(items)


class MoreSourceTests(unittest.TestCase):
    def test_provider_releases_slot_when_body_exceeds_the_source_budget(self):
        from web import provider_limits

        url = "https://api.crossref.org/works"
        provider = provider_limits._Provider(threading.BoundedSemaphore(1))
        read_count = 0

        def check_budget():
            if read_count:
                raise TimeoutError("Source search timed out")

        def read_chunk(_size):
            nonlocal read_count
            read_count += 1
            return b"incomplete response"

        with mock.patch.dict(provider_limits._PROVIDERS, {"api.crossref.org": provider}), mock.patch(
            "urllib.request.urlopen",
        ) as fetch:
            response = fetch.return_value.__enter__.return_value
            response.read1.side_effect = read_chunk
            with self.assertRaises(TimeoutError):
                provider_limits.read_response(urllib.request.Request(url), 5, check_budget)
        self.assertEqual(read_count, 1)
        self.assertTrue(provider.slots.acquire(blocking=False))
        provider.slots.release()

    def test_provider_cooldown_blocks_other_crossref_calls(self):
        import urllib.request

        from web import provider_limits

        url = "https://api.crossref.org/works"
        error = urllib.error.HTTPError(url, 429, "rate limited", {"Retry-After": "60"}, None)
        provider = provider_limits._Provider(threading.BoundedSemaphore(1))
        with (
            mock.patch.dict(provider_limits._PROVIDERS, {"api.crossref.org": provider}),
            mock.patch("urllib.request.urlopen", side_effect=error) as fetch,
        ):
            for _ in range(2):
                with self.assertRaises(urllib.error.HTTPError) as failed:
                    provider_limits.read_response(urllib.request.Request(url), 5)
                self.assertEqual(failed.exception.code, 429)
        fetch.assert_called_once()

    def test_openreview_conference_keeps_only_its_own_venue(self):
        notes = [
            {"title": "An ICLR poster", "venue": "ICLR 2025 poster"},
            {"title": "A NeurIPS oral presentation", "venue": "NeurIPS 2025 Oral"},
            {"title": "An ICLR workshop paper", "venue": "ICLR 2025 Workshop"},
            {"title": "An ICLR undecided submission", "venue": "ICLR"},
            {"title": "A NeurIPS submission", "venue": "NeurIPS 2025 Submitted"},
            {"title": "A CoRR paper", "venue": "CoRR 2025"},
        ]
        for venue, expected in (("iclr", "An ICLR poster"), ("neurips", "A NeurIPS oral presentation")):
            with (
                self.subTest(venue=venue),
                mock.patch.object(web, "_http_json", return_value={"message": {"items": []}}),
                mock.patch.object(web, "_openreview_rows", side_effect=lambda query: [dict(row) for row in notes]),
            ):
                row, = web.topic_search("representations", [f"venue:{venue}"])["rows"]
                self.assertEqual((row["title"], row["site"]), (expected, f"venue:{venue}"))

    def test_engineering_conference_excludes_other_proceedings_and_checks_pdf_license(self):
        records = [
            {"title": ["Chip placement"], "DOI": "10.1145/main",
             "container-title": ["Proceedings of the 56th Annual Design Automation Conference 2019"],
             "link": [{"URL": "https://publisher.example/subscription.pdf", "content-type": "application/pdf"}]},
            {"title": ["Chip placement workshop"], "DOI": "10.1145/workshop",
             "container-title": ["Workshop at the Design Automation Conference"]},
            {"title": ["Chip placement in Asia"], "DOI": "10.1109/aspdac",
             "container-title": ["2025 Asia and South Pacific Design Automation Conference (ASP-DAC)"]},
        ]
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": records}}) as get:
            result = web.topic_search("chip placement", ["venue:dac"])
        row, = result["rows"]
        self.assertEqual((row["site"], row["doi"], row["pdf_url"]), ("venue:dac", "https://doi.org/10.1145/main", ""))
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(get.call_args.args[0]).query)
        self.assertEqual(params["query.container-title"], ["Design Automation Conference"])

    def test_engineering_journal_filters_by_issn(self):
        records = [{"title": ["A ring oscillator"], "DOI": "10.1109/jssc",
                    "container-title": ["IEEE Journal of Solid-State Circuits"],
                    "license": [{"URL": "https://creativecommons.org/licenses/by/4.0/"}],
                    "link": [{"URL": "https://publisher.example/open.pdf", "content-type": "application/pdf"}]}]
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": records}}) as get:
            row, = web.topic_search("ring oscillator", ["venue:jssc"])["rows"]
        self.assertEqual(row["pdf_url"], "https://publisher.example/open.pdf")
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(get.call_args.args[0]).query)
        self.assertEqual(params["filter"], ["issn:0018-9200"])

    def test_journal_retries_zero_titles_with_same_issn_and_years(self):
        item = {"title": ["OpeNPDN"], "DOI": "10.1109/tcad.2021.3132554"}
        with mock.patch.object(web, "_http_json", side_effect=[{}, {"message": {"items": [item]}}]) as fetch:
            row, = web.topic_search("OpenROAD", ["venue:tcad"], years=("2022", "2022"))["rows"]
        self.assertEqual(row["title"], "OpeNPDN")
        first, second = (
            urllib.parse.parse_qs(urllib.parse.urlsplit(call.args[0]).query)
            for call in fetch.call_args_list
        )
        self.assertEqual(first["filter"], second["filter"])
        self.assertEqual(first["query.title"], second["query"])

    def test_journal_uses_issn_and_year_range_with_alternate_container_title(self):
        item = {"title": ["Blood pressure control"], "DOI": "10.1001/example", "type": "journal-article",
                "container-title": ["JAMA: The Journal of the American Medical Association"],
                "issued": {"date-parts": [[2020]]}, "published-print": {"date-parts": [[2021]]}}
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": [item]}}) as get:
            row, = web.topic_search("blood pressure", ["venue:jama"], years=("2021", "2021"))["rows"]
        self.assertEqual(row["site"], "venue:jama")
        self.assertEqual(row["venue"], item["container-title"][0])
        self.assertEqual(row["date"], "2021")
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(get.call_args.args[0]).query)
        self.assertEqual(params["filter"], ["issn:0098-7484,from-pub-date:2021-01-01,until-pub-date:2021-12-31"])
        self.assertEqual(params["query.title"], ["blood pressure"])

    def test_journal_prefers_live_records_and_reports_cached_fallback_as_partial(self):
        from web import venue_index

        item = {"title": ["A historical Lancet paper"], "DOI": "10.1016/historical",
                "container-title": ["The Lancet"]}
        cached = {"title": "A recent Lancet paper", "site": "venue:lancet", "doi": "10.1016/recent",
                  "pdf_url": "https://publisher.example/subscription.pdf"}
        with (
            mock.patch.object(venue_index, "journal_db", return_value=Path(__file__)),
            mock.patch.object(venue_index, "search_index", side_effect=lambda *args: [dict(cached)]),
            mock.patch.object(web, "_http_json", side_effect=[{"message": {"items": [item]}}, OSError("timeout")]),
        ):
            live = web.topic_search("Lancet", ["venue:lancet"])
            partial = web.topic_search("Lancet", ["venue:lancet"])
        self.assertEqual([row["title"] for row in live["rows"]], [item["title"][0]])
        self.assertEqual([row["title"] for row in partial["rows"]], [cached["title"]])
        self.assertEqual(partial["rows"][0]["pdf_url"], "")
        self.assertEqual(partial["source_status"], {"venue:lancet": "partial"})

    def test_chinese_topic_queries_a_selected_chinese_journal(self):
        item = {"title": ["医学图像分割"], "DOI": "10.11834/example",
                "container-title": ["Journal of Image and Graphics"]}
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": [item]}}) as get:
            result = web.topic_search("医学图像分割", ["venue:jig", "venue:nejm"])
        self.assertEqual(result["sources"], ["venue:jig"])
        self.assertEqual(result["skipped_sources"], ["venue:nejm"])
        self.assertEqual(result["rows"][0]["title"], "医学图像分割")
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(get.call_args.args[0]).query)
        self.assertEqual(params["query.title"], ["医学图像分割"])
        self.assertEqual(params["filter"], ["issn:1006-8961"])

    def test_sigcomm_excludes_imc_and_poster_proceedings(self):
        items = [
            {"title": [title], "container-title": [container]}
            for title, container in (
                ("Data Center TCP", "Proceedings of the ACM SIGCOMM 2010 conference"),
                ("A network paper", "Proceedings of the 2014 ACM conference on SIGCOMM"),
                ("IMC paper", "Proceedings of the 10th ACM SIGCOMM conference on Internet measurement"),
                ("Poster", "Proceedings of the ACM SIGCOMM 2024 Conference: Posters and Demos"),
            )
        ]
        with mock.patch.object(web, "_http_json", return_value={"message": {"items": items}}):
            rows = web.topic_search("networks", ["venue:sigcomm"])["rows"]
        self.assertEqual({row["title"] for row in rows}, {"Data Center TCP", "A network paper"})

    def test_europepmc_maps_pmcid_pdf_and_doi(self):
        payload = {"resultList": {"result": [{
            "title": "A biomedical paper", "pubYear": "2024", "citedByCount": 3,
            "authorString": "A. Author, B. Author.", "abstractText": "Abstract.",
            "doi": "10.1/abc", "pmcid": "PMC123", "pmid": "999", "source": "MED",
            "isOpenAccess": "Y", "hasPDF": "Y",
            "fullTextUrlList": {"fullTextUrl": []},
        }]}}
        with mock.patch.object(web, "_http_json", return_value=payload) as fetch:
            rows = web._europepmc_rows("cancer")
        self.assertIn("pageSize=100&", fetch.call_args.args[0])
        self.assertEqual(rows[0]["pdf_url"],
                         "https://europepmc.org/articles/PMC123?pdf=render")
        self.assertEqual(rows[0]["doi"], "https://doi.org/10.1/abc")
        self.assertEqual(rows[0]["authors"], "A. Author, B. Author")

    def test_openreview_reads_nested_content(self):
        payload = {"notes": [{
            "id": "abc", "pdate": 1700000000000,
            "content": {"title": {"value": "A conference paper"},
                        "abstract": {"value": "Abstract."},
                        "authors": {"value": ["A", "B"]},
                        "pdf": {"value": "/pdf/abc.pdf"}},
        }]}
        with mock.patch.object(web, "_http_json", return_value=payload):
            rows = web._openreview_rows("agent")
        self.assertEqual(rows[0]["title"], "A conference paper")
        self.assertEqual(rows[0]["pdf_url"], "https://openreview.net/pdf/abc.pdf")
        self.assertEqual(rows[0]["authors"], "A, B")

    def test_hal_maps_file_and_doi(self):
        payload = {"response": {"docs": [{
            "title_s": ["Un article"], "authFullName_s": ["A", "B"],
            "producedDateY_i": 2024, "citationCount_i": 5,
            "doiId_s": "10.1/hal", "uri_s": "https://hal/x",
            "abstract_s": ["Résumé."], "fileMain_s": "https://hal/x.pdf",
        }]}}
        with mock.patch.object(web, "_http_json", return_value=payload):
            rows = web._hal_rows("x")
        self.assertEqual(rows[0]["pdf_url"], "https://hal/x.pdf")
        self.assertEqual(rows[0]["doi"], "https://doi.org/10.1/hal")

    def test_zenodo_maps_pdf_file(self):
        payload = {"hits": {"hits": [{
            "metadata": {"title": "Dataset paper", "doi": "10.5281/zenodo.1",
                         "publication_date": "2024-01-01",
                         "creators": [{"name": "A"}, {"name": "B"}],
                         "description": "<p>Abstract.</p>"},
            "files": [{"key": "paper.pdf", "links": {"self": "https://z/paper.pdf"}}],
            "links": {"self_html": "https://zenodo.org/records/1"},
        }]}}
        with mock.patch.object(web, "_http_json", return_value=payload):
            rows = web._zenodo_rows("x")
        self.assertEqual(rows[0]["pdf_url"], "https://z/paper.pdf")
        self.assertEqual(rows[0]["authors"], "A, B")
        self.assertEqual(rows[0]["abstract"], "Abstract.")

class FulltextTests(unittest.TestCase):
    def test_download_links_collects_pdf_and_doi(self):
        work = {
            "best_oa_location": {
                "is_oa": True, "pdf_url": "https://repo.example/paper.pdf",
                "landing_page_url": "https://repo.example/paper",
                "source": {"display_name": "Example Repository", "type": "repository"},
            },
            "locations": [],
            "open_access": {},
        }
        with mock.patch.object(web, "_openalex_work_for", return_value=work), \
                mock.patch.object(web, "_europepmc_doi_pdf", return_value=""), \
                mock.patch.object(web, "_unpaywall_options"):
            result = web.download_links("10.9999/unique-links-test",
                                        "A paper", "https://doi.org/10.9999/unique-links-test")
        urls = {option["url"] for option in result["options"]}
        self.assertIn("https://repo.example/paper.pdf", urls)
        self.assertIn("https://doi.org/10.9999/unique-links-test", urls)

    def test_europepmc_doi_fallback_finds_pmcid(self):
        payload = {"resultList": {"result": [{
            "pmcid": "PMC999", "fullTextUrlList": {"fullTextUrl": []},
            "isOpenAccess": "Y", "hasPDF": "Y", "doi": "10.1/x",
        }]}}
        with mock.patch.object(web, "_http_json", return_value=payload):
            url = web._europepmc_doi_pdf("10.1/x")
        self.assertEqual(url, "https://europepmc.org/articles/PMC999?pdf=render")

    def test_europepmc_does_not_offer_a_subscription_pdf(self):
        payload = {"resultList": {"result": [{
            "title": "Subscription paper", "doi": "10.1/x", "pmcid": "PMC999",
            "isOpenAccess": "N", "hasPDF": "Y", "fullTextUrlList": {"fullTextUrl": [{
                "documentStyle": "pdf", "availability": "Subscription required",
                "url": "https://example.test/subscription.pdf",
            }]},
        }]}}
        with mock.patch.object(web, "_http_json", return_value=payload):
            self.assertEqual(web._europepmc_rows("subscription")[0]["pdf_url"], "")
            self.assertEqual(web._europepmc_doi_pdf("10.1/x"), "")

    def test_europepmc_timeout_falls_back_to_lightweight_metadata(self):
        payload = {"resultList": {"result": [{"title": "A paper", "doi": "10.1/x"}]}}
        with mock.patch.object(web, "_http_json", side_effect=[TimeoutError(), payload]) as fetch:
            rows = web._europepmc_rows("topic")
        detailed, lightweight = fetch.call_args_list
        self.assertIn("resultType=core", detailed.args[0])
        self.assertEqual(detailed.kwargs["timeout"], 40)
        self.assertIn("resultType=lite", lightweight.args[0])
        self.assertEqual(lightweight.kwargs["timeout"], 10)
        self.assertEqual(rows[0]["doi"], "https://doi.org/10.1/x")

    def test_europepmc_does_not_repeat_both_requests_after_timeout(self):
        with mock.patch.object(web, "_http_json", side_effect=TimeoutError) as fetch:
            data = web.topic_search("cancer", ["europepmc"])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(data["source_status"]["europepmc"], "failed")
        self.assertIn("timed out", data["source_errors_en"]["europepmc"].lower())

    def test_doi_lookup_returns_the_primary_pdf(self):
        with mock.patch.object(web, "_http_json", return_value={
                "primary_location": {"pdf_url": "https://example.test/a.pdf"},
                "open_access": {"oa_url": "https://example.test/landing"}}):
            result = web.find_fulltext("https://doi.org/10.1234/abc")
        self.assertTrue(result["found"])
        self.assertEqual(result["pdf_url"], "https://example.test/a.pdf")
        self.assertEqual(result["via"], "OpenAlex DOI")

    def test_doi_lookup_returns_repository_pdf_when_open_url_is_a_landing_page(self):
        with mock.patch.object(web, "_http_json", return_value={
                "primary_location": {"landing_page_url": "https://example.test/landing"},
                "open_access": {"oa_url": "https://example.test/landing"},
                "locations": [{"pdf_url": "https://arxiv.org/pdf/1706.03762", "is_oa": True}]}):
            result = web.find_fulltext("10.48550/arXiv.1706.03762")
        self.assertEqual(result["pdf_url"], "https://arxiv.org/pdf/1706.03762")

    def test_a_miss_is_an_answer_not_an_exception(self):
        with mock.patch.object(web, "_http_json", side_effect=OSError("down")), \
                mock.patch.object(web, "_openalex_rows", return_value=[]):
            result = web.find_fulltext("10.1234/missing", "Some paper")
        self.assertFalse(result["found"])
        self.assertEqual(result["pdf_url"], "")

    def test_title_fallback_requires_a_close_match(self):
        rows = [{"title": "Other paper", "pdf_url": "https://bad.pdf"},
                {"title": "A Study of Deep Learning", "pdf_url": "https://good.pdf"}]
        with mock.patch.object(web, "_http_json", side_effect=OSError("no doi")), \
                mock.patch.object(web, "_openalex_rows", return_value=rows):
            result = web.find_fulltext("", "A study of deep learning")
        self.assertTrue(result["found"])
        self.assertEqual(result["pdf_url"], "https://good.pdf")


class SafeDirTests(unittest.TestCase):
    def test_the_runs_root_itself_is_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = web.DEFAULT_RUNS_DIR
            web.DEFAULT_RUNS_DIR = Path(tmp).resolve()
            try:
                self.assertIsNotNone(web._safe_dir(web.DEFAULT_RUNS_DIR / "one"))
            finally:
                web.DEFAULT_RUNS_DIR = original

    def test_a_path_outside_the_root_is_refused(self):
        # Without this, ?dir= would read any directory on the machine.
        with tempfile.TemporaryDirectory() as tmp:
            original = web.DEFAULT_RUNS_DIR
            web.DEFAULT_RUNS_DIR = (Path(tmp) / "runs").resolve()
            web.DEFAULT_RUNS_DIR.mkdir(parents=True, exist_ok=True)
            try:
                self.assertIsNone(web._safe_dir(str(Path(tmp) / "elsewhere")))
                self.assertIsNone(web._safe_dir(str(Path(tmp).parent)))
            finally:
                web.DEFAULT_RUNS_DIR = original

    def test_an_empty_value_is_refused(self):
        self.assertIsNone(web._safe_dir(""))


class ProgressParsingTests(unittest.TestCase):
    def _job(self):
        return web.Job(id="t", kind="run", argv=[], output=Path("."))

    def test_candidates_and_downloads_are_read_out_of_the_log(self):
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO [arxiv] 读取到 5 条候选结果")
        self.assertEqual(job.sites["arxiv"]["candidates"], 5)
        self.assertEqual(job.sites["arxiv"]["state"], "found")
        web.parse_progress(job, "19:00:05 INFO [arxiv] 关键词「x」下载 3 个")
        self.assertEqual(job.sites["arxiv"]["downloaded"], 3)
        self.assertEqual(job.sites["arxiv"]["state"], "done")

    def test_the_api_legs_phrasing_is_understood_too(self):
        # Browser sites say "候选结果", API sites say "结构化结果".  Matching
        # only the first left every API site showing 0 candidates in a run that
        # had actually read two -- measured, and the reason this test exists.
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO [arxiv] API 读取到 2 条结构化结果")
        self.assertEqual(job.sites["arxiv"]["candidates"], 2)
        self.assertEqual(job.sites["arxiv"]["state"], "found")

    def test_candidates_survive_a_later_download_line(self):
        # The two lines arrive at different moments and must accumulate.
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO [arxiv] API 读取到 2 条结构化结果")
        web.parse_progress(job, "19:00:09 INFO [arxiv] 关键词「x」下载 2 个")
        self.assertEqual(job.sites["arxiv"]["candidates"], 2)
        self.assertEqual(job.sites["arxiv"]["downloaded"], 2)
        self.assertEqual(job.sites["arxiv"]["state"], "done")

    def test_a_failure_line_does_not_erase_what_was_already_read(self):
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO [pubmed] API 读取到 2 条结构化结果")
        web.parse_progress(job, "19:00:02 WARNING [pubmed] PDF 响应不是 PDF 文件: x")
        # 这一行没有进度信息，不该把状态打回不确定
        self.assertEqual(job.sites["pubmed"]["state"], "found")


    def test_a_line_that_is_not_about_a_site_changes_nothing(self):
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO 本地索引: /tmp/index.db")
        self.assertEqual(job.sites, {})

    def test_an_unknown_site_name_is_ignored(self):
        job = self._job()
        web.parse_progress(job, "19:00:00 INFO [not-a-real-site] 读取到 9 条候选结果")
        self.assertEqual(job.sites, {})


class AnalysisTests(unittest.TestCase):
    """The derived numbers on the results page: years, per-site, duplicates."""

    def _rows(self, *rows):
        return list(rows)

    def test_years_are_read_out_of_whatever_date_format_the_site_used(self):
        # PubMed says "2026Oct11", arXiv says "2016-09-15", CNKI says "2021".
        rows = self._rows(
            {"date": "2016-09-15"}, {"date": "2026Oct11"}, {"date": "2021"},
            {"date": ""}, {"title": "no date at all"})
        histogram = web._year_histogram(rows)
        self.assertEqual(histogram, {"2016": 1, "2021": 1, "2026": 1})

    def test_the_histogram_is_sorted_by_year(self):
        rows = [{"date": "2020"}, {"date": "2010"}, {"date": "2015"}]
        self.assertEqual(list(web._year_histogram(rows)), ["2010", "2015", "2020"])

    def test_per_site_counts_what_was_found_and_what_landed(self):
        rows = self._rows(
            {"site": "arxiv", "status": "downloaded"},
            {"site": "arxiv", "status": "found"},
            {"site": "pubmed", "status": "not_a_pdf"},
            {"site": "", "status": "found"})
        self.assertEqual(web._by_site(rows),
                         {"arxiv": {"found": 2, "downloaded": 1},
                          "pubmed": {"found": 1, "downloaded": 0}})

    def test_a_paper_from_two_sites_is_reported_once(self):
        rows = self._rows(
            {"title": "Same Paper", "site": "arxiv"},
            {"title": "Same Paper", "site": "cnki"},
            {"title": "Lonely Paper", "site": "arxiv"})
        duplicates = web._duplicates(rows)
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(duplicates[0]["title"], "Same Paper")
        self.assertEqual(sorted(duplicates[0]["sites"]), ["arxiv", "cnki"])

    def test_the_same_site_twice_is_not_a_duplicate(self):
        rows = self._rows({"title": "T", "site": "arxiv"},
                          {"title": "T", "site": "arxiv"})
        self.assertEqual(web._duplicates(rows), [])


class FrontEndContractTests(unittest.TestCase):
    """The page and its scripts have to agree on element ids.

    A renamed id fails quietly: ``getElementById`` returns null, the listener is
    never attached, and the control just stops working while the page still
    looks fine.  That happened for real -- the run button lost its id during a
    rewrite and only the browser console said so.

    These checks are deliberately shallow (regexes, not a parser).  The deep
    ones live in Node: ``web/check_js.mjs`` loads every module for real and
    verifies the import graph, and ``tests/js/`` unit-tests the pure helpers.
    Shallow-but-fast here, authoritative-but-slow there.
    """

    @classmethod
    def setUpClass(cls):
        cls.html = (web.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        cls.css = (web.STATIC_DIR / "style.css").read_text(encoding="utf-8")
        cls.modules = {
            path.name: path.read_text(encoding="utf-8")
            for path in sorted((web.STATIC_DIR / "js").glob("*.js"))
        }
        cls.js = "\n".join(cls.modules.values())

    def test_the_module_tree_is_there(self):
        self.assertGreaterEqual(len(self.modules), 8, "前端应该已经拆成模块")
        self.assertIn("main.js", self.modules)

    def test_the_page_loads_the_entry_as_a_module(self):
        # 少了 type="module" 就只剩 import/export 的语法错误，页面一片空白。
        self.assertIn('type="module"', self.html)
        self.assertIn('src="js/main.js"', self.html)

    def test_the_old_single_file_is_gone(self):
        self.assertFalse((web.STATIC_DIR / "app.js").exists(),
                         "app.js 已被 js/ 模块树取代，留着会让人以为它还在生效")

    def test_a_focused_input_keeps_a_theme_aware_background(self):
        # 曾经 input:focus 写死 #0b0d10，浅色主题一敲字就变成黑底黑字，
        # 看起来像输入框坏了。焦点底色必须是令牌，两套主题各给一次。
        focused = self._rule_for(
            'input[type="text"]:focus, input[type="number"]:focus, select:focus')
        self.assertIn("var(--field-focus)", focused)
        self.assertNotIn("#0b0d10", focused)
        self.assertRegex(self.css, r":root\s*\{[^}]*--field-focus")
        light = re.search(r'\[data-theme="light"\]\s*\{([^}]*)\}', self.css)
        self.assertIsNotNone(light)
        self.assertIn("--field-focus", light.group(1))

    def test_the_tutorial_has_a_button_and_a_dialog(self):
        # 教程不是装饰：没有入口，第一次打开的人只能猜。
        self.assertIn('id="help-btn"', self.html)
        self.assertIn('id="help"', self.html)
        self.assertIn('id="help-close"', self.html)

    def test_the_app_has_logs_without_stop_or_quit_controls(self):
        self.assertNotIn('id="quit-btn"', self.html)
        self.assertNotIn('id="stop-btn"', self.html)
        self.assertIn('id="service-log"', self.html)
        self.assertIn('id="log"', self.html)
        self.assertNotIn('id="log-filter"', self.html)

    def test_every_id_the_scripts_look_up_exists_in_the_markup(self):
        markup = set(re.findall(r'id="([^"]+)"', self.html))
        # 只看 $(，不看 $$（后者是 querySelectorAll，参数是选择器不是 id）。
        wanted = set(re.findall(r'(?<!\$)\$\("([^"]+)"\)', self.js))
        missing = sorted(wanted - markup)
        self.assertEqual(missing, [], f"脚本引用了 HTML 里没有的 id: {missing}")

    def test_only_the_templating_module_writes_inner_html(self):
        # 这是「默认转义」这个设计真正落地的地方：只要还有第二处直接写
        # innerHTML，那里就没走 html``，漏一处不会报错、只会变成注入。
        offenders = []
        for name, source in self.modules.items():
            if name == "html.js":
                continue
            for match in re.finditer(r"\.(innerHTML|outerHTML|insertAdjacentHTML)\b", source):
                line = source[:match.start()].count("\n") + 1
                offenders.append(f"{name}:{line}")
        self.assertEqual(offenders, [],
                         "只有 html.js 的 render() 可以写 innerHTML：" + "、".join(offenders))

    def test_no_module_uses_document_write(self):
        for name, source in self.modules.items():
            self.assertNotIn("document.write", source, name)

    def test_the_style_and_script_files_are_actually_served(self):
        # index.html 里写的路径必须真的存在，否则浏览器 404 而页面只是不工作。
        for asset in ("style.css", "js/main.js"):
            self.assertTrue((web.STATIC_DIR / asset).is_file(), asset)

    def test_the_page_has_one_main_area_with_native_dialogs(self):
        self.assertIn('<main class="layout" id="workspace">', self.html)
        self.assertNotIn('role="tablist"', self.html)
        self.assertIn('<dialog class="modal"', self.html)
        self.assertIn('aria-labelledby="history-title"', self.html)
        self.assertIn('aria-labelledby="library-title"', self.html)

    def test_the_page_keeps_history_and_favorites_without_saved_search_automation(self):
        topbar = self.html.split('<header class="topbar">', 1)[1].split("</header>", 1)[0]
        self.assertIn('id="history-btn" aria-haspopup="dialog"', topbar)
        self.assertIn('id="library-btn" aria-haspopup="dialog"', topbar)
        for removed in ("manual-search", "stats-box", "tool-menu", "save-search-btn",
                        "saved-check", "snowball", "export-format", "research-years"):
            self.assertNotIn(f'id="{removed}"', self.html)

    def test_the_site_picker_uses_real_checkboxes(self):
        self.assertIn('<div class="source-strip">', self.html)
        self.assertNotIn('class="search-sources"', self.html)
        self.assertLess(self.html.index('id="api-sources"'), self.html.index('id="pack-venues"'))
        defaults = re.findall(r'<input type="checkbox" data-source="([^"]+)" checked>', self.html)
        self.assertEqual(tuple(defaults), web.DEFAULT_TOPIC_SOURCES)

    def test_the_stylesheet_defines_both_themes(self):
        # 主题切换靠 data-theme 覆盖令牌；只写一套会让浅色下读不清。
        self.assertIn(":root {", self.css)
        self.assertIn('[data-theme="light"]', self.css)

    def test_every_token_the_light_theme_overrides_exists_in_the_dark_one(self):
        dark = self.css.split("[data-theme=\"light\"]")[0]
        light = self.css.split("[data-theme=\"light\"]", 1)[1].split("}", 1)[0]
        dark_tokens = set(re.findall(r"(--[a-z-]+):", dark))
        light_tokens = set(re.findall(r"(--[a-z-]+):", light))
        unknown = sorted(light_tokens - dark_tokens)
        self.assertEqual(unknown, [], f"浅色主题引用了未定义的令牌: {unknown}")

    def test_the_theme_is_set_before_the_stylesheet_loads(self):
        # 否则浅色系统上会先闪一下深色。
        head = self.html.split("</head>", 1)[0]
        self.assertLess(head.index("localStorage.getItem"), head.index('href="style.css"'))

    def test_no_module_has_an_unclosed_template_literal(self):
        # A stray backtick is the one syntax error that produces a page which
        # still renders but does nothing; the browser console catches it in a
        # real run, and this catches it before that.
        for name, source in self.modules.items():
            self.assertEqual(source.count("`") % 2, 0, f"{name} 的反引号数量不是偶数")

    def _rule_for(self, selector: str) -> str:
        # 用拼接而不是 f-string：f-string 会把开头的 \{ 当成替换字段，
        # 于是模式里凭空多出一个反斜杠，永远匹配不到（这里踩过）。
        pattern = re.escape(selector) + r"\s*\{([^}]*)\}"
        match = re.search(pattern, self.css)
        self.assertIsNotNone(match, f"样式表里没有 {selector}")
        return match.group(1)


@unittest.skipUnless(shutil.which("node"), "没装 node，跳过前端静态检查")
class NodeCheckTests(unittest.TestCase):
    """Run the real front-end checks: module graph plus the pure unit tests.

    These live in Node because that is where the modules can actually be loaded.
    The Python suite runs them so that ``pwsh -File run-tests.ps1`` covers the
    front end too, instead of the checks only running when someone remembers.
    """

    ROOT = web.ROOT

    def _run(self, *args):
        return subprocess.run(
            ["node", *args],
            cwd=self.ROOT, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180,
        )

    def test_the_module_graph_is_sound(self):
        done = self._run("web/check_js.mjs")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("模块图 OK", done.stdout)

    def test_the_pure_helpers_pass_their_unit_tests(self):
        files = sorted(str(path) for path in (self.ROOT / "tests" / "js").glob("*.test.mjs"))
        self.assertTrue(files, "tests/js 下应该有测试文件")
        done = self._run("--test", *files)
        self.assertEqual(done.returncode, 0, done.stdout[-4000:] + done.stderr[-2000:])


class HttpTests(unittest.TestCase):
    """A real server on a real port, because the routing is the point."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._original = web.DEFAULT_RUNS_DIR
        web.DEFAULT_RUNS_DIR = Path(cls._tmp.name).resolve()
        # One finished run to look at, so the file endpoints have something real.
        cls.run_dir = web.DEFAULT_RUNS_DIR / "20260101-000000-demo"
        cls.run_dir.mkdir(parents=True)
        (cls.run_dir / "Paper.pdf").write_bytes(b"%PDF-1.4 demo")
        (cls.run_dir / "Paper.txt").write_text("neural networks are useful",
                                               encoding="utf-8")
        (cls.run_dir / "results.jsonl").write_text(
            json.dumps({"title": "Paper", "site": "arxiv", "date": "2024",
                        "status": "downloaded"}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        cls.handler = web.Handler
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        web.DEFAULT_RUNS_DIR = cls._original
        cls._tmp.cleanup()

    def _get(self, path):
        with urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as response:
            return response.status, response.read()

    def _post(self, path, body):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()


    def test_the_site_list_excludes_retired_browser_sources(self):
        status, body = self._get("/api/sites")
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertTrue(web.BROWSER_SEARCH_SITES.isdisjoint(
            {site["name"] for site in payload["sites"]}))
        self.assertIn("access_labels", payload)

    def test_topic_search_rejects_semantic_scholar(self):
        with self.assertRaises(HTTPError) as caught:
            self._post("/api/topic", {"topic": "paper", "sources": ["semantic-scholar"]})
        self.assertEqual(caught.exception.code, 400)

    def test_every_site_name_is_distinct(self):
        payload = json.loads(self._get("/api/sites")[1])
        names = [site["name"] for site in payload["sites"]]
        self.assertEqual(len(names), len(set(names)))

    def test_the_front_page_is_served(self):
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("ScholarSpider".encode("utf-8"), body)

    def test_the_page_and_search_api_share_the_startup_year(self):
        year = date.today().year
        self.assertIn(f'data-search-years="1900:{year}"'.encode("ascii"), self._get("/")[1])
        with mock.patch.object(web, "topic_search", return_value={"rows": []}) as search:
            status, _ = self._post("/api/topic", {"topic": "paper", "year_to": str(year)})
            self.assertEqual(status, 200)
            search.assert_called_once_with("paper", None, years=("", str(year)))
            with self.assertRaises(HTTPError) as caught:
                self._post("/api/topic", {"topic": "paper", "year_to": str(year + 1)})
            self.assertEqual(caught.exception.code, 400)
            self.assertEqual(search.call_count, 1)

    def test_the_stylesheet_and_script_are_served(self):
        for path in ("/style.css", "/js/main.js"):
            status, body = self._get(path)
            self.assertEqual(status, 200, path)
            self.assertGreater(len(body), 500, path)

    def test_every_module_the_page_needs_is_served(self):
        # 模块在子目录里。曾经只服务 static/ 第一层的文件，于是 index.html
        # 正常、每个模块都 404——页面看起来就是「什么都没发生」。
        for path in sorted((web.STATIC_DIR / "js").glob("*.js")):
            status, _ = self._get(f"/js/{path.name}")
            self.assertEqual(status, 200, path.name)

    def test_static_serving_cannot_walk_out_of_the_directory(self):
        for path in ("/js/../../server.py", "/%2e%2e/%2e%2e/server.py",
                     "/../academic_spider.py", "/js/..%2f..%2fREADME.md"):
            with self.assertRaises(HTTPError) as caught:
                self._get(path)
            self.assertEqual(caught.exception.code, 404, path)

    def test_a_missing_asset_is_a_404_not_a_crash(self):
        with self.assertRaises(HTTPError) as caught:
            self._get("/js/nope.js")
        self.assertEqual(caught.exception.code, 404)

    def test_a_file_request_cannot_leave_the_runs_directory(self):
        # HttpTests has no output directory at all, so any name must fail --
        # and it must fail as a client error, not by reading the checkout.
        with self.assertRaises(HTTPError) as caught:
            self._get("/api/file?name=..%2F..%2FREADME.md&dir=")
        self.assertIn(caught.exception.code, (400, 404))

    def test_a_file_request_without_a_name_is_refused(self):
        with self.assertRaises(HTTPError) as caught:
            self._get("/api/file")
        self.assertEqual(caught.exception.code, 400)

    def test_an_unknown_page_is_a_404(self):
        with self.assertRaises(HTTPError) as caught:
            self._get("/nope.html")
        self.assertEqual(caught.exception.code, 404)

    def test_the_state_endpoint_answers_before_anything_has_run(self):
        status, body = self._get("/api/state")
        self.assertEqual(status, 200)
        self.assertIsNone(json.loads(body)["current"])


class _StubLaunch:
    """Stands in for ``web._launch``: records the argv instead of crawling.

    Substituting it is not a shortcut around the hard part.  What these routes
    *do* is build an argv out of a JSON body and guard the output directory;
    actually starting `academic_spider.py` would test the crawler (which has its
    own suite) and take minutes per case.  The argv is where the bugs live --
    a dropped `--headed`, a lost `--profile`, an `--limit` that silently stayed
    at its default all produce a run that looks fine and does the wrong thing.
    """

    def __init__(self, fail: bool = False, error: str = "无法启动子进程: stub"):
        self.calls: list[dict] = []
        self.fail = fail
        self.error = error

    def __call__(self, kind, argv, output, title):
        self.calls.append({"kind": kind, "argv": list(argv),
                           "output": output, "title": title})
        if not self.fail:
            output.mkdir(parents=True, exist_ok=True)
        job = web.Job(id=f"stub{len(self.calls)}", kind=kind, argv=list(argv),
                      output=output, title=title)
        if self.fail:
            job.status = "failed"
            job.error = self.error
        return job

    def argv(self, index: int = 0) -> list[str]:
        return self.calls[index]["argv"]


class _FakeProcess:
    def __init__(self, lines=(), returncode=0, explode=False):
        self._explode = explode
        self._lines = list(lines)
        self.returncode = returncode
        self.terminated = False
        self.stdout = self._reader()

    def _reader(self):
        for line in self._lines:
            yield line + "\n"
        if self._explode:
            raise OSError("管道断了")

    def wait(self):
        return self.returncode

    def terminate(self):
        self.terminated = True


class HttpRouteTests(unittest.TestCase):
    """Every route, against a real server, with the child process stubbed out.

    `HttpTests` above covers the read-only surface.  This class is about the
    routes that *act* -- they are the ones where a wrong answer starts a run you
    did not ask for, or refuses one you did.
    """

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._original_runs_dir = web.DEFAULT_RUNS_DIR
        web.DEFAULT_RUNS_DIR = Path(cls._tmp.name).resolve() / "runs"
        web.DEFAULT_RUNS_DIR.mkdir(parents=True, exist_ok=True)

        cls.run_dir = web.DEFAULT_RUNS_DIR / "20260101-000000-demo"
        cls.run_dir.mkdir(parents=True, exist_ok=True)
        (cls.run_dir / "Paper.pdf").write_bytes(b"%PDF-1.4 demo")
        (cls.run_dir / "Paper.txt").write_text(
            "neural networks are very useful indeed", encoding="utf-8")
        cls._write(cls.run_dir / "results.jsonl", [
            {"title": "Paper", "site": "arxiv", "date": "2024", "status": "downloaded"}])
        cls._write(cls.run_dir / "unfinished.jsonl", [
            {"title": "Missing One", "site": "cnki", "status": "found"},
            {"title": "Missing Two", "site": "cnki", "status": "found"}])

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.server.daemon_threads = True
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        web.DEFAULT_RUNS_DIR = cls._original_runs_dir
        cls._tmp.cleanup()

    @staticmethod
    def _write(path, rows):
        path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8")

    def setUp(self):
        # The handlers read and write module globals; a test that leaves a job
        # behind turns the next test's "no task is running" into a 409.
        self._saved = (dict(web._JOBS), web._CURRENT, web._LAST_JOB, dict(web._procs))
        web._JOBS.clear()
        web._CURRENT = None
        web._LAST_JOB = None
        web._procs.clear()

    def tearDown(self):
        jobs, current, last, procs = self._saved
        web._JOBS.clear()
        web._JOBS.update(jobs)
        web._CURRENT = current
        web._LAST_JOB = last
        web._procs.clear()
        web._procs.update(procs)

    # -- helpers -----------------------------------------------------------

    def _stub(self, fail: bool = False) -> _StubLaunch:
        stub = _StubLaunch(fail=fail)
        original = web._launch
        web._launch = stub
        self.addCleanup(lambda: setattr(web, "_launch", original))
        return stub

    def _busy(self):
        """A job that is running right now, so the 409 branches are reachable."""
        job = web.Job(id="busy", kind="run", argv=[], output=self.run_dir)
        web._CURRENT = job
        web._JOBS[job.id] = job
        return job

    def _post(self, path, body):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())


    def _get(self, path):
        with urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as response:
            return response.status, response.read()

    def _refused(self, method, path, body=None, code=400):
        """Assert a 4xx and return the decoded message."""
        if method == "GET":
            call = lambda: self._get(path)  # noqa: E731
        elif method == "DELETE":
            call = lambda: self._delete(path)  # noqa: E731
        else:
            call = lambda: self._post(path, body or {})  # noqa: E731
        with self.assertRaises(HTTPError) as caught:
            call()
        self.assertEqual(caught.exception.code, code)
        return json.loads(caught.exception.read())

    def test_retired_browser_search_route_does_not_launch_any_process(self):
        with mock.patch.object(web, "_launch") as launch:
            data = self._refused("POST", "/api/run", {
                "keywords": ["医学影像分割"], "sites": ["cnki", "wanfang", "cqvip"],
            }, code=410)
        self.assertIn("Automated searches", data["error_en"])
        launch.assert_not_called()

    def test_topic_search_returns_metadata_rows_without_a_job(self):
        with mock.patch.object(
                web, "topic_search",
                return_value={"rows": [{"title": "T"}], "no_pdf": True}):
            status, payload = self._post("/api/topic", {"topic": "大语言模型"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["rows"][0]["title"], "T")

    def test_topic_search_requires_a_topic(self):
        payload = self._refused("POST", "/api/topic", {})
        self.assertIn("主题", payload["error"])

    def test_cancelled_search_does_not_contact_its_source(self):
        search_id = "f" * 32
        self.assertEqual(self._post("/api/topic/cancel", {"search_id": search_id})[0], 200)
        with mock.patch.object(web, "_http_json") as fetch:
            self._refused("POST", "/api/topic",
                          {"topic": "Paper", "sources": ["openalex"], "search_id": search_id},
                          code=409)
        fetch.assert_not_called()

    def test_library_writes_are_persistent_and_import_does_not_overwrite_existing_entries(self):
        entry = {"key": "doi:10.1/a", "row": {"title": "Paper"}, "tags": ["core"], "note": "keep"}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            saved = self._post("/api/collections", {
                "collection": "library", "mode": "save", "entries": [entry],
            })
            self.assertEqual(saved[1]["library"], [entry])
            merged = self._post("/api/collections", {
                "collection": "library", "mode": "merge", "entries": [{**entry, "note": "old"}],
            })
            self.assertEqual(merged[1]["library"], [entry])
            self.assertEqual(json.loads(self._get("/api/collections")[1])["library"], [entry])
            self.assertEqual(self._post("/api/collections", {
                "collection": "library", "mode": "remove", "entries": [{"key": entry["key"]}],
            })[1]["library"], [])

    def test_backup_restore_merges_both_collections_in_one_write(self):
        existing = {"key": "doi:10.1/test", "row": {"title": "Existing"}, "note": "local"}
        added = {"key": "title:newpaper", "row": {"title": "New paper"},
                 "tags": ["methods"], "note": "backup note"}
        search = {"key": "history:term", "query": "term", "sources": ["crossref"],
                  "years": ["2020", "2023"], "browserSites": []}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            self.assertEqual(self._post("/api/collections", {
                "collection": "library", "mode": "save", "entries": [existing],
            })[0], 200)
            backup = {"version": 1, "library": [{**existing, "note": "remote"}, added], "searches": [search]}
            status, restored = self._post("/api/collections", {"backup": backup})
            self.assertEqual(status, 200)
            self.assertEqual(restored, {"library": [existing, added], "searches": [search]})
            invalid = {**backup, "library": [], "searches": [{**search, "years": ["2023", "2020"]}]}
            self._refused("POST", "/api/collections", {"backup": invalid})
            self.assertEqual(json.loads(self._get("/api/collections")[1]), restored)

    def test_web_and_terminal_share_library_groups_and_strategies(self):
        saved = {"key": "title:paper", "row": {"title": "Paper"}, "note": "keep", "tags": ["old"]}
        search = {"key": "history:topic", "query": "Topic", "sources": ["crossref"],
                  "years": ["2020", "2023"]}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            for collection, entry in (("library", saved), ("searches", search)):
                self.assertEqual(self._post("/api/collections", {
                    "collection": collection, "mode": "save", "entries": [entry],
                })[0], 200)
            self.assertEqual(spider.main(["library", "--organize", "1", "--group", "Reading",
                                          "--add-tag", "methods", "--remove-tag", "old"]), 0)
            self.assertEqual(spider.main(["strategy", "My topic", "--from-history", "1"]), 0)
            data = json.loads(self._get("/api/collections")[1])
            self.assertEqual(data["library"], [{**saved, "group": "Reading", "tags": ["methods"]}])
            self.assertEqual(data["strategies"][0]["query"], "Topic")
            self.assertEqual(self._post("/api/collections", {"backup": {"version": 1, **data}})[1], data)
            with mock.patch.object(web, "topic_search", return_value={"rows": [], "source_errors": {}}) as fetch:
                self.assertEqual(spider.main(["strategy", "my topic"]), 0)
            fetch.assert_called_once_with("Topic", ["crossref"], years=("2020", "2023"))

    def test_web_and_terminal_share_undo_batches(self):
        saved = {"key": "title:saved", "row": {"title": "Saved"}, "note": "original",
                 "tags": ["methods"]}
        newest = {**saved, "note": "edited after deletion"}
        search = {"key": "history:study", "query": "Study", "sources": ["crossref"],
                  "years": ["2020", "2023"]}
        legacy = {**search, "key": "legacy:study", "query": " study "}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            def post(name, mode, entries=()):
                return self._post("/api/collections", {
                    "collection": name, "mode": mode, "entries": list(entries),
                })[1]

            post("library", "save", [saved])
            self.assertEqual(spider.main(["library", "--delete", "1", "--yes"]), 0)
            data = json.loads(self._get("/api/collections")[1])
            self.assertEqual(data["library"], [])
            deletion = data["latestDeletion"]["library"]
            self.assertEqual(deletion["count"], 1)
            self.assertEqual(post("library", "undo", [{"key": deletion["id"]}])["library"], [saved])

            older = post("library", "clear")["latestDeletion"]["library"]
            post("library", "save", [newest])
            newer = post("library", "clear")["latestDeletion"]["library"]
            with self.assertRaises(HTTPError) as stale:
                post("library", "undo", [{"key": older["id"]}])
            self.assertEqual(stale.exception.code, 409)
            self.assertEqual(spider.main(["library", "--undo"]), 0)
            self.assertNotEqual(older["id"], newer["id"])
            self.assertEqual(spider.main(["library", "--undo"]), 0)
            self.assertEqual(json.loads(self._get("/api/collections")[1])["library"], [newest])

            post("searches", "save", [search, legacy])
            self.assertEqual(spider.main(["history", "--delete", "1", "--yes"]), 0)
            data = json.loads(self._get("/api/collections")[1])
            self.assertEqual(data["searches"], [])
            deletion = data["latestDeletion"]["searches"]
            self.assertEqual(deletion["count"], 2)
            self.assertEqual(post("searches", "undo", [{"key": deletion["id"]}])["searches"],
                             [search, legacy])

    def test_terminal_confirms_and_deletes_multiple_items_in_the_web_library(self):
        entries = [{"key": f"title:paper{n}", "row": {"title": f"Paper {n}"}} for n in range(3)]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            self.assertEqual(self._post("/api/collections", {
                "collection": "library", "mode": "save", "entries": entries,
            })[0], 200)
            with mock.patch("sys.stdin", io.StringIO("\n")):
                self.assertEqual(spider.main(["library", "--delete", "1", "3"]), 0)
            self.assertEqual(json.loads(self._get("/api/collections")[1])["library"], entries)
            with mock.patch("sys.stdin", io.StringIO("y\n")):
                self.assertEqual(spider.main(["library", "--delete", "1", "3"]), 0)
            self.assertEqual(json.loads(self._get("/api/collections")[1])["library"], entries[1:2])
            self.assertEqual(spider.main(["library", "--clear", "--yes"]), 0)
            self.assertEqual(json.loads(self._get("/api/collections")[1])["library"], [])

    def test_terminal_filters_sorts_and_exports_all_visible_results(self):
        rows = [
            {"title": "No JIF", "type": "journal-article", "venue": "Other Journal"},
            {"title": "Nature paper", "type": "article", "venue": "Nature",
             "doi": "https://doi.org/10.1234/nature", "authors": "Doe, Jane; Smith, John"},
            {"title": "Geoscience paper", "type": "journal-article", "venue": "Nature Geoscience"},
            {"title": "预印本", "type": "posted-content", "venue": "Nature", "language": "zho"},
            {"title": "No PDF", "type": "article", "venue": "Nature"},
            {"title": "JAMA item", "type": "article", "venue": "JAMA", "language": "en"},
        ]
        for row in rows:
            row.update(abstract="A test of causal models", date="2024-05-01",
                       pdf_url="https://example.org/paper.pdf" if row["title"] not in {"No PDF", "JAMA item"} else "")
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"), mock.patch.object(
                web, "topic_search", return_value={"rows": rows, "source_errors": {}}):
            destination = Path(directory) / "papers.ris"
            args = ["search", "causal models", "--json", "--filter", "CAUSAL MODELS",
                    "--language", "en", "--type", "journal-article", "--pdf", "--sort", "jif"]
            for direction, titles in (("asc", ["Geoscience paper", "Nature paper", "No JIF"]),
                                      ("desc", ["Nature paper", "Geoscience paper", "No JIF"])):
                with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                    self.assertEqual(spider.main([*args, "--direction", direction]), 0)
                self.assertEqual([row["title"] for row in json.loads(output.getvalue())["rows"]], titles)
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(spider.main([*args, "--limit", "1", "--ris", str(destination)]), 0)
            self.assertEqual(json.loads(output.getvalue())["total"], 3)
            exported = destination.read_text(encoding="utf-8")
            self.assertEqual(re.findall(r"^TI  - (.*)$", exported, flags=re.M),
                             ["Nature paper", "Geoscience paper", "No JIF"])
            self.assertIn("DO  - 10.1234/nature\n", exported)
            self.assertIn("AU  - Doe, Jane\nAU  - Smith, John\n", exported)
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(spider.main([*args, "--venue", "Nature Geoscience"]), 0)
            self.assertEqual([row["title"] for row in json.loads(output.getvalue())["rows"]],
                             ["Geoscience paper"])
            with mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                self.assertEqual(spider.main(["search", "causal models", "--json", "--venue",
                                              "JAMA (Journal of the American Medical Association)"]), 0)
            self.assertEqual([row["title"] for row in json.loads(output.getvalue())["rows"]], ["JAMA item"])

    def test_terminal_backup_restores_web_entries_and_recovers_damaged_data(self):
        library = [{"key": "title:paper", "row": {"title": "Paper"}, "group": "Study", "tags": ["methods"]}]
        searches = [{"key": "history:topic", "query": "Topic", "sources": ["crossref"]}]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            files = Path(directory)
            backup = files / "backup.json"
            self.assertEqual(self._post("/api/collections", {
                "backup": {"version": 1, "library": library, "searches": searches},
            })[0], 200)
            self.assertEqual(spider.main(["library", "--backup", str(backup)]), 0)
            self.assertEqual(json.loads(backup.read_text(encoding="utf-8")),
                             {"version": 1, "library": library, "searches": searches})
            (files / "collections.json").write_bytes(b"{")
            self.assertEqual(spider.main(["library", "--restore", str(backup)]), 0)
            self.assertEqual(json.loads(self._get("/api/collections")[1]), {"library": library, "searches": searches})
            preserved, = files.glob("collections.damaged-*.json")
            self.assertEqual(preserved.read_bytes(), b"{")

    def test_terminal_subject_and_language_follow_browser_defaults(self):
        from web.source_catalog import API_PRESETS, PACK_VENUES

        data = {"rows": [{"title": "English paper"}, {"title": "中文论文"}], "source_errors": {}}
        expected = [*API_PRESETS["medicine"], *PACK_VENUES["medicine"]]
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"), mock.patch.object(
                    web, "topic_search", return_value=data) as fetch, mock.patch.dict(
                    "os.environ", {"SCHOLARSPIDER_LANG": "en"}), mock.patch(
                    "sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(spider.main(["search", "topic", "--subject", "medicine"]), 0)
            fetch.assert_called_once_with("topic", expected)
            self.assertIn("English paper", output.getvalue())
            self.assertLess(output.getvalue().index("English paper"), output.getvalue().index("中文论文"))

    def test_terminal_replays_web_history_with_saved_sources_and_years(self):
        from web import search_cli

        entry = {"key": "history:study", "query": "study", "sources": ["crossref"],
                 "years": ["2023", "2023"], "browserSites": []}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
            self.assertEqual(self._post("/api/collections", {
                "collection": "searches", "mode": "save", "entries": [entry],
            })[0], 200)
            with mock.patch.object(web, "topic_search", return_value={"rows": [], "source_errors": {}}) as search:
                self.assertEqual(search_cli.main(["history", "--rerun", "1"]), 0)
            search.assert_called_once_with("study", ["crossref"], years=("2023", "2023"))

    def test_backup_restores_damaged_collections_and_preserves_the_original_file(self):
        for damaged in (b"{", b'{"library": null, "searches": []}'):
            with self.subTest(damaged=damaged), tempfile.TemporaryDirectory() as directory, mock.patch.object(
                    web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"):
                path = Path(directory) / "collections.json"
                path.write_bytes(damaged)
                backup = {"version": 1, "library": [{"key": "doi:example", "row": {"title": "Recovered"}}],
                          "searches": [{"key": "history:study", "query": "study", "sources": ["crossref"]}]}
                with self.assertRaises(HTTPError) as failure:
                    self._get("/api/collections")
                self.assertEqual(failure.exception.code, 409)
                self.assertIn("Restore a backup from Library", json.load(failure.exception)["error_en"])
                self.assertEqual(self._post("/api/collections", {"backup": backup})[0], 200)
                self.assertEqual(json.loads(path.read_bytes()), {key: backup[key] for key in ("library", "searches")})
                preserved, = Path(directory).glob("collections.damaged-*.json")
                self.assertEqual(preserved.read_bytes(), damaged)

    def test_terminal_and_web_share_search_history_and_favorites(self):
        row = {"title": "Paper", "doi": "10.1234/example", "site": "crossref", "relevance": 100}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(
                web, "DEFAULT_RUNS_DIR", Path(directory) / "runs"), mock.patch.object(
                    web, "topic_search", return_value={"rows": [row], "source_errors": {}}
                ) as search, mock.patch("sys.stdout", new_callable=io.StringIO) as terminal:
            self.assertEqual(spider.main(["search", "10.1234/example", "--save", "1"]), 0)
            search.assert_called_once_with("10.1234/example", ["openalex", "crossref"])
            data = json.loads(self._get("/api/collections")[1])
            self.assertEqual(data["searches"][0]["query"], "10.1234/example")
            self.assertEqual(data["library"][0]["row"], row)

            self._post("/api/collections", {
                "collection": "searches", "mode": "save", "entries": [
                    {"key": "history:web", "query": "Web query", "sources": ["crossref"]},
                ],
            })
            self.assertEqual(spider.main(["history"]), 0)
            self.assertIn("Web query", terminal.getvalue())

    def test_terminal_history_replays_retired_sources_through_public_apis(self):
        from web import search_cli

        entry = {"key": "history:研究", "query": "研究", "sources": [],
                 "years": ["", ""], "browserSites": ["cnki", "wanfang"]}

        with mock.patch.dict("os.environ", {"SCHOLARSPIDER_LANG": "en"}), mock.patch.object(
                search_cli, "_history", return_value=[entry]), mock.patch.object(
                search_cli, "update_collections"), mock.patch.object(
                web, "topic_search", return_value={"rows": [], "source_errors": {}}) as search, mock.patch(
                "sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(search_cli.main(["history", "--rerun", "1"]), 0)
        search.assert_called_once_with("研究", ["openalex", "crossref"])
        self.assertIn("Searching public academic APIs", output.getvalue())

    def test_terminal_search_applies_year_range_and_reports_partial(self):
        from web import search_cli

        rows = [
            {"title": "Online first only", "date": "2022", "relevance": 9},
            {"title": "Published in range", "date": "2023", "relevance": 3},
        ]
        response = {
            "rows": rows,
            "source_status": {"crossref": "partial"},
            "source_errors": {"crossref": "slow"},
        }
        with mock.patch.dict("os.environ", {"SCHOLARSPIDER_LANG": "en"}), mock.patch.object(
            web, "topic_search", return_value=response,
        ) as search, mock.patch("sys.stdout", new_callable=io.StringIO) as output:
            status = search_cli.main([
                "search", "paper", "--sites", "crossref", "--year-from", "2023", "--year-to", "2023",
            ])
        self.assertEqual(status, 0)
        search.assert_called_once_with("paper", ["crossref"], years=("2023", "2023"))
        self.assertIn("Published in range", output.getvalue())
        self.assertNotIn("Online first only", output.getvalue())
        self.assertIn("returned partial results", output.getvalue())

    def test_terminal_rejects_a_year_after_startup(self):
        from web import search_cli

        year = date.today().year
        with mock.patch.object(web, "topic_search") as search, mock.patch.dict(
            "os.environ", {"SCHOLARSPIDER_LANG": "en"}
        ), mock.patch("sys.stderr", new_callable=io.StringIO) as error, self.assertRaises(SystemExit) as caught:
            search_cli.main(["search", "paper", "--year-to", str(year + 1)])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn(f"1900 to {year}", error.getvalue())
        search.assert_not_called()

    def test_terminal_doi_distinguishes_an_incomplete_search_from_no_matches(self):
        from web import search_cli

        cases = (
            (set(), 0, ("DOI not found",), False),
            ({"openalex"}, 1, ("Source crossref completed with no matches",
                              "Source openalex failed", "Search incomplete"), True),
            ({"openalex", "crossref"}, 1,
             ("Source openalex failed", "Source crossref failed", "Search incomplete"), True),
        )
        for unavailable, expected, messages, incomplete in cases:
            with self.subTest(unavailable=unavailable):
                def lookup(doi, source):
                    if source in unavailable:
                        raise TimeoutError("fixture timeout")
                    return []

                with mock.patch.dict("os.environ", {"SCHOLARSPIDER_LANG": "en"}), mock.patch.object(
                    web, "_doi_topic_rows", side_effect=lookup,
                ), mock.patch.object(web, "_topic_pause"), mock.patch("sys.stdout", new_callable=io.StringIO) as output:
                    status = search_cli.main(["search", "10.1234/fixture", "--sites", "openalex,crossref"])
                self.assertEqual(status, expected)
                for message in messages:
                    self.assertIn(message, output.getvalue())
                if incomplete:
                    self.assertNotIn("DOI not found", output.getvalue())

    def test_terminal_json_keeps_both_failed_sources(self):
        from web import search_cli

        with mock.patch.object(web, "_doi_topic_rows", side_effect=TimeoutError), \
                mock.patch.object(web, "_topic_pause"), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as output, \
                mock.patch("sys.stderr", new_callable=io.StringIO):
            status = search_cli.main(["search", "10.1234/fixture", "--json"])
        result = json.loads(output.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(result["rows"], [])
        self.assertEqual(result["source_status"], {"openalex": "failed", "crossref": "failed"})
        self.assertIn("timed out", result["source_errors_en"]["crossref"])

    def test_topic_search_openalex_page_is_opt_in_and_validated(self):
        with mock.patch.object(web, "topic_search", return_value={"next_page": 2}) as search:
            status, payload = self._post(
                "/api/topic", {"topic": "Paper", "sources": ["openalex"], "openalex_page": 1})
        self.assertEqual((status, payload), (200, {"next_page": 2}))
        search.assert_called_once_with("Paper", ["openalex"], openalex_page=1)
        for page, sources in ((0, ["openalex"]), (6, ["openalex"]), (True, ["openalex"]),
                              (1, ["openalex", "crossref"])):
            with self.subTest(page=page, sources=sources):
                self._refused("POST", "/api/topic",
                              {"topic": "Paper", "sources": sources, "openalex_page": page})

    def test_fulltext_endpoint_resolves_a_missing_pdf(self):
        with mock.patch.object(
                web, "find_fulltext",
                return_value={"found": True, "pdf_url": "https://x.pdf"}):
            status, payload = self._post("/api/fulltext", {"title": "T"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["pdf_url"], "https://x.pdf")

    def test_fulltext_endpoint_needs_a_doi_or_title(self):
        payload = self._refused("POST", "/api/fulltext", {})
        self.assertIn("标题", payload["error"])


    # -- GET /api/stream ---------------------------------------------------

    def test_stream_replays_the_current_job_before_streaming(self):
        job = web.Job(id="live", kind="run", argv=[], output=self.run_dir)
        job.title = "抓取「x」"
        web._CURRENT = job
        response = urlopen(f"http://127.0.0.1:{self.port}/api/stream", timeout=10)
        try:
            self.assertEqual(response.status, 200)
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            # read1, not read: 这条流是设计上不结束的，read(n) 会一直等满 n 字节。
            first = response.read1(4096).decode("utf-8")
        finally:
            response.close()
        self.assertIn("data: ", first)
        self.assertIn("live", first)
        self.assertIn("抓取", first)

    def test_stream_falls_back_to_the_last_finished_job(self):
        job = web.Job(id="lastone", kind="run", argv=[], output=self.run_dir)
        job.status = "done"
        web._LAST_JOB = job
        response = urlopen(f"http://127.0.0.1:{self.port}/api/stream?since=abc",
                           timeout=10)
        try:
            first = response.read1(4096).decode("utf-8")
        finally:
            response.close()
        # 一个不是数字的 since 不能把这条流打断。
        self.assertIn("lastone", first)

    def test_stream_survives_a_page_that_opens_with_no_job_at_all(self):
        # 只读表头：没有任务时这条流什么都不发，正文要等到第一次 ping 才动。
        response = urlopen(f"http://127.0.0.1:{self.port}/api/stream", timeout=10)
        try:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        finally:
            response.close()

    # -- GET /api/file and its guards --------------------------------------

    def test_file_is_served_by_name_through_the_path_form(self):
        status, body = self._get(
            f"/api/file/Paper.txt?dir={urllib.parse.quote(str(self.run_dir))}")
        self.assertEqual(status, 200)
        self.assertIn(b"neural networks", body)

    def test_file_download_gets_an_attachment_header(self):
        response = urlopen(
            f"http://127.0.0.1:{self.port}/api/file?name=Paper.txt"
            f"&dir={urllib.parse.quote(str(self.run_dir))}&download=1", timeout=10)
        try:
            disposition = response.headers.get("Content-Disposition", "")
        finally:
            response.close()
        self.assertIn("attachment", disposition)
        self.assertIn("Paper.txt", disposition)

    def test_file_without_a_name_is_a_client_error(self):
        self.assertIn("name", self._refused(
            "GET", f"/api/file?dir={urllib.parse.quote(str(self.run_dir))}",
            code=400)["error"])

    def test_file_outside_the_runs_root_is_refused(self):
        self._refused("GET", f"/api/file?name=README.md&dir="
                             f"{urllib.parse.quote(str(Path(self._tmp.name)))}",
                      code=400)

    def test_a_traversing_file_name_cannot_escape_the_run(self):
        self.assertIn("越界", self._refused(
            "GET", f"/api/file?name=../../README.md&dir="
                   f"{urllib.parse.quote(str(self.run_dir))}", code=400)["error"])

    def test_a_missing_file_is_a_404(self):
        self._refused("GET", f"/api/file?name=nope.pdf&dir="
                             f"{urllib.parse.quote(str(self.run_dir))}", code=404)


    # -- GET /api/results, /api/state ---------------

    def test_results_for_a_directory_lists_its_pdfs(self):
        payload = json.loads(self._get(
            f"/api/results?dir={urllib.parse.quote(str(self.run_dir))}")[1])
        self.assertEqual([pdf["name"] for pdf in payload["pdfs"]], ["Paper.pdf"])
        self.assertTrue(payload["pdfs"][0]["has_text"])

    def test_results_for_a_forbidden_directory_answers_with_an_error_not_a_500(self):
        payload = json.loads(self._get(
            f"/api/results?dir={urllib.parse.quote(str(Path(self._tmp.name)))}")[1])
        self.assertIn("error", payload)
        self.assertEqual(payload["pdfs"], [])

    def test_results_with_no_directory_falls_back_to_the_newest_run(self):
        payload = json.loads(self._get("/api/results")[1])
        self.assertTrue(payload["output"])
        self.assertIn("counts", payload)


    def test_state_reports_what_is_running(self):
        payload = json.loads(self._get("/api/state")[1])
        self.assertIn("current", payload)
        self.assertIn("running", payload)
        self.assertTrue(payload["runs_dir"].endswith("runs"))

    # -- unknown routes ----------------------------------------------------

    def test_unknown_get_and_post_routes_are_404(self):
        self._refused("GET", "/api/nope", code=404)
        self._refused("POST", "/api/nope", {}, code=404)


class JobLifecycleTests(unittest.TestCase):
    """`_tail`, `stop_job`, `publish` and `_launch`'s failure path.

    These run the child-process bookkeeping without a child process: a fake
    process with a real stdout is enough, and it is the only way to reach the
    branches that decide whether a job reads "done" or "failed" -- which is what
    the whole page's progress display is derived from.
    """

    def setUp(self):
        self._saved = (dict(web._JOBS), web._CURRENT, web._LAST_JOB, dict(web._procs),
                       set(web._SUBSCRIBERS))
        web._JOBS.clear()
        web._CURRENT = None
        web._LAST_JOB = None
        web._procs.clear()
        web._SUBSCRIBERS.clear()

    def tearDown(self):
        jobs, current, last, procs, subs = self._saved
        web._JOBS.clear()
        web._JOBS.update(jobs)
        web._CURRENT = current
        web._LAST_JOB = last
        web._procs.clear()
        web._procs.update(procs)
        web._SUBSCRIBERS.clear()
        web._SUBSCRIBERS.update(subs)

    def _job(self):
        return web.Job(id="j1", kind="run", argv=[], output=Path("."), title="t")

    def test_tail_collects_lines_and_finishes_a_successful_job(self):
        job = self._job()
        web._tail(job, _FakeProcess(["hello", "world"], returncode=0))
        self.assertEqual([entry["text"] for entry in job.lines][:2],
                         ["hello", "world"])
        self.assertEqual(job.status, "done")
        self.assertEqual(job.returncode, 0)
        self.assertIsNone(web._CURRENT)
        self.assertIs(web._LAST_JOB, job)
        self.assertIn("已完成", job.lines[-1]["text"])
        self.assertIn("done", job.lines[-1]["en"])

    def test_tail_marks_a_nonzero_exit_as_failed_with_the_code(self):
        job = self._job()
        web._tail(job, _FakeProcess(["boom"], returncode=3))
        self.assertEqual(job.status, "failed")
        self.assertIn("3", job.error)

    def test_tail_keeps_a_job_that_was_already_stopped_stopped(self):
        # 停止是用户做的决定，子进程随后以非零码退出不该把它改回 failed。
        job = self._job()
        job.status = "stopped"
        web._tail(job, _FakeProcess([], returncode=1))
        self.assertEqual(job.status, "stopped")
        self.assertFalse(job.error)

    def test_tail_records_a_read_failure_and_still_finishes_the_job(self):
        job = self._job()
        web._tail(job, _FakeProcess(["one"], returncode=0, explode=True))
        self.assertIn("读取子进程输出失败", job.error)
        self.assertIs(web._LAST_JOB, job)

    def test_tail_feeds_the_per_site_progress_parser(self):
        job = self._job()
        original = "[arxiv] 读取到 7 条候选结果"
        english = "[arxiv] Found 7 candidate records"
        frame = web.LOG_FRAME_PREFIX + json.dumps({"text": original, "en": english})
        web._tail(job, _FakeProcess([frame], returncode=0))
        self.assertEqual(job.sites["arxiv"]["candidates"], 7)
        self.assertEqual(job.sites["arxiv"]["state"], "found")
        self.assertEqual(job.lines[0]["en"], english)

    def test_tail_publishes_the_final_line_inside_the_job_event(self):
        # 收尾那行不是单独发的 log 事件，而是随 job 事件里的 job_state.lines
        # 一起送达——所以「最后一行有没有到页面」这件事要在这里断言，
        # 单看有没有 log 事件会得出相反的结论。
        job = self._job()
        channel: queue.Queue = queue.Queue()
        web._SUBSCRIBERS.add(channel)
        web._tail(job, _FakeProcess([], returncode=0))
        events = []
        while not channel.empty():
            events.append(channel.get_nowait())
        kinds = [event["type"] for event in events]
        self.assertIn("job", kinds)
        self.assertIn("finished", kinds)
        job_event = [event for event in events if event["type"] == "job"][-1]
        texts = [line["en"] for line in job_event["job_state"]["lines"]]
        self.assertTrue(any("done" in text for text in texts), texts)

    def test_stop_job_on_a_finished_job_is_false(self):
        job = self._job()
        job.status = "done"
        self.assertFalse(web.stop_job(job))

    def test_stop_job_terminates_the_process_and_publishes(self):
        job = self._job()
        process = _FakeProcess()
        web._procs[job.id] = process
        channel: queue.Queue = queue.Queue()
        web._SUBSCRIBERS.add(channel)
        self.assertTrue(web.stop_job(job))
        self.assertEqual(job.status, "stopped")
        self.assertTrue(process.terminated)
        self.assertFalse(channel.empty())

    def test_stop_job_without_a_process_handle_still_reports_success(self):
        job = self._job()
        self.assertTrue(web.stop_job(job))

    def test_publish_drops_events_for_a_page_that_is_not_reading(self):
        # 一个卡住的页面不能把整次抓取堵死。
        full: queue.Queue = queue.Queue(maxsize=1)
        full.put_nowait({"type": "filler"})
        web._SUBSCRIBERS.add(full)
        web.publish({"type": "log", "text": "x"})  # must not raise
        self.assertEqual(full.qsize(), 1)

    def test_publish_reaches_every_open_page(self):
        channels = [queue.Queue() for _ in range(3)]
        for channel in channels:
            web._SUBSCRIBERS.add(channel)
        web.publish({"type": "job", "job": "x"})
        for channel in channels:
            self.assertEqual(channel.get_nowait()["type"], "job")

    def test_launch_reports_a_child_that_cannot_start(self):
        # 用临时目录而不是真的 runs 根：失败路径也会先 mkdir。
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(web.subprocess, "Popen",
                                   side_effect=OSError("没有这个程序")):
                job = web._launch("run", ["--keyword", "x"],
                                  Path(tmp) / "launchfail", "抓取「x」")
            self.assertEqual(job.status, "failed")
            self.assertIn("无法启动子进程", job.error)
            self.assertIs(web._JOBS[job.id], job)

    def test_child_env_forces_utf8_for_the_childs_chinese_log(self):
        env = web._child_env()
        self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(env["PYTHONUNBUFFERED"], "1")


    def test_new_run_dir_keeps_chinese_and_drops_path_characters(self):
        name = web._new_run_dir("深度/学习: 综述").name
        self.assertIn("深度", name)
        self.assertIn("学习", name)
        self.assertNotIn("/", name)
        self.assertNotIn(":", name)

    def test_new_run_dir_never_produces_an_empty_suffix(self):
        self.assertTrue(web._new_run_dir("///").name.endswith("run"))


class LocalVenueBucketTests(unittest.TestCase):
    """A local index row must keep the source key the UI asked for."""

    def test_acl_rows_survive_merge_and_keep_source_key(self):
        root = Path(__file__).resolve().parent.parent
        if not (root / "out" / "index" / "acl.sqlite3").exists():
            self.skipTest("ACL index not built on this machine")
        data = web.topic_search("deep learning", ["venue:acl"])
        self.assertTrue(data["rows"])
        self.assertTrue(all(row.get("site") == "venue:acl" for row in data["rows"]))
        self.assertTrue(all(row.get("citation_count") is None for row in data["rows"]))


class AutoIndexTests(unittest.TestCase):
    def test_missing_indexes_are_built_without_user_action(self):
        from web import venue_index

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.sqlite3"
            with mock.patch.object(venue_index, "ACL_DB", missing), \
                    mock.patch.object(venue_index, "CVF_DB", missing), \
                    mock.patch.object(venue_index, "PMLR_DB", missing), \
                    mock.patch.object(venue_index, "JOURNAL_NAMES", ["nature"]), \
                    mock.patch.object(venue_index, "journal_db", return_value=missing), \
                    mock.patch.object(venue_index, "build_acl") as acl, \
                    mock.patch.object(venue_index, "build_pmlr") as pmlr, \
                    mock.patch.object(venue_index, "build_journals") as journals:
                web._auto_build_indexes()
            acl.assert_called_once()
            pmlr.assert_called_once()
            journals.assert_called_once()


if __name__ == "__main__":
    unittest.main()

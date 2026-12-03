"""开放获取链的两条 API 腿：Crossref 反查与引用扩展。

`expand_citations` 在整份套件里只被覆盖到 30%——而它是唯一会**往结果里加论文**的
路径（`--expand-citations`）。它加错东西不会抛异常，只会让输出目录里多出几篇不该
在那儿的论文，所以过滤条件必须逐条测：没 DOI 的跳过、标题对不上的跳过、下过的跳过、
`limit` 到了就停。

`_crossref_doi` 是「按标题反查 DOI」的唯一入口，而按标题反查正是最可能拿到**另一篇**
论文的地方——所以它是「匹配不上就必须返回空」而不是「返回最像的那个」。
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

import requests
from test_api_throttle import _Response, _Session

from spider import fallback
from spider.fallback import _crossref_doi, expand_citations


class CrossrefDoiTests(unittest.TestCase):
    def _ok(self, titles):
        return _Session(_Response(200, payload={
            "message": {"items": [{"DOI": "10.1234/right", "title": titles}]}}))

    def test_a_confident_title_match_returns_the_doi(self):
        self.assertEqual(_crossref_doi("Deep Learning", self._ok(["Deep Learning"])),
                         "10.1234/right")

    def test_a_different_title_is_refused(self):
        # 这正是那 0.86 门槛要挡的：Crossref 按标题反查会回相近但不同的论文。
        session = self._ok(["Deep Reinforcement Learning for Robots"])
        self.assertEqual(_crossref_doi("Deep Learning", session), "")

    def test_an_item_without_a_title_list_is_refused_not_crashed(self):
        # schema.org 允许缺字段；`titles[0] if titles else ""` 就是这个分支。
        session = _Session(_Response(200, payload={
            "message": {"items": [{"DOI": "10.1234/x"}]}}))
        self.assertEqual(_crossref_doi("Deep Learning", session), "")

    def test_an_empty_item_list_returns_nothing(self):
        session = _Session(_Response(200, payload={"message": {"items": []}}))
        self.assertEqual(_crossref_doi("Deep Learning", session), "")

    def test_a_transport_failure_warns_and_returns_nothing(self):
        session = _Session(lambda: (_ for _ in ()).throw(requests.ConnectionError("down")))
        with mock.patch.object(fallback.time, "sleep"), \
                self.assertLogs("academic_spider", level="WARNING") as logs:
            self.assertEqual(_crossref_doi("Deep Learning", session), "")
        self.assertTrue(any("Crossref 反查失败" in line for line in logs.output), logs.output)

    def test_a_doi_field_that_is_absent_yields_an_empty_string(self):
        session = _Session(_Response(200, payload={
            "message": {"items": [{"title": ["Deep Learning"]}]}}))
        self.assertEqual(_crossref_doi("Deep Learning", session), "")


def _row(title, doi="", **extra):
    row = {"title": title, "doi": doi, "url": "", "status": "found"}
    row.update(extra)
    return row


class _CitationSession:
    """两段式回答：按 DOI 取 referenced_works，再按 id 批量取 works。"""

    def __init__(self, referenced=None, works=None, fail_dois=()):
        self.referenced = referenced or {}
        self.works = works or []
        self.fail_dois = set(fail_dois)
        self.work_calls = []
        self.filter_calls = []

    def get(self, url, params=None, timeout=None):
        params = params or {}
        if "filter" in params:
            self.filter_calls.append(params["filter"])
            return _Response(200, payload={"results": self.works})
        # OPENALEX_WORK 结尾就是 ".../works/doi:"，而 DOI 本身还带一个斜杠
        # （10.1234/a）——所以两种切法都不能用。
        doi = unquote(url.split("/works/doi:", 1)[-1])
        self.work_calls.append(doi)
        if doi in self.fail_dois:
            raise requests.ConnectionError(f"{doi} down")
        return _Response(200, payload={"referenced_works": self.referenced.get(doi, [])})


class ExpandCitationsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.output = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_missing_session_expands_nothing(self):
        self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output, None, 5), [])

    def test_a_non_positive_limit_expands_nothing(self):
        session = _CitationSession()
        self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output, session, 0), [])
        self.assertEqual(session.work_calls, [])

    def test_rows_without_a_doi_are_skipped_rather_than_resolved_by_title(self):
        # 按标题反查 DOI 可能拿到另一篇作品，让后面每一步都长在错的根上。
        session = _CitationSession()
        with self.assertLogs("academic_spider", level="INFO") as logs:
            self.assertEqual(expand_citations([_row("Deep Learning")], self.output,
                                              session, 5), [])
        self.assertEqual(session.work_calls, [])
        self.assertTrue(any("没有可用的 DOI" in line for line in logs.output), logs.output)

    def test_a_doi_kept_in_quality_tags_still_seeds_the_expansion(self):
        # PubMed 把 DOI 写在 quality_tags 里、doi 字段留空。只看 doi/url 会让一次
        # 纯 PubMed 运行的引用扩展直接报「没有可用的 DOI」，而 DOI 就在行里。
        row = {"title": "x", "quality_tags": "PubMed, DOI:10.1234/a",
               "url": "https://pubmed.ncbi.nlm.nih.gov/1/", "status": "found"}
        session = _CitationSession(referenced={"10.1234/a": []})
        with self.assertLogs("academic_spider", level="INFO"):
            expand_citations([row], self.output, session, 5)
        self.assertEqual(session.work_calls, ["10.1234/a"])

    def test_the_same_doi_is_only_queried_once(self):
        session = _CitationSession(referenced={"10.1234/a": []})
        expand_citations([_row("x", "10.1234/a"), _row("y", "10.1234/a")], self.output, session, 5)
        self.assertEqual(session.work_calls, ["10.1234/a"])

    def test_the_seed_count_is_capped(self):
        from spider import runtime

        dois = [f"10.1234/{i}" for i in range(runtime.MAX_CITATION_SEEDS + 4)]
        session = _CitationSession()
        expand_citations([_row(f"t{i}", doi) for i, doi in enumerate(dois)],
                         self.output, session, 5)
        self.assertEqual(len(session.work_calls), runtime.MAX_CITATION_SEEDS)

    def test_a_seed_that_fails_does_not_stop_the_others(self):
        # 无界的引文图遍历是有害的，但一篇取不到参考文献不该让整步作废。
        session = _CitationSession(
            referenced={"10.1234/b": ["https://openalex.org/W2"]},
            works=[{"id": "W2", "display_name": "Second", "doi": "",
                    "open_access": {"is_oa": True, "oa_url": "https://e.test/b.pdf"},
                    "locations": []}],
            fail_dois={"10.1234/a"})
        with mock.patch.object(fallback.time, "sleep"), \
                mock.patch.object(fallback, "download_pdf") as download:
            download.return_value = {"status": "downloaded", "pdf_path": "b.pdf"}
            result = expand_citations([_row("t1", "10.1234/a"), _row("t2", "10.1234/b")],
                                      self.output, session, 5)
        # 连接失败会按 2/4/8 秒退避重试 —— 这是 _api_get 的既定行为，所以 a 会被
        # 问 4 次；关键是 b 在 a 彻底失败之后仍然被问了。
        self.assertEqual(session.work_calls.count("10.1234/a"), 4)
        self.assertIn("10.1234/b", session.work_calls)
        self.assertEqual(len(result), 1)

    def test_a_seed_that_fails_is_logged_rather_than_swallowed(self):
        session = _CitationSession(fail_dois={"10.1234/a"})
        with mock.patch.object(fallback.time, "sleep"), \
                self.assertLogs("academic_spider", level="INFO") as logs:
            expand_citations([_row("t1", "10.1234/a")], self.output, session, 5)
        self.assertTrue(any("参考文献失败" in line for line in logs.output), logs.output)

    def test_referenced_ids_are_deduplicated_across_seeds(self):
        session = _CitationSession(
            referenced={"10.1234/a": ["https://openalex.org/W1", "https://openalex.org/W1"],
                        "10.1234/b": ["https://openalex.org/W1"]},
            works=[])
        expand_citations([_row("x", "10.1234/a"), _row("y", "10.1234/b")], self.output, session, 5)
        self.assertEqual(session.filter_calls, ["openalex_id:W1"])

    def test_ids_are_batched_fifty_at_a_time(self):
        ids = [f"https://openalex.org/W{i}" for i in range(130)]
        session = _CitationSession(referenced={"10.1234/a": ids}, works=[])
        expand_citations([_row("x", "10.1234/a")], self.output, session, 5)
        self.assertEqual([len(call.split("|")) for call in session.filter_calls], [50, 50, 30])

    def test_no_referenced_works_ends_the_step_with_a_log(self):
        session = _CitationSession(referenced={"10.1234/a": []})
        with self.assertLogs("academic_spider", level="INFO") as logs:
            self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output,
                                              session, 5), [])
        self.assertTrue(any("没有可用的参考文献记录" in line for line in logs.output),
                        logs.output)

    def _candidate(self, name, url="https://e.test/a.pdf"):
        return {"id": "W1", "display_name": name, "doi": "",
                "open_access": {"is_oa": True, "oa_url": url}, "locations": []}

    def test_a_candidate_without_an_open_access_url_is_skipped(self):
        session = _CitationSession(referenced={"10.1234/a": ["https://openalex.org/W1"]},
                                   works=[{"id": "W1", "display_name": "T", "doi": "",
                                           "open_access": {"is_oa": False, "oa_url": ""},
                                           "locations": []}])
        with mock.patch.object(fallback, "download_pdf") as download:
            self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output,
                                              session, 5), [])
        download.assert_not_called()

    def test_a_candidate_without_a_title_is_skipped(self):
        session = _CitationSession(referenced={"10.1234/a": ["https://openalex.org/W1"]},
                                   works=[self._candidate("")])
        with mock.patch.object(fallback, "download_pdf") as download:
            self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output,
                                              session, 5), [])
        download.assert_not_called()

    def test_a_paper_already_on_disk_is_not_downloaded_again(self):
        session = _CitationSession(referenced={"10.1234/a": ["https://openalex.org/W1"]},
                                   works=[self._candidate("Already Here")])
        (self.output / "Already Here.pdf").write_bytes(b"%PDF-1.7\n")
        with mock.patch.object(fallback, "download_pdf") as download:
            result = expand_citations([_row("x", "10.1234/a")], self.output, session, 5)
        download.assert_not_called()
        self.assertEqual(result, [])

    def test_the_limit_stops_it_and_the_row_carries_its_provenance(self):
        session = _CitationSession(
            referenced={"10.1234/a": [f"https://openalex.org/W{i}" for i in range(5)]},
            works=[self._candidate(f"Paper {i}") for i in range(5)])
        with mock.patch.object(fallback, "download_pdf") as download:
            download.side_effect = lambda row, *a, **k: dict(
                row, status="downloaded", pdf_path="x.pdf")
            result = expand_citations([_row("x", "10.1234/a")], self.output, session, 2)
        self.assertEqual(len(result), 2)
        # limit 到了就停：5 篇候选只下 2 篇。
        self.assertEqual(download.call_count, 2)

        # 喂给 download_pdf 的行必须带着出处——它决定了这一行是不是「回退救回来的」。
        fed = download.call_args_list[0].args[0]
        self.assertEqual(fed["site"], "openalex-citations")
        self.assertEqual(fed["recovered_by"], "citation-graph")
        self.assertEqual(fed["status"], "found")
        self.assertEqual(fed["quality_tags"], "OpenAlex 引文")
        self.assertTrue(fed["pdf_url"].endswith(".pdf"))

        # 回来的行改成 open-access 而不是 fallback：它走的是合法全文，不是回退。
        for row in result:
            self.assertEqual(row["status"], "open-access")
            self.assertEqual(row["recovered_by"], "citation-graph")

    def test_a_page_that_is_not_a_pdf_is_not_counted(self):
        session = _CitationSession(referenced={"10.1234/a": ["https://openalex.org/W1"]},
                                   works=[self._candidate("Nope")])
        with mock.patch.object(fallback, "download_pdf") as download:
            download.return_value = {"status": "wall", "pdf_path": ""}
            self.assertEqual(expand_citations([_row("x", "10.1234/a")], self.output,
                                              session, 5), [])

    def test_a_batch_that_fails_does_not_lose_the_other_batches(self):
        ids = [f"https://openalex.org/W{i}" for i in range(60)]
        original_get = _CitationSession.get

        class Flaky(_CitationSession):
            """第一批的每一次重试都失败，第二批照常。"""

            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self._failures = 0

            def get(self, url, params=None, timeout=None):
                if params and "filter" in params and self._failures < 4:
                    self._failures += 1
                    self.filter_calls.append(params["filter"])
                    raise requests.ConnectionError("batch down")
                return original_get(self, url, params, timeout)

        session = Flaky(referenced={"10.1234/a": ids}, works=[])
        with mock.patch.object(fallback.time, "sleep"), \
                self.assertLogs("academic_spider", level="INFO") as logs:
            expand_citations([_row("x", "10.1234/a")], self.output, session, 5)
        self.assertTrue(any("批量查询失败" in line for line in logs.output), logs.output)
        # 失败的那一批之后仍然发了第二批（60 篇 = 50 + 10），一次批量失败不该
        # 把整步作废。第二批的 id 是 W50..W59。
        self.assertTrue(any("W59" in call for call in session.filter_calls),
                        session.filter_calls)
        self.assertEqual(session._failures, 4)


if __name__ == "__main__":
    unittest.main()

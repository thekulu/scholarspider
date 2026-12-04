"""Tests for the parts that reuse a site's own controls and metadata.

Paging, year facets, deduplication and citation export all work off structures
that a browser produces, so the browser is replaced with a stand-in that answers
exactly the calls these functions make.
"""

import json
import logging
import sqlite3

import pytest

from spider import academic_spider as spider


class _Element:
    def __init__(self, text="", cls="", displayed=True):
        self.text = text
        self.cls = cls
        self.displayed = displayed
        self.clicked = False

    def is_displayed(self):
        return self.displayed

    def get_attribute(self, name):
        return self.cls if name == "class" else None


class _FakeDriver:
    """Answers find_elements and the script click that next_page/再 issue."""

    def __init__(self, elements=None):
        self._elements = elements or {}

    def find_elements(self, by, selector):
        return list(self._elements.get(selector, []))

    def execute_script(self, script, *args):
        if args and isinstance(args[0], _Element):
            args[0].clicked = True
        return None


class _Args:
    def __init__(self, **kw):
        self.limit = 10
        self.pages = 0
        self.result_timeout = 12
        self.verify_timeout = 180
        self.year_from = ""
        self.year_to = ""
        self.__dict__.update(kw)


class _Response:
    def __init__(self, status_code, body=b"%PDF-1.4\n"):
        self.status_code = status_code
        self._body = body

    def iter_content(self, size):
        yield self._body


class _Session:
    def __init__(self, response=None):
        self._response = response

    def get(self, *args, **kwargs):
        if self._response is None:
            raise AssertionError("a paper already on disk must not be fetched")
        return self._response


# --- deduplication -----------------------------------------------------------


def test_already_downloaded_finds_the_plain_name(tmp_path):
    (tmp_path / "论文甲.pdf").write_bytes(b"%PDF-1.4")
    assert spider.already_downloaded(tmp_path, "论文甲") == tmp_path / "论文甲.pdf"


def test_already_downloaded_finds_the_hashed_variant(tmp_path):
    hashed = tmp_path / "论文乙_78b40ff0.pdf"
    hashed.write_bytes(b"%PDF-1.4")
    assert spider.already_downloaded(tmp_path, "论文乙") == hashed


def test_already_downloaded_ignores_a_longer_title_that_starts_the_same(tmp_path):
    (tmp_path / "人工智能导论.pdf").write_bytes(b"%PDF-1.4")
    assert spider.already_downloaded(tmp_path, "人工智能") is None


def test_download_pdf_does_not_refetch_a_paper_already_on_disk(tmp_path):
    (tmp_path / "已有论文.pdf").write_bytes(b"%PDF-1.4\nx")
    row = {"title": "已有论文", "url": "https://example.org/a", "pdf_url": "https://example.org/a.pdf"}
    result = spider.download_pdf(row, tmp_path, _Session())
    assert result["status"] == "already_downloaded"
    assert result["pdf_path"].endswith("已有论文.pdf")


def test_pdf_ok_counts_a_paper_already_on_disk():
    assert spider._pdf_ok({"status": "already_downloaded"}) is True
    assert spider._pdf_ok({"status": "downloaded"}) is True
    assert spider._pdf_ok({"status": "found"}) is False
    assert spider._pdf_ok(None) is False


# --- failure status ----------------------------------------------------------


def test_download_pdf_records_an_http_error(tmp_path):
    row = {"title": "被拒", "url": "https://example.org/b", "pdf_url": "https://example.org/b.pdf"}
    result = spider.download_pdf(row, tmp_path, _Session(_Response(403)))
    assert result["status"] == "http_error: 403"


def test_download_pdf_records_a_body_that_is_not_a_pdf(tmp_path):
    row = {"title": "登录页", "url": "https://example.org/c", "pdf_url": "https://example.org/c.pdf"}
    result = spider.download_pdf(row, tmp_path, _Session(_Response(200, b"<html>login</html>")))
    assert result["status"] == "not_a_pdf"


def test_download_pdf_writes_the_file_and_marks_it_downloaded(tmp_path):
    row = {"title": "正常", "url": "https://example.org/d", "pdf_url": "https://example.org/d.pdf"}
    result = spider.download_pdf(row, tmp_path, _Session(_Response(200, b"%PDF-1.4\nbody")))
    assert result["status"] == "downloaded"
    assert (tmp_path / "正常.pdf").read_bytes().startswith(b"%PDF")


# --- unfinished list ---------------------------------------------------------


def test_record_outcomes_keeps_only_the_papers_still_missing(tmp_path):
    rows = [
        {"title": "拿到", "status": "downloaded", "pdf_path": "x.pdf"},
        {"title": "没有", "status": "http_error: 403", "url": "https://example.org/e", "_tried": True},
    ]
    assert spider.record_outcomes(rows, tmp_path, "wanfang", "人工智能") == 1
    record = json.loads((tmp_path / spider.UNFINISHED_FILE).read_text(encoding="utf-8").strip())
    assert record["title"] == "没有"
    assert record["status"] == "http_error: 403"
    assert record["site"] == "wanfang"
    assert record["query"] == "人工智能"
    assert "_tried" not in record


def test_record_outcomes_writes_nothing_when_everything_arrived(tmp_path):
    rows = [{"title": "拿到", "status": "already_downloaded"}]
    assert spider.record_outcomes(rows, tmp_path, "cnki", "x") == 0
    assert not (tmp_path / spider.UNFINISHED_FILE).exists()


# --- year range --------------------------------------------------------------


@pytest.mark.parametrize("date,year_from,year_to,expected", [
    ("2024-05-01", "2020", "2025", True),
    ("2019", "2020", "", False),
    ("2026", "", "2025", False),
    ("2020", "2020", "2020", True),
    ("", "2020", "2025", True),
    ("没有年份", "2020", "2025", True),
])
def test_row_in_year_range(date, year_from, year_to, expected):
    assert spider._row_in_year_range({"date": date}, year_from, year_to) is expected


def test_apply_year_facets_clicks_only_the_boxes_in_range(monkeypatch):
    boxes = [_Element(text="2024"), _Element(text="2010"), _Element(text="2022")]
    driver = _FakeDriver({"span.words": boxes})
    seq = iter(["a", "b", "c", "d", "e", "f"])
    monkeypatch.setattr(spider, "_result_head_idents", lambda d, s, count=5: next(seq, "z"))
    applied = spider.apply_year_facets(driver, "wanfang", "2020", "2025")
    assert applied == ["2024", "2022"]
    assert boxes[1].clicked is False


def test_apply_year_facets_stands_down_for_a_wide_range():
    boxes = [_Element(text=str(2000 + index)) for index in range(10)]
    driver = _FakeDriver({"span.words": boxes})
    assert spider.apply_year_facets(driver, "wanfang", "", "") == []
    assert spider.apply_year_facets(driver, "wanfang", "2000", "2020") == []
    assert not any(box.clicked for box in boxes)


def test_apply_year_facets_ignores_a_site_without_a_year_facet():
    assert spider.apply_year_facets(_FakeDriver(), "google-scholar", "2020", "2025") == []


# --- paging ------------------------------------------------------------------


def test_next_page_clicks_the_site_control_and_waits_for_a_new_list(monkeypatch):
    element = _Element(cls="btn-next")
    driver = _FakeDriver({".btn-next": [element]})
    seq = iter(["old", "new"])
    monkeypatch.setattr(spider, "_result_head_idents", lambda d, s, count=5: next(seq, "new"))
    assert spider.next_page(driver, "cqvip") is True
    assert element.clicked is True


def test_next_page_skips_a_hidden_control(monkeypatch):
    hidden = _Element(cls="btn-next", displayed=False)
    driver = _FakeDriver({".btn-next": [hidden]})
    assert spider.next_page(driver, "cqvip") is False
    assert hidden.clicked is False


def test_next_page_skips_a_disabled_control(monkeypatch):
    disabled = _Element(cls="btn-next disabled")
    driver = _FakeDriver({".btn-next": [disabled]})
    assert spider.next_page(driver, "cnki") is False
    assert disabled.clicked is False


def test_next_page_returns_false_for_a_site_with_no_pager():
    assert spider.next_page(_FakeDriver(), "pubmed") is False


def test_collect_rows_turns_pages_until_the_limit_is_met(monkeypatch):
    pages = [
        [{"title": f"A{index}", "url": f"https://example.org/a{index}"} for index in range(10)],
        [{"title": f"B{index}", "url": f"https://example.org/b{index}"} for index in range(10)],
    ]
    state = {"page": 0}
    monkeypatch.setattr(spider, "extract", lambda d, s, limit: list(pages[state["page"]]))
    monkeypatch.setattr(spider, "wait_for_site_results", lambda *a, **k: True)

    def fake_next(driver, site, timeout=15):
        state["page"] += 1
        return state["page"] < len(pages)

    monkeypatch.setattr(spider, "next_page", fake_next)
    rows = spider._collect_rows(object(), "google-scholar", _Args(limit=15))
    assert len(rows) == 15
    assert rows[0]["title"] == "A0"
    assert rows[-1]["title"] == "B4"


def test_collect_rows_drops_duplicates_a_pager_repeats(monkeypatch):
    shared = {"title": "重复", "url": "https://example.org/same"}
    monkeypatch.setattr(spider, "extract",
                        lambda d, s, limit: [shared, {"title": "新", "url": "https://example.org/new"}])
    monkeypatch.setattr(spider, "next_page", lambda *a, **k: False)
    monkeypatch.setattr(spider, "wait_for_site_results", lambda *a, **k: True)
    rows = spider._collect_rows(object(), "wanfang", _Args(limit=10, pages=1))
    assert [row["title"] for row in rows] == ["重复", "新"]


def test_collect_rows_applies_the_year_range(monkeypatch):
    page = [
        {"title": "旧", "url": "https://example.org/old", "date": "2010"},
        {"title": "新", "url": "https://example.org/new", "date": "2024"},
    ]
    monkeypatch.setattr(spider, "extract", lambda d, s, limit: list(page))
    monkeypatch.setattr(spider, "next_page", lambda *a, **k: False)
    monkeypatch.setattr(spider, "wait_for_site_results", lambda *a, **k: True)
    rows = spider._collect_rows(object(), "google-scholar", _Args(limit=10, pages=1, year_from="2020"))
    assert [row["title"] for row in rows] == ["新"]


# --- citation export ---------------------------------------------------------


def _write_metadata(path, records):
    path.write_text("\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
                    encoding="utf-8")


def test_export_records_keeps_one_row_per_paper_and_prefers_the_downloaded_one(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [
        {"title": "同一篇", "site": "wanfang", "status": "found", "authors": "张三", "date": "2024"},
        {"title": "同一篇", "site": "google-scholar", "status": "downloaded", "authors": "张三; 李四",
         "date": "2024-01", "pdf_path": "papers/x.pdf"},
    ])
    body = spider.export_records(tmp_path, "bibtex").read_text(encoding="utf-8")
    assert body.count("@article{") == 1
    assert "李四" in body
    assert "papers/x.pdf" not in body


def test_export_bibtex_escapes_braces_that_would_end_an_entry(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [
        {"title": "关于 {深度学习} 的综述", "authors": "张三", "date": "2021", "status": "downloaded"}])
    body = spider.export_records(tmp_path, "bibtex").read_text(encoding="utf-8")
    assert "(深度学习)" in body
    assert body.count("{") == body.count("}")


def test_bibtex_key_is_readable_and_stable():
    assert spider._bibtex_key({"authors": "张三; 李四", "date": "2024-01-01"}, 7) == "张三2024007"
    assert spider._bibtex_key({}, 1) == "ref0000001"


def test_export_records_writes_ris_with_one_author_per_line(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [
        {"title": "标题", "authors": "张三; 李四", "date": "2021", "url": "https://example.org/1",
         "status": "downloaded"}])
    body = spider.export_records(tmp_path, "ris").read_text(encoding="utf-8")
    assert "TY  - JOUR" in body
    assert "AU  - 张三" in body
    assert "AU  - 李四" in body
    assert "PY  - 2021" in body
    assert body.strip().endswith("ER  -")


def test_export_records_writes_csv_readable_by_excel(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [
        {"title": "题目", "site": "cnki", "status": "downloaded", "citation_count": 12}])
    raw = spider.export_records(tmp_path, "csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8-sig")
    assert "题目" in text
    assert "citation_count" in text


def test_export_records_rejects_an_unknown_format(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [{"title": "x"}])
    assert spider.export_records(tmp_path, "docx") is None


def test_export_records_reports_a_missing_metadata_file(tmp_path):
    assert spider.export_records(tmp_path, "bibtex") is None


def test_export_records_skips_a_corrupt_line(tmp_path):
    target = tmp_path / "results.jsonl"
    target.write_text('{"title": "好的", "status": "downloaded"}\nnot json\n', encoding="utf-8")
    body = spider.export_records(tmp_path, "bibtex").read_text(encoding="utf-8")
    assert body.count("@article{") == 1


# --- --export-existing: export a run that already happened ---------------------
#
# This is the CLI mode behind the results page's export button.  It is dispatched
# before the keyword check, so it must work with no --keyword at all, and it must
# report failure rather than write an empty file -- the caller named a format.


class _ExportArgs:
    def __init__(self, output, fmt, metadata_file=""):
        self.output = str(output)
        self.export_existing = fmt
        self.metadata_file = metadata_file


def test_export_existing_writes_the_file_and_succeeds(tmp_path):
    _write_metadata(tmp_path / "results.jsonl", [
        {"title": "一篇论文", "authors": "张三", "date": "2024", "status": "downloaded"}])
    assert spider.export_existing(_ExportArgs(tmp_path, "bibtex")) == 0
    assert (tmp_path / "references.bib").is_file()


def test_export_existing_needs_metadata_and_says_so(tmp_path):
    # 空目录：这是「点错了」而不是「导出成功但文件是空的」。
    assert spider.export_existing(_ExportArgs(tmp_path, "bibtex")) == 1
    assert not (tmp_path / "references.bib").exists()


def test_export_existing_needs_a_directory_that_exists(tmp_path):
    missing = tmp_path / "never-created"
    assert spider.export_existing(_ExportArgs(missing, "bibtex")) == 2


def test_export_existing_honours_the_metadata_file_argument(tmp_path):
    _write_metadata(tmp_path / "other.jsonl", [
        {"title": "来自别的文件", "authors": "李四", "date": "2023", "status": "downloaded"}])
    args = _ExportArgs(tmp_path, "ris", metadata_file="other.jsonl")
    assert spider.export_existing(args) == 0
    assert "来自别的文件" in (tmp_path / "references.ris").read_text(encoding="utf-8")


def test_export_existing_writes_every_format_the_cli_offers(tmp_path):
    for fmt in spider.EXPORT_FORMATS:
        _write_metadata(tmp_path / "results.jsonl", [
            {"title": f"论文 {fmt}", "authors": "张三", "date": "2024", "status": "downloaded"}])
        assert spider.export_existing(_ExportArgs(tmp_path, fmt)) == 0, fmt
        assert (tmp_path / f"references.{'bib' if fmt == 'bibtex' else fmt}").is_file(), fmt


def test_export_existing_dispatches_before_the_keyword_check(tmp_path):
    # 这是这个模式最容易坏的地方：它回答的是「已经发生的那次运行」，
    # 所以不该先被要求给关键词。放在 args.keywords 检查之后就会要求 --keyword。
    _write_metadata(tmp_path / "results.jsonl", [{"title": "t", "status": "downloaded"}])
    code = spider.main(["--export-existing", "bibtex", "--output", str(tmp_path)])
    assert code == 0
    assert (tmp_path / "references.bib").is_file()


def test_export_existing_reports_failure_through_main(tmp_path):
    assert spider.main(["--export-existing", "bibtex", "--output", str(tmp_path)]) == 1


def test_export_existing_does_not_touch_the_network(tmp_path, monkeypatch):
    # 它只读磁盘。任何一次 HTTP 调用都说明哪里接错了腿。
    def explode(*args, **kwargs):
        raise AssertionError("--export-existing 不该发网络请求")

    monkeypatch.setattr(spider.requests, "get", explode)
    _write_metadata(tmp_path / "results.jsonl", [{"title": "t", "status": "downloaded"}])
    assert spider.export_existing(_ExportArgs(tmp_path, "bibtex")) == 0


# --- the year range, expressed in each provider's own vocabulary ---------------


@pytest.mark.parametrize("year_from, year_to, expected", [
    ("2020", "2024", " AND submittedDate:[202001010000 TO 202412312359]"),
    ("2020", "", " AND submittedDate:[202001010000 TO 299912312359]"),
    ("", "2024", " AND submittedDate:[199101010000 TO 202412312359]"),
    ("", "", ""),
])
def test_arxiv_date_clause_fills_an_open_end(year_from, year_to, expected):
    # An open end must become the widest stamp the field can hold: dropping it
    # would turn "from 2020 on" into an unbounded query with no filter at all.
    assert spider._arxiv_date_clause(year_from, year_to) == expected


def test_pubmed_params_use_the_publication_date():
    assert spider._pubmed_search_params("cancer", 5, "", "") == {
        "db": "pubmed", "term": "cancer", "retmode": "json", "retmax": 5}
    dated = spider._pubmed_search_params("cancer", 5, "2020", "2024")
    assert dated["datetype"] == "pdat"
    assert dated["mindate"] == "2020"
    assert dated["maxdate"] == "2024"
    # A half range still sends the field, or PubMed filters on the entry date.
    assert spider._pubmed_search_params("cancer", 5, "2020", "")["maxdate"] == "3000"


@pytest.mark.parametrize("year_from, year_to, expected", [
    ("2020", "2024", "2020-2024"),
    ("2020", "", "2020-"),
    ("", "2024", "-2024"),
])
def test_semantic_scholar_year_range_keeps_a_bare_open_end(year_from, year_to, expected):
    # "--year-to 2024" has to reach the API as "-2024"; omitting the dash would
    # send "2024" and mean that single year instead of everything up to it.
    params = spider._semantic_scholar_params("kw", 5, year_from, year_to, "title")
    assert params["year"] == expected
    assert "year" not in spider._semantic_scholar_params("kw", 5, "", "", "title")


@pytest.mark.parametrize("url, site, expected", [
    ("https://scholar.google.com/scholar?q=x", "google-scholar",
     "https://scholar.google.com/scholar?q=x&as_ylo=2020&as_yhi=2024"),
    ("https://scholar.google.com/scholar?q=x", "wanfang", "https://scholar.google.com/scholar?q=x"),
    ("https://scholar.google.com/scholar", "google-scholar",
     "https://scholar.google.com/scholar?as_ylo=2020&as_yhi=2024"),
])
def test_apply_year_url_adds_only_the_sites_own_parameters(url, site, expected):
    # A site without a mapping is untouched, and a URL that already carries a
    # query string gets "&" rather than a second "?".
    assert spider.apply_year_url(url, site, "2020", "2024") == expected


def test_apply_year_url_leaves_a_url_alone_without_a_range():
    url = "https://scholar.google.com/scholar?q=x"
    assert spider.apply_year_url(url, "google-scholar", "", "") == url
    assert spider.apply_year_url(url, "google-scholar", "2020", "2024").count("as_ylo") == 1


def test_api_search_hands_the_year_range_to_the_parser(monkeypatch):
    seen = {}

    def fake_parser(keyword, limit, year_from="", year_to=""):
        seen.update({"keyword": keyword, "limit": limit,
                     "year_from": year_from, "year_to": year_to})
        return [{"title": "x"}]

    monkeypatch.setitem(spider.API_PARSERS, "arxiv", fake_parser)
    rows = spider.api_search("arxiv", "kw", 7, "2020", "2024")
    assert rows == [{"title": "x"}]
    assert seen == {"keyword": "kw", "limit": 7, "year_from": "2020", "year_to": "2024"}


def test_result_head_idents_reads_cnki_rows():
    # CNKI has no SITE_RESULT_SELECTORS entry, so before SITE_HEAD_SELECTORS
    # existed the head was always empty and _fresh_idents could never be true:
    # every page turn timed out on a list that had in fact changed.
    class _Scripted:
        def __init__(self):
            self.seen = []

        def execute_script(self, script, selector, count):
            self.seen.append(selector)
            if selector.startswith("#gridTable"):
                return ["Article A", "Article B"]
            return []

    driver = _Scripted()
    assert spider._result_head_idents(driver, "cnki") == ("Article A", "Article B")
    assert driver.seen[0].startswith("#gridTable")


def test_result_head_idents_falls_through_to_the_next_selector():
    class _Scripted:
        def execute_script(self, script, selector, count):
            return [] if selector == "a.title" else ["Second shape"]

    assert spider._result_head_idents(_Scripted(), "cqvip") == ("Second shape",)


def test_result_head_idents_is_empty_for_a_site_with_neither_mapping():
    class _Scripted:
        def execute_script(self, script, selector, count):
            return ["unexpected"]

    assert spider._result_head_idents(_Scripted(), "nosuchsite") == ()


# --- page furniture never becomes a record ------------------------------------


@pytest.mark.parametrize("title", [
    "\u25bd More", "More", "less", "PDF", "ps", "other", "Download",
    "Full text", "\u5168\u6587", "Abstract", "\u6458\u8981", "Cited by",
    "arXiv:2609.28446", "arXiv:cond-mat/0011267v1",
])
def test_is_ui_text_rejects_page_furniture(title):
    # "▽ More" is exactly what the arXiv page handed back as a title once the
    # API was rate-limited and the code fell through to scraping.
    assert spider._is_ui_text(title)


@pytest.mark.parametrize("title", [
    "Field-induced incipient spin-density phase stabilized inside FeSe",
    "\u5377\u79ef\u795e\u7ecf\u7f51\u7edc\u7814\u7a76\u7efc\u8ff0",
    "\u25bd More or less a real title that happens to start with the arrow",
])
def test_is_ui_text_keeps_real_titles(title):
    # The match is anchored: a title that merely begins with "More" is a title.
    assert not spider._is_ui_text(title)


def test_api_site_does_not_fall_back_to_the_browser(monkeypatch, tmp_path):
    # A rate-limited API used to fall through to page scraping, which produced
    # rows titled "▽ More" -- records that look valid and carry no paper.
    monkeypatch.setattr(spider, "api_search", lambda *a, **k: [])

    def explode(*args, **kwargs):
        pytest.fail("API 站点不应回退到浏览器抓取")

    monkeypatch.setattr(spider, "make_driver", explode)
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                 browser_only=False, headless=False, headed=False, attach=None)
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], "electron", args, tmp_path) == 0


def test_api_site_runs_through_its_api_even_with_a_handed_in_driver(monkeypatch, tmp_path):
    # --headed passes a shared driver to every site; that must not push an
    # API-first site onto its browser route.
    monkeypatch.setattr(spider, "api_search",
                        lambda *a, **k: [{"title": "T", "url": "u", "status": "found"}])
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                 browser_only=False, headless=False, headed=True, attach=None)
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], "electron", args, tmp_path, driver=object()) == 1


def test_a_purely_chinese_keyword_never_asks_a_latin_api(monkeypatch, tmp_path):
    # Measured: arXiv answers a Chinese query in 8 seconds with nothing, PubMed
    # in 22.  Both then reported it as "rate limited, timed out or no match",
    # which reads like a broken site instead of a keyword it cannot answer.
    def explode(*args, **kwargs):
        pytest.fail("纯中文关键词不应发起必然落空的接口请求")

    monkeypatch.setattr(spider, "api_search", explode)
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                 browser_only=False, headless=False, headed=False, attach=None)
    keyword = "\u4eba\u5de5\u667a\u80fd"
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], keyword, args, tmp_path) == 0


def test_a_mixed_keyword_still_reaches_an_api(monkeypatch, tmp_path):
    # A Latin word in the query means the site can answer it; only a query with
    # no Latin characters at all is a guaranteed miss.
    calls = []

    def fake_search(site, keyword, limit, year_from="", year_to=""):
        calls.append(keyword)
        return [{"title": "T", "url": "u", "status": "found"}]

    monkeypatch.setattr(spider, "api_search", fake_search)
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                 browser_only=False, headless=False, headed=False, attach=None)
    keyword = "\u4eba\u5de5\u667a\u80fd AI"
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], keyword, args, tmp_path) == 1
    assert calls == [keyword]


def test_retry_titles_drops_a_result_with_a_different_title(monkeypatch, tmp_path):
    # 实测：拿一篇牙科论文的完整标题重试 arXiv，API 回的是一篇 CMS 的
    # B_s -> mu+mu- 论文，并被当成缺失的那篇下载下来。重试只找一个已知标题，
    # 所以必须过和回退链同一条 _title_matches 闸。
    monkeypatch.setattr(spider, "api_search", lambda *a, **k: [
        {"title": "Observation of the rare B0s decay from CMS and LHCb",
         "url": "https://arxiv.org/abs/1411.4413"}])
    persisted = []
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: persisted.append(a))
    args = _Args(no_pdf=True, retry_titles=True, metadata_file="results.jsonl",
                 download_timeout=30, browser_only=False, headless=False,
                 headed=False, attach=None)
    title = ("Machine Learning for Predicting Dental Caries Presence and Severity: "
             "An Age-Cohort Perspective from a Nationally Representative Survey in Brazil.")
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], title, args, tmp_path) == 0
    assert persisted == []


def test_retry_titles_keeps_the_result_whose_title_matches(monkeypatch, tmp_path):
    monkeypatch.setattr(spider, "api_search", lambda *a, **k: [
        {"title": "Deep Learning for Remote Sensing", "url": "u"}])
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, retry_titles=True, metadata_file="results.jsonl",
                 download_timeout=30, browser_only=False, headless=False,
                 headed=False, attach=None)
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"],
                            "Deep Learning for Remote Sensing", args, tmp_path) == 1


def test_retry_titles_applies_the_same_gate_on_the_browser_leg(
        monkeypatch, tmp_path, caplog):
    # The browser branch has its own return path; a gate that only exists on the
    # API leg would leave the retry wrong for exactly the sites that scrape.
    monkeypatch.setattr(spider, "wait_for_verification", lambda *a, **k: True)
    monkeypatch.setattr(spider, "browser_access_gate", lambda *a, **k: "")
    monkeypatch.setattr(spider, "wait_for_site_results", lambda *a, **k: True)
    monkeypatch.setattr(spider, "browser_page_error", lambda *a, **k: "")
    monkeypatch.setattr(spider, "_collect_rows", lambda *a, **k: [
        {"title": "A Completely Different Paper", "url": "u"}])
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, retry_titles=True, metadata_file="results.jsonl",
                 download_timeout=30, browser_only=False, headless=True,
                 headed=False, attach=None, result_timeout=1)
    driver = type("_D", (), {"get": lambda self, url: None})()
    with caplog.at_level(logging.WARNING, logger="academic_spider"):
        assert spider.crawl_one("wanfang", "https://example.test/?q={query}",
                                "Deep Learning for Remote Sensing",
                                args, tmp_path, driver) == 0
    assert "标题都不符" in caplog.text


def test_a_metadata_only_run_records_what_it_saw(monkeypatch, tmp_path):
    # --no-pdf is still a run that saw these titles.  Leaving them out of the
    # index made --skip-seen silently do nothing for metadata-only crawling.
    index = tmp_path / "index.db"
    monkeypatch.setattr(spider, "INDEX_PATH", index)
    monkeypatch.setattr(spider, "api_search", lambda *a, **k: [
        {"title": "Seen Paper", "url": "u"}])
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    args = _Args(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                 browser_only=False, headless=False, headed=False, attach=None)
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], "electron", args, tmp_path) == 1

    conn = sqlite3.connect(index)
    try:
        status, site = conn.execute("SELECT status, site FROM papers").fetchone()
    finally:
        conn.close()
    assert (status, site) == (spider.spider_index.METADATA_ONLY_STATUS, "arxiv")


def test_skip_seen_skips_titles_a_metadata_only_run_already_saw(
        monkeypatch, tmp_path, caplog):
    index = tmp_path / "index.db"
    monkeypatch.setattr(spider, "INDEX_PATH", index)
    monkeypatch.setattr(spider, "api_search", lambda *a, **k: [
        {"title": "Seen Paper", "url": "u"}])
    monkeypatch.setattr(spider, "persist_rows", lambda *a, **k: None)
    base = dict(no_pdf=True, metadata_file="results.jsonl", download_timeout=30,
                browser_only=False, headless=False, headed=False, attach=None)

    first = _Args(**base)
    assert spider.crawl_one("arxiv", spider.SITES["arxiv"], "electron", first, tmp_path) == 1

    second = _Args(skip_seen=True, **base)
    with caplog.at_level(logging.INFO, logger="academic_spider"):
        assert spider.crawl_one(
            "arxiv", spider.SITES["arxiv"], "electron", second, tmp_path) == 0
    # Zero here must mean "all seen", not the rate-limited/no-match report.
    assert "增量模式：本次没有新论文" in caplog.text
    assert "API 未返回结果" not in caplog.text


class _WanfangFacetPage:
    """A Wanfang result page that stages facet ticks until 确定 is clicked."""

    def __init__(self, before="找到1,328,977条文献", after="找到973,067条文献",
                 submit=True, labels=("有全文", "期刊论文")):
        self.before = before
        self.after = after
        self.submit = submit
        self.labels = list(labels)
        self.submitted = False
        self.ticked = []
        self.reads = []

    def find_elements(self, by, selector):
        return [_Element()]

    def execute_script(self, script, *args):
        if "fixed-btn-submit" in script:
            self.submitted = True
            return self.submit
        if "total-number" in script:
            total = self.after if self.submitted else self.before
            self.reads.append(total)
            return total
        if "normal-list" in script:
            return ["first"] if self.submitted else ["second"]
        if ".normallabel .words" in script:
            return list(self.labels)
        if ".normallabel" in script:
            self.ticked.append(args[0])
            return True
        return None


class _WanfangHeadPage(_WanfangFacetPage):
    """A page whose result counter cannot be read at all."""

    def __init__(self, **kwargs):
        super().__init__(before="", after="", **kwargs)
        self.head_reads = 0

    def execute_script(self, script, *args):
        if "normal-list" in script:
            self.head_reads += 1
            return ["first"] if self.head_reads > 1 else ["second"]
        return super().execute_script(script, *args)


@pytest.fixture
def fast_waits(monkeypatch):
    """Keep the waits, drop the wall-clock cost of the ones that must expire."""
    real = spider.WebDriverWait

    def wrapper(driver, timeout, **kwargs):
        return real(driver, 0.4, **kwargs)

    monkeypatch.setattr(spider, "WebDriverWait", wrapper)


def test_wanfang_facets_are_submitted_once_not_per_tick(fast_waits):
    # Ticking is staged; the result set only moves on 确定.
    page = _WanfangFacetPage()
    assert spider.apply_wanfang_facets(page) == ["有全文", "期刊论文"]
    assert page.ticked == ["有全文", "期刊论文"]
    assert page.submitted is True


def test_wanfang_facets_without_a_submit_button_are_not_reported_as_applied(fast_waits):
    page = _WanfangFacetPage(submit=False)
    assert spider.apply_wanfang_facets(page) == []


def test_a_submitted_facet_that_never_moves_the_count_is_not_reported(fast_waits):
    # The old code called this a success anyway, which it never was.
    page = _WanfangFacetPage(after="找到1,328,977条文献")
    assert spider.apply_wanfang_facets(page) == []


def test_wanfang_facet_success_is_read_from_the_site_counter(fast_waits):
    page = _WanfangFacetPage()
    spider.apply_wanfang_facets(page)
    assert page.reads[0] == "找到1,328,977条文献"
    assert page.reads[-1] == "找到973,067条文献"


def test_a_page_with_no_counter_is_neither_filtered_nor_claimed(fast_waits):
    # Without the site's own count there is no honest way to confirm a facet,
    # so nothing is ticked and nothing is reported as applied.
    page = _WanfangHeadPage()
    assert spider.apply_wanfang_facets(page) == []
    assert page.ticked == []


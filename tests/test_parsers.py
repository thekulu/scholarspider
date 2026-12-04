"""Parsing what each site's page hands back.

These are the functions that turn a rendered result page into rows.  They are the
ones that go quiet when a site changes its markup: a broken parser does not
raise, it returns zero rows, and zero rows reads as "this site does not have that
paper" -- which is exactly the false report AGENTS.md warns about.

None of them need a browser to test.  ``extract_wanfang``, ``extract_cqvip`` and
``extract_structured_rows`` take a driver and call ``execute_script`` on it; the
script itself runs in the real browser, but everything they do with what comes
back (URL rebuilding, date regexes, author cleanup, tag reconstruction,
de-duplication, the limit) is ordinary Python.  So the driver is replaced with a
stand-in that answers exactly those calls.

Measured before this file existed: ``extract_wanfang`` 73% uncovered,
``extract_cqvip`` 54%, ``extract_structured_rows`` 65% -- while ``extract_cnki``,
tested the same way, sat at 7%.
"""

import json

import pytest
from selenium.common.exceptions import TimeoutException, WebDriverException

from spider import academic_spider as spider


class _ScriptDriver:
    """Answers the two calls these parsers make, and nothing else."""

    def __init__(self, script_result=None, elements=None, url="https://www.example.org/search"):
        self.script_result = script_result
        self._elements = elements or {}
        self.current_url = url
        self.scripts_seen = []

    def find_elements(self, by, selector):
        return list(self._elements.get(selector, []))

    def execute_script(self, script, *args):
        self.scripts_seen.append(script)
        if isinstance(self.script_result, Exception):
            raise self.script_result
        return self.script_result


class _AngryDriver(_ScriptDriver):
    """Raises on every script, standing in for a dead browser session."""

    def execute_script(self, script, *args):
        raise WebDriverException("session deleted")


class _Waiting:
    """Stands in for WebDriverWait: one predicate call, then pass or time out.

    The real one polls for 8 seconds.  A test that waited that long for the sad
    path would be a test nobody runs.
    """

    def __init__(self, driver, timeout, poll_frequency=0.5):
        self.driver = driver

    def until(self, predicate):
        found = predicate(self.driver)
        if not found:
            raise TimeoutException("never appeared")
        return found


@pytest.fixture
def waiting(monkeypatch):
    monkeypatch.setattr(spider, "WebDriverWait", _Waiting)


# --- Wanfang ------------------------------------------------------------------


def test_wanfang_rebuilds_a_detail_url_from_the_hidden_ident():
    assert spider._wanfang_detail_url("perio_12345") == f"{spider.WANFANG_DETAIL_BASE}perio/12345"


def test_wanfang_rejects_an_ident_without_the_two_halves():
    # 少一半就没法拼出详情页；拼出个半截 URL 比空串更糟，因为下游会去访问它。
    for broken in ("", "   ", "perio", "perio_", "_12345"):
        assert spider._wanfang_detail_url(broken) == "", broken


def test_wanfang_pulls_the_citation_counter_out_of_the_stats_strip():
    assert spider._wanfang_count(["被引 12", "下载 340"], "被引") == 12
    assert spider._wanfang_count(["被引 12", "下载 340"], "下载") == 340
    assert spider._wanfang_count(["下载 340"], "被引") == 0
    assert spider._wanfang_count([], "被引") == 0
    assert spider._wanfang_count(None, "被引") == 0


def test_wanfang_reads_a_card_into_a_row():
    driver = _ScriptDriver([{
        "ident": "perio_987",
        "title": "  企业数字化转型  对绩效的影响 ",
        "authors": ["张三", "李四", "2024 年"],
        "stats": ["被引 37", "下载 1200"],
        "tags": ["北大核心"],
        "essayType": "期刊论文",
        "journal": "管理世界",
        "abstract": "摘要 里\n有换行",
    }])
    rows = spider.extract_wanfang(driver, 10)
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "企业数字化转型 对绩效的影响"     # 空白被折叠
    assert row["url"] == f"{spider.WANFANG_DETAIL_BASE}perio/987"
    assert row["authors"] == "张三, 李四"                    # 日期混在作者里，被摘出去
    assert row["date"] == "2024 年"
    assert row["citation_count"] == 37
    assert "管理世界" in row["quality_tags"]
    assert "期刊论文" in row["quality_tags"]
    assert "北大核心" in row["quality_tags"]
    assert row["abstract"] == "摘要 里 有换行"
    assert row["status"] == "found"
    assert row["site"] == "wanfang"


def test_wanfang_recognises_the_date_forms_it_actually_prints():
    assert spider._WANFANG_DATE.match("2024 年")
    assert spider._WANFANG_DATE.match("2024 年 3 期")
    assert spider._WANFANG_DATE.match("2024年")
    # 作者名不会长得像日期。
    for name in ("张三", "Li Wei", "2024", "2024 年 3 月"):
        assert not spider._WANFANG_DATE.match(name), name


def test_wanfang_skips_cards_without_a_title_or_a_usable_ident():
    driver = _ScriptDriver([
        {"title": "没有 ident"},
        {"ident": "perio_1", "title": "   "},
        None,
        {"ident": "perio_2", "title": "好的"},
    ])
    rows = spider.extract_wanfang(driver, 10)
    assert [row["title"] for row in rows] == ["好的"]


def test_wanfang_keeps_one_row_per_detail_url():
    driver = _ScriptDriver([
        {"ident": "perio_5", "title": "第一篇"},
        {"ident": "perio_5", "title": "同一个详情页"},
        {"ident": "perio_6", "title": "第二篇"},
    ])
    rows = spider.extract_wanfang(driver, 10)
    assert [row["title"] for row in rows] == ["第一篇", "第二篇"]


def test_wanfang_stops_at_the_limit():
    driver = _ScriptDriver([{"ident": f"perio_{n}", "title": f"第 {n} 篇"} for n in range(20)])
    assert len(spider.extract_wanfang(driver, 3)) == 3


def test_wanfang_returns_nothing_when_the_card_script_dies():
    # 会话没了不该抛到调用方去：一次解析失败只是一次空结果，不是整次抓取失败。
    assert spider.extract_wanfang(_AngryDriver(), 10) == []


def test_wanfang_returns_nothing_for_an_empty_page():
    assert spider.extract_wanfang(_ScriptDriver([]), 10) == []


# --- CQVIP --------------------------------------------------------------------


def test_cqvip_turns_a_first_line_into_tags():
    line = "《计算机学报》【研究论文】北大核心 CSCD 2024 年第 3 期"
    tags = spider._cqvip_tags(line)
    assert "《计算机学报》" in tags
    assert "研究论文" in tags
    assert "北大核心" in tags
    assert "CSCD" in tags
    assert "2024 年第 3 期" not in tags          # 期号是日期，不是标签


def test_cqvip_tags_do_not_repeat_themselves():
    tags = spider._cqvip_tags("《期刊》北大核心 北大核心 北大核心")
    assert tags.count("北大核心") == 1


def test_cqvip_handles_a_line_with_no_tags_at_all():
    assert spider._cqvip_tags("") == ""
    assert spider._cqvip_tags("就是一段普通文字") == ""


def test_cqvip_strips_the_institution_superscripts_off_author_names():
    # CQVIP 把单位角标粘在名字后面：「张三 1,2」。
    assert spider._cqvip_clean_authors(["张三 1", "李四 1,2", "王五", "  "]) == ["张三", "李四", "王五"]


def test_cqvip_keeps_a_real_digit_that_is_part_of_a_name():
    # 只吃掉结尾的角标，不要碰到名字里的数字。
    assert spider._cqvip_clean_authors(["Xiao 2 Wang 3"]) == ["Xiao 2 Wang"]


def test_cqvip_reads_a_card_into_a_row(waiting):
    driver = _ScriptDriver(
        [{
            "href": "/doc/abc123",
            "title": "基于深度学习的图像分类",
            "authors": ["张三 1", "李四 2"],
            "line": "《计算机学报》【研究论文】北大核心 2024 年第 3 期",
        }],
        elements={"a.title": [object()]},
    )
    rows = spider.extract_cqvip(driver, 10)
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "基于深度学习的图像分类"
    assert row["url"] == "https://www.cqvip.com/doc/abc123"
    assert row["authors"] == "张三, 李四"
    assert row["date"] == "2024年第3期"
    assert "《计算机学报》" in row["quality_tags"]
    assert row["status"] == "found"


def test_cqvip_leaves_the_date_empty_when_the_line_has_no_issue():
    driver = _ScriptDriver(
        [{"href": "/doc/a", "title": "标题", "authors": [], "line": "《期刊》北大核心"}],
        elements={"a.title": [object()]},
    )
    assert spider.extract_cqvip(driver, 10)[0]["date"] == ""


def test_cqvip_gives_up_when_no_title_ever_appears(waiting):
    # 8 秒轮询什么都没等到 = 页面不是结果页。返回空，不抛。
    driver = _ScriptDriver([], elements={"a.title": []})
    assert spider.extract_cqvip(driver, 10) == []


def test_cqvip_drops_empty_and_incomplete_cards(waiting):
    driver = _ScriptDriver(
        [None, {}, {"href": "/doc/a", "title": "  "}, {"href": "", "title": "无链接"},
         {"href": "/doc/ok", "title": "有链接", "authors": [], "line": ""}],
        elements={"a.title": [object()]},
    )
    assert [row["title"] for row in spider.extract_cqvip(driver, 10)] == ["有链接"]


def test_cqvip_deduplicates_the_same_document_reached_by_two_links(waiting):
    driver = _ScriptDriver(
        [{"href": "/doc/x", "title": "第一次"},
         {"href": "/doc/x#anchor", "title": "同一篇，带锚点"},
         {"href": "/doc/y", "title": "第二篇"}],
        elements={"a.title": [object()]},
    )
    rows = spider.extract_cqvip(driver, 10)
    assert [row["title"] for row in rows] == ["第一次", "第二篇"]


def test_cqvip_stops_at_the_limit(waiting):
    driver = _ScriptDriver(
        [{"href": f"/doc/{n}", "title": f"第 {n} 篇", "authors": [], "line": ""} for n in range(20)],
        elements={"a.title": [object()]},
    )
    assert len(spider.extract_cqvip(driver, 2)) == 2


def test_cqvip_returns_nothing_when_the_card_script_dies(waiting):
    driver = _AngryDriver(elements={"a.title": [object()]})
    assert spider.extract_cqvip(driver, 10) == []


# --- JSON-LD (the route Web of Science and Scopus take) ------------------------


def _ld(driver, *payloads, site="web-of-science"):
    driver.script_result = [json.dumps(payload, ensure_ascii=False) for payload in payloads]
    return spider.extract_structured_rows(driver, site, 10)


def test_jsonld_reads_a_plain_record():
    rows = _ld(_ScriptDriver(), {
        "headline": "A Study of Something",
        "url": "https://www.example.org/article/1",
        "author": [{"name": "Zhang San"}, {"name": "Li Si"}],
        "datePublished": "2024-03-01",
        "citationCount": 12,
        "description": "An abstract.",
    })
    assert len(rows) == 1
    assert rows[0]["title"] == "A Study of Something"
    assert rows[0]["authors"] == "Zhang San, Li Si"
    assert rows[0]["date"] == "2024-03-01"
    assert rows[0]["citation_count"] == 12
    assert rows[0]["site"] == "web-of-science"


def test_jsonld_walks_an_at_graph():
    rows = _ld(_ScriptDriver(), {"@graph": [
        {"headline": "Inside a graph", "url": "https://www.example.org/a"},
    ]})
    assert [row["title"] for row in rows] == ["Inside a graph"]


def test_jsonld_walks_an_item_list():
    rows = _ld(_ScriptDriver(), {"itemListElement": [
        {"headline": "First", "url": "https://www.example.org/1"},
        {"headline": "Second", "url": "https://www.example.org/2"},
    ]})
    assert [row["title"] for row in rows] == ["First", "Second"]


def test_jsonld_accepts_a_lone_author_object():
    # 一个作者时出版商写的是对象，不是数组——两种都得出得来。
    rows = _ld(_ScriptDriver(), {
        "name": "Solo", "url": "https://www.example.org/s", "author": {"name": "Only Author"}})
    assert rows[0]["authors"] == "Only Author"


def test_jsonld_accepts_a_plain_string_author():
    rows = _ld(_ScriptDriver(), {
        "name": "Plain", "url": "https://www.example.org/p", "author": "Just A Name"})
    assert rows[0]["authors"] == "Just A Name"


def test_jsonld_prefers_headline_over_name():
    rows = _ld(_ScriptDriver(), {
        "headline": "Headline wins", "name": "Name loses",
        "url": "https://www.example.org/h"})
    assert rows[0]["title"] == "Headline wins"


def test_jsonld_reads_an_embedded_pdf_url():
    rows = _ld(_ScriptDriver(), {
        "headline": "Has PDF", "url": "https://www.example.org/d",
        "encoding": {"contentUrl": "https://www.example.org/d.pdf"}})
    assert rows[0]["pdf_url"] == "https://www.example.org/d.pdf"


def test_jsonld_ignores_a_malformed_encoding_block():
    rows = _ld(_ScriptDriver(), {
        "headline": "Weird encoding", "url": "https://www.example.org/w",
        "encoding": "not a dict"})
    assert rows[0]["pdf_url"] == ""


def test_jsonld_cleans_a_citation_count_carrying_decoration():
    rows = _ld(_ScriptDriver(), {
        "headline": "Cited", "url": "https://www.example.org/c", "citationCount": "1,234 次"})
    assert rows[0]["citation_count"] == 1234


def test_jsonld_falls_back_to_zero_for_an_unreadable_citation_count():
    rows = _ld(_ScriptDriver(), {
        "headline": "Uncited", "url": "https://www.example.org/u", "citationCount": "暂无"})
    assert rows[0]["citation_count"] == 0


def test_jsonld_keeps_a_same_host_record_and_drops_a_foreign_one():
    # 结果页上常挂着别的站点的推荐条目；收进来就是往一次检索里掺私货。
    rows = _ld(_ScriptDriver(), [
        {"headline": "Ours", "url": "https://www.example.org/ours"},
        {"headline": "Theirs", "url": "https://predatory.example.net/stolen"},
    ])
    assert [row["title"] for row in rows] == ["Ours"]


def test_jsonld_still_accepts_a_foreign_pdf_url():
    # 例外是 PDF 本身：托管在别处也算这篇的全文。
    rows = _ld(_ScriptDriver(), [
        {"headline": "Hosted elsewhere", "url": "https://cdn.example.net/paper.pdf"},
    ])
    assert [row["title"] for row in rows] == ["Hosted elsewhere"]


def test_jsonld_skips_one_broken_block_and_keeps_the_rest():
    driver = _ScriptDriver()
    driver.script_result = [
        "{ not json at all",
        json.dumps({"headline": "Still parsed", "url": "https://www.example.org/ok"}),
    ]
    rows = spider.extract_structured_rows(driver, "scopus", 10)
    assert [row["title"] for row in rows] == ["Still parsed"]


def test_jsonld_survives_a_script_returning_something_that_is_not_a_list():
    driver = _ScriptDriver("a string, not a list")
    assert spider.extract_structured_rows(driver, "scopus", 10) == []


def test_jsonld_returns_nothing_when_the_script_dies():
    assert spider.extract_structured_rows(_AngryDriver(), "scopus", 10) == []


def test_jsonld_keeps_one_row_per_url():
    rows = _ld(_ScriptDriver(), [
        {"headline": "One", "url": "https://www.example.org/same"},
        {"headline": "One again", "url": "https://www.example.org/same#frag"},
    ])
    assert [row["title"] for row in rows] == ["One"]


def test_jsonld_ignores_a_block_with_no_title():
    rows = _ld(_ScriptDriver(), [
        {"url": "https://www.example.org/notitle"},
        {"description": "only a description", "url": "https://www.example.org/d"},
    ])
    # articleBody/description 也算命中，但标题为空就出不了行。
    assert rows == []


def test_jsonld_keeps_the_source_marker():
    # 兜底链靠这个字段分辨「这行是网页给的还是 JSON-LD 给的」。
    rows = _ld(_ScriptDriver(), {"headline": "X", "url": "https://www.example.org/x"})
    assert rows[0]["source"] == "json-ld"


def test_jsonld_stops_at_the_limit():
    driver = _ScriptDriver()
    driver.script_result = [json.dumps(
        {"headline": f"Paper {n}", "url": f"https://www.example.org/{n}"}) for n in range(20)]
    assert len(spider.extract_structured_rows(driver, "scopus", 3)) == 3

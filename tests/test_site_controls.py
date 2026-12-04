"""站点自带控件的驱动：排序、筛选、年份。

这四个 `apply_*` 函数共用一个形状——等控件出现、点它、再等结果集真的换掉、然后
报成功。它们不需要真浏览器：收一个 driver，用 `find_elements` 找元素、用
`execute_script` 点它并读回「列表头变了没有」，所以一个按脚本回答的假 driver
就够了（`test_site_tools.py` 里那个 `_FakeDriver` 是同一个思路的更小版本）。

为什么值得测：这些函数的失败方式是**静默的**。点没点上、列表换没换，只有它们
自己的日志知道；一旦成功日志打在验证之前，日志就会同时说「已切换」和「未刷新」，
读日志的人只会看到前一句。

假 driver 按**脚本身份**回答，不按文本片段猜：这些注入脚本里有好几个都含
`arguments[0]`，用片段匹配等于把测试写成对实现细节的猜谜。
"""

import pytest
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)

from spider import academic_spider as spider


class _Element:
    def __init__(self, text="", explode=None):
        self._text = text
        self.explode = explode
        self.clicked = False

    @property
    def text(self):
        # 真的会出现 StaleElementReferenceException：调用方专门捕获它并跳过
        # 这一个控件，所以它必须是「读 .text 时抛」，不是构造时抛。
        if self.explode is not None:
            raise self.explode
        return self._text


class _Waiting:
    """一次谓词调用就决定成败的 WebDriverWait。

    真的那个要轮询 8~15 秒。等满失败路径的测试是没人会跑的测试。
    """

    def __init__(self, driver, timeout, poll_frequency=0.5):
        self.driver = driver
        self.timeout = timeout

    def until(self, predicate):
        result = predicate(self.driver)
        if not result:
            raise TimeoutException("从未出现")
        return result


# 模块级注入脚本的名字 → 假 driver 里的键。
_KNOWN_SCRIPTS = ("_WANFANG_FACET_LABELS_JS", "_WANFANG_FACET_CLICK_JS",
                  "_WANFANG_SUBMIT_JS", "_WANFANG_TOTAL_JS")


def script_kind(script: str) -> str:
    """认出这段注入脚本是谁——先按与模块常量相等，再按特征串。"""
    for name in _KNOWN_SCRIPTS:
        if script == getattr(spider, name):
            return name
    if "const sel = arguments[0], n = arguments[1]" in script:
        return "result_head"
    if ".normal-list .title-id-hidden" in script:
        return "wanfang_head"
    if ".content-arrange .item a.title" in script:
        return "cqvip_head"
    if "arguments[0].click()" in script:
        return "click_element"
    return f"未知脚本: {script[:60]!r}"


class _ScriptedDriver:
    def __init__(self, answers=None, elements=None, url="https://www.example.org/s"):
        self.answers = dict(answers or {})
        self.elements = elements or {}
        self.current_url = url
        self.scripts: list[str] = []

    def find_elements(self, by, selector):
        return list(self.elements.get(selector, []))

    def execute_script(self, script, *args):
        self.scripts.append(script)
        kind = script_kind(script)
        if kind not in self.answers:
            raise AssertionError(f"假 driver 没有为 {kind} 准备答案")
        value = self.answers[kind]
        if isinstance(value, Exception):
            raise value
        return value(*args) if callable(value) else value

    def kinds(self):
        return [script_kind(script) for script in self.scripts]

    def clicks(self):
        return [kind for kind in self.kinds() if kind == "click_element"]


@pytest.fixture(autouse=True)
def _fast_waits(monkeypatch):
    monkeypatch.setattr(spider, "WebDriverWait", _Waiting)


def _sequence(*values):
    """依次返回这些值；用完之后一直返回最后一个。"""
    queue = list(values)

    def take(*_args):
        return queue.pop(0) if len(queue) > 1 else (queue[0] if queue else None)

    return take


# --- _fresh_idents -------------------------------------------------------------


def test_fresh_idents_needs_a_different_non_empty_head():
    assert spider._fresh_idents(("b",), ("a",))
    assert not spider._fresh_idents(("a",), ("a",))


def test_fresh_idents_rejects_the_transient_empty_state():
    # 点一下之后列表会先空掉再填回来。只看「和之前不一样」会把那个空档当成
    # 「新列表到了」，然后读到上一次的结果集。
    assert not spider._fresh_idents((), ("a",))
    assert not spider._fresh_idents(None, ("a",))


def test_fresh_idents_treats_a_missing_baseline_as_fresh():
    assert spider._fresh_idents(("a",), None)
    assert spider._fresh_idents(("a",), ())


# --- apply_wanfang_ranking -----------------------------------------------------


def _wanfang_ranking_driver(label="被引频次", head_after=("b",), click_error=None,
                            text_error=None, has_control=True):
    element = _Element(label, explode=text_error)
    return _ScriptedDriver(
        {"wanfang_head": _sequence(("a",), head_after),
         "click_element": click_error or None},
        {".sort-area .sort-item": [element] if has_control else []}), element


def test_wanfang_ranking_clicks_the_matching_control_and_reports_success(caplog):
    driver, _ = _wanfang_ranking_driver()
    with caplog.at_level("INFO"):
        assert spider.apply_wanfang_ranking(driver) is True
    assert driver.clicks(), "应当真的点了那个控件"
    assert any("已切换到被引频次排序" in record.getMessage()
               for record in caplog.records)


def test_wanfang_ranking_gives_up_when_the_control_never_renders():
    driver, _ = _wanfang_ranking_driver(has_control=False)
    assert spider.apply_wanfang_ranking(driver) is False
    assert not driver.clicks()


def test_wanfang_ranking_ignores_controls_with_another_label():
    driver, _ = _wanfang_ranking_driver(label="相关度")
    assert spider.apply_wanfang_ranking(driver) is False
    assert not driver.clicks()


def test_wanfang_ranking_reports_a_failed_click():
    driver, _ = _wanfang_ranking_driver(click_error=WebDriverException("元素不见了"))
    assert spider.apply_wanfang_ranking(driver) is False


def test_wanfang_ranking_refuses_to_claim_success_when_the_list_did_not_move():
    # 点了但结果集没换 = 可能还读着旧顺序。必须返回 False，让调用方知道排序
    # 没生效——而不是报成功之后让人以为拿到的是被引降序。
    driver, _ = _wanfang_ranking_driver(head_after=("a",))
    assert spider.apply_wanfang_ranking(driver) is False


def test_wanfang_ranking_skips_a_stale_control_instead_of_dying():
    driver, _ = _wanfang_ranking_driver(text_error=StaleElementReferenceException("过期"))
    assert spider.apply_wanfang_ranking(driver) is False
    assert not driver.clicks()


# --- apply_cqvip_ranking -------------------------------------------------------


def _cqvip_ranking_driver(label="被引量", head_after=("https://x/2",),
                          click_error=None, has_control=True):
    return _ScriptedDriver(
        {"cqvip_head": _sequence(("https://x/1",), head_after),
         "click_element": click_error or None},
        {".conditionCss": [_Element(label)] if has_control else []})


def test_cqvip_ranking_reports_success_only_after_the_list_actually_moved(caplog):
    driver = _cqvip_ranking_driver()
    with caplog.at_level("INFO"):
        assert spider.apply_cqvip_ranking(driver) is True
    assert any("已切换到被引量排序" in record.getMessage()
               for record in caplog.records)


def test_cqvip_ranking_does_not_print_success_when_the_refresh_timed_out(caplog):
    """成功日志不许打在验证之前——维普这条原来就打在之前。

    表现是日志里同时出现「维普结果已切换到被引量排序」和「排序后结果列表未在
    超时内刷新」，而读日志的人只看到前一句。和 `apply_wanfang_facets` 那个
    「勾选超时」+「已应用筛选」是同一个反模式。
    """
    driver = _cqvip_ranking_driver(head_after=("https://x/1",))  # 列表头没变
    with caplog.at_level("INFO"):
        assert spider.apply_cqvip_ranking(driver) is False
    messages = [record.getMessage() for record in caplog.records]
    assert not any("已切换到" in message for message in messages), messages
    assert any("未在超时内刷新" in message for message in messages), messages


def test_cqvip_ranking_gives_up_when_the_control_never_renders():
    assert spider.apply_cqvip_ranking(_cqvip_ranking_driver(has_control=False)) is False


def test_cqvip_ranking_reports_a_failed_click():
    driver = _cqvip_ranking_driver(click_error=WebDriverException("没了"))
    assert spider.apply_cqvip_ranking(driver) is False


def test_cqvip_ranking_ignores_controls_with_another_label():
    driver = _cqvip_ranking_driver(label="相关度")
    assert spider.apply_cqvip_ranking(driver) is False
    assert not driver.clicks()


# --- apply_year_facets ---------------------------------------------------------


def _year_driver(texts, site="wanfang", click_error=None):
    return _ScriptedDriver(
        {"result_head": _sequence(("a",), ("b",)),
         "click_element": click_error or None},
        {spider.SITE_YEAR_FACET_SELECTORS[site][0]: [_Element(text) for text in texts]})


def test_year_facets_do_nothing_without_a_requested_range():
    driver = _year_driver(["2020", "2021"])
    assert spider.apply_year_facets(driver, "wanfang", "", "") == []
    assert not driver.clicks()


def test_year_facets_do_nothing_for_a_site_with_no_year_control():
    driver = _year_driver(["2020"])
    assert spider.apply_year_facets(driver, "cnki", "2020", "2024") == []
    assert not driver.clicks()


def test_year_facets_clicks_only_the_years_inside_the_range():
    driver = _year_driver(["2018", "2020", "2022", "2025"])
    applied = spider.apply_year_facets(driver, "wanfang", "2020", "2024")
    assert sorted(applied) == ["2020", "2022"]
    assert len(driver.clicks()) == 2


def test_year_facets_ignores_text_that_is_not_a_year():
    driver = _year_driver(["2020", "按年份", "20", "2021"])
    assert sorted(spider.apply_year_facets(driver, "wanfang", "2020", "2021")) == \
        ["2020", "2021"]


def test_year_facets_stands_down_past_the_click_budget():
    # 每勾一年就是一次服务端查询，而本地的年份过滤是免费的。
    driver = _year_driver([str(year) for year in range(2000, 2020)])
    assert spider.apply_year_facets(driver, "wanfang", "2000", "2019") == []
    assert not driver.clicks()


def test_year_facets_keeps_going_when_one_click_fails():
    elements = {"span.words": [_Element("2022"), _Element("2020")]}
    driver = _ScriptedDriver(
        {"result_head": _sequence(("a",), ("b",)),
         "click_element": None}, elements)
    assert sorted(spider.apply_year_facets(driver, "wanfang", "2020", "2022")) == \
        ["2020", "2022"]


def test_year_facets_reports_nothing_when_there_is_nothing_to_click():
    assert spider.apply_year_facets(_year_driver([]), "wanfang", "2020", "2024") == []


# --- apply_wanfang_facets ------------------------------------------------------


FACET = ".wf-facet-box"
ARROW = ".facet-arrow.arrow-down"
SUBMIT = "#floatBox .fixed-btn-submit"


def _facet_driver(label_readings, totals=("100", "100", "80"), click_hit=True,
                  submit=True, has_panel=True, has_total=True, has_submit=True):
    """万方筛选面板的假页面。

    ``label_readings`` 是每次读筛选标签时依次返回的列表——传 `[[], ["有全文"]]`
    就走「先展开折叠面板、再找到选项」那条路。

    计数的默认值是三段而不是两段：生效前它会被读两次（判它就绪一次、取基线
    一次），第三段才是提交之后的读数。写两段会让基线和结果都落在同一个值上，
    于是这个测试无论实现对不对都会失败。
    """
    return _ScriptedDriver(
        {
            "_WANFANG_FACET_LABELS_JS": _sequence(*label_readings),
            "_WANFANG_TOTAL_JS": _sequence(*totals),
            "_WANFANG_FACET_CLICK_JS": click_hit,
            "_WANFANG_SUBMIT_JS": submit,
            "wanfang_head": _sequence(("a",), ("b",)),
            "click_element": None,
        },
        {
            FACET: [object()] if has_panel else [],
            ARROW: [object()],
            SUBMIT: [object()] if has_submit else [],
        })


def test_wanfang_facets_reports_the_labels_it_actually_applied(caplog):
    driver = _facet_driver([["有全文"], ["有全文"]])
    with caplog.at_level("INFO"):
        applied = spider.apply_wanfang_facets(driver, ("有全文",))
    assert applied == ["有全文"]
    assert any("已应用筛选" in record.getMessage() for record in caplog.records)


def test_wanfang_facets_returns_nothing_when_the_panel_never_renders():
    assert spider.apply_wanfang_facets(_facet_driver([["有全文"]], has_panel=False)) == []


def test_wanfang_facets_refuses_to_guess_without_the_result_counter():
    # 计数是唯一诚实的判据；读不到它就没法确认筛选生效，宁可什么都不做。
    driver = _facet_driver([["有全文"]], has_total=False, totals=("",))
    assert spider.apply_wanfang_facets(driver) == []


def test_wanfang_facets_opens_the_collapsed_panel_before_looking_for_the_option():
    # 第一次读不到标签 → 展开所有面板 → 第二次读到了。
    driver = _facet_driver([[], ["有全文"]])
    assert spider.apply_wanfang_facets(driver, ("有全文",)) == ["有全文"]
    assert "click_element" in driver.kinds()


def test_wanfang_facets_skips_an_option_that_never_appears():
    assert spider.apply_wanfang_facets(_facet_driver([[], []]), ("不存在的筛选",)) == []


def test_wanfang_facets_returns_nothing_when_no_tick_landed():
    assert spider.apply_wanfang_facets(_facet_driver([["有全文"]], click_hit=False),
                                       ("有全文",)) == []


def test_wanfang_facets_returns_nothing_when_the_confirm_button_never_appears():
    driver = _facet_driver([["有全文"]], has_submit=False)
    assert spider.apply_wanfang_facets(driver, ("有全文",)) == []


def test_wanfang_facets_returns_nothing_when_the_submit_script_reports_failure():
    driver = _facet_driver([["有全文"]], submit=False)
    assert spider.apply_wanfang_facets(driver, ("有全文",)) == []


def test_wanfang_facets_does_not_claim_success_when_the_result_set_did_not_move(caplog):
    """提交了但结果集没变 = 无法确认生效。

    这是这个函数最要紧的一条：它原来无条件 `applied.append(label)`，于是
    「勾选超时」和「已应用筛选」同时出现在日志里。先验证，再报成功。
    """
    driver = _facet_driver([["有全文"]], totals=("100", "100", "100"))
    with caplog.at_level("INFO"):
        applied = spider.apply_wanfang_facets(driver, ("有全文",))
    assert applied == []
    messages = [record.getMessage() for record in caplog.records]
    assert not any("已应用筛选" in message for message in messages), messages
    assert any("未变化" in message for message in messages), messages


# --- extract: 先走站点自己的解析器 ---------------------------------------------


def test_extract_prefers_the_site_parser_when_it_returns_rows(monkeypatch):
    monkeypatch.setattr(spider, "extract_wanfang", lambda driver, limit: [{"title": "wf"}])
    monkeypatch.setattr(spider, "extract_structured_rows",
                        lambda *a: pytest.fail("站点解析器有结果时不该走通用解析"))
    assert spider.extract(object(), "wanfang", 5) == [{"title": "wf"}]


def test_extract_falls_through_to_the_generic_path_when_the_site_parser_is_empty(monkeypatch):
    monkeypatch.setattr(spider, "extract_cqvip", lambda driver, limit: [])
    monkeypatch.setattr(spider, "extract_structured_rows", lambda *a: [])
    driver = _ScriptedDriver({}, {}, url="https://www.example.org/s")
    assert spider.extract(driver, "cqvip", 5) == []


def test_extract_from_cnki_honours_the_local_sort_flag(monkeypatch):
    seen = {}

    def fake_cnki(driver, limit, sort):
        seen["sort"] = sort
        return [{"title": "cnki"}]

    monkeypatch.setattr(spider, "extract_cnki", fake_cnki)
    assert spider.extract(object(), "cnki", 5, sort=False) == [{"title": "cnki"}]
    assert seen["sort"] is False

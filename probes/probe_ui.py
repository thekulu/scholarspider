"""Verify the web interface in Edge against a running ScholarSpider server.

    py -3 probes/probe_ui.py --port 8765
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.edge.options import Options
from selenium.webdriver.support.ui import Select, WebDriverWait

failures: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        failures.append(name)
        print(f"  FAIL {name}" + (f" — {detail}" if detail else ""))


def choose_display_option(driver, menu_id: str, value: str) -> None:
    trigger = driver.find_element(By.CSS_SELECTOR, f"#{menu_id} summary")
    trigger.click()
    check(f"{menu_id} 展开后与按钮等宽", driver.execute_script("""
      const trigger = arguments[0].getBoundingClientRect();
      const panel = arguments[0].parentElement.querySelector(".dropdown-panel");
      const box = panel.getBoundingClientRect();
      return Math.abs(box.left - trigger.left) < 1 && Math.abs(box.right - trigger.right) < 1
        && [...panel.querySelectorAll("button")].every(button => button.scrollWidth <= button.clientWidth);
    """, trigger))
    driver.find_element(By.CSS_SELECTOR, f"#{menu_id} button[value='{value}']").click()


def check_source_layout(driver) -> None:
    for width in (1474, 1180, 1024):
        driver.set_window_size(width, 950)
        sizes = driver.execute_script("""
          const menu = document.getElementById("preset-menu");
          const buttons = [...menu.querySelectorAll("[data-preset]")];
          return buttons.map(button => {
            button.click();
            return [
              document.querySelector(".source-strip").offsetHeight,
              document.querySelector(".results-top").getBoundingClientRect().top
            ];
          });
        """)
        check(f"{width}px 学科包切换时来源区高度及结果位置一致",
              all(size == sizes[0] for size in sizes), str(sizes))
    driver.set_window_size(1500, 950)


def run(driver, port: int) -> None:
    driver.get(f"http://127.0.0.1:{port}/")
    _wait_for(driver, "#topic")
    check("首次打开使用英文", driver.find_element(By.TAG_NAME, "html").get_attribute("lang") == "en")
    check("英文界面默认显示英文论文",
          driver.find_element(By.ID, "result-language").get_attribute("value") == "en")
    driver.find_element(By.ID, "help-btn").click()
    help_dialog = driver.find_element(By.ID, "help")
    example_languages = """
        return Array.from(arguments[0].querySelectorAll("[data-help-example]"))
            .filter(button => getComputedStyle(button).display !== "none")
            .map(button => button.lang);
    """
    check("英文界面只显示 14 个英文示例",
          driver.execute_script(example_languages, help_dialog) == ["en"] * 14)
    check("英文示例按领域分组",
          driver.find_element(By.ID, "examples-engineering").get_property("textContent") == "Computing and engineering"
          and driver.find_element(By.ID, "examples-humanities").get_property("textContent") == "Humanities and society")
    previous = driver.find_element(By.ID, "help-prev")
    next_page = driver.find_element(By.ID, "help-next")
    page_number = driver.find_element(By.ID, "help-page-number")
    jump = Select(driver.find_element(By.ID, "help-jump"))
    check("打开帮助显示英文首页", not previous.is_enabled() and page_number.text == "Page 1 of 7")
    next_page.click()
    check("下一页只显示对应主题",
          page_number.text == "Page 2 of 7"
          and not driver.find_element(By.ID, "help-topic-1").is_displayed()
          and driver.find_element(By.ID, "help-topic-2").text == "Choose search sources")
    jump.select_by_value("6")
    check("主题列表可跳到末页", not next_page.is_enabled() and page_number.text == "Page 7 of 7")
    previous.click()
    check("可以翻回上一页", page_number.text == "Page 6 of 7")
    driver.find_element(By.ID, "help-close").click()
    language = driver.find_element(By.CSS_SELECTOR, "#ui-language summary")
    text_size = driver.find_element(By.CSS_SELECTOR, "#ui-text-size summary")
    check("语言和字号是两个独立的下拉菜单",
          language.text == "Language" and text_size.text == "Text size"
          and not driver.find_element(By.CSS_SELECTOR, "#ui-language button[value='en']").is_displayed()
          and not driver.find_element(By.CSS_SELECTOR, "#ui-text-size button[value='standard']").is_displayed())
    language.click()
    text_size.click()
    check("打开字号菜单会收起语言菜单",
          not driver.find_element(By.CSS_SELECTOR, "#ui-language button[value='en']").is_displayed())
    text_size.send_keys(Keys.ESCAPE)
    choose_display_option(driver, "ui-language", "zh-CN")
    choose_display_option(driver, "ui-text-size", "extra-large")
    driver.refresh()
    WebDriverWait(driver, 5).until(
        lambda d: d.find_element(By.TAG_NAME, "html").get_dom_attribute("lang") == "zh-CN")
    check("刷新后记住语言和字号",
          driver.find_element(By.CSS_SELECTOR,
                              "#ui-language button[value='zh-CN']").get_dom_attribute("aria-pressed") == "true"
          and driver.find_element(By.TAG_NAME, "html").get_dom_attribute("data-text-size") == "extra-large")
    choose_display_option(driver, "ui-text-size", "standard")

    check("搜索框在第一屏",
          driver.find_element(By.ID, "topic").is_displayed())
    check("搜索按钮可用",
          driver.find_element(By.ID, "search-btn").is_displayed()
          and driver.find_element(By.ID, "search-btn").is_enabled())
    sources = driver.find_elements(
        By.CSS_SELECTOR, "#api-sources label input[type=checkbox]")
    check("来源可以勾选（9 个）", len(sources) == 9, str(len(sources)))
    check("默认勾选的来源可用", sum(1 for box in sources if box.is_selected()) >= 1)
    check("来源标签直接显示", all(box.is_displayed() for box in sources))
    check("首屏保留结果标题", driver.find_element(By.ID, "current-query").is_displayed())
    check("未搜索时隐藏结果筛选", not driver.find_element(By.ID, "result-filters").is_displayed())
    check("未搜索时禁用 RIS 导出", not driver.find_element(By.ID, "export-btn").is_enabled())

    # Tab 补全：中文主题来自本地研究词表，不依赖网络。
    topic = driver.find_element(By.ID, "topic")
    topic.send_keys("大语言")
    WebDriverWait(driver, 8).until(
        lambda d: d.find_element(By.ID, "suggestions").is_displayed())
    check("搜索框有补全建议",
          len(driver.find_elements(By.CSS_SELECTOR, ".suggestion")) >= 1)
    topic.send_keys(Keys.TAB)
    check("Tab 能补全搜索词", topic.get_attribute("value") != "大语言")
    topic.clear()

    check("初始状态结果区是空的",
          not driver.find_elements(By.CSS_SELECTOR, "#results .result-entry"))

    legal = driver.find_element(By.ID, "legal")
    driver.find_element(By.CSS_SELECTOR, "[data-legal='compliance']").click()
    check("合法合规声明能打开",
          driver.execute_script("return arguments[0].open === true", legal))
    check("声明写明遵守法律法规",
          "中华人民共和国" in driver.execute_script("return arguments[0].innerText", legal))
    driver.find_element(By.ID, "legal-close").click()
    check("声明能关闭", not driver.execute_script("return arguments[0].open", legal))

    for selector in (".controls", ".tabs", "#tool-menu", "#saved-check", "#snowball"):
        check(f"已移除 {selector}", not driver.find_elements(By.CSS_SELECTOR, selector))

    # 空主题不发起搜索，只把焦点放回输入框并提示。
    driver.find_element(By.ID, "search-btn").click()
    _wait_for(driver, "#toasts .toast")
    WebDriverWait(driver, 5).until(
        lambda d: "请先输入研究主题" in d.find_element(By.ID, "toasts").text)
    check("空主题只提示，不搜索",
          "请先输入研究主题" in driver.find_element(By.ID, "toasts").text)
    check("提示后焦点回到搜索框",
          driver.switch_to.active_element.get_attribute("id") == "topic")

    # 日志就在输入框下面，不是另一个看不见的标签页。
    driver.execute_async_script("""
      const done = arguments[0];
      import('/js/log.js').then((m) => {
        m.appendLines([{t: 0, text: 'INFO 日志探针'}]);
        done(true);
      }).catch((e) => done(String(e)));
    """)
    log_details = driver.find_element(By.CSS_SELECTOR, ".log-panel")
    if log_details.get_attribute("open") is None:
        log_details.find_element(By.TAG_NAME, "summary").click()
    check("运行日志可以展开", driver.find_element(By.ID, "log").is_displayed())

    body = driver.find_element(By.TAG_NAME, "body")
    for button, dialog in (("history-btn", "search-history"), ("library-btn", "library")):
        trigger = driver.find_element(By.CSS_SELECTOR, f".topbar #{button}")
        check(f"{button} 在顶栏可直接使用", trigger.is_displayed() and trigger.is_enabled())
        trigger.click()
        modal = driver.find_element(By.ID, dialog)
        WebDriverWait(driver, 5).until(lambda _, node=modal: node.get_dom_attribute("open") is not None)
        check(f"{button} 可以打开", modal.get_dom_attribute("open") is not None)
        check(f"{dialog} 内的焦点可用",
              driver.execute_script("return arguments[0].contains(document.activeElement)", modal))
        if dialog == "search-history":
            check("历史记录关闭按钮位于标题栏右上角", driver.execute_script("""
              const title = document.getElementById("history-title").getBoundingClientRect();
              const close = document.getElementById("history-close").getBoundingClientRect();
              const header = document.querySelector("#search-history header");
              const rightEdge = header.getBoundingClientRect().right - parseFloat(getComputedStyle(header).paddingRight);
              return title.right < close.left && Math.abs(close.right - rightEdge) < 1
                  && close.top < title.bottom && close.bottom > title.top;
            """))
            driver.find_element(By.ID, "history-close").click()
            check("点右上角关闭历史记录", modal.get_dom_attribute("open") is None)
            trigger.click()
            WebDriverWait(driver, 5).until(lambda _: modal.get_dom_attribute("open") is not None)
        else:
            summary = driver.find_element(By.CSS_SELECTOR, "#library-actions summary")
            backup = driver.find_element(By.ID, "library-backup")
            check("收藏夹默认收起导出和备份操作", not backup.is_displayed())
            summary.click()
            check("收藏夹操作菜单可用",
                  backup.is_displayed() and driver.find_element(By.ID, "library-restore").is_displayed())
            summary.send_keys(Keys.ESCAPE)
            check("第一次 Esc 只收起收藏夹操作菜单",
                  not backup.is_displayed() and modal.get_dom_attribute("open") is not None)
        body.send_keys(Keys.ESCAPE)
        WebDriverWait(driver, 5).until(lambda _: modal.get_dom_attribute("open") is None)
        check(f"Esc 可以关闭 {dialog}", modal.get_dom_attribute("open") is None)
        check(f"关闭 {dialog} 后焦点回到顶栏按钮", driver.switch_to.active_element == trigger)

    # ── 主题切换 ─────────────────────────────────────────────────────
    driver.find_element(By.ID, "theme-btn").click()
    theme = driver.execute_script("return document.documentElement.dataset.theme")
    check("点按钮能切主题", theme in ("dark", "light"), str(theme))
    check("主题写进了 localStorage",
          driver.execute_script(
              "return localStorage.getItem('scholarspider.theme')") == theme)
    driver.find_element(By.ID, "theme-btn").click()

    help_btn = driver.find_element(By.ID, "help-btn")
    check("页面上有“怎么用？”", help_btn.is_displayed() and help_btn.is_enabled())
    help_btn.click()
    help_dialog = driver.find_element(By.ID, "help")
    WebDriverWait(driver, 5).until(lambda d: d.find_element(By.ID, "help-page-number").is_displayed())
    check("教程以原生模态打开",
          driver.execute_script("return arguments[0].open === true", help_dialog))
    check("中文界面显示 14 个英文示例和 9 个中文示例",
          sorted(driver.execute_script(example_languages, help_dialog)) == ["en"] * 14 + ["zh-CN"] * 9)
    number = driver.find_element(By.ID, "help-page-number").text
    check("重新打开帮助回到首页并显示中文页码", number == "第 1 页，共 7 页", repr(number))
    body.send_keys(Keys.ESCAPE)
    WebDriverWait(driver, 5).until(lambda _: help_dialog.get_dom_attribute("open") is None)
    check("Esc 能关掉教程", help_dialog.get_dom_attribute("open") is None)
    check_source_layout(driver)

    driver.set_window_size(400, 700)
    choose_display_option(driver, "ui-text-size", "extra-large")
    choose_display_option(driver, "ui-language", "en")
    choose_display_option(driver, "ui-text-size", "extra-large")
    help_btn.click()
    WebDriverWait(driver, 5).until(lambda d: d.find_element(By.ID, "help-next").is_displayed())
    check("窄窗口和特大字号下仍可翻页",
          driver.execute_script("""
            const card = document.querySelector("#help .help-card").getBoundingClientRect();
            const next = document.querySelector("#help-next").getBoundingClientRect();
            return card.left >= 0 && card.right <= innerWidth
                && next.right <= card.right && next.bottom <= innerHeight;
          """))
    driver.find_element(By.ID, "help-close").click()


def _wait_for(driver, selector: str, timeout: float = 15.0) -> None:
    WebDriverWait(driver, timeout).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, selector))


@contextmanager
def fixture_server(*, damaged_collections=False):
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    from web import server

    release_page = threading.Event()
    first = {"title": "Employment survey", "language": "en", "site": "crossref",
             "doi": "10.1234/survey", "relevance": 20}
    newer = {"title": "Employment survey replication", "language": "en", "site": "openalex",
             "doi": "10.1234/replication", "relevance": 90}

    class Handler(server.Handler):
        def _topic_search(self, body):
            query = body.get("topic")
            source = body["sources"][0]
            if query == "就业研究":
                return self._json({"rows": [{**first, "title": "就业研究", "language": "zh"}]})
            if query == "empty fixture":
                return self._json({"rows": []})
            if query == "unavailable fixture":
                return self._json({"rows": [], "source_errors": {source: "Fixture timeout"}})
            if query == "10.1234/missing":
                return self._json({"rows": [], "source_errors": {source: "Fixture timeout"}})
            if source == "openalex":
                release_page.wait(timeout=15)
                return self._json({"rows": [newer], "source_errors": {source: "Fixture timeout"}})
            return self._json({"rows": [first]})

        def _start_run(self):
            query = self._body()["keywords"][0]
            status, site_state = {
                "浏览器零命中": ("done", "empty"),
                "浏览器访问失败": ("done", "blocked"),
                "浏览器中途退出": ("failed", "working"),
                "浏览器结果丢失": ("done", "empty"),
            }[query]
            output = server.DEFAULT_RUNS_DIR / query
            if query == "浏览器结果丢失":
                output = output.parent.parent / query
            job = server.Job(id=query, kind="run", argv=[], output=output, status=status,
                             sites={"cnki": {"state": site_state, "candidates": 0}})
            return self._json({"job": job.public()})

    with tempfile.TemporaryDirectory() as directory:
        server.DEFAULT_RUNS_DIR = Path(directory) / "runs"
        if damaged_collections:
            (Path(directory) / "collections.json").write_text("{", encoding="utf-8")
        with server._Server(("127.0.0.1", 0), Handler) as http:
            threading.Thread(target=http.serve_forever, daemon=True).start()
            try:
                yield http.server_port, release_page
            finally:
                release_page.set()
                http.shutdown()


def check_search_workflow(driver, port, release_page):
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": 400, "height": 850, "deviceScaleFactor": 1, "mobile": False,
    })
    driver.get(f"http://127.0.0.1:{port}/")
    choose_display_option(driver, "ui-language", "en")
    wait = WebDriverWait(driver, 8)

    def find(selector):
        return driver.find_element(By.CSS_SELECTOR, selector)

    def search(query, sources, sites=()):
        wait.until(lambda _: find("#search-btn").is_enabled())
        driver.execute_script("""
          for (const box of document.querySelectorAll('#source-picker input[data-source]')) {
            box.checked = arguments[0].includes(box.dataset.source);
          }
          for (const box of document.querySelectorAll('#browser-sources input[data-site]')) {
            box.checked = arguments[1].includes(box.dataset.site);
          }
        """, sources, sites)
        topic = find("#topic")
        topic.clear()
        topic.send_keys(query)
        find("#search-btn").click()

    find("#preset-menu summary").click()
    find('#preset-menu [data-preset="architecture"]').click()
    selected = driver.execute_script("""
        return [...document.querySelectorAll('#source-picker input[data-source]:checked')]
            .map(box => box.dataset.source);
    """)
    check("体系结构学科包选择专属会议、期刊和开放索引", set(selected) == {
        "arxiv", "crossref", "openalex", "openaire",
        "venue:hpca", "venue:isca", "venue:micro", "venue:tc", "venue:tocs",
    }, str(selected))
    driver.execute_script("""
        for (const box of document.querySelectorAll('#source-picker input[data-source]')) {
            box.checked = box.dataset.source === 'venue:isca';
        }
    """)
    find("#help-btn").click()
    example = find("#examples-engineering + div button:nth-child(3)")
    query = wait.until(lambda _: example.text)
    example.click()
    wait.until(lambda _: find("#current-query").text == query and find(".result-paper-title").is_displayed())
    check("体系结构示例一键检索并保留勾选的会议",
          query == "systolic array matrix multiplication" and find("#topic").get_property("value") == query
          and find("#pack-venues input[data-source='venue:isca']").is_selected())
    wait.until(lambda _: find("#search-btn").is_enabled())
    find("#preset-menu summary").click()
    find('#preset-menu [data-preset="chinese"]').click()
    search("就业研究", ["venue:jig"])
    wait.until(lambda _: find("#result-empty-action").text == "Show all languages")
    check("中文专刊可直接发起中文检索",
          find("#current-query").text == "就业研究"
          and find("#pack-venues input[data-source='venue:jig']").is_selected())

    search("就业研究", ["crossref"])
    wait.until(lambda _: find("#result-empty-action").text == "Show all languages")
    find("#jump-results").click()
    check("窄屏查看结果跳转并聚焦结果标题", driver.switch_to.active_element == find("#current-query"))
    find("#result-empty-action").click()
    check("一键显示被语言筛选隐藏的论文", find(".result-paper-title").text == "就业研究")

    search("empty fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "No papers found")
    find("#result-empty-action").click()
    check("正常零命中提供修改检索词入口", driver.switch_to.active_element == find("#topic"))
    search("unavailable fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "Search incomplete")
    check("来源失败与零命中区分", "Crossref did not finish" in find("#result-source-status").text)

    search("10.1234/missing", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "Search incomplete")
    check("DOI 来源失败不显示编号未命中", "No match" not in find("#search-status").text)

    search("浏览器零命中", [], ["cnki"])
    wait.until(lambda _: find("#result-empty-title").text == "No papers found")
    check("浏览器检索零命中", not find("#result-source-status").is_displayed())
    for topic in ("浏览器访问失败", "浏览器中途退出", "浏览器结果丢失"):
        search(topic, [], ["cnki"])
        wait.until(lambda _: find("#result-empty-title").text == "Search incomplete")
        check(topic + "显示检索未完成", "did not finish" in find("#result-source-status").text)

    search("employment survey", ["crossref", "openalex"])
    wait.until(lambda _: find(".result-paper-title").text == "Employment survey")
    save = find(".action-save")
    ActionChains(driver).move_to_element(save).click_and_hold().perform()
    release_page.set()
    wait.until(lambda _: find("#search-btn").is_enabled())
    check("鼠标按住收藏时保持当前结果和按钮", find(".action-save") == save)
    ActionChains(driver).release().perform()
    wait.until(lambda _: len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 2)
    wait.until(lambda page: page.execute_script("return document.activeElement.getAttribute('aria-pressed') === 'true';"))
    check("后续结果抵达后焦点和收藏状态仍对应原论文", driver.execute_script("""
      return document.activeElement.closest('.result-entry')
        .querySelector('.result-paper-title').textContent === 'Employment survey';
    """))
    check("部分来源失败时保留现有论文", "OpenAlex returned partial results" in find("#result-source-status").text)

    find("#filter-toggle").click()
    find("#quick-filter").send_keys("replication")
    wait.until(lambda _: find(".result-paper-title").text == "Employment survey replication")
    driver.refresh()
    wait.until(lambda _: find(".result-paper-title").text == "Employment survey replication")
    check("刷新后恢复检索词、结果、筛选和来源状态",
          find("#topic").get_property("value") == "employment survey"
          and find("#quick-filter").get_property("value") == "replication"
          and "partial results" in find("#result-source-status").text)

    choose_display_option(driver, "ui-language", "zh-CN")
    search("unavailable fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "检索未完成")
    check("中文界面显示对应的来源失败提示", "Crossref 未完成" in find("#result-source-status").text)


def download_collections_backup(driver, directory):
    driver.execute_cdp_cmd("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(directory)})
    driver.find_element(By.ID, "library-btn").click()
    wait = WebDriverWait(driver, 8)
    wait.until(lambda page: page.find_element(By.ID, "library").get_dom_attribute("open") is not None)
    driver.find_element(By.CSS_SELECTOR, "#library-actions summary").click()
    driver.find_element(By.ID, "library-backup").click()
    backup = directory / "scholarspider-backup.json"
    wait.until(lambda _: backup.is_file())
    data = json.loads(backup.read_text(encoding="utf-8"))
    check("备份包含已收藏的论文和检索历史", data["library"][0]["row"]["title"] == "Employment survey"
          and any(entry["query"] == "employment survey" for entry in data["searches"]))
    return backup


def check_collections_restore(driver, port, backup, *, damaged=False):
    driver.get(f"http://127.0.0.1:{port}/")
    wait = WebDriverWait(driver, 8)
    if driver.find_element(By.TAG_NAME, "html").get_attribute("lang") != "en":
        choose_display_option(driver, "ui-language", "en")
    wait.until(lambda page: page.find_element(By.ID, "library-btn").text.endswith("(0)"))
    driver.find_element(By.ID, "library-btn").click()
    wait.until(lambda page: page.find_element(By.ID, "library").get_dom_attribute("open") is not None)
    if damaged:
        alert_text = wait.until(lambda page: page.find_element(By.CSS_SELECTOR, "#library [role='alert']").text)
        check("损坏的收藏文件在英文界面显示恢复提示",
              "Restore a backup from Library" in alert_text, alert_text)
    driver.find_element(By.ID, "library-backup-file").send_keys(str(backup))
    wait.until(lambda page: "Employment survey" in page.find_element(By.ID, "library").text)
    driver.find_element(By.ID, "library-close").click()
    driver.find_element(By.ID, "history-btn").click()
    wait.until(lambda page: "employment survey" in page.find_element(By.ID, "search-history").text)
    check("从损坏文件恢复了收藏和历史" if damaged else "全新数据目录恢复备份后可查看收藏和检索历史", True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="界面行为探针")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fixture", action="store_true", help="在独立本地夹具上测试界面和检索交互")
    args = parser.parse_args(argv)

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--hide-scrollbars")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    driver = webdriver.Edge(options=options)
    console: list = []
    damaged_port = None
    try:
        driver.set_window_size(1500, 950)
        if args.fixture:
            with tempfile.TemporaryDirectory() as directory:
                with fixture_server() as (port, release_page):
                    run(driver, port)
                    check_search_workflow(driver, port, release_page)
                    backup = download_collections_backup(driver, Path(directory))
                with fixture_server() as (port, _):
                    check_collections_restore(driver, port, backup)
                with fixture_server(damaged_collections=True) as (damaged_port, _):
                    check_collections_restore(driver, damaged_port, backup, damaged=True)
        else:
            run(driver, args.port)
        console = [entry for entry in driver.get_log("browser")
                   if entry.get("level") == "SEVERE"
                   and not (damaged_port and f":{damaged_port}/api/collections" in entry["message"]
                            and "409" in entry["message"])]
    finally:
        driver.quit()

    severe = [entry for entry in console]
    if severe:
        for entry in severe[:8]:
            print(f"  控制台严重错误: {entry['message'][:160]}")

    if failures:
        print(f"\n  {len(failures)} 项未通过：" + "、".join(failures))
        return 1
    if severe:
        print(f"\n  {len(severe)} 条控制台严重错误")
        return 1
    print("\n  界面行为全部通过，控制台无严重错误")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

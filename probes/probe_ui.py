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
from datetime import date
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


def check_dropdown_spacing(driver, context: str) -> None:
    issues = driver.execute_script("""
      const visible = node => node.getClientRects().length > 0;
      const canvas = document.createElement("canvas").getContext("2d");
      const issues = [];
      for (const select of [...document.querySelectorAll("select")].filter(visible)) {
        const style = getComputedStyle(select);
        const fontSize = parseFloat(style.fontSize);
        const padding = parseFloat(style.paddingInlineEnd);
        if (padding < 2.2 * fontSize || style.backgroundImage === "none") {
          issues.push(select.id + " arrow clearance");
        }
        if (select.id === "help-jump") continue;
        canvas.font = [style.fontWeight, style.fontSize, style.fontFamily].join(" ");
        const longest = Math.max(...[...select.options].map(option => canvas.measureText(option.label).width));
        const available = select.clientWidth - parseFloat(style.paddingInlineStart) - padding;
        if (longest > available + 1) issues.push(select.id + " label fit");
      }
      const triggers = document.querySelectorAll(".dropdown > summary, .preset-menu > summary, .filter-toggle");
      for (const trigger of [...triggers].filter(visible)) {
        const style = getComputedStyle(trigger);
        const arrow = getComputedStyle(trigger, "::after");
        if (parseFloat(style.columnGap) < 0.6 * parseFloat(style.fontSize) || arrow.flexShrink !== "0") {
          issues.push(trigger.id || trigger.parentElement.id);
        }
      }
      return issues;
    """)
    check(f"{context} 下拉文字和箭头保有独立空间", not issues, str(issues))


def check_source_layout(driver) -> None:
    for width in (1474, 1180, 1024, 400):
        driver.set_window_size(width, 950)
        sizes = driver.execute_script("""
          const menu = document.getElementById("preset-menu");
          const sources = document.getElementById("source-menu");
          const summary = sources.querySelector("summary");
          const panel = sources.querySelector(".source-panel");
          const options = [...panel.querySelectorAll("input[data-source]")];
          const buttons = [...menu.querySelectorAll("[data-preset]")];
          const current = document.getElementById("active-preset");
          const geometry = () => [
            document.querySelector(".source-strip").offsetHeight,
            document.querySelector(".results-top").getBoundingClientRect().top,
            summary.getBoundingClientRect().left,
            summary.offsetWidth
          ].join();
          const baseline = geometry();
          return buttons.filter(button => {
            button.click();
            const closed = geometry();
            sources.open = true;
            const bounds = panel.getBoundingClientRect();
            const fits = bounds.left >= 0 && bounds.right <= document.documentElement.clientWidth + 1
              && panel.scrollWidth === panel.clientWidth;
            const stable = geometry() === baseline && closed === baseline;
            const currentOptions = [...panel.querySelectorAll("input[data-source]")];
            const sameOptions = currentOptions.length === options.length
              && currentOptions.every((option, index) => option === options[index]);
            const allSelected = button.dataset.preset !== "all" || currentOptions.every(option => option.checked);
            sources.open = false;
            return !fits || !stable || !sameOptions || !allSelected
              || (arguments[0] > 400 && current.scrollWidth > current.clientWidth);
          }).map(button => button.dataset.preset);
        """, width)
        check(f"{width}px 学科切换和来源展开时布局稳定，面板适合窗口", not sizes, str(sizes))
    driver.set_window_size(1500, 950)


def check_examples(driver, language):
    return driver.execute_script("""
      const subjects = [...document.querySelectorAll("#preset-menu [data-preset]")]
        .filter(button => !["default", "all"].includes(button.dataset.preset));
      const examples = [...document.querySelectorAll("[data-example-subject]")];
      const visible = button => getComputedStyle(button).display !== "none";
      return examples.length === subjects.length && subjects.every(subject => {
        const examplesForSubject = examples.find(example => example.dataset.exampleSubject === subject.dataset.preset);
        if (!examplesForSubject) return false;
        const buttons = [...examplesForSubject.querySelectorAll("[data-help-example]")];
        const chineseButtons = buttons.filter(button => button.lang === "zh-CN");
        return examplesForSubject.dataset.exampleSubject === subject.dataset.preset
          && examplesForSubject.querySelector("dt").textContent === subject.textContent
          && buttons.some(button => button.lang === "en" && visible(button))
          && chineseButtons.length > 0
          && chineseButtons.every(button => visible(button) === arguments[0]);
      });
    """, language == "zh-CN")


def check_dialog_position(driver, trigger, dialog):
    positions = driver.execute_async_script("""
        const [trigger, dialog, done] = arguments;
        const card = dialog.querySelector(".modal-card");
        const positions = [];
        const deadline = performance.now() + 2000;
        function sample() {
          if (dialog.open) {
            const box = card.getBoundingClientRect();
            positions.push([box.left, box.top]);
          }
          if (positions.length >= 16 || performance.now() >= deadline) done(positions);
          else requestAnimationFrame(sample);
        }
        trigger.click();
        sample();
        """, trigger, dialog)
    check(f"{dialog.get_attribute('id')} 打开时弹窗位置稳定",
          len(positions) == 16 and all(abs(x - positions[0][0]) < 1
                                       and abs(y - positions[0][1]) < 1
                                       for x, y in positions), str(positions))


def run(driver, port: int) -> None:
    driver.get(f"http://127.0.0.1:{port}/")
    _wait_for(driver, "#result-year-to option:nth-child(2)")
    for control in ("result-year-from", "result-year-to"):
        years = [option.get_property("value") for option in Select(driver.find_element(By.ID, control)).options]
        check(f"{control} 从本机年份列到 1900", years == ["", *map(str, range(date.today().year, 1899, -1))])
    check("首次打开使用英文", driver.find_element(By.TAG_NAME, "html").get_attribute("lang") == "en")
    check("英文界面默认显示全部语言",
          driver.find_element(By.ID, "result-language").get_attribute("value") == "")
    check("学科按钮显示默认选择", driver.find_element(By.ID, "active-preset").text == "Default")
    chinese_journals = "#pack-venues input[data-source='venue:jig'], #pack-venues input[data-source='venue:ssi']"
    check("英文界面隐藏两本中文期刊", not driver.find_elements(By.CSS_SELECTOR, chinese_journals))
    help_dialog = driver.find_element(By.ID, "help")
    check_dialog_position(driver, driver.find_element(By.ID, "help-btn"), help_dialog)
    check("英文界面为每个学科显示英文示例并隐藏中文示例", check_examples(driver, "en"))
    check("英文示例按领域分组",
          driver.find_element(By.ID, "examples-engineering").get_property("textContent") == "Hardware and engineering"
          and driver.find_element(By.ID, "examples-society").get_property("textContent") == "Economics and society")
    previous = driver.find_element(By.ID, "help-prev")
    next_page = driver.find_element(By.ID, "help-next")
    page_number = driver.find_element(By.ID, "help-page-number")
    jump = Select(driver.find_element(By.ID, "help-jump"))
    check_dropdown_spacing(driver, "桌面英文帮助")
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
    driver.find_element(By.CSS_SELECTOR, "#preset-menu summary").click()
    driver.find_element(By.CSS_SELECTOR, "#preset-menu [data-preset='all']").click()
    journals = driver.find_elements(By.CSS_SELECTOR, chinese_journals)
    check("中文界面全学科选中两本中文期刊", len(journals) == 2 and all(box.is_selected() for box in journals))
    choose_display_option(driver, "ui-language", "en")
    all_sources = driver.find_elements(By.CSS_SELECTOR, "#source-picker input[data-source]")
    check("英文全学科选中全部可见来源", not driver.find_elements(By.CSS_SELECTOR, chinese_journals)
          and all_sources and all(box.is_selected() for box in all_sources))
    choose_display_option(driver, "ui-language", "zh-CN")
    journals = driver.find_elements(By.CSS_SELECTOR, chinese_journals)
    check("切回中文恢复全学科的两本中文期刊", len(journals) == 2 and all(box.is_selected() for box in journals))
    driver.find_element(By.CSS_SELECTOR, "#preset-menu summary").click()
    driver.find_element(By.CSS_SELECTOR, "#preset-menu [data-preset='default']").click()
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
    catalog_path = Path(__file__).resolve().parents[1] / "web/static/js/venue-catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    expected = set(catalog["venues"])
    for presets in (catalog["apiPresets"], catalog["packs"]):
        expected.update(source for sources_in_pack in presets.values() for source in sources_in_pack)
    actual = driver.execute_script("""
      return [...document.querySelectorAll('#source-menu input[data-source]')].map(box => box.dataset.source);
    """)
    check("默认包提供全部来源且每个来源只列一次", set(actual) == expected and len(actual) == len(expected))
    check("默认勾选的来源可用", sum(1 for box in sources if box.is_selected()) >= 1)
    source_menu = driver.find_element(By.ID, "source-menu")
    source_trigger = source_menu.find_element(By.TAG_NAME, "summary")
    source_preview = driver.find_element(By.ID, "source-preview")
    check("收起时显示三个默认来源的名称",
          source_preview.text == "OpenAlex、Crossref、arXiv" and not any(box.is_displayed() for box in sources))
    source_trigger.send_keys(Keys.ENTER)
    check("可用键盘展开来源面板", all(box.is_displayed() for box in sources))
    sources[0].click()
    sources[1].click()
    check("连续勾选时面板保持展开，摘要即时更新",
          source_menu.get_dom_attribute("open") is not None and source_preview.text == "arXiv")
    sources[2].click()
    check("取消全部勾选后显示未选择", source_preview.text == "未选择")
    for box in sources[:3]:
        box.click()
    sources[2].send_keys(Keys.ESCAPE)
    check("Esc 收起来源面板并将焦点还给按钮",
          source_menu.get_dom_attribute("open") is None and driver.switch_to.active_element == source_trigger)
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
    check("补全建议位于学科包和来源菜单上方", driver.execute_script("""
      const list = document.getElementById('suggestions');
      const rect = list.getBoundingClientRect();
      return [...document.querySelectorAll('#preset-menu summary, #source-menu summary')].every(control => {
        const other = control.getBoundingClientRect();
        const left = Math.max(rect.left, other.left), right = Math.min(rect.right, other.right);
        const top = Math.max(rect.top, other.top), bottom = Math.min(rect.bottom, other.bottom);
        return right <= left || bottom <= top || list.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2));
      });
    """))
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
    check("运行日志的展开按钮、区块标题和正文使用相同字号", driver.execute_script("""
      const sizes = [...document.querySelectorAll(".log-panel :is(summary, h3, pre)")]
        .map(node => getComputedStyle(node).fontSize);
      return sizes.every(size => size === sizes[0]);
    """))

    body = driver.find_element(By.TAG_NAME, "body")
    for button, dialog in (("history-btn", "search-history"), ("library-btn", "library")):
        trigger = driver.find_element(By.CSS_SELECTOR, f".topbar #{button}")
        check(f"{button} 在顶栏可直接使用", trigger.is_displayed() and trigger.is_enabled())
        modal = driver.find_element(By.ID, dialog)
        if dialog == "search-history":
            check_dialog_position(driver, trigger, modal)
        else:
            trigger.click()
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
            WebDriverWait(driver, 5).until(lambda _: backup.is_displayed())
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
    check("中文界面为每个学科显示中英示例", check_examples(driver, "zh-CN"))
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
    check_dropdown_spacing(driver, "窄屏特大字号帮助与菜单")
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
    release_superseded = threading.Event()
    retry_calls = []
    first = {"title": "Employment survey", "language": "en", "site": "crossref",
             "doi": "10.1234/survey", "relevance": 20, "venue": "Example Journal",
             "authors": "Jane Doe", "date": "2024", "type": "journal-article", "citation_count": 12,
             "abstract": r"An example of $x^2 + y^2$ in an academic abstract."}
    newer = {"title": "Employment survey replication", "language": "en", "site": "openalex",
             "doi": "10.1234/replication", "relevance": 90, "pdf_url": "https://example.org/replication.pdf"}

    class Handler(server.Handler):
        def _topic_search(self, body):
            query = body.get("topic")
            source = body["sources"][0]
            if query == "就业研究":
                return self._json({"rows": [{**first, "title": "就业研究", "language": "zh"}]})
            if query == "empty fixture":
                return self._json({"rows": []})
            if query == "journal impact fixture":
                return self._json({"rows": [
                    {**first, "title": "Nature paper", "venue": "Nature", "doi": "10.1234/nature"},
                    {**first, "title": "Materials paper", "venue": "Nature Materials",
                     "doi": "10.1234/materials"},
                    {**first, "title": "Similar journal name", "venue": "Nature Communications",
                     "doi": "10.1234/similar"},
                    {**first, "title": "Nature preprint", "venue": "Nature", "type": "preprint",
                     "doi": "10.1234/preprint"},
                ]})
            if query == "pagination fixture":
                return self._json({"rows": [
                    {**first, "title": f"Paper {number:03}", "doi": f"10.1234/page-{number}"}
                    for number in range(101)
                ]})
            if query == "unavailable fixture":
                detail = "来源响应超时，请稍后再试"
                return self._json({
                    "rows": [], "source_errors": {source: detail},
                    "source_errors_en": {source: server.english_detail(detail)},
                    "source_status": {source: "failed"},
                })
            if query == "slow fixture" and source == "openalex":
                release_superseded.wait(timeout=15)
                return self._json({"rows": [newer]})
            if query == "cancel source fixture" and source == "openalex":
                server._topic_event(body["search_id"]).wait(timeout=5)
                return
            if query == "retry fixture":
                retry_calls.append(source)
                if source == "europepmc":
                    if retry_calls.count(source) == 1:
                        detail = "来源响应超时，请稍后再试"
                        return self._json({
                            "rows": [], "source_errors": {source: detail},
                            "source_errors_en": {source: server.english_detail(detail)},
                            "source_status": {source: "failed"},
                        })
                    return self._json({"rows": [{
                        **newer, "site": source, "title": "Recovered Europe PMC paper",
                    }]})
                return self._json({"rows": [first]})
            if query == "replacement fixture":
                release_superseded.set()
                return self._json({"rows": [{**first, "title": "Replacement fixture paper"}]})
            if query == "10.1234/missing":
                return self._json({"rows": [], "source_errors": {source: "Fixture timeout"}})
            if query == "systolic array matrix multiplication" and source == "venue:jama":
                return self._json({"rows": [{
                    **first, "title": "Cross-subject journal fixture", "doi": "10.1234/journal", "site": source,
                }]})
            if query == "systolic array matrix multiplication":
                return self._json({"rows": [first, {
                    **first, "title": "Architecture conference paper", "doi": "10.1234/isca",
                    "venue": "ISCA", "type": "proceedings-article", "citation_count": 0,
                }]})
            if source == "openalex":
                release_page.wait(timeout=15)
                return self._json({"rows": [newer], "source_errors": {source: "Fixture timeout"}})
            return self._json({"rows": [first]})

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
                release_superseded.set()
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

    def search(query, sources):
        wait.until(lambda _: find("#search-btn").is_enabled())
        driver.execute_script("""
          for (const box of document.querySelectorAll('#source-picker input[data-source]')) {
            box.checked = arguments[0].includes(box.dataset.source);
          }
        """, sources)
        topic = find("#topic")
        topic.clear()
        topic.send_keys(query)
        find("#search-btn").click()

    find("#preset-menu summary").click()
    check("已移除中文文献学科包", not driver.find_elements(By.CSS_SELECTOR, '[data-preset="chinese"]'))
    check("学科菜单不包含停用的浏览器来源",
          not driver.find_elements(By.CSS_SELECTOR, "#preset-menu input[data-site]"))
    find('#preset-menu [data-preset="architecture"]').click()
    check("收起菜单显示学科简称，悬停可见全称",
          find("#active-preset").text == "Architecture"
          and find("#preset-menu summary").get_attribute("title") == "Computer architecture")
    choose_display_option(driver, "ui-language", "zh-CN")
    check("切换语言后显示同一学科包", find("#active-preset").text == "计算机架构")
    choose_display_option(driver, "ui-language", "en")
    find("#preset-menu summary").click()
    check("菜单标记当前学科包",
          find('#preset-menu [aria-pressed="true"]').get_attribute("data-preset") == "architecture")
    find("#preset-menu summary").click()
    selected = driver.execute_script("""
        return [...document.querySelectorAll('#source-picker input[data-source]:checked')]
            .map(box => box.dataset.source);
    """)
    check("体系结构学科包选择专属会议、期刊和开放索引", set(selected) == {
        "arxiv", "crossref", "openalex", "openaire",
        "venue:hpca", "venue:isca", "venue:micro", "venue:tc", "venue:tocs",
    }, str(selected))
    check("学科包摘要显示来源名称和其余数量",
          find("#source-preview").text.startswith("OpenAlex")
          and find("#source-overflow").text == "+7")
    find("#source-menu summary").click()
    check("展开后能看到分组中的会议来源", find("#subject-sources").is_displayed()
          and find("#pack-venues input[data-source='venue:isca']").is_displayed())
    find("#preset-menu summary").click()
    check("打开学科菜单时收起来源面板", find("#source-menu").get_dom_attribute("open") is None)
    find("#preset-menu summary").click()
    driver.execute_script("""
        for (const box of document.querySelectorAll('#source-picker input[data-source]')) {
            box.checked = box.dataset.source === 'venue:isca';
        }
    """)
    find("#source-menu summary").click()
    jama = find("#pack-venues input[data-source='venue:jama']")
    check("体系结构包可加选医学期刊", jama.is_displayed() and not jama.is_selected())
    jama.click()
    check("跨学科组合显示为自选来源", find("#active-preset").text == "Custom sources")
    jama.send_keys(Keys.ESCAPE)
    find("#help-btn").click()
    example = find('[data-example-subject="architecture"] button[lang="en"]')
    query = wait.until(lambda _: example.text)
    example.click()
    wait.until(lambda _: driver.execute_script(
        "return document.querySelector('#current-query').textContent === arguments[0] "
        "&& Boolean(document.querySelector('.result-paper-title')?.getClientRects().length)", query))
    check("体系结构示例自动应用对应学科包并检索",
          query == "systolic array matrix multiplication" and find("#topic").get_property("value") == query
          and find("#active-preset").text == "Architecture"
          and set(driver.execute_script("""
              return [...document.querySelectorAll('#source-picker input[data-source]:checked')]
                  .map(box => box.dataset.source);
          """)) == set(selected))
    wait.until(lambda _: find("#search-btn").is_enabled())
    check("一键示例不沿用旧的自选期刊",
          not any(title.text == "Cross-subject journal fixture"
              for title in driver.find_elements(By.CSS_SELECTOR, ".result-paper-title")))
    check("结果列表显示作者、刊名、年份、类型、被引、来源和获取状态",
          "Jane Doe" in find(".result-authors").text
          and all(value in find(".result-meta").text for value in ("Example Journal", "2024", "12 citations"))
          and "Crossref" in find(".result-origin").text and "Access:" in find(".result-origin").text)
    check("学科刊会筛选只显示实际命中的刊会",
          bool(find('#result-venue option[value="venue:isca"]'))
          and bool(find('#result-venue option[value="example journal"]'))
          and not driver.find_elements(By.CSS_SELECTOR, '#result-venue option[value="venue:hpca"]'))
    if find("#filter-toggle").get_attribute("aria-expanded") != "true":
        find("#filter-toggle").click()
    find("#venue-filter summary").click()
    isca = wait.until(lambda _: find('#venue-filter-options button[value="venue:isca"]'))
    check("窄屏刊会菜单展开全名，选项只显示刊会名称",
          isca.text.startswith("International Symposium on Computer Architecture")
          and "CCF" not in find("#venue-filter-options").text
          and not driver.find_elements(By.CSS_SELECTOR, "#venue-filter-options a")
          and driver.execute_script("""
            const panel = document.querySelector('#venue-filter .result-facet-panel');
            const rect = panel.getBoundingClientRect();
            return rect.left >= 0 && rect.right <= innerWidth && panel.scrollWidth <= panel.clientWidth;
          """))
    find("#venue-option-search").send_keys("Example Journal")
    check("刊会菜单可搜索且隐藏不匹配的选项", not isca.is_displayed())
    find('#venue-filter-options button[value="example journal"]').click()
    check("按实际刊会筛选并保留字段名", find("#venue-filter-label").text == "Example Journal"
          and find("#venue-filter .facet-caption").text == "Venue")
    find("#type-filter summary").click()
    journal_type = wait.until(lambda _: find('#type-filter-options button[value="journal-article"]'))
    check("文献类型菜单给出全名", journal_type.text == "Journal article")
    journal_type.click()
    check("文献类型筛选生效并保留字段名", find("#type-filter-label").text == "Journal article"
          and find("#type-filter .facet-caption").text == "Type"
          and find(".result-paper-title").is_displayed())
    search("journal impact fixture", ["crossref"])
    wait.until(lambda _: len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 4)
    if find("#filter-toggle").get_attribute("aria-expanded") != "true":
        find("#filter-toggle").click()
    links = driver.find_elements(By.CSS_SELECTOR, "#results .paper-jif")
    check("期刊影响因子有年份和出版方链接，预印本及相似刊名不误标",
          {link.text: link.get_attribute("href") for link in links} == {
              "2025 Journal Impact Factor 56.1": "https://www.nature.com/nature/journal-impact",
              "2025 Journal Impact Factor 38.0": "https://www.nature.com/nmat/journal-impact",
          } and len(links) == 2)
    def paper_titles():
        return [item.text for item in driver.find_elements(By.CSS_SELECTOR, ".result-paper-title")]

    Select(find("#result-sort")).select_by_value("jif")
    descending = paper_titles()
    direction = find("#result-sort-direction")
    direction.send_keys(Keys.SPACE)
    check("影响因子排序可用键盘切换，缺失值始终排在末尾",
          descending[:2] == ["Nature paper", "Materials paper"]
          and paper_titles() == ["Materials paper", "Nature paper", *descending[2:]]
          and direction.text == "↑ Ascending" and direction.get_attribute("aria-label").startswith("Ascending"))
    sort = Select(find("#result-sort"))
    sort.select_by_value("title")
    check("切换排序字段时保持箭头方向", paper_titles() == sorted(descending))
    direction.click()
    check("标题支持反向排列", paper_titles() == sorted(descending, reverse=True))
    direction.click()
    sort.select_by_value("jif")
    check("影响因子只用于排序，缺失数据的论文仍在结果中",
          not driver.find_elements(By.CSS_SELECTOR, "#result-filters #jif-filter, #result-filters #result-jif-min")
          and len(paper_titles()) == 4 and "Impact factor" not in find("#result-filters").text)
    driver.find_element(By.XPATH, '//button[contains(@class, "result-paper-title") and text()="Nature paper"]').click()
    detail_jif = wait.until(lambda _: find("#paper-detail-body .paper-jif").text)
    check("详情显示期刊影响因子", detail_jif == "2025 Journal Impact Factor 56.1", detail_jif)
    find("#paper-detail-close").click()
    set_export_type = """
        const select = document.querySelector('#result-type');
        select.value = arguments[0];
        select.dispatchEvent(new Event('change', { bubbles: true }));
    """
    driver.execute_script(set_export_type, "journal-article")
    expected_export = paper_titles()
    with tempfile.TemporaryDirectory() as directory:
        driver.execute_cdp_cmd("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": directory})
        for button in ("#export-btn", "#export-record"):
            if find("#result-export").get_dom_attribute("open") is None:
                find("#result-export summary").click()
            find(button).click()
        downloads = Path(directory)
        ris = wait.until(lambda _: next(downloads.glob("*.ris"), None)).read_text(encoding="utf-8")
        record = wait.until(lambda _: next(downloads.glob("*.search.json"), None)).read_text(encoding="utf-8")
        check("RIS 和检索记录导出采用当前筛选和排序",
              expected_export == ["Materials paper", "Nature paper", "Similar journal name"]
              and [line[6:] for line in ris.splitlines() if line.startswith("TI  - ")] == expected_export
              and [paper["title"] for paper in json.loads(record)["papers"]] == expected_export)
    if find("#result-export").get_dom_attribute("open") is not None:
        find("#result-export summary").click()
    driver.execute_script(set_export_type, "")
    driver.refresh()
    wait.until(lambda _: find("#result-sort").get_property("value") == "jif" and len(paper_titles()) == 4)
    check("刷新保留排序字段和方向", find("#result-sort").get_property("value") == "jif"
          and find("#result-sort-direction").text == "↑ Ascending")
    Select(find("#result-sort")).select_by_value("relevance")
    find("#result-sort-direction").click()
    check("结果中的 LaTeX 渲染为 MathML", bool(find(".row-abstract math")))
    find(".result-paper-title").click()
    check("论文详情中的 LaTeX 渲染为 MathML", bool(find("#paper-detail-body math")))
    find("#paper-detail-close").click()
    search("就业研究", ["crossref"])
    wait.until(lambda _: find(".result-paper-title").text == "就业研究")
    driver.execute_script("""
      const language = document.querySelector("#result-language");
      language.value = "en";
      language.dispatchEvent(new Event("change"));
    """)
    wait.until(lambda _: find("#result-empty-action").text == "Show all languages")
    find("#jump-results").click()
    check("窄屏查看结果跳转并聚焦结果标题", driver.switch_to.active_element == find("#current-query"))
    find("#result-empty-action").click()
    check("一键显示被语言筛选隐藏的论文", find(".result-paper-title").text == "就业研究")

    search("pagination fixture", ["crossref"])
    top_pager = '.results-pagination[data-position="top"]'
    bottom_pager = '.results-pagination[data-position="bottom"]'
    wait.until(lambda _: find(top_pager + " .hint").text == "Page 1 of 2")
    check("结果列表两端都有分页", find(bottom_pager + " .hint").text == "Page 1 of 2")
    next_page = find(bottom_pager + ' [data-page-action="next"]')
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", next_page)
    center = "return arguments[0].getBoundingClientRect().top"
    before = driver.execute_script(center, find(bottom_pager))
    next_page.click()
    check("翻页后保留底部分页在屏幕上的位置",
          find(bottom_pager + " .hint").text == "Page 2 of 2"
          and abs(driver.execute_script(center, find(bottom_pager)) - before) < 5)
    wait.until(lambda _: find("#back-to-search").is_displayed())
    find("#back-to-search").click()
    check("返回搜索会聚焦搜索框", driver.switch_to.active_element == find("#topic"))

    search("empty fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "No papers found")
    find("#result-empty-action").click()
    check("正常零命中提供修改检索词入口", driver.switch_to.active_element == find("#topic"))
    search("unavailable fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "Search incomplete")
    check("来源失败与零命中区分", "Crossref did not finish" in find("#result-source-status").text)
    check("英文来源超时详情", "timed out" in find("#notice-bar").text)

    search("10.1234/missing", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "Search incomplete")
    check("DOI 来源失败不显示编号未命中", "No match" not in find("#search-status").text)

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

    find("#library-btn").click()
    wait.until(lambda _: find("#library").get_dom_attribute("open") is not None)
    find("#library-search").send_keys("employment")
    check("收藏搜索匹配论文", len(driver.find_elements(By.CSS_SELECTOR, ".library-item")) == 1)
    find("#library-search").send_keys(Keys.ENTER)
    check("收藏搜索框记录本框用词", find("#library-search-recent option").get_property("value") == "employment")
    find(".library-editor summary").click()
    find(".library-editor input").send_keys("methods")
    find(".library-editor textarea").send_keys("Read next")
    find(".library-editor button").click()
    wait.until(lambda _: "Read next" in find("#library-body").text)
    check("收藏标签和笔记可保存", bool(find('#library-tag option[value="methods"]')))
    find(".library-item .paper-links button").click()
    check("收藏论文详情中的公式正常显示", bool(find("#paper-detail-body math")))
    find("#paper-detail-close").click()
    find("#library-close").click()
    find("#history-btn").click()
    wait.until(lambda _: find("#search-history").get_dom_attribute("open") is not None)
    find("#history-search").send_keys("employment survey")
    check("历史记录可搜索且显示来源", len(driver.find_elements(By.CSS_SELECTOR, ".history-item")) == 1
          and "Crossref" in find(".history-sources").text)
    check("历史记录里已移除命名保存入口", not driver.find_elements(By.ID, "history-strategies"))
    find("#history-search").send_keys(Keys.ENTER)
    check("历史搜索框记录本框用词",
          find("#history-search-recent option").get_property("value") == "employment survey")
    find("#history-close").click()

    find("#filter-toggle").click()
    for width in (400, 1024, 1180, 1474):
        driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": 850, "deviceScaleFactor": 1, "mobile": False,
        })
        pdf_filter = find("#only-oa")
        driver.execute_script("arguments[0].scrollIntoView({block: 'center'})", pdf_filter)
        check_dropdown_spacing(driver, f"{width}px 英文结果筛选")
        check(f"{width}px 筛选控件和 Reset 处于同一行", driver.execute_script("""
          const row = document.querySelector(".filter-fields");
          const reset = document.getElementById("reset-filters").getBoundingClientRect();
          const center = element => { const r = element.getBoundingClientRect(); return r.top + r.height / 2; };
          return [...row.children].filter(control => control.getClientRects().length)
            .every(control => Math.abs(center(control) - (reset.top + reset.height / 2)) < 10)
            && reset.right <= document.documentElement.clientWidth
            && row.getBoundingClientRect().right < reset.left;
        """))

        def control_positions():
            return driver.execute_script("""
              const row = document.querySelector(".filter-fields");
              return [".results-top", "#result-tools", "#result-filters", "#reset-filters", "#only-oa"]
                .map(selector => {
                  const element = document.querySelector(selector);
                  const {x, y, width, height} = element.getBoundingClientRect();
                  return [x + scrollX + (row.contains(element) ? row.scrollLeft : 0), y + scrollY, width, height];
                });
            """)

        baseline = control_positions()
        pdf_filter.click()
        check(f"{width}px 仅看 PDF 筛掉无 PDF 论文且控件位置不变",
              len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 1
              and find(".result-paper-title").text == "Employment survey replication"
              and control_positions() == baseline, f"{baseline} -> {control_positions()}")
        find("#quick-filter").send_keys("no matching fixture")
        check(f"{width}px 筛选零匹配时保留控件位置",
              find("#result-empty-title").text == "No matches for these filters"
              and control_positions() == baseline, f"{baseline} -> {control_positions()}")
        find("#quick-filter").send_keys(Keys.CONTROL, "a")
        find("#quick-filter").send_keys(Keys.BACKSPACE)
        pdf_filter.click()
        check(f"{width}px 取消 PDF 筛选恢复结果且控件位置不变",
              len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 2
              and control_positions() == baseline, f"{baseline} -> {control_positions()}")
    choose_display_option(driver, "ui-language", "zh-CN")
    choose_display_option(driver, "ui-text-size", "extra-large")
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": 320, "height": 850, "deviceScaleFactor": 1, "mobile": False,
    })
    check_dropdown_spacing(driver, "320px 中文特大字号结果筛选")
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": 400, "height": 850, "deviceScaleFactor": 1, "mobile": False,
    })
    choose_display_option(driver, "ui-text-size", "standard")
    choose_display_option(driver, "ui-language", "en")
    find("#quick-filter").send_keys("replication")
    find("#quick-filter").send_keys(Keys.ENTER)
    result_title = "return document.querySelector('.result-paper-title')?.textContent;"
    wait.until(lambda d: d.execute_script(result_title) == "Employment survey replication")
    driver.refresh()
    wait.until(lambda d: d.execute_script(result_title) == "Employment survey replication")
    check("刷新后恢复检索词、结果、筛选和来源状态",
          find("#topic").get_property("value") == "employment survey"
          and find("#quick-filter").get_property("value") == "replication"
          and "partial results" in find("#result-source-status").text)

    check("刷新后各搜索框仍保留独立的用词",
          find("#quick-filter-recent option").get_property("value") == "replication"
          and find("#library-search-recent option").get_property("value") == "employment"
          and find("#history-search-recent option").get_property("value") == "employment survey")
    find("#topic").send_keys(Keys.CONTROL, "a", Keys.BACKSPACE)
    wait.until(lambda _: "employment survey" in find("#suggestions").text)
    check("主搜索框清空时显示最近检索", find("#suggestions").is_displayed())
    find("#history-btn").click()
    saved = wait.until(lambda _: find("#history-body [data-history-query]"))
    saved.click()
    wait.until(lambda _: find("#search-btn").is_enabled())
    check("重跑手选来源时显示自选来源",
          find("#active-preset").text == "Custom sources"
          and find("#api-sources input[data-source='crossref']").is_selected()
          and find("#api-sources input[data-source='openalex']").is_selected())

    choose_display_option(driver, "ui-language", "zh-CN")
    search("unavailable fixture", ["crossref"])
    wait.until(lambda _: find("#result-empty-title").text == "检索未完成")
    check("中文界面显示对应的来源失败提示", "Crossref 未完成" in find("#result-source-status").text)
    check("中文来源超时详情", "响应超时" in find("#notice-bar").text)
    choose_display_option(driver, "ui-language", "en")
    check("切换语言后当前来源详情随之更新", "timed out" in find("#notice-bar").text)
    driver.refresh()
    wait.until(lambda _: "timed out" in find("#notice-bar").text)
    check("刷新后来源失败详情可见", "Crossref did not finish" in find("#result-source-status").text)

    search("retry fixture", ["crossref", "europepmc"])
    retry_button = '[data-retry-source="europepmc"]'
    wait.until(lambda _: find(retry_button).is_enabled())
    driver.refresh()
    wait.until(lambda _: find(retry_button).is_enabled())
    find(retry_button).click()
    wait.until(lambda _: len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 2)
    check("刷新后仅重试失败来源，并合并刷新前的论文",
          {title.text for title in driver.find_elements(By.CSS_SELECTOR, ".result-paper-title")}
          == {"Employment survey", "Recovered Europe PMC paper"}
          and "[europepmc]" in find("#log").get_attribute("textContent")
          and "[crossref]" not in find("#log").get_attribute("textContent")
          and not find("#notice-bar").is_displayed())

    driver.execute_script("""
      const timeout = AbortSignal.timeout;
      const fetchPage = window.fetch;
      window.cancelledSourceIds = [];
      window.sourceIds = {};
      AbortSignal.timeout = ms => timeout.call(AbortSignal, ms === 40000 ? 500 : ms);
      window.fetch = (url, options) => {
        if (url === "/api/topic") {
          const { sources, search_id } = JSON.parse(options.body);
          window.sourceIds[sources[0]] = search_id;
        }
        const request = fetchPage(url, options);
        if (url === "/api/topic/cancel") {
          request.then(response => {
            if (response.ok) window.cancelledSourceIds.push(JSON.parse(options.body).search_id);
          });
        }
        return request;
      };
      window.restoreFetch = () => {
        AbortSignal.timeout = timeout;
        window.fetch = fetchPage;
      };
    """)
    search("cancel source fixture", ["crossref", "openalex"])
    try:
        wait.until(lambda _: driver.execute_script("return window.cancelledSourceIds.length > 0"))
        wait.until(lambda _: find("#search-btn").is_enabled())
        check("网页超时取消对应来源并保留其他来源结果",
              driver.execute_script("""
                return window.cancelledSourceIds.length === 1
                    && window.cancelledSourceIds[0] === window.sourceIds.openalex
                    && window.sourceIds.crossref !== window.sourceIds.openalex;
              """) and find(".result-paper-title").text == "Employment survey"
              and "timed out" in find("#notice-bar").text)
    finally:
        driver.execute_script("window.restoreFetch()")

    search("slow fixture", ["crossref", "openalex"])
    wait.until(lambda _: "Waiting for OpenAlex" in find("#search-status").text)
    choose_display_option(driver, "ui-language", "zh-CN")
    check("正在等待的来源和进度随语言变化", "等待 OpenAlex" in find("#search-status").text)
    check("相同检索词正在运行时防止重复提交", not find("#search-btn").is_enabled())
    driver.execute_script("""
      const input = document.querySelector('#topic');
      input.value = 'replacement fixture';
      input.dispatchEvent(new Event('input', {bubbles: true}));
      input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', isComposing: true, bubbles: true}));
    """)
    check("输入法确认不会提交检索",
          find("#current-query").text == "slow fixture" and find("#search-btn").is_enabled())
    driver.execute_script("document.querySelector('[data-source=openalex]').checked = false;")
    find("#search-btn").click()
    wait.until(lambda _: find(".result-paper-title").text == "Replacement fixture paper")
    check("不同主题可立即检索并替换旧请求",
          find("#current-query").text == "replacement fixture"
          and len(driver.find_elements(By.CSS_SELECTOR, ".result-entry")) == 1)


def download_collections_backup(driver, directory):
    driver.execute_cdp_cmd("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(directory)})
    driver.find_element(By.ID, "library-btn").click()
    wait = WebDriverWait(driver, 8)
    wait.until(lambda page: page.find_element(By.ID, "library").get_dom_attribute("open") is not None)
    driver.find_element(By.CSS_SELECTOR, "#library-actions summary").click()
    driver.find_element(By.ID, "library-backup").click()
    backup = directory / "scholarspider-backup.json"
    def read_download(_):
        try:
            return json.loads(backup.read_text(encoding="utf-8"))
        except (FileNotFoundError, PermissionError, json.JSONDecodeError):
            return None

    data = wait.until(read_download)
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
    if damaged:
        return
    def find(selector):
        return driver.find_element(By.CSS_SELECTOR, selector)

    check("历史列表逐条删除", not driver.find_elements(By.CSS_SELECTOR, "#search-history input[type=checkbox]"))
    count = len(driver.find_elements(By.CSS_SELECTOR, "#history-body .history-item"))
    query_buttons = "#history-body .history-query"
    recent_queries = [button.text for button in driver.find_elements(By.CSS_SELECTOR, query_buttons)]
    find("#history-sort-direction").click()
    check("检索时间可用箭头反向排列",
          [button.text for button in driver.find_elements(By.CSS_SELECTOR, query_buttons)]
          == recent_queries[::-1])
    find("#history-sort-direction").click()
    selected_queries = [button.text for button in driver.find_elements(By.CSS_SELECTOR, query_buttons)[:2]]
    find("#history-select").click()
    check("批量选择时隐藏历史逐条操作",
          not driver.find_elements(By.CSS_SELECTOR, "#history-body button"))
    find("#history-body .history-item time").click()
    check("点击历史记录的时间可勾选整条", find("#history-body .collection-check").is_selected()
          and find("#history-selected").text == "1 selected")
    search = find("#history-search")
    search.send_keys(selected_queries[1])
    wait.until(lambda _: find(query_buttons).text == selected_queries[1])
    find("#history-body .collection-check").click()
    check("切换筛选仍保留已勾选的历史记录", find("#history-selected").text == "2 selected")
    find("#history-delete-selected").click()
    check("删除确认打开时居中且无入场位移", driver.execute_script("""
      const card = document.querySelector("#collection-delete-dialog .modal-card");
      const {left, width} = card.getBoundingClientRect();
      return Math.abs(left + width / 2 - innerWidth / 2) < 8
        && getComputedStyle(card).animationName === "none";
    """))
    find("#skip-delete-confirmation").click()
    find('#collection-delete-dialog [value="cancel"]').click()
    wait.until(lambda _: not find("#collection-delete-dialog").is_displayed())
    check("取消批量删除保留勾选", find("#history-selected").text == "2 selected")
    find("#history-delete-selected").click()
    check("取消后保留删除确认", find("#skip-delete-confirmation").is_displayed()
          and not find("#skip-delete-confirmation").is_selected())
    find('#collection-delete-dialog [value="delete"]').click()
    wait.until(lambda _: find("#history-selection").get_dom_attribute("hidden") is not None)
    driver.refresh()
    find("#history-btn").click()
    wait.until(lambda _: len(driver.find_elements(By.CSS_SELECTOR, query_buttons)) == count - 2)
    remaining = [button.text for button in driver.find_elements(By.CSS_SELECTOR, query_buttons)]
    check("只删除勾选的历史记录", all(query not in remaining for query in selected_queries))
    find("#history-body .history-item button:last-child").click()
    title = find("#collection-delete-title").get_property("textContent")
    check("单条历史删除也使用确认弹窗", title == "Delete this search history entry?", title)
    find('#collection-delete-dialog [value="cancel"]').click()
    find("#history-search").send_keys("no matching history")
    find("#history-clear").click()
    title = find("#collection-delete-title").get_property("textContent")
    check("清空历史使用确认弹窗", title == "Delete all search history?", title)
    find('#collection-delete-dialog [value="delete"]').click()
    wait.until(lambda _: not find("#history-clear").is_enabled())
    find("#history-search").clear()
    check("清空历史包含被筛选隐藏的条目", not driver.find_elements(By.CSS_SELECTOR, query_buttons))
    find("#history-close").click()
    find("#library-btn").click()
    wait.until(lambda _: find(".library-item").is_displayed())
    check("收藏搜索框内边距充足", driver.execute_script("return parseFloat(getComputedStyle(document.getElementById('library-search')).paddingLeft) >= 12"))
    check("收藏列表逐条取消收藏", not driver.find_elements(By.CSS_SELECTOR, "#library input[type=checkbox]"))
    find(".library-item .paper-links button:last-child").click()
    title = find("#collection-delete-title").get_property("textContent")
    check("取消收藏使用确认弹窗", title == "Remove this paper from the library?", title)
    find('#collection-delete-dialog [value="cancel"]').click()
    check("取消后保留收藏", find(".library-item").is_displayed())
    find(".library-item .paper-links button:last-child").click()
    find('#collection-delete-dialog [value="delete"]').click()
    wait.until(lambda _: not driver.find_elements(By.CSS_SELECTOR, ".library-item"))
    check("取消收藏同步顶栏数量", find("#library-btn").text.endswith("(0)"))
    find("#library-backup-file").send_keys(str(backup))
    wait.until(lambda _: find(".library-item").is_displayed())

    added = driver.execute_async_script("""
      const done = arguments[0];
      import("/js/api.js").then(({post}) => post("/api/collections", {
        collection: "library", mode: "merge",
        entries: [{key: "title:untouchedpaper", row: {title: "Untouched paper"}}],
      })).then(() => done(true), () => done(false));
      """)
    assert added
    find("#library-close").click()
    find("#library-btn").click()
    wait.until(lambda _: len(driver.find_elements(By.CSS_SELECTOR, ".library-item")) == 2)
    Select(find("#library-sort")).select_by_value("title")
    check("收藏标题默认沿用当前箭头方向", find(".library-item strong").text == "Untouched paper")
    find("#library-sort-direction").click()
    check("收藏标题可用箭头反向排列", find(".library-item strong").text == "Employment survey")
    check("普通收藏列表隐藏批量整理", not find("#library-organize-form").is_displayed())
    find("#library-select").click()
    check("批量选择时隐藏收藏逐条操作",
          not driver.find_elements(By.CSS_SELECTOR, "#library-body .paper-links, #library-body .library-editor"))
    apply = "#library-organize-form button"
    check("勾选前不可批量整理", not find(apply).is_enabled())
    find("#library-body .library-item .result-authors").click()
    check("点击收藏的作者信息可勾选整条", find("#library-body .collection-check").is_selected()
          and find("#library-selected").text == "1 selected")
    find("#library-search").send_keys("Untouched paper")
    wait.until(lambda _: find(".library-item strong").text == "Untouched paper")
    find("#library-organize-value").send_keys("Reading")
    find(apply).click()
    wait.until(lambda _: find("#library-group option[value='Reading']"))
    Select(find("#library-operation")).select_by_value("addTags")
    find("#library-organize-value").send_keys("fixture-tag")
    find(apply).click()
    wait.until(lambda _: find("#library-tag option[value='fixture-tag']"))
    check("分组和标签只作用于勾选项，包含被筛选隐藏的项",
          "Reading" not in find(".library-item").text and "fixture-tag" not in find(".library-item").text
          and find("#library-selected").text == "1 selected")
    find("#library-delete-selected").click()
    find('#collection-delete-dialog [value="delete"]').click()
    wait.until(lambda _: find("#library-btn").text.endswith("(1)"))
    check("删除沿用整理时的勾选", find(".library-item strong").text == "Untouched paper")
    find("#library-search").send_keys(" no match")
    find("#library-clear").click()
    title = find("#collection-delete-title").get_property("textContent")
    check("清空收藏使用确认弹窗", title == "Delete all saved papers?", title)
    find("#skip-delete-confirmation").click()
    find('#collection-delete-dialog [value="delete"]').click()
    wait.until(lambda _: find("#library-btn").text.endswith("(0)"))
    check("删除完成后无撤销入口", not driver.find_elements(By.CSS_SELECTOR, "#library-undo, #history-undo"))
    driver.refresh()
    find("#library-btn").click()
    find("#library-backup-file").send_keys(str(backup))
    wait.until(lambda _: find(".library-item").is_displayed())
    find("#library-clear").click()
    wait.until(lambda _: not find("#library-clear").is_enabled())
    check("刷新后沿用不再提示设置", not find("#collection-delete-dialog").is_displayed())
    find("#library-close").click()
    find("#help-btn").click()
    Select(find("#help-jump")).select_by_value("3")
    check("恢复删除确认沿用恢复关闭提醒的按钮样式",
          find("#restore-delete-confirmation").get_dom_attribute("class")
          == find("#restore-close-reminder").get_dom_attribute("class"))
    find("#restore-delete-confirmation").click()
    check("帮助里可恢复删除确认", not find("#restore-delete-confirmation").is_displayed()
          and driver.execute_script("return localStorage.getItem('scholarspider.skip-delete-confirmation')") is None)
    find("#help-close").click()


def check_large_results(driver, port):
    driver.get(f"http://127.0.0.1:{port}/")
    _wait_for(driver, "#result-year-to option:nth-child(2)")
    measured = driver.execute_async_script("""
        const done = arguments[0];
        Promise.all([import("/js/store.js"), import("/js/results.js")]).then(([{state}, results]) => {
          state.results = {rows: Array.from({length: 5000}, (_, index) => ({
            title: `Paper ${index}`, abstract: index % 2 ? "Causal model" : "Other",
            venue: `Journal ${index % 250}`, doi: `10.1000/${index}`, topic_rank: index,
          }))};
          results.renderResults();
          const venueOption = document.querySelector("#result-venue option");
          document.querySelector("#quick-filter").value = "causal model";
          const start = performance.now();
          const filtered = results.visibleRows().rows;
          const filterMs = performance.now() - start;
          results.renderResults();
          const pageStart = performance.now();
          document.querySelector('[data-page-action="next"]').click();
          const pageMs = performance.now() - pageStart;
          done({filterMs, pageMs, count: filtered.length,
                reused: filtered === results.visibleRows().rows,
                facetReused: venueOption === document.querySelector("#result-venue option"),
                first: document.querySelector(".result-paper-title").textContent});
        }).catch(error => done({error: String(error)}));
        """)
    check("5000 条结果可筛选和翻页，复用筛选结果及刊会选项",
          measured.get("count") == 2500 and measured["reused"] and measured["facetReused"]
          and measured["first"] == "Paper 201", str(measured))
    print(f"  Performance: {measured}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="界面行为探针")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fixture", action="store_true", help="在独立本地夹具上测试界面和检索交互")
    args = parser.parse_args(argv)

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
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
                    check_large_results(driver, port)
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

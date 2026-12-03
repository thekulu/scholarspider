"""Verify the web interface in Edge against a running ScholarSpider server.

    py -3 probes/probe_ui.py --port 8765
"""
from __future__ import annotations

import argparse

from selenium import webdriver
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
    check("英文界面只显示六个英文示例",
          driver.execute_script(example_languages, help_dialog) == ["en"] * 6)
    driver.find_element(By.ID, "help-close").click()
    settings = driver.find_element(By.CSS_SELECTOR, "#display-settings summary")
    settings.click()
    Select(driver.find_element(By.ID, "ui-language")).select_by_value("zh-CN")
    WebDriverWait(driver, 5).until(
        lambda d: d.find_element(By.TAG_NAME, "html").get_dom_attribute("lang") == "zh-CN")
    settings.click()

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
          not driver.find_elements(By.CSS_SELECTOR, "#results .row-table"))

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

    # ── 教程还在，但不占顶栏 ─────────────────────────────────────────
    help_btn = driver.find_element(By.ID, "help-btn")
    check("页面上有“怎么用？”", help_btn.is_displayed() and help_btn.is_enabled())
    help_btn.click()
    help_dialog = driver.find_element(By.ID, "help")
    check("教程以原生模态打开",
          driver.execute_script("return arguments[0].open === true", help_dialog))
    check("中文界面显示中英两组示例",
          driver.execute_script(example_languages, help_dialog) == ["en"] * 6 + ["zh-CN"] * 4)
    body.send_keys(Keys.ESCAPE)
    WebDriverWait(driver, 5).until(lambda _: help_dialog.get_dom_attribute("open") is None)
    check("Esc 能关掉教程", help_dialog.get_dom_attribute("open") is None)


def _wait_for(driver, selector: str, timeout: float = 15.0) -> None:
    WebDriverWait(driver, timeout).until(
        lambda d: d.find_elements(By.CSS_SELECTOR, selector))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="界面行为探针")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--hide-scrollbars")
    options.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    driver = webdriver.Edge(options=options)
    console: list = []
    try:
        driver.set_window_size(1500, 950)
        run(driver, args.port)
        console = [entry for entry in driver.get_log("browser")
                   if entry.get("level") == "SEVERE"]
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

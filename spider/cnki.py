"""
cnki 层。由拆包时从 academic_spider.py 切出，主程序再把名字导出。
"""
from __future__ import annotations

import re
import time
from pathlib import Path

try:
    from selenium import webdriver
    from selenium.common.exceptions import (
        NoSuchWindowException,
        StaleElementReferenceException,
        TimeoutException,
        WebDriverException,
    )
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError:  # pragma: no cover - 只在没装 selenium 的环境里走到
    class WebDriverException(Exception):  # type: ignore[no-redef]
        """占位：让 `except WebDriverException` 仍然是一句合法代码。"""

    By = Keys = ActionChains = WebDriverWait = None  # type: ignore[assignment]
    NoSuchWindowException = TimeoutException = WebDriverException  # type: ignore[assignment]
    StaleElementReferenceException = WebDriverException  # type: ignore[assignment]
    webdriver = None

from .download import (
    browser_session,
    close_detail_tabs,
    download_pdf,
    download_wall,
    open_detail_and_click_pdf,
    wait_for_browser_pdf,
    wait_for_verification,
)
from .runtime import _OUTPUT_DOWNLOAD_LOCK, _pdf_ok, already_downloaded, debug_dump
from .util import LOG, canonical_url

# Two waits inside apply_cnki_ranking.  They are module constants rather than
# literals so the sad path -- the table never repaints -- is testable in under a
# second instead of taking 11 seconds of real wall clock per case.
CNKI_CITATION_TIMEOUT = 8.0


CNKI_STABLE_TIMEOUT = 3.0


def _read_cnki_rows(table_rows, rows) -> bool:
    """Append parsed CNKI rows; return True when the table was replaced mid-read.

    A sort/filter request swaps ``#gridTable`` asynchronously.  Element handles
    captured just before that swap are stale and raise instead of yielding an
    article, so the caller re-acquires the table and reads it again rather than
    reporting an empty result for a page that does show results.
    """
    for tr in table_rows:
        try:
            cells = tr.find_elements(By.CSS_SELECTOR, "td")
            if len(cells) < 7:
                continue
            title_link = cells[1].find_element(By.CSS_SELECTOR, "a")
            title = " ".join((title_link.text or cells[1].text or "").split())
            url = canonical_url(title_link.get_attribute("href") or "")
            if not title or not url:
                continue
            authors = " ".join((cells[2].text or "").split())
            date = " ".join((cells[4].text or "").split())
            tags = " ".join((cells[5].text or "").split())
            if tags in {"报纸", "图书"}:
                continue
            quote_text = cells[6].text or ""
            if not quote_text.strip():
                # Selenium's rendered ``.text`` can be empty for CNKI's
                # dynamically injected quoteCnt anchor even though the DOM
                # text is present.  textContent/innerHTML read the same node
                # without depending on layout visibility.
                quote_text = cells[6].get_attribute("textContent") or ""
            if not quote_text.strip():
                quote_text = cells[6].get_attribute("innerHTML") or ""
            # Depending on the CNKI result template, the citation value may
            # be rendered as text, or retained on the quote cell/row as a
            # data attribute while the table is being refreshed.  Read those
            # explicit fields before treating the value as unavailable.
            if not quote_text.strip():
                for attr in ("data-citation", "data-quote", "data-cf", "aria-label", "title"):
                    value = cells[6].get_attribute(attr) or tr.get_attribute(attr) or ""
                    if re.search(r"\d", value):
                        quote_text = value
                        break
            quote_text = re.sub(r"[^0-9]", "", quote_text)
            citation = int(quote_text or 0)
            rows.append({"site": "cnki", "title": title, "url": url, "authors": authors,
                         "date": date, "abstract": "", "citation_count": citation,
                         "quality_tags": tags, "pdf_url": "", "status": "found",
                         "_rank": citation})
        except StaleElementReferenceException:
            return True
        except WebDriverException:
            continue
    return False


def apply_cnki_ranking(driver, sort: bool = True) -> bool:
    """Select CNKI's actual source panel and citation sort control.

    ``sort=False`` applies the source panel only.  A fallback lookup searches for
    one known title, and citation order pushes an ordinary paper far past the
    rows the caller reads, so that path keeps CNKI's own relevance order.
    """
    categories = ("北大核心", "CSSCI", "CSCD", "WJCI", "AMI", "EI", "SCI")
    LOG.info("开始处理 CNKI 来源类别和被引排序")
    # The source panel renders asynchronously alongside the result table. Without
    # this wait the one-shot pass below can run before the panel exists, report
    # zero controls, and then the confirmation pass finds the panel a moment
    # later with nothing ticked -- aborting a search that was actually fine.
    try:
        WebDriverWait(driver, 4, poll_frequency=0.1).until(
            lambda d: d.execute_script(
                """return !!document.querySelector('dd[field="LYBSM"] input[type=checkbox]')"""
            )
        )
    except WebDriverException:
        pass
    try:
        state = driver.execute_script(
            """
            const names = arguments[0];
            const isChecked = box => box.checked || box.getAttribute('aria-checked') === 'true' ||
              /checked|selected|active/i.test(box.className || '');
            let panel = document.querySelector('dl[groupid="LYBSM"], dd[field="LYBSM"]');
            let boxes = panel ? [...panel.querySelectorAll('input[type=checkbox]')] : [];
            if (!boxes.length) {
              const leaves = [...document.querySelectorAll('label,span,a,b')].filter(el => {
                const text = (el.textContent || '').replace(/\\s+/g, ' ').trim();
                return names.some(name => text === name || text.startsWith(name + '('));
              });
              boxes = leaves.map(el => {
                const root = el.closest('li,dd,dl,label') || el.parentElement;
                return root && (root.matches('input[type=checkbox]') ? root : root.querySelector('input[type=checkbox]'));
              }).filter(Boolean);
            }
            boxes = [...new Set(boxes)];
            let clicked = 0;
            for (const box of boxes) {
              if (!isChecked(box)) {
                box.click();
                if (!isChecked(box)) {
                  box.checked = true;
                  box.dispatchEvent(new Event('input', {bubbles: true}));
                  box.dispatchEvent(new Event('change', {bubbles: true}));
                }
                clicked++;
              }
            }
            const submit = [...document.querySelectorAll('a.btn-submit,button.btn-submit')]
              .find(el => el.getClientRects().length > 0);
            if (submit) submit.click();
            return {total: boxes.length, checked: boxes.filter(isChecked).length,
                    clicked, submitted: !!submit, panelFound: !!panel};
            """,
            list(categories),
        )
    except WebDriverException:
        state = {"total": 0, "checked": 0}
    if state.get("total", 0):
        LOG.info("来源类别面板一次性全选 %s 个复选框", state["total"])
        LOG.info("来源类别筛选: %s", ", ".join(categories))
        if state.get("submitted"):
            # Applying the source panel refreshes the result table
            # asynchronously. Wait briefly before changing its sort order.
            time.sleep(0.6)
    else:
        LOG.info("当前页面未找到来源类别复选框，将使用结果表中的来源类别排序")
    try:
        confirmed = driver.execute_script(
            """
            const panel = document.querySelector('dl[groupid="LYBSM"], dd[field="LYBSM"]');
            // Without the source panel, page-wide checkboxes are result-row
            // selection controls and must not be treated as source filters.
            const boxes = panel ? [...panel.querySelectorAll('input[type=checkbox]')] : [];
            const isChecked = box => box.checked || box.getAttribute('aria-checked') === 'true' ||
              /checked|selected|active/i.test(box.className || '');
            return {controls: boxes.length, checked: boxes.filter(isChecked).length};
            """
        )
    except WebDriverException:
        confirmed = {"controls": 0, "checked": 0}
    if not confirmed.get("controls", 0):
        LOG.info("未找到可确认的来源类别面板，继续使用结果表中的来源类别排序")
    elif confirmed.get("checked", 0) != confirmed.get("controls", 0):
        try:
            debug_dump("cnki_debug_source.html", driver.page_source)
            debug_dump("cnki_debug_url.txt", driver.current_url)
            LOG.error("已保存 CNKI 失败页面 DOM: out/debug/cnki_debug_source.html")
        except Exception:
            pass
        LOG.error("来源类别未确认全选，禁止开始下载: %s", confirmed)
        return False
    if confirmed.get("controls", 0):
        LOG.info("已确认来源类别全部选中: %s 个", confirmed["controls"])
    if not sort:
        LOG.info("按相关性保留 CNKI 默认顺序，不切换被引降序")
        return True
    # Read the first row's signature *before* the sort click: the wait below uses
    # it to tell "CNKI replaced the rows" apart from "nothing has happened yet".
    # This used to be read in a different function and referenced here, so the
    # reference raised NameError, the surrounding ``except Exception`` swallowed
    # it, and the post-sort confirmation silently never ran.
    try:
        previous_first = driver.execute_script(
            """const a=document.querySelector('#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a');
               return a ? (a.getAttribute('href') || a.textContent || '') : '';"""
        )
    except WebDriverException:
        previous_first = ""
    try:
        sort_state = driver.execute_script(
            """
            // The result-page order control is #orderList #CF.  A separate
            // input#CF may exist in the filter form and does not sort rows.
            const order = document.querySelector('#orderList #CF');
            if (order) {
              let state = (order.className || '') + ' ' + (order.textContent || '');
              if (!/DESC|被引↓/.test(state)) order.click();
              state = (order.className || '') + ' ' + (order.textContent || '');
              // CNKI may start with ascending order on the first click.
              if (/ASC|被引↑/.test(state)) {
                order.click();
                state = (order.className || '') + ' ' + (order.textContent || '');
              }
              return '被引↓';
            }
            const radio = document.querySelector('input[name="order"][value="CF"]');
            if (radio) { if (!radio.checked) radio.click(); return '被引'; }
            const node = [...document.querySelectorAll('a,span,li')].find(el => {
              const text = (el.textContent || '').trim();
              return el.children.length === 0 && (text === '被引' || text === '被引↓' || text === '被引↑');
            });
            if (!node) return '';
            let text = (node.textContent || '').trim();
            if (!text.includes('↓')) node.click();
            return text.includes('↑') ? '被引↓' : text || '被引↓';
            """
        )
        if sort_state:
            LOG.info("已通过页面元素切换到被引降序: %s", sort_state)
        else:
            LOG.info("未找到被引排序控件，将使用结果表中的被引次数排序")
    except WebDriverException:
        LOG.info("未找到被引排序控件，将使用结果表中的被引次数排序")
    # Do not extract while CNKI is still replacing the result rows. The order
    # item is marked DESC/cur (or rendered as 被引↓) only after the refresh.
    try:
        has_order = driver.execute_script("return !!document.querySelector('#orderList #CF')")
        if has_order:
            WebDriverWait(driver, 4, poll_frequency=0.05).until(
                lambda d: d.execute_script(
                    """const n=document.querySelector('#orderList #CF');
                    if (!n) return false;
                    const s=(n.className||'')+' '+(n.textContent||'');
                    return /DESC|被引↓/.test(s);"""
                )
            )
            # SortBY marks DESC before its AJAX result replacement completes.
            # Wait for the replacement to settle before reading row 1.
            time.sleep(0.8)
            try:
                WebDriverWait(driver, CNKI_CITATION_TIMEOUT, poll_frequency=0.1).until(
                    lambda d: d.execute_script(
                        """const a=document.querySelector('#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a');
                           if (!a) return false;
                           const sig=a.getAttribute('href') || a.textContent || '';
                           const hasQuote=[...document.querySelectorAll('#gridTable tbody tr td.quote a.quoteCnt, #gridTable tbody tr td.quote')].some(el => /\\d/.test((el.textContent || '').trim()));
                           return hasQuote || !arguments[0] || sig !== arguments[0];""",
                        previous_first,
                    )
                )
                LOG.info("已确认 CNKI 引用数列刷新完成")
            except Exception as exc:
                # Some records legitimately have no citation value.  The
                # extraction layer will keep the page order and report that
                # condition; do not discard an otherwise populated table.
                #
                # 但不能只记在 debug 上：这个等待失败意味着结果表可能仍是页面
                # 自己的顺序而不是被引降序，而「按被引挑哪几篇下载」正是主流程
                # 依赖的东西。原来这里是 LOG.debug，等于没人看得见。
                LOG.warning("CNKI 引用数列未在 %.0f 秒内刷新（%s），按当前顺序继续读取",
                            CNKI_CITATION_TIMEOUT, exc)
            # The response can still be painting rows after the first
            # signature change.  Require the first row to remain unchanged
            # across a short interval before Selenium snapshots the cells.
            settled = True
            try:
                WebDriverWait(driver, CNKI_STABLE_TIMEOUT, poll_frequency=0.1).until(
                    lambda d: d.execute_script(
                        """const a=document.querySelector('#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a');
                           if (!a) return false;
                           const sig=a.getAttribute('href') || a.textContent || '';
                           if (window.__cnkiSortSig === sig) {
                             window.__cnkiSortStable = (window.__cnkiSortStable || 0) + 1;
                           } else {
                             window.__cnkiSortSig = sig; window.__cnkiSortStable = 0;
                           }
                           return window.__cnkiSortStable >= 3;"""
                    )
                )
            except Exception as exc:
                # 这里原来无条件打印「已确认 CNKI 被引降序刷新完成」，于是等待
                # 超时也会说成功——和万方那个「勾选超时」与「已应用筛选」同时
                # 出现在日志里是同一个反模式。先验证，再报成功。
                settled = False
                LOG.warning("CNKI 结果表在 %.1f 秒内未稳定（%s）；仍按当前 DOM 读取，"
                            "顺序可能尚未落定", CNKI_STABLE_TIMEOUT, exc)
            if settled:
                LOG.info("已确认 CNKI 被引降序刷新完成")
        else:
            LOG.info("未发现 CNKI 结果排序标记，保留页面返回顺序")
    except Exception:
        LOG.error("未确认 CNKI 被引降序刷新完成，停止当前关键词以避免顺序错误")
        return False
    return True


def apply_cnki_search_type(driver, label: str = "篇名") -> bool:
    """Match CNKI against the title field instead of its topic default.

    A fallback lookup hands CNKI a complete title.  Under the topic default that
    becomes a bag of terms and fans out into pages of loosely related surveys --
    for 「卷积神经网络研究综述」, sixty rows over three pages without once
    returning the paper.  The result page's own search-type dropdown
    (``div.sort-default``, currently showing 主题) is bound to real pointer
    events: a ``.click()`` issued from JS reports success and changes nothing, so
    this drives it with element clicks.
    """
    try:
        trigger = next(
            (element for element in driver.find_elements(By.CSS_SELECTOR, "div.sort-default")
             if element.is_displayed() and "主题" in element.text),
            None,
        )
    except WebDriverException:
        return False
    if trigger is None:
        return False
    LOG.info("CNKI 检索类型切换为「%s」，以匹配完整标题", label)
    try:
        trigger.click()
        option = next(
            (element for element in driver.find_elements(By.CSS_SELECTOR, "li")
             if element.text.strip() == label and element.is_displayed()),
            None,
        )
        if option is None:
            LOG.warning("CNKI 检索类型下拉里没有「%s」选项", label)
            return False
        option.click()
    except WebDriverException:
        return False
    time.sleep(0.6)
    return wait_for_cnki_results(driver, timeout=20)


def download_cnki_rows(driver, rows: list[dict], output: Path, args, site: str = "cnki") -> int:
    """Walk each result's detail page and press that site's own download control.

    CNKI, Wanfang and CQVIP all hide the file behind a rendered control, so the
    browser click -- never a guessed file URL -- is the only honest way to ask
    the site for the paper.
    """
    downloaded = 0
    main_handle = driver.current_window_handle
    result_url = driver.current_url
    for row in rows:
        if not wait_for_verification(driver, args.verify_timeout, not args.headless):
            LOG.error("[%s] 结果页验证未完成，停止当前关键词以避免跳过论文", site)
            break
        existing = already_downloaded(output, row["title"])
        if existing is not None:
            # Already on disk: count it.  Reporting zero here would read as a
            # failed run and hand the paper to the fallback sites for nothing.
            row["pdf_path"], row["status"] = str(existing), "already_downloaded"
            LOG.info("跳过已下载论文: %s", row["title"])
            continue
        # The finally block closes this exact tab, so it must exist even when
        # the detail page never opened.
        detail_handle = ""
        # Set inside ``finally``, acted on after it: a ``break`` in a finally
        # block swallows whatever exception was in flight, so the stop decision
        # has to leave the block before it can be taken.
        stop_reason = ""
        try:
            # Hold the output folder from the moment the button is pressed until
            # the file is on disk.  The wait adopts "whatever PDF appeared", so a
            # neighbouring crawl writing into the same folder during that window
            # would be filed under this paper.
            with _OUTPUT_DOWNLOAD_LOCK:
                before = set(output.glob("*.pdf"))
                session = browser_session(driver)
                main_handle, pdf_url, detail_handle = open_detail_and_click_pdf(driver, row, args)
                pressed = pdf_url == "__BROWSER_PDF_DOWNLOAD__"
                downloaded_file = (wait_for_browser_pdf(driver, output, row["title"], before,
                                                        args.download_timeout)
                                   if pressed else None)
            if pressed:
                if downloaded_file:
                    # Record the win on the row: without it _pdf_ok() reports the
                    # paper as unfinished, so it lands in unfinished.jsonl and
                    # the fallback sites are asked for a file already on disk.
                    row["pdf_path"], row["status"] = str(downloaded_file), "downloaded"
                    downloaded += 1
                    LOG.info("PDF 已保存: %s", downloaded_file)
                else:
                    # Read the wall while the detail tab is still open: an
                    # unentitled site answers with a login or transaction page
                    # instead of a file, and that page disappears with the tab.
                    wall = download_wall(driver, main_handle)
                    fallback_url = row.pop("_fallback_pdf_url", "")
                    if fallback_url:
                        recovered_handle = close_detail_tabs(
                            driver, main_handle, result_url, return_handle=True,
                            detail_handle=detail_handle)
                        if recovered_handle:
                            main_handle = recovered_handle
                            session = browser_session(driver) or session
                        row["pdf_url"] = fallback_url
                        result = download_pdf(row, output, session, timeout=args.download_timeout)
                        if _pdf_ok(result):
                            downloaded += 1
                            LOG.info("PDF 已保存（按钮下载兜底）: %s", result.get("pdf_path"))
                        else:
                            LOG.warning("站点未返回 PDF 文件: %s%s",
                                        row["title"], f"（{wall}）" if wall else "")
                    else:
                        LOG.warning("浏览器点击 PDF下载后未产生文件: %s%s",
                                    row["title"], f"（{wall}）" if wall else "")
            elif pdf_url:
                # The PDF click may navigate or close the detail tab. Return
                # to the result page before using the saved authenticated
                # session, so a browser download target cannot block requests.
                recovered_handle = close_detail_tabs(
                    driver, main_handle, result_url, return_handle=True,
                    detail_handle=detail_handle)
                if recovered_handle:
                    main_handle = recovered_handle
                    session = browser_session(driver) or session
                row["pdf_url"] = pdf_url
                result = download_pdf(row, output, session, timeout=args.download_timeout)
                if _pdf_ok(result):
                    downloaded += 1
                    LOG.info("PDF 已保存: %s", result.get("pdf_path"))
            else:
                LOG.warning("跳过无 PDF下载控件的详情页: %s", row["title"])
            if downloaded >= args.limit:
                break
        except WebDriverException as exc:
            LOG.warning("详情页失败 [%s]: %s", row.get("title", ""), exc)
        finally:
            recovered_handle = close_detail_tabs(
                driver, main_handle, result_url, return_handle=True,
                detail_handle=detail_handle)
            if not recovered_handle:
                LOG.error("[%s] 结果页窗口已关闭，停止当前关键词", site)
                stop_reason = "window"
            else:
                main_handle = recovered_handle
                try:
                    driver.switch_to.window(main_handle)
                except WebDriverException:
                    pass
                if not wait_for_verification(driver, args.verify_timeout, not args.headless):
                    LOG.error("[%s] 返回结果页后验证未完成，停止当前关键词", site)
                    stop_reason = "verify"
        if stop_reason:
            break
    return downloaded


def extract_cnki(driver, limit: int, sort: bool = True) -> list[dict]:
    """Read CNKI's result table, including citation and index labels.

    ``sort=False`` keeps the page's own order.  The main crawl wants citation
    order -- it is choosing which papers to download -- but a fallback lookup is
    after one known title, and re-ranking by citations pushes an ordinary paper
    out of the rows the caller asked for.
    """
    rows: list[dict] = []
    for attempt in range(3):
        try:
            # A sort/filter request can replace the table after the order marker
            # itself has already changed.  Give the replacement a short grace
            # period here as well; callers may invoke extraction directly in
            # tests or after a slower CNKI response.
            WebDriverWait(driver, 8 if attempt == 0 else 4, poll_frequency=0.05).until(
                lambda d: bool(d.find_elements(By.CSS_SELECTOR, "#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a"))
            )
            table_rows = driver.find_elements(By.CSS_SELECTOR, "#gridTable tbody tr")
        except WebDriverException:
            break
        if not _read_cnki_rows(table_rows, rows):
            break
        LOG.info("CNKI 结果表在读取过程中被刷新，重新读取第 %s 次", attempt + 2)
        time.sleep(0.4)
    if rows:
        # A retry re-reads rows that an earlier attempt already collected.
        seen: set[str] = set()
        deduped: list[dict] = []
        for row in rows:
            if row["url"] in seen:
                continue
            seen.add(row["url"])
            deduped.append(row)
        rows = deduped
    if sort:
        rows.sort(key=lambda row: row.get("_rank", 0), reverse=True)
    if rows:
        max_citation = max(row.get("citation_count", 0) for row in rows)
        if not sort:
            LOG.info("保留 CNKI 页面顺序（最高被引: %s）", max_citation)
        elif max_citation:
            LOG.info("结果已按被引次数降序排列（最高被引: %s）", max_citation)
        else:
            LOG.info("CNKI 页面已请求被引降序，但结果表未提供被引数字，保留页面顺序")
            try:
                # Preserve the rendered post-sort DOM for diagnosing CNKI
                # template changes.  This is written only when every visible
                # citation value is empty, never during normal downloads.
                debug_dump("cnki_debug_nocitation.html", driver.page_source)
                debug_dump("cnki_debug_nocitation_url.txt", driver.current_url)
            except Exception:
                pass
        LOG.info("首条候选: %s（被引: %s）", rows[0].get("title", ""), rows[0].get("citation_count", 0))
    for row in rows:
        row.pop("_rank", None)
    return rows[:limit]


def wait_for_cnki_results(driver, timeout: int = 12) -> bool:
    try:
        WebDriverWait(driver, timeout, poll_frequency=0.05).until(
            # During a CNKI sort/filter refresh the table briefly contains
            # placeholder rows.  Those rows satisfy ``tbody tr`` but have no
            # article link, so extracting at that point yields zero records.
            # Wait for an actual title link instead.
            lambda d: bool(d.find_elements(By.CSS_SELECTOR, "#gridTable tbody tr td.name a, #gridTable tbody tr td:nth-child(2) a"))
        )
        return True
    except Exception:
        return False

"""Configurable multi-site academic search crawler.

The default mode is headless, so it does not repeatedly open desktop windows.
For sites requiring a human verification, start Edge with remote debugging and
use ``--attach 127.0.0.1:9222``.

Verification handling is per-site.  Every other site only waits for the redirect
to finish.  CNKI is handled on purpose by ``solve_cnki_slider``: on a visible
session (``--headed`` or ``--attach``) ``wait_for_verification`` reads the puzzle
images served by ``kns.cnki.net``, estimates the gap with OpenCV and drags the
piece, falling back to a manual wait when that fails.  Headless runs never solve
a challenge -- they stop the keyword instead.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote, quote_plus, urlencode, urljoin, urlparse

# 拆出去的模块在这里**全部**再导出：入口仍然是本文件，诊断脚本、
# verify-*.ps1、web/server.py 起的子进程、以及 tests/ 都按
# `import academic_spider as spider` 用它，所以每一个搬走的名字都必须留在这里。
#
# 「只导出用得到的那几个」是个陷阱，而且是个会过好几关的陷阱：py_compile 过、
# import 过、大部分测试过，只有引用到漏掉的那个名字的测试才炸——实测漏了
# `_year_of` 和 `_CQVIP_SORT_SELECTOR` 时 22 条失败，ruff 的 F821 只报出 3 条，
# 剩下的（tests 里 `spider._bibtex_key` 这类）要跑完测试才现形。
from spider import __version__ as __version__  # noqa: F401 - re-exported for --version
from spider import runtime as runtime  # noqa: F401 - 活全局的归属模块
from spider.cnki import (  # noqa: F401 - 再导出，主程序是唯一入口
    CNKI_CITATION_TIMEOUT,
    CNKI_STABLE_TIMEOUT,
    _read_cnki_rows,
    apply_cnki_ranking,
    apply_cnki_search_type,
    download_cnki_rows,
    extract_cnki,
    wait_for_cnki_results,
)
from spider.download import (  # noqa: F401 - 再导出，主程序是唯一入口
    _DOWNLOAD_WALL_MARKERS,
    _HIDDEN_CONTROL_JS,
    _INTERNAL_TARGET_PREFIXES,
    _PAGE_LOAD_SCRIPT,
    _PAGE_MIN_HTML,
    _PAGE_PDF_SCRIPT,
    DEFAULT_PROXY_BYPASS,
    DETAIL_DOWNLOAD_SITES,
    SITE_DOWNLOAD_SELECTORS,
    _close_internal_targets,
    _close_page_target,
    _download_name_matches,
    _pdf_url_from_page,
    _point_downloads_at,
    browser_access_gate,
    browser_page_error,
    browser_session,
    cleanup_partial_downloads,
    close_detail_tabs,
    cnki_verification_present,
    dismiss_download_bar,
    download_pdf,
    download_wall,
    extract_pdf_text,
    hidden_download_control,
    host_bypassed,
    make_driver,
    open_background_tab,
    open_detail_and_click_pdf,
    proxy_bypass_from_args,
    system_proxy_server,
    wait_for_browser_pdf,
    wait_for_verification,
    wake,
    write_pdf_text,
)
from spider.exporter import (  # noqa: F401
    _EXPORT_COLUMNS,
    _EXPORT_STATUS_RANK,
    _YEAR_IN_TEXT,
    EXPORT_FORMATS,
    _bibtex_authors,
    _bibtex_entry,
    _bibtex_escape,
    _bibtex_key,
    _export_rank,
    _ris_entry,
    _year_of,
    collect_run_rows,
    export_existing,
    export_records,
)
from spider.fallback import (  # noqa: F401 - 再导出，主程序是唯一入口
    SEMANTIC_SCHOLAR_SEARCH_URL,
    _api_get,
    _api_session,
    _crossref_doi,
    _fetch_open_access_pdf,
    _open_access_pdf_url,
    _open_access_via_browser,
    _openalex_doi,
    driver_alive,
    expand_citations,
    open_access_download,
    openalex_recover,
    resolve_open_access,
)
from spider.parsers import (  # noqa: F401
    _CQVIP_AUTHOR_AFFIL,
    _CQVIP_CARD_JS,
    _CQVIP_DATE,
    _CQVIP_INDEX_MARKS,
    _CQVIP_JOURNAL,
    _CQVIP_SORT_SELECTOR,
    _CQVIP_TYPE,
    _WANFANG_CARDS_JS,
    _WANFANG_DATE,
    CQVIP_SORT_LABEL,
    WANFANG_DETAIL_BASE,
    WANFANG_SORT_LABEL,
    _cqvip_clean_authors,
    _cqvip_tags,
    _wanfang_count,
    _wanfang_detail_url,
    extract_cqvip,
    extract_structured_rows,
    extract_wanfang,
)
from spider.runtime import (  # noqa: F401 - 再导出，主程序是唯一入口
    _BROWSER_ERROR_CODE,
    _CJK_CHAR,
    _CLAIMED_TITLES,
    _DEBUG_DIR,
    _ERROR_PAGE_MAX_CHARS,
    _LAST_REQUEST_AT,
    _LATIN_CHAR,
    _NON_TITLE_TEXT,
    _OUTPUT_DOWNLOAD_LOCK,
    _PACE_LOCK,
    _PDF_OK_STATUSES,
    _PDF_URL_HINT,
    BROWSER_ERROR_MARKERS,
    CROSSREF_LOOKUP,
    GENERIC_RESULT_SELECTORS,
    MAX_AUTO_PAGES,
    MAX_CITATION_SEEDS,
    MAX_YEAR_FACETS,
    MIN_TITLE_SIMILARITY,
    OPENALEX_SEARCH,
    OPENALEX_SEARCH_SIZE,
    OPENALEX_WORK,
    SITE_ALIASES,
    SITE_CARD_FIELD_SELECTORS,
    SITE_PROFILES,
    SITE_RESULT_SELECTORS,
    SITES,
    SITES_WITHOUT_RESULT_ANCHORS,
    _chunks,
    _citation_number,
    _claim_key,
    _claim_title,
    _is_ui_text,
    _looks_like_pdf,
    _pdf_ok,
    _retry_after_seconds,
    _text_content,
    _title_matches,
    _title_tokens,
    already_downloaded,
    debug_dump,
    pace,
    safe_name,
)
from spider.slider import (  # noqa: F401 - 再导出，主程序是唯一入口
    _decode_data_image,
    estimate_slider_offset,
    is_local_lab_url,
    solve_cnki_slider,
    solve_local_lab,
)
from spider.util import LOG, canonical_url  # noqa: F401
from web.localization import configure_console_logging, console_text, message, print_message

try:
    import requests
except ImportError:
    requests = None

try:
    import pypdf
except ImportError:
    pypdf = None

# Python 3.11+ ships a TOML reader.  On anything older, --config reports that
# instead of pretending the option exists.
try:
    import tomllib
except ImportError:
    tomllib = None

# A local index of what every run has seen.  Optional on purpose: the spider
# must work when the module is absent or the database is unreadable, because
# the index is a cache and the PDFs are the product.
try:
    from spider import index as spider_index
except ImportError:
    spider_index = None

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

try:
    from selenium import webdriver
    from selenium.common.exceptions import StaleElementReferenceException, WebDriverException
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError:  # pragma: no cover - 只在没装 selenium 的环境里走到
    # 不在导入时 raise：导出、索引等不需要浏览器的功能要能正常运行。
    # make_driver() 在实际要启动浏览器时会检查 webdriver is None 并报清楚的错。
    class WebDriverException(Exception):  # type: ignore[no-redef]
        """占位：让 `except WebDriverException` 仍然是一句合法代码。"""

    By = Keys = ActionChains = WebDriverWait = None  # type: ignore[assignment]
    StaleElementReferenceException = WebDriverException  # type: ignore[assignment]
    webdriver = None


def _institutional_site(name: str) -> bool:
    candidate = name.lower().strip().rstrip(".")
    return candidate in {"web-of-science", "scopus", "wos"} or any(
        candidate == domain or candidate.endswith("." + domain)
        for domain in ("webofscience.com", "webofknowledge.com", "clarivate.com", "scopus.com")
    )


def selected_sites(names: str | None) -> list[tuple[str, str]]:
    if not names or names.strip().lower() == "all":
        return [(name, url) for name, url in SITES.items() if not _institutional_site(name)]
    result = []
    for name in (part.strip() for part in names.split(",")):
        host = urlparse(name).hostname if name.lower().startswith(("http://", "https://")) else ""
        if _institutional_site(name) or (host and _institutional_site(host)):
            raise SystemExit(console_text("机构订阅库已停用，请选择公开学术来源"))
        alias = SITE_ALIASES.get(name.lower().rstrip("/"))
        if alias:
            result.append((alias, SITES[alias]))
        elif name.startswith("http://") or name.startswith("https://"):
            # A full CNKI URL should still use the CNKI-specific extraction,
            # ranking, and PDF workflow rather than the generic link parser.
            host = (urlparse(name).hostname or "").lower()
            result.append((SITE_ALIASES.get(host, name), name))
        elif name in SITES:
            result.append((name, SITES[name]))
        else:
            choices = ", ".join(name for name in (*SITES, *SITE_ALIASES)
                                if not _institutional_site(name))
            raise SystemExit(console_text("未知站点: %s; 可选: %s", name, choices))
    return result


def quality_score(tags: str) -> int:
    weights = {"SCI": 100, "SSCI": 100, "EI": 90, "CSSCI": 80, "北大核心": 70, "核心": 60, "CSCD": 60}
    return max((weight for tag, weight in weights.items() if tag.lower() in tags.lower()), default=0)


# Wanfang result cards carry no anchors at all: the title is a span that the
# page turns into a click handler, and the record id lives in a hidden span.
# The detail URL therefore has to be rebuilt from that id
# (``periodical_dqwlxb202607001`` -> ``/periodical/dqwlxb202607001``).
def _fresh_idents(current, before) -> bool:
    """True once a site list renders a new, non-empty head after a control click.

    A sort or filter click briefly empties the list before the response lands,
    so ``current != before`` alone would accept that transient empty state and
    let the caller read the previous result set.
    """
    return bool(current) and tuple(current) != tuple(before or ())


# The repeating row titles that mark the head of a result list, used only for
# "did the page turn" checks.  Kept apart from SITE_RESULT_SELECTORS on purpose:
# that mapping points at whatever is extractable -- Wanfang's entries are card
# containers, not anchors -- while this one needs one element per result.  With a
# single container the comparison collapses the whole list into one string, and
# with no entry at all (CNKI, whose mapping is absent) it reads nothing at all,
# so the wait can never observe a change and every page turn times out.
SITE_HEAD_SELECTORS = {
    "cnki": ("#gridTable tbody tr td.name a", "#gridTable tbody tr td:nth-child(2) a"),
    "cqvip": ("a.title", ".search-result a"),
    "google-scholar": ("div.gs_ri h3 a", "h3.gs_rt a"),
    "pubmed": ("article.full-docsum a.docsum-title", "a.docsum-title"),
    "arxiv": ("li.arxiv-result p.title a", "li.arxiv-result a[href*='/abs/']"),
    "semantic-scholar": ("a[data-test-id='title-link']", "a[href*='/paper/']"),
}


def _result_head_idents(driver, site: str, count: int = 5) -> tuple:
    """Identify the head of a site's result list, for "did the page change" checks.

    A pager click re-renders the list asynchronously and leaves the previous
    cards in the DOM until the response lands, so comparing the head before and
    after is what separates a real page turn from a stale read.  Every selector
    is tried until one yields entries: a site whose precise anchor is absent from
    a particular template must still be observable through its other shape.
    """
    selectors = SITE_HEAD_SELECTORS.get(site) or SITE_RESULT_SELECTORS.get(site) or ()
    for selector in selectors:
        try:
            raw = driver.execute_script(
                "const sel = arguments[0], n = arguments[1];"
                "return Array.from(document.querySelectorAll(sel)).slice(0, n)"
                ".map(el => el.getAttribute('href') || (el.textContent || '').trim());",
                selector, count)
        except WebDriverException:
            continue
        if raw:
            return tuple(raw)
    return ()


# Each site draws its own pager and they share no class name: CNKI an
# <a id="PageNext"> reading 下一页, Wanfang a bare arrow <span class="next">,
# Google Scholar an <a id="pnnext">.  The site's own control is the only honest
# way to turn a page -- a constructed ?page=N URL skips the site's own state.
SITE_PAGE_SELECTORS = {
    "cnki": ("#PageNext", "a#Page_next_top"),
    "wanfang": (".bottom-pagination .next", ".pager.next"),
    "cqvip": (".btn-next", ".el-pagination .btn-next", "li.btn-next"),
    "google-scholar": ("a#pnnext", "button#pnnext"),
    "researchgate": ("button[aria-label='Next page']", "button[aria-label='下一页']"),
}

def next_page(driver, site: str, timeout: int = 15) -> bool:
    """Press the site's own "next page" control and wait for a fresh list.

    False means stop paging: the control is absent, disabled, or the list never
    changed.  Reporting the last case as success would re-read the same page and
    duplicate every row.
    """
    selectors = SITE_PAGE_SELECTORS.get(site)
    if not selectors:
        return False
    before = _result_head_idents(driver, site)
    for selector in selectors:
        for element in driver.find_elements(By.CSS_SELECTOR, selector):
            try:
                if not element.is_displayed():
                    continue
                if "disabled" in (element.get_attribute("class") or ""):
                    continue
                driver.execute_script("arguments[0].click();", element)
            except (StaleElementReferenceException, WebDriverException):
                continue
            try:
                WebDriverWait(driver, timeout, poll_frequency=0.2).until(
                    lambda d: _fresh_idents(_result_head_idents(d, site), before))
            except Exception:
                LOG.warning("[%s] 点击下一页后结果列表未刷新，停止翻页", site)
                return False
            return True
    return False


# Sites that filter by year through their own URL parameters.  Where one
# exists it is the native control and the server applies it before the page is
# rendered: cheaper and more reliable than clicking one year at a time.
SITE_YEAR_URL_PARAMS = {
    "google-scholar": (("as_ylo", "year_from"), ("as_yhi", "year_to")),
}


def apply_year_url(url: str, site: str, year_from: str, year_to: str) -> str:
    """Add the site's own date-range parameters to a search URL."""
    mapping = SITE_YEAR_URL_PARAMS.get(site)
    if not mapping:
        return url
    values = {"year_from": (year_from or "").strip(), "year_to": (year_to or "").strip()}
    extra = [(name, values[key]) for name, key in mapping if values.get(key)]
    if not extra:
        return url
    return f"{url}{'&' if '?' in url else '?'}{urlencode(extra)}"


SITE_YEAR_FACET_SELECTORS = {
    # Wanfang prints its years as plain spans inside the facet panel; CQVIP
    # uses Element-UI checkboxes.  CNKI's own year control was not found in the
    # rendered DOM, so it is deliberately absent rather than guessed.
    "wanfang": ("span.words",),
    "cqvip": ("label.el-checkbox",),
}

def _row_in_year_range(row: dict, year_from: str, year_to: str) -> bool:
    """Whether a result falls inside the requested publication years.

    A site exposes years as a list of checkboxes, not as a range control, and a
    wide range would mean one server round trip per year, so this is the filter
    that always applies.  A row with no readable year is kept -- dropping it
    would silently lose papers that simply did not print a date.
    """
    year = _year_of(row.get("date"))
    if not year:
        return True
    if year_from and year < year_from:
        return False
    if year_to and year > year_to:
        return False
    return True


def apply_year_facets(driver, site: str, year_from: str, year_to: str) -> list[str]:
    """Tick the site's own year boxes inside the requested range.

    Past a handful of boxes this stands down: each tick is a separate server
    query, while the local filter in ``_collect_rows`` produces the same result
    for free, and a run that clicks twenty years is slower and no more correct.
    """
    if not year_from and not year_to:
        return []
    selectors = SITE_YEAR_FACET_SELECTORS.get(site)
    if not selectors:
        return []
    targets = []
    for selector in selectors:
        for element in driver.find_elements(By.CSS_SELECTOR, selector):
            try:
                text = " ".join((element.text or "").split())
            except (StaleElementReferenceException, WebDriverException):
                continue
            if not re.fullmatch(r"(?:19|20)\d{2}", text):
                continue
            if (year_from and text < year_from) or (year_to and text > year_to):
                continue
            targets.append((text, element))
    if not targets:
        LOG.info("[%s] 未发现可点击的年份筛选项，改由本地按年份过滤", site)
        return []
    if len(targets) > MAX_YEAR_FACETS:
        LOG.info("[%s] 年份范围内有 %s 个筛选项，超过 %s 个上限，改由本地按年份过滤",
                 site, len(targets), MAX_YEAR_FACETS)
        return []
    applied: list[str] = []
    for text, element in sorted(targets, key=lambda item: item[0], reverse=True):
        before = _result_head_idents(driver, site)
        try:
            driver.execute_script("arguments[0].click();", element)
        except (StaleElementReferenceException, WebDriverException) as exc:
            LOG.warning("[%s] 年份筛选项「%s」点击失败: %s", site, text, exc)
            continue
        applied.append(text)
        try:
            WebDriverWait(driver, 12, poll_frequency=0.2).until(
                lambda d: _fresh_idents(_result_head_idents(d, site), before))
        except Exception:
            LOG.warning("[%s] 勾选年份「%s」后结果列表未在超时内刷新", site, text)
    if applied:
        LOG.info("[%s] 已勾选年份筛选: %s", site, ", ".join(applied))
    return applied


def _collect_rows(driver, site: str, args) -> list[dict]:
    """Read result cards, turning the site's own pages until the limit is met.

    Without this every site contributed only its first page -- ten cards on
    Google Scholar, twenty on CNKI -- so a larger --limit came back short with no
    error at all.  Rows are deduplicated by URL, because a site's pager can
    repeat a card across a page boundary.
    """
    wanted = args.limit * 3 if site == "cnki" else args.limit
    year_from = str(getattr(args, "year_from", "") or "").strip()
    year_to = str(getattr(args, "year_to", "") or "").strip()
    dropped = 0
    configured = getattr(args, "pages", 0)
    try:
        configured = int(configured)
    except (TypeError, ValueError):
        configured = 0
    page_budget = configured if configured > 0 else MAX_AUTO_PAGES
    result_timeout = max(1, int(getattr(args, "result_timeout", 12)))
    rows: list[dict] = []
    seen: set[str] = set()
    for page in range(page_budget):
        if page:
            # CNKI rebuilds a whole result table per page, so its page turn is
            # the slowest of the sites and needs a longer window than the rest.
            pace(site)
            if not next_page(driver, site, timeout=30 if site == "cnki" else 15):
                break
            if site == "cnki":
                wait_for_cnki_results(driver, timeout=max(10, args.verify_timeout // 12))
            else:
                wait_for_site_results(
                    driver, site, timeout=result_timeout,
                    require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
        for row in extract(driver, site, wanted):
            if not _row_in_year_range(row, year_from, year_to):
                dropped += 1
                continue
            key = canonical_url(row.get("url") or row.get("title") or "")
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append(row)
            if len(rows) >= wanted:
                break
        if len(rows) >= wanted:
            break
        if page + 1 < page_budget:
            LOG.info("[%s] 已读取 %s/%s 条，继续翻页", site, len(rows), wanted)
    if dropped:
        LOG.info("[%s] 年份过滤（%s - %s）跳过 %s 条", site,
                 year_from or "不限", year_to or "不限", dropped)
    if page_budget > 1 and len(rows) < wanted:
        LOG.info("[%s] 翻页结束，共读取 %s/%s 条（站点没有更多结果）", site, len(rows), wanted)
    return rows


def _cqvip_head_idents(driver, count: int = 5) -> tuple:
    """Identify the current head of the CQVIP result list."""
    try:
        raw = driver.execute_script(
            "return Array.from(document.querySelectorAll('.content-arrange .item a.title'))"
            f".slice(0, {count}).map(el => (el.getAttribute('href') || ''));"
        )
    except WebDriverException:
        return ()
    return tuple(raw or ())


def apply_cqvip_ranking(driver, label: str = CQVIP_SORT_LABEL) -> bool:
    """Sort CQVIP results by citation count with the site's own control.

    CQVIP marks the active option with ``activeCondition`` on the same
    ``.conditionCss`` spans it exposes for 相关度/时效性/被引量.
    """
    try:
        WebDriverWait(driver, 8, poll_frequency=0.1).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, _CQVIP_SORT_SELECTOR)
        )
    except Exception:
        LOG.warning("维普排序控件未出现，沿用默认相关度排序")
        return False
    for item in driver.find_elements(By.CSS_SELECTOR, _CQVIP_SORT_SELECTOR):
        try:
            text = " ".join((item.text or "").split())
        except (StaleElementReferenceException, WebDriverException):
            continue
        if text != label:
            continue
        before = _cqvip_head_idents(driver)
        try:
            driver.execute_script("arguments[0].click();", item)
        except WebDriverException as exc:
            LOG.warning("维普%s排序点击失败: %s", label, exc)
            return False
        # CQVIP swaps the list from a server response while the previous cards
        # are still in the DOM, so a presence check would read the old order.
        #
        # 成功日志必须打在下面这次等待**之后**。原来它写在等待之前，于是
        # 「已切换到被引量排序」和「结果列表未在超时内刷新」会同时出现在日志里
        # ——和 apply_wanfang_facets 那个「勾选超时」+「已应用筛选」是同一个反模式。
        # 万方那条路一直是对的（等完再报），维普这条漏了。
        try:
            WebDriverWait(driver, 12, poll_frequency=0.2).until(
                lambda d: _fresh_idents(_cqvip_head_idents(d), before)
            )
        except Exception:
            LOG.warning("维普%s排序后结果列表未在超时内刷新，可能读到旧顺序", label)
            return False
        LOG.info("维普结果已切换到%s排序", label)
        return True
    LOG.warning("未找到维普%s排序控件", label)
    return False


def _wanfang_head_idents(driver, count: int = 5) -> tuple:
    """Identify the current head of the Wanfang result list."""
    try:
        raw = driver.execute_script(
            "return Array.from(document.querySelectorAll('.normal-list .title-id-hidden'))"
            f".slice(0, {count}).map(el => el.textContent.trim());"
        )
    except WebDriverException:
        return ()
    return tuple(raw or ())


WANFANG_FACET_TARGETS = ("有全文", "期刊论文")

_WANFANG_FACET_LABELS_JS = r"""
return Array.from(document.querySelectorAll('.wf-facet-box .normallabel .words'))
  .map(el => (el.textContent || '').trim());
"""

_WANFANG_FACET_CLICK_JS = r"""
const label = arguments[0];
for (const item of Array.from(document.querySelectorAll('.wf-facet-box .normallabel'))) {
  const words = (item.querySelector('.words') || {}).textContent || '';
  if (words.trim() !== label) continue;
  const host = item.closest('label');
  const input = host ? host.querySelector('input[type=checkbox]') : null;
  if (!input) continue;
  if (!input.checked) host.click();
  return true;
}
return false;
"""


def _wanfang_facet_labels(driver) -> list[str]:
    try:
        return driver.execute_script(_WANFANG_FACET_LABELS_JS) or []
    except WebDriverException:
        return []


_WANFANG_TOTAL_JS = r"""
const el = document.querySelector('.total-number') || document.querySelector('.total');
return el ? (el.innerText || '').trim() : '';
"""

_WANFANG_SUBMIT_JS = r"""
const btn = document.querySelector('#floatBox .fixed-btn-submit');
if (!btn) return false;
btn.click();
return true;
"""


def _wanfang_total(driver) -> str:
    """Read the count Wanfang prints for the current result set."""
    try:
        return (driver.execute_script(_WANFANG_TOTAL_JS) or "").strip()
    except WebDriverException:
        return ""


def _wanfang_facets_settled(driver, before_total: str, before_head: tuple) -> bool:
    """Decide whether a submitted facet has landed.

    The result total is the honest signal -- ticking 有全文 takes Wanfang from
    1,328,977 to 973,067, a number the site prints itself. The head of the list
    is only a fallback for a page whose counter could not be read.
    """
    total = _wanfang_total(driver)
    if before_total and total:
        return total != before_total
    return _fresh_idents(_wanfang_head_idents(driver), before_head)


def apply_wanfang_facets(driver, labels=WANFANG_FACET_TARGETS) -> list[str]:
    """Apply Wanfang's own facet checkboxes.

    Wanfang renders part of its seven facet panels collapsed with no option
    markup in the DOM at all, so every panel is opened before its options are
    read; the option itself is an iView checkbox whose ``label`` owns the
    click handler.

    Ticking is only a staged choice. The panel grows a ``确定 (N)`` button in
    ``#floatBox`` and the result set does not move until it is clicked, so the
    labels are collected first and submitted once -- waiting after each tick
    can only ever time out.
    """
    try:
        WebDriverWait(driver, 8, poll_frequency=0.1).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, ".wf-facet-box")
        )
    except Exception:
        LOG.warning("万方筛选面板未出现，跳过筛选")
        return []
    # The count is what proves a facet landed, and it renders later than the
    # cards do. Reading it too early loses the baseline and leaves the (still
    # loading) head of the list as the only signal -- which moves on its own.
    try:
        WebDriverWait(driver, 12, poll_frequency=0.2).until(lambda d: _wanfang_total(d))
    except Exception:
        LOG.warning("万方结果计数未出现，无法确认筛选是否生效，跳过筛选")
        return []
    before_total = _wanfang_total(driver)
    before_head = _wanfang_head_idents(driver)
    ticked: list[str] = []
    opened = False
    for label in labels:
        if label not in _wanfang_facet_labels(driver):
            if not opened:
                for arrow in driver.find_elements(By.CSS_SELECTOR, ".facet-arrow.arrow-down"):
                    try:
                        driver.execute_script("arguments[0].click();", arrow)
                    except WebDriverException:
                        continue
                opened = True
            try:
                WebDriverWait(driver, 5, poll_frequency=0.2).until(
                    lambda d: label in _wanfang_facet_labels(d)
                )
            except Exception:
                LOG.warning("万方筛选项「%s」未找到，跳过", label)
                continue
        try:
            hit = driver.execute_script(_WANFANG_FACET_CLICK_JS, label)
        except WebDriverException as exc:
            LOG.warning("万方筛选项「%s」点击失败: %s", label, exc)
            continue
        if hit:
            ticked.append(label)
    if not ticked:
        return []
    # The footer is rendered reactively once something is ticked, so it is not
    # in the DOM at the moment the last box was clicked.
    try:
        WebDriverWait(driver, 8, poll_frequency=0.2).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "#floatBox .fixed-btn-submit")
        )
    except Exception:
        LOG.warning("万方筛选「确定」按钮未出现，未提交: %s", ", ".join(ticked))
        return []
    try:
        submitted = driver.execute_script(_WANFANG_SUBMIT_JS)
    except WebDriverException as exc:
        LOG.warning("万方筛选提交失败: %s", exc)
        return []
    if not submitted:
        LOG.warning("万方筛选面板未出现「确定」按钮，未提交: %s", ", ".join(ticked))
        return []
    try:
        WebDriverWait(driver, 15, poll_frequency=0.2).until(
            lambda d: _wanfang_facets_settled(d, before_total, before_head)
        )
    except Exception:
        LOG.warning("万方已提交筛选但结果集未变化，无法确认生效: %s", ", ".join(ticked))
        return []
    LOG.info("万方已应用筛选: %s（结果 %s → %s）",
             ", ".join(ticked), before_total or "?", _wanfang_total(driver) or "?")
    return ticked


def apply_wanfang_ranking(driver, label: str = WANFANG_SORT_LABEL) -> bool:
    """Sort Wanfang results with the site's own sort control.

    Wanfang marks the active option by adding ``down`` to the ``.sort-item``
    and drives the click through a Vue handler, so a script click is the
    reliable route; the panel also repeats the label in the facet area, which
    is why the selector stays scoped to ``.sort-area``.
    """
    selector = ".sort-area .sort-item"
    try:
        WebDriverWait(driver, 8, poll_frequency=0.1).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, selector)
        )
    except Exception:
        LOG.warning("万方排序控件未出现，沿用默认相关度排序")
        return False
    for item in driver.find_elements(By.CSS_SELECTOR, selector):
        try:
            text = " ".join((item.text or "").split())
        except (StaleElementReferenceException, WebDriverException):
            continue
        if text != label:
            continue
        before = _wanfang_head_idents(driver)
        try:
            driver.execute_script("arguments[0].click();", item)
        except WebDriverException as exc:
            LOG.warning("万方%s排序点击失败: %s", label, exc)
            return False
        # Wanfang re-renders the list from a server response and leaves the
        # previous cards in the DOM until it lands, so a presence check would
        # happily read the old order; wait for the head of the list to change.
        try:
            WebDriverWait(driver, 12, poll_frequency=0.2).until(
                lambda d: _fresh_idents(_wanfang_head_idents(d), before)
            )
        except Exception:
            LOG.warning("万方%s排序后结果列表未在超时内刷新，可能读到旧顺序", label)
            return False
        LOG.info("万方结果已切换到%s排序", label)
        return True
    LOG.warning("未找到万方%s排序控件", label)
    return False


def submit_search_form(driver, site: str, keyword: str, timeout: int = 40) -> bool:
    """Run a site's own search box when its URL template carries no query.

    Web of Science keeps the query inside a server session and publishes only
    a search form, so ``SITES`` cannot express the search as a URL. Typing into
    the real control keeps the site's own routing, facets, and session intact.
    """
    if Keys is None:
        return False
    # page_load_strategy="none" means get() returns before the page exists, and
    # this is the one site whose whole search lives in a rendered form: looking
    # for the box immediately found nothing and reported "页面未提供可用的搜索框"
    # for a page that had not been drawn yet (the same page renders 207,252
    # characters given time).  The form gets its own wait; a block or error page
    # is checked first so a WAF answer does not burn that whole wait.
    #
    # 40 seconds rather than 20: this wait is an upper bound on a first paint the
    # page itself controls, and it was measured straddling 20 -- one run
    # submitted the query, the next found no box at all with nothing else
    # changed.  A generous bound costs nothing when the box does appear.
    error = browser_page_error(driver)
    if error:
        LOG.warning("[%s] 浏览器未能加载目标站点（%s），无法提交关键词；"
                    "如果是 VPN/代理，请检查节点是否可用", site, error)
        return False
    # A gate is checked here too, and not only before the result wait: WoS
    # answered with its Clarivate login page, there is no search box on it, and
    # the form wait then spent its whole 40-second budget looking for one.  The
    # run measured 49 seconds for a site that had already said "sign in" at
    # second 44 of that.  Naming the gate here costs one DOM read and saves the
    # wait; the result wait still runs afterwards and classifies it again.
    gate = browser_access_gate(driver, site)
    if gate:
        LOG.warning("[%s] 当前页面被识别为 %s，跳过搜索框提交（请使用 --headed/--attach 完成登录）",
                    site, gate)
        return False
    selector = ("input[type='search'],input[type='text'],input:not([type]),"
                "textarea[role='searchbox']")

    def find_box(current_driver):
        try:
            boxes = current_driver.find_elements(By.CSS_SELECTOR, selector)
        except WebDriverException:
            return False
        for element in boxes:
            try:
                if element.is_displayed() and element.is_enabled():
                    return element
            except WebDriverException:
                continue
        # No box yet.  The gate check at the top of this function reads a page
        # that has not been drawn -- page_load_strategy="none" returns from get()
        # before the DOM exists -- so a login wall passes it with an empty body
        # and this wait then burns its whole 40 seconds looking for a search box
        # that was never going to appear.  WoS measured exactly that: 44 seconds
        # before "提交搜索后页面地址未变化", with the Clarivate login page the
        # whole time.  Classifying the settled page here ends the wait.
        try:
            ready = current_driver.execute_script("return document.readyState")
        except WebDriverException:
            return False
        if ready in {"interactive", "complete"} and browser_access_gate(current_driver, site):
            raise _SiteUnreachable(site)
        return False

    try:
        target = WebDriverWait(driver, timeout, poll_frequency=0.2).until(find_box)
    except Exception:
        target = None
    if target is None:
        # "页面未提供可用的搜索框" alone reads as "the site redesigned itself",
        # when the likelier cause is a page that never finished loading.  Report
        # the drawn size so the two can be told apart from the log alone.
        try:
            length = driver.execute_script(
                "return document.documentElement.outerHTML.length") or 0
        except Exception:  # a stub driver without the method must not break this
            length = 0
        LOG.warning("[%s] 页面未提供可用的搜索框（已渲染 %s 字符），无法提交关键词",
                    site, length)
        return False
    before = driver.current_url
    try:
        target.clear()
        target.send_keys(keyword)
        target.send_keys(Keys.ENTER)
    except WebDriverException as exc:
        LOG.warning("[%s] 搜索框提交失败: %s", site, exc)
        return False
    try:
        WebDriverWait(driver, timeout, poll_frequency=0.2).until(
            lambda d: d.current_url != before
        )
    except Exception:
        LOG.warning("[%s] 提交搜索后页面地址未变化，可能在等待登录或验证", site)
        return False
    LOG.info("[%s] 已通过站点自带搜索框提交关键词", site)
    return True


class _SiteUnreachable(Exception):
    """Ends a result wait at once when the browser never reached the site."""


class _BrowserQueryError(RuntimeError):
    """The browser could not complete the requested search."""


def wait_for_site_results(driver, site: str, timeout: int = 12, require_href: bool = True) -> bool:
    """Wait for a dynamically rendered site's result links before parsing.

    A browser network error page finishes loading like any other page, so the
    settle branch below used to call it a hit: the caller then extracted nothing
    and reported the site as not matching the title, while the site had never
    been reached (measured against Google Scholar behind a dead proxy --
    ``ERR_CONNECTION_TIMED_OUT`` was reported as "no title matched").

    A login wall settles the same way, and it is the same mistake: measured
    with a profile that was not signed in, scopus stops at
    ``id.elsevier.com/.../authorization.oauth2`` ("输入您的电子邮箱以继续访问
    Scopus") and web-of-science at ``access.clarivate.com/login``
    ("登录以继续使用 Web of Science").  Both report ``readyState: complete``,
    neither has a single result link, and both were called hit -- so the caller
    spent the whole timeout and then blamed the site for having no results.
    """
    selectors = SITE_RESULT_SELECTORS.get(site, GENERIC_RESULT_SELECTORS)
    started = time.monotonic()

    def has_results(current_driver):
        if browser_page_error(current_driver):
            raise _SiteUnreachable(site)
        for selector in selectors:
            try:
                for element in current_driver.find_elements(By.CSS_SELECTOR, selector):
                    href = (element.get_attribute("href") or "").strip()
                    text = (element.text or "").strip()
                    if text and (href or not require_href):
                        return True
            except WebDriverException:
                continue
        # Keep a short settle period for sites that render an empty result or
        # an access-denied page; this avoids reporting zero before the DOM is
        # ready without adding the full timeout to every site.
        try:
            ready = current_driver.execute_script("return document.readyState")
        except WebDriverException:
            ready = ""
        if ready not in {"interactive", "complete"} or time.monotonic() - started < min(2, timeout):
            return False
        # The page has settled and no result link matched -- which is exactly
        # what a login wall looks like.  Checking the gate only here keeps it to
        # one call per wait instead of one per poll.
        if browser_access_gate(current_driver, site):
            raise _SiteUnreachable(site)
        return True

    try:
        WebDriverWait(driver, timeout, poll_frequency=0.1).until(has_results)
        return True
    except Exception:
        return False


def _arxiv_date_clause(year_from: str, year_to: str) -> str:
    """arXiv's own date filter, in its query syntax.

    ``submittedDate`` takes a YYYYMMDDHHMM range, so an open end is filled with
    the earliest or latest stamp the field can express rather than dropped:
    ``all:kw AND submittedDate:[202001010000 TO ...]`` is the site's native way
    to say "from 2020 on", and it filters before the result set is built.
    """
    if not year_from and not year_to:
        return ""
    start = f"{year_from}01010000" if year_from else "199101010000"
    end = f"{year_to}12312359" if year_to else "299912312359"
    return f" AND submittedDate:[{start} TO {end}]"


class _ApiQueryError(RuntimeError):
    """The API did not return a usable response."""


def _parse_arxiv_rows(keyword: str, limit: int, year_from: str = "", year_to: str = "",
                      *, title_only: bool = False, quick: bool = False) -> list[dict]:
    session = _api_session()
    if session is None:
        raise _ApiQueryError("缺少 requests 依赖")
    term = " ".join(keyword.replace('"', " ").replace("\\", " ").split())
    query = (f'ti:"{term}"' if title_only else f"all:{keyword}") + _arxiv_date_clause(year_from, year_to)
    try:
        response = _api_get(
            session,
            "https://export.arxiv.org/api/query",
            params={"search_query": query, "start": 0, "max_results": limit,
                    "sortBy": "relevance", "sortOrder": "descending"},
            **({"timeout": 8, "attempts": 1} if quick else {"timeout": 20}),
        )
        root = ET.fromstring(response.text)
    except (OSError, ValueError, ET.ParseError, requests.RequestException) as exc:
        raise _ApiQueryError(str(exc)) from exc
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    rows = []
    for entry in root.findall("a:entry", ns):
        title = _text_content(entry.find("a:title", ns))
        url = _text_content(entry.find("a:id", ns))
        if not title or not url:
            continue
        author_names = [
            _text_content(node.find("a:name", ns))
            for node in entry.findall("a:author", ns)
            if node.find("a:name", ns) is not None
        ]
        pdf_url = ""
        for link in entry.findall("a:link", ns):
            if link.attrib.get("title") == "pdf" or link.attrib.get("type") == "application/pdf":
                pdf_url = link.attrib.get("href", "")
                break
        identifier = re.sub(r"v\d+$", "", urlparse(url).path.removeprefix("/abs/"))
        doi = (f"https://doi.org/10.48550/arXiv.{identifier}"
               if re.fullmatch(r"\d{4}\.\d{4,5}", identifier) else "")
        publication_doi = _text_content(entry.find("arxiv:doi", ns))
        rows.append({
            "site": "arxiv", "title": title, "url": url,
            "authors": ", ".join(author_names), "author_names": author_names,
            "doi": doi, "type": "preprint",
            "related_dois": [publication_doi] if publication_doi else [],
            "date": _text_content(entry.find("a:published", ns))[:10],
            "abstract": _text_content(entry.find("a:summary", ns)),
            "citation_count": 0, "quality_tags": "arXiv",
            "pdf_url": pdf_url or url.replace("/abs/", "/pdf/") + ".pdf",
            "status": "found", "source": "arxiv-api", "query": keyword,
        })
    return rows[:limit]


def _pubmed_search_params(keyword: str, limit: int, year_from: str, year_to: str) -> dict:
    """PubMed's own date filter.

    ``datetype=pdat`` is the publication date, which is what a reader means by
    "papers from 2020"; the default would filter on the entry date and return
    old papers newly indexed.
    """
    params = {"db": "pubmed", "term": keyword, "retmode": "json", "retmax": limit}
    if year_from or year_to:
        params.update({"datetype": "pdat",
                       "mindate": year_from or "1900", "maxdate": year_to or "3000"})
    return params


def _parse_pubmed_rows(keyword: str, limit: int, year_from: str = "", year_to: str = "") -> list[dict]:
    session = _api_session()
    if session is None:
        raise _ApiQueryError("缺少 requests 依赖")
    try:
        search = _api_get(
            session,
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
            params=_pubmed_search_params(keyword, limit, year_from, year_to),
            timeout=20,
        )
        ids = search.json().get("esearchresult", {}).get("idlist", [])
        if not ids:
            return []
        details = _api_get(
            session,
            "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi",
            params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"},
            timeout=20,
        )
        root = ET.fromstring(details.text)
    except (OSError, ValueError, ET.ParseError, requests.RequestException) as exc:
        raise _ApiQueryError(str(exc)) from exc
    rows = []
    for article in root.findall(".//PubmedArticle"):
        citation = article.find("MedlineCitation")
        medline_article = citation.find("Article") if citation is not None else None
        if medline_article is None:
            continue
        pmid = _text_content(citation.find("PMID")) if citation is not None else ""
        title = _text_content(medline_article.find("ArticleTitle"))
        if not pmid or not title:
            continue
        author_names = []
        for author in medline_article.findall("AuthorList/Author"):
            name = " ".join(filter(None, [
                _text_content(author.find("ForeName")),
                _text_content(author.find("LastName")),
                _text_content(author.find("CollectiveName")),
            ])).strip()
            if name:
                author_names.append(name)
        abstract_parts = []
        for node in medline_article.findall("Abstract/AbstractText"):
            label = node.attrib.get("Label", "")
            text = _text_content(node)
            abstract_parts.append(f"{label}: {text}" if label else text)
        pub_date = medline_article.find("Journal/JournalIssue/PubDate")
        date = _text_content(pub_date)
        pmcid, doi = "", ""
        for article_id in article.findall("PubmedData/ArticleIdList/ArticleId"):
            kind = article_id.attrib.get("IdType", "").lower()
            if kind == "pmc":
                pmcid = _text_content(article_id)
            elif kind == "doi":
                doi = _text_content(article_id)
        pdf_url = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/pdf/" if pmcid else ""
        rows.append({
            "site": "pubmed", "title": title,
            "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
            "authors": ", ".join(author_names), "author_names": author_names, "date": date,
            "type": "article",
            "abstract": " ".join(abstract_parts), "citation_count": 0,
            "doi": doi, "quality_tags": "PubMed" + (f", DOI:{doi}" if doi else ""),
            "pdf_url": pdf_url, "status": "found", "source": "pubmed-eutils",
            "query": keyword,
        })
    return rows[:limit]


def _semantic_scholar_params(keyword: str, limit: int, year_from: str, year_to: str,
                             fields: str) -> dict:
    """Semantic Scholar's own year range, as ``year=2020-2025``.

    An empty side is written as an open end (``2020-`` / ``-2020``) rather than
    omitted, because that is the syntax this API documents for a half range.
    """
    params = {"query": keyword, "limit": limit, "fields": fields}
    if year_from or year_to:
        params["year"] = f"{year_from}-{year_to}"
    return params


def _parse_semantic_scholar_rows(keyword: str, limit: int,
                                 year_from: str = "", year_to: str = "") -> list[dict]:
    session = _api_session()
    if session is None:
        raise _ApiQueryError("缺少 requests 依赖")
    fields = "title,authors,year,publicationDate,abstract,citationCount,venue,url,openAccessPdf,externalIds"
    try:
        response = _api_get(
            session,
            SEMANTIC_SCHOLAR_SEARCH_URL,
            params=_semantic_scholar_params(keyword, limit, year_from, year_to, fields),
            timeout=20,
        )
        data = response.json().get("data", [])
    except (OSError, ValueError, requests.RequestException) as exc:
        raise _ApiQueryError(str(exc)) from exc
    rows = []
    for item in data:
        title = " ".join((item.get("title") or "").split())
        url = item.get("url") or ""
        if not title or not url:
            continue
        authors = ", ".join(
            author.get("name", "") for author in item.get("authors") or [] if author.get("name")
        )
        oa = item.get("openAccessPdf") or {}
        rows.append({
            "site": "semantic-scholar", "title": title, "url": url,
            "authors": authors, "date": item.get("publicationDate") or str(item.get("year") or ""),
            "abstract": " ".join((item.get("abstract") or "").split()),
            "citation_count": int(item.get("citationCount") or 0),
            "quality_tags": ", ".join(filter(None, [item.get("venue"), "Semantic Scholar"])),
            "pdf_url": oa.get("url", ""), "status": "found",
            "source": "semantic-scholar-api", "query": keyword,
        })
    return rows[:limit]


API_PARSERS = {
    "arxiv": _parse_arxiv_rows,
    "pubmed": _parse_pubmed_rows,
    "semantic-scholar": _parse_semantic_scholar_rows,
}


def api_search(site: str, keyword: str, limit: int,
               year_from: str = "", year_to: str = "", *,
               title_only: bool = False, quick: bool = False) -> list[dict]:
    parser = API_PARSERS.get(site)
    if not parser:
        return []
    options = {"title_only": True} if title_only and site == "arxiv" else {}
    if quick and site == "arxiv":
        options["quick"] = True
    rows = parser(keyword, limit, year_from, year_to, **options)
    if rows:
        LOG.info("[%s] API 读取到 %s 条结构化结果", site, len(rows))
    return rows


def persist_rows(rows: list[dict], output: Path, site: str, keyword: str, filename: str = "results.jsonl") -> None:
    """Append normalized metadata so every site's non-PDF fields are retained."""
    if not rows or not filename:
        return
    target = output / filename
    try:
        with target.open("a", encoding="utf-8") as handle:
            for row in rows:
                # Underscore-prefixed keys are this run's scratch state (which
                # recovery already tried), not metadata about the paper.
                record = {"site": site, "query": keyword,
                          **{key: value for key, value in row.items()
                             if not key.startswith("_")}}
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as exc:
        LOG.warning("元数据写入失败 [%s]: %s", site, exc)


UNFINISHED_FILE = "unfinished.jsonl"


def record_outcomes(rows: list[dict], output: Path, site: str, keyword: str,
                    filename: str = UNFINISHED_FILE) -> int:
    """Write down the papers this run did not get, and why.

    ``results.jsonl`` is written before any download and only says what a site
    *offered* (status=found), so a run that fetched nothing and a run that
    fetched everything leave the same record there.  This file is written after
    the downloads and keeps the final status of every paper still missing; a PDF
    already on disk counts as had, so re-runs stay quiet instead of piling up.
    """
    missing = [row for row in rows if row.get("title") and not _pdf_ok(row)]
    # Record every candidate, not only the missing ones: "have I seen this
    # paper" is a question about what a site offered, and the unfinished list
    # alone would answer it wrongly for everything that was fetched.
    index_rows(rows, site)
    if not missing:
        return 0
    target = output / filename
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            for row in missing:
                record = {key: value for key, value in row.items()
                          if not key.startswith("_")}
                record.update({"site": site, "query": keyword,
                               "status": row.get("status", "found")})
                handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as exc:
        LOG.warning("未完成清单写入失败 [%s]: %s", site, exc)
        return 0
    LOG.info("[%s] 未取得全文 %s 篇，已记入 %s", site, len(missing), target.name)
    return len(missing)


# --- local index ---------------------------------------------------------
#
# One row per paper ever seen, so a later run can tell "already fetched" from
# "new", and one row per site per keyword, so the fallback order can be sorted
# by what actually works.  ``INDEX_PATH`` stays None unless --index is passed,
# which keeps the default run exactly as it was.
INDEX_PATH = None
_INDEX_LOCK = threading.Lock()


def index_rows(rows, site: str) -> int:
    """Record this site's rows in the local index; never fail the crawl."""
    if not rows or INDEX_PATH is None or spider_index is None:
        return 0
    with _INDEX_LOCK:
        conn = spider_index.connect(INDEX_PATH)
        if conn is None:
            return 0
        try:
            return spider_index.record_papers(conn, rows, site)
        finally:
            conn.close()


def index_seen(rows, site: str) -> int:
    """Record metadata-only rows without pretending a download was attempted.

    ``--no-pdf`` asks the site what it has and stops there.  Those titles were
    still *seen*, so a later ``--skip-seen`` run has to know about them -- but
    they say nothing about whether a PDF is obtainable, so they must not count
    as failed downloads in the fallback success rates, and they must not
    overwrite a status an earlier download run already established.
    """
    if not rows or INDEX_PATH is None or spider_index is None:
        return 0
    with _INDEX_LOCK:
        conn = spider_index.connect(INDEX_PATH)
        if conn is None:
            return 0
        try:
            return spider_index.record_seen(conn, rows, site)
        finally:
            conn.close()


def index_site_run(site: str, keyword: str, started_at: str, seconds: float,
                   candidates: int, downloaded: int, unfinished: int) -> None:
    """Record one site/keyword outcome for the success-rate ordering."""
    if INDEX_PATH is None or spider_index is None:
        return
    with _INDEX_LOCK:
        conn = spider_index.connect(INDEX_PATH)
        if conn is None:
            return
        try:
            spider_index.record_site_run(conn, site, keyword, started_at,
                                         seconds, candidates, downloaded,
                                         unfinished)
        finally:
            conn.close()


def known_fingerprints() -> set[str]:
    """Titles an earlier run already saw, for --skip-seen."""
    if INDEX_PATH is None or spider_index is None:
        return set()
    conn = spider_index.connect(INDEX_PATH)
    if conn is None:
        return set()
    try:
        return spider_index.seen_fingerprints(conn)
    finally:
        conn.close()


def _skip_seen_rows(rows: list[dict], site: str) -> list[dict]:
    """Drop rows an earlier indexed run already recorded, for --skip-seen.

    Applied after collection so the site's own paging and ranking are untouched;
    the skipped rows simply are not downloaded a second time.  Without an index
    (or without the module) nothing is skipped and nothing fails -- an optional
    feature must not turn a working run into a broken one.

    Both the API branch and the browser branch call this: leaving the API sites
    out made --skip-seen silently do nothing for arxiv, pubmed and
    semantic-scholar, which is worse than not offering it.
    """
    if not rows or spider_index is None:
        return rows
    seen = known_fingerprints()
    if not seen:
        return rows
    kept = [row for row in rows
            if spider_index.fingerprint(row.get("title", "")) not in seen]
    if len(kept) != len(rows):
        LOG.info("[%s] 增量模式：跳过 %s 篇索引里已有的论文",
                 site, len(rows) - len(kept))
    return kept


# Google Scholar packs authors, year and venue into one .gs_a line shaped like
# "史忠植， 师昌绪 - 1998 - ecsponline.com"; the card has nowhere else to read
# them from, so the split happens here instead of in the card selectors.
_SCHOLAR_META_SEPARATOR = re.compile(r"\s+-\s+")
_SCHOLAR_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


# What a row's status says about the paper being safely on disk.  The export
# keeps one row per paper and wants the row whose download actually worked,
# because that row carries the path of a PDF the reader can open.
def _refine_scholar_metadata(data: dict) -> dict:
    """Split .gs_a into authors, a bare year and the source line."""
    parts = [part.strip() for part in _SCHOLAR_META_SEPARATOR.split(data.get("authors") or "")
             if part.strip()]
    if len(parts) < 2:
        return data
    data["authors"] = parts[0]
    remainder = " - ".join(parts[1:-1]) if len(parts) > 2 else parts[1]
    year = _SCHOLAR_YEAR.search(remainder)
    data["date"] = year.group(0) if year else ""
    source = _SCHOLAR_YEAR.sub("", remainder).strip(" ,、;:-")
    if source:
        data["quality_tags"] = source
    return data


def _card_metadata(driver, link, site: str) -> dict:
    """Read common fields from the result card containing a title link."""
    try:
        data = driver.execute_script(
            """
            const link = arguments[0], site = arguments[1], custom = arguments[2] || {};
            const card = link.closest('article,li,.result-item,.search-result,.search-result-item,' +
              '.gs_ri,.docsum-content,.arxiv-result,[data-test-id="paper-tile"],' +
              '[data-test-id="search-result"],.flex-row,' +
              '.nova-legacy-o-stack__item') || link.parentElement;
            if (!card) return {};
            const text = el => (el?.innerText || el?.textContent || '').replace(/\\s+/g, ' ').trim();
            const first = selectors => {
              for (const selector of selectors) {
                const node = card.querySelector(selector);
                if (node && text(node)) return text(node);
              }
              return '';
            };
            const href = node => node ? (node.href || node.getAttribute('data-url') || '') : '';
            const pdf = card.querySelector('a[href*=".pdf"],a[href*="download"],a[data-url*=".pdf"]');
            const author = first([...(custom.authors || []),
              '.gs_a','.authors','.author','.authors-list','[class*="author"]',
              '[data-test-id*="author"]','[data-ta*="author"]'
            ]);
            const date = first([...(custom.date || []),
              '.date','.year','.publication-date','.docsum-journal-citation',
              '[class*="date"]','[class*="year"]','[data-test-id*="date"]'
            ]);
            const abstract = first([...(custom.abstract || []),
              '.gs_rs','.abstract','.snippet','.summary','.docsum-snippet',
              '[class*="abstract"]','[class*="summary"]','[data-test-id*="abstract"]'
            ]);
            const citation = first([...(custom.citation || []),
              '.gs_fl','[class*="citation"]','[data-test-id*="citation"]',
              '[data-ta*="citation"]'
            ]);
            const tags = first([...(custom.quality_tags || []),
              '.tags','.keywords','.source','.journal','.venue','[class*="tag"]',
              '[data-test-id*="venue"]'
            ]);
            return {authors: author, date, abstract, citation, quality_tags: tags,
                    pdf_url: href(pdf)};
            """,
            link, site, SITE_CARD_FIELD_SELECTORS.get(site, {}),
        )
        if not isinstance(data, dict):
            return {}
        return _refine_scholar_metadata(data) if site == "google-scholar" else data
    except WebDriverException as exc:
        LOG.warning("[%s] 卡片元数据读取失败: %s", site, exc)
        return {}


def extract(driver, site: str, limit: int, sort: bool = True) -> list[dict]:
    if site == "cnki":
        cnki_rows = extract_cnki(driver, limit, sort)
        if cnki_rows:
            return cnki_rows
    if site == "wanfang":
        wanfang_rows = extract_wanfang(driver, limit)
        if wanfang_rows:
            return wanfang_rows
    if site == "cqvip":
        cqvip_rows = extract_cqvip(driver, limit)
        if cqvip_rows:
            return cqvip_rows
    selectors = list(dict.fromkeys((
        "a[href*='.pdf']",
        *SITE_RESULT_SELECTORS.get(site, ()),
        *GENERIC_RESULT_SELECTORS,
    )))
    rows = extract_structured_rows(driver, site, limit)
    seen = {row["url"] for row in rows}
    base_url = driver.current_url
    host = urlparse(base_url).netloc.lower()
    for selector in selectors:
        try:
            links = driver.find_elements(By.CSS_SELECTOR, selector)
        except WebDriverException:
            continue
        for link in links:
            try:
                href = (link.get_attribute("href") or "").strip()
                if not href or href.lower().startswith("javascript:"):
                    continue
                url = canonical_url(urljoin(base_url, href))
                title = " ".join((link.text or "").split())
            except WebDriverException:
                continue
            if not url or not title or url in seen or _is_ui_text(title):
                continue
            # A PDF action link is an attachment of its result card, not a
            # separate paper.  Keep it in the card's ``pdf_url`` field so
            # title/author/abstract metadata stay attached to one record.
            if ".pdf" in url.lower() and (
                selector == "a[href*='.pdf']" or title.strip().lower() in {"pdf", "download", "full text", "全文"}
            ):
                continue
            if urlparse(url).netloc.lower() != host and ".pdf" not in url.lower():
                continue
            seen.add(url)
            metadata = _card_metadata(driver, link, site)
            pdf_url = metadata.get("pdf_url", "") or (url if ".pdf" in url.lower() else "")
            rows.append({"site": site, "title": title, "url": url,
                         "authors": metadata.get("authors", ""),
                         "date": metadata.get("date", ""),
                         "abstract": metadata.get("abstract", ""),
                         "citation_count": _citation_number(metadata.get("citation", "")),
                         "quality_tags": metadata.get("quality_tags", ""),
                         "pdf_url": pdf_url, "status": "found"})
            if len(rows) >= limit:
                return rows
    return rows


# A ten-second window for the first byte used to live here, on the theory that a
# refused download never writes one. Measured on mededu.jmir.org, that theory is
# wrong: the site accepted the file, took eleven seconds to start writing it, and
# the window declared the paper unobtainable one second before the 3 MB file
# landed -- the PDF sat in the output folder while the run reported it missing.
# So there is no short guess here any more; the caller's --download-timeout is
# the whole patience for one paper, and byte growth is what extends it.


# Wanfang and CQVIP both answer an unentitled download with a paywall, while the
# same paper is frequently free on CNKI or Google Scholar.  A fallback re-runs
# the search by title on a site that can serve the file.
FALLBACK_SITE_ORDER = ("cnki", "google-scholar")

# A closed browser answers every navigation with the same error, and a CNKI
# verification reload can take the window down with it.  Recognizing it stops
# the fallback from printing one full stack trace per paper per site.
_DEAD_DRIVER_MARKERS = ("no such window", "web view not found", "disconnected",
                        "chrome not reachable", "browser has closed",
                        "invalid session id")


def _rate_ordered_sites(sites, rates: dict):
    """Order fallback sites by measured success, keeping the order as tie-break.

    A site with no history is treated as neutral (0.5) rather than as bad: "not
    measured yet" is not "known broken", and scoring it zero would bury a newly
    added site permanently.  The sort is stable, so sites that are equally good
    (or equally unknown) stay exactly as configured.
    """
    if not rates:
        return tuple(sites)
    return tuple(sorted(sites, key=lambda site: -rates.get(site, 0.5)))


def historical_success_rates() -> dict:
    """Success rates from the local index, or {} when there is no index."""
    if INDEX_PATH is None or spider_index is None:
        return {}
    conn = spider_index.connect(INDEX_PATH)
    if conn is None:
        return {}
    try:
        return spider_index.site_success_rates(conn)
    finally:
        conn.close()


# Cached for the process: the rates come from a file that only this run writes
# to, so re-reading it per paper would be pure overhead.
_HISTORY_CACHE: dict | None = None


def _maybe_reorder(sites, enabled: bool):
    """Apply the measured ordering to one target list, when asked to."""
    global _HISTORY_CACHE
    if not enabled:
        return tuple(sites)
    if _HISTORY_CACHE is None:
        _HISTORY_CACHE = historical_success_rates()
        if _HISTORY_CACHE:
            LOG.info("[回退] 按历史成功率排序: %s", ", ".join(
                f"{site}={rate:.0%}" for site, rate in
                sorted(_HISTORY_CACHE.items(), key=lambda item: -item[1])))
    return _rate_ordered_sites(sites, _HISTORY_CACHE)


def _fallback_targets(title: str, preferred, origin: str = "") -> tuple:
    """Order fallback sites for one title: CNKI leads for Chinese, Scholar for Latin.

    CNKI is worth trying for a Chinese title because the institutional IP here
    holds a subscription there, and not worth the slider for a Latin one.  The
    site that just failed is dropped: re-asking the site that paywalled a paper
    spends a slider and cannot succeed.
    """
    sites = tuple(site for site in (preferred or FALLBACK_SITE_ORDER)
                  if site in SITES and site != origin and not _institutional_site(site))
    if _CJK_CHAR.search(title or ""):
        return sites
    return tuple(site for site in sites if site != "cnki")


def fallback_download(driver, rows: list[dict], args, output: Path) -> list[dict]:
    """Re-look-up unfinished papers on a site that can actually serve the file.

    Each unfinished row is searched by title on a fallback site, and downloaded
    only when a result card's title still matches the request -- a miss must stay
    a miss instead of silently becoming the wrong paper.  Returns the recovered
    rows so the caller can persist them.
    """
    if not getattr(args, "fallback_sites", ()):
        return []
    recovered = []
    # A network-level failure says nothing about the paper being looked for, so
    # it is remembered for the rest of the run: without this every remaining
    # title pays the same timeout for the same answer (measured on
    # google-scholar, 21 seconds per title, twice in one run).
    unreachable = getattr(args, "unreachable_sites", None)
    if unreachable is None:
        unreachable = args.unreachable_sites = set()
    pending = [row for row in rows
               if not _pdf_ok(row) and not row.get("_fallback_tried")]
    # 0 means "every unfinished paper": a capped default would leave most of a
    # large batch unrecovered, which reads as a silent failure.
    limit = max(0, args.fallback_limit)
    for row in (pending[:limit] if limit else pending):
        title = (row.get("title") or "").strip()
        if not title:
            continue
        row["_fallback_tried"] = True
        # An API leg comes first.  It is a metadata query that costs a second or
        # two and cannot be blocked by a WAF, while every browser leg below opens
        # a window, navigates and waits -- the same reasoning that puts the
        # open-access lookup ahead of the browser fallback.  It also gives
        # Latin-script papers a route that does not depend on Google Scholar,
        # which measured 21 seconds of ERR_CONNECTION_TIMED_OUT per title in one
        # run and a plain 0-result page in the next.
        api_session_obj = _api_session()
        if api_session_obj is not None:
            LOG.info("[回退] 先用 OpenAlex 按标题查开放获取: %s", title)
            via_api = openalex_recover(title, output, api_session_obj)
            if via_api is not None and _pdf_ok(via_api):
                recovered.append(dict(
                    via_api, status="fallback", recovered_by="openalex",
                    fallback_site="openalex", fallback_from=row.get("url", ""),
                    fallback_path=via_api.get("pdf_path", "")))
                row["status"] = "fallback"
                row["fallback_site"] = "openalex"
                row["fallback_url"] = via_api.get("url", "")
                row["fallback_path"] = via_api.get("pdf_path", "")
                LOG.info("[回退] 已在 OpenAlex 上取得全文: %s", title)
                continue
        for site in _maybe_reorder(_fallback_targets(title, args.fallback_sites, row.get("site", "")),
                                   getattr(args, "order_by_history", False)):
            # A session that died mid-crawl would otherwise fail once per paper
            # per site with the same stack trace.
            if not driver_alive(driver):
                LOG.warning("[回退] 浏览器会话已失效，停止本次回退")
                return recovered
            if site in unreachable:
                LOG.info("[回退] %s 本次运行已确认不可达，跳过: %s", site, title)
                continue
            LOG.info("[回退] 在 %s 上按标题重找: %s", site, title)
            try:
                driver.get(SITES[site].format(query=quote(title)))
            except WebDriverException as exc:
                LOG.warning("[回退] 打开 %s 失败: %s", site, exc)
                if any(marker in str(exc).lower() for marker in _DEAD_DRIVER_MARKERS):
                    LOG.warning("[回退] 浏览器窗口已关闭，停止本次回退")
                    return recovered
                if "err_" in str(exc).lower() and site not in unreachable:
                    # Same reasoning as the empty-result branch: a navigation
                    # that never reached the site is not a statement about the
                    # paper.
                    unreachable.add(site)
                    LOG.warning("[回退] %s 本次运行不再尝试（网络不可达）", site)
                continue
            if not wait_for_verification(driver, args.verify_timeout, not args.headless):
                LOG.warning("[回退] %s 上人工验证未完成: %s", site, title)
                continue
            if site == "cnki":
                # CNKI has no entry in SITE_RESULT_SELECTORS -- it renders its own
                # result table -- so the generic wait would fall through to
                # GENERIC_RESULT_SELECTORS, match nothing, and return on its
                # two-second settle with an empty table.  The source panel gets
                # the same treatment as the main crawl: a table without it is not
                # the table CNKI shows its own users.
                ready = wait_for_cnki_results(
                    driver, timeout=max(10, args.verify_timeout // 12))
                if ready:
                    # The lookup carries a full title, so match the title field.
                    # Citation order is not applied either: it exists to pick
                    # which papers to download, and here the paper is already
                    # known -- re-ranking only pushes it out of the rows read.
                    apply_cnki_search_type(driver)
                    apply_cnki_ranking(driver, sort=False)
                    ready = wait_for_cnki_results(driver)
            else:
                ready = wait_for_site_results(
                    driver, site, timeout=args.result_timeout,
                    require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
            if not ready:
                # Name the reason.  "未返回结果" alone reads as "the site does
                # not have this paper", which is wrong when the browser never
                # loaded the site at all.
                error = browser_page_error(driver)
                LOG.warning("[回退] %s 未返回结果（%s）: %s", site,
                            error or "无结果链接", title)
                if error and site not in unreachable:
                    # A missing result link may simply mean this site does not
                    # have the paper.  A network error does not: the site is
                    # unreachable from here, so every remaining title would pay
                    # the same timeout for the same answer -- measured on
                    # google-scholar at 21 seconds, twice in one run.
                    unreachable.add(site)
                    LOG.warning("[回退] %s 本次运行不再尝试（网络不可达）", site)
                continue
            match = None
            # Look past the first few cards: a site's own ranking can push the
            # requested paper below a broad match, and the title check below is
            # what decides anyway.
            for candidate in extract(driver, site, 20, sort=False):
                if _title_matches(title, candidate.get("title") or ""):
                    match = candidate
                    break
            if match is None:
                LOG.warning("[回退] %s 上没有标题匹配的结果: %s", site, title)
                continue
            match["site"] = site
            match["fallback_from"] = row.get("url", "")
            if site in DETAIL_DOWNLOAD_SITES:
                saved = download_cnki_rows(driver, [match], output, args, site) > 0
            else:
                session = browser_session(driver, match.get("pdf_url"))
                saved = _pdf_ok(download_pdf(match, output, session,
                                             timeout=args.download_timeout))
            if saved:
                # The match is what gets persisted, so the recovery story has to
                # ride on it too -- otherwise the metadata file shows a paper
                # with no trace of where it actually came from.
                recovered.append(dict(
                    match, status="fallback", recovered_by="fallback", fallback_site=site,
                    fallback_from=row.get("url", ""),
                    fallback_path=match.get("pdf_path", "")))
                row["status"] = "fallback"
                row["fallback_site"] = site
                row["fallback_url"] = match.get("url", "")
                row["fallback_path"] = match.get("pdf_path", "")
                LOG.info("[回退] 已在 %s 上取得全文: %s", site, title)
                break
            LOG.warning("[回退] %s 上也拿不到全文: %s", site, title)
    return recovered


def recover_unfinished(driver, rows: list[dict], args, output: Path,
                       site: str, keyword: str) -> int:
    """Fill the gap left by an entitlement wall: open access, then fallback sites.

    Persisting here keeps the recovered rows indistinguishable from a normal run
    in the metadata file, which is what a later reader needs to see.

    Open access goes first because it is a metadata lookup, not a browsing
    session: measured on a PubMed batch, the fallback leg spent 66 seconds
    searching Google Scholar for a paper the open-access leg then produced on the
    first try.  A Chinese title skips the open-access lookup by design, so the
    reordering costs the CNKI route nothing.
    """
    if getattr(args, "public_only", False):
        recovered = open_access_download(rows, args, output)
    else:
        recovered = open_access_download(rows, args, output, driver)
        recovered += fallback_download(driver, rows, args, output)
    if not recovered:
        return 0
    for row in recovered:
        row.setdefault("site", site)
    persist_rows(recovered, output, site, keyword,
                 getattr(args, "metadata_file", "results.jsonl"))
    return len(recovered)


def recover_api_rows(driver, rows: list[dict], args, output: Path,
                     site: str, keyword: str) -> int:
    """Recover API records that carried no downloadable full text.

    PubMed only publishes a PDF when the record has a PMC id, and an arXiv or
    Semantic Scholar link can still be refused, so an interface site produces
    exactly the papers the fallback sites and the open-access lookup exist for.
    Without this the API branch dropped them silently: nothing reached
    unfinished.jsonl, and no recovery was attempted.

    The browser is started lazily.  An API-only run whose rows all downloaded
    should not pay for a window, and ``--no-fallback --no-oa-fallback`` asks for
    no recovery at all.
    """
    if not any(not _pdf_ok(row) for row in rows):
        return 0
    if getattr(args, "public_only", False):
        return recover_unfinished(None, rows, args, output, site, keyword)
    if not getattr(args, "fallback_sites", ()) and not getattr(args, "oa_fallback", False):
        return 0
    owns_driver = driver is None
    if owns_driver:
        driver = make_driver(output, args.headless, args.attach,
                             proxy_bypass_from_args(args),
                             profile=getattr(args, "profile", None))
    try:
        return recover_unfinished(driver, rows, args, output, site, keyword)
    finally:
        if owns_driver and not args.attach and not (args.headed and args.keep_browser):
            try:
                driver.quit()
            except WebDriverException:
                pass


def crawl_one(site, template, keyword, args, output, driver=None):
    if is_local_lab_url(template):
        return int(solve_local_lab(template))
    # Prefer the stable public API where the provider exposes the same corpus.
    # This does not depend on whether a browser was handed in: --headed only asks
    # for a visible window, and none of these three APIs needs a session.
    if site in API_PARSERS and not getattr(args, "browser_only", False):
        if _CJK_CHAR.search(keyword) and not _LATIN_CHAR.search(keyword):
            # These three index Latin text.  A purely Chinese query is a
            # guaranteed empty round trip -- measured at 8 seconds on arXiv and
            # 22 on PubMed -- and the miss then gets reported as "rate limited,
            # timed out or no match", which reads like a broken site rather than
            # a keyword that site cannot answer.
            LOG.warning("[%s] 接口站点按拉丁文检索，纯中文关键词必然无命中，已跳过: %s",
                        site, keyword)
            return 0
        retry_title = getattr(args, "retry_titles", False)
        options = {"title_only": True} if retry_title and site == "arxiv" else {}
        api_rows = api_search(site, keyword, args.limit,
                              getattr(args, "year_from", ""), getattr(args, "year_to", ""), **options)
        if retry_title:
            # A retry passes a full paper title as the keyword.  Relevance search
            # answers it with whatever it thinks is closest: measured on arXiv, a
            # dental-caries title returned a CMS B_s -> mu+mu- paper, which was
            # then downloaded as if it were the missing work.  The fallback chain
            # has always guarded this with _title_matches; retry must too.
            matched = [row for row in api_rows
                       if _title_matches(keyword, row.get("title", ""))]
            if api_rows and not matched:
                LOG.warning("[%s] 检索到 %s 条结果但标题都不符，已丢弃: %s",
                            site, len(api_rows), keyword)
                return 0
            api_rows = matched
        returned = len(api_rows)
        if getattr(args, "skip_seen", False):
            api_rows = _skip_seen_rows(api_rows, site)
        if not api_rows:
            if returned:
                # The API answered fine; every row was already indexed.  Saying
                # "限流、超时或关键词无命中" here would report a successful
                # incremental run as a failure.
                LOG.info("[%s] 增量模式：本次没有新论文", site)
                return 0
            # Falling through to the browser would quietly swap a rate-limited
            # API for page-scraped records that are wrong rather than merely
            # poorer: arXiv's current search page keeps its titles in a <p> with
            # no anchor, so a link-based extractor picks up action labels like
            # "▽ More" and the bare arXiv id instead.
            LOG.info("[%s] 未找到匹配论文: %s", site, keyword)
            return 0
        persist_rows(api_rows, output, site, keyword, getattr(args, "metadata_file", "results.jsonl"))
        if args.no_pdf:
            # The run still *saw* these titles; without this the index stays
            # empty and --skip-seen is silently useless for metadata-only runs.
            index_seen(api_rows, site)
            return len(api_rows)
        session = _api_session()
        downloaded = 0
        for row in api_rows:
            result = download_pdf(row, output, session, timeout=args.download_timeout)
            downloaded += result.get("status") == "downloaded"
            if downloaded >= args.limit:
                break
        # An interface site is not exempt from the recovery chain.  A PubMed
        # record with no PMC id, or an arXiv PDF that refuses the request, is
        # the case the fallback sites and the open-access lookup were built for.
        downloaded += recover_api_rows(driver, api_rows, args, output, site, keyword)
        record_outcomes(api_rows, output, site, keyword)
        return downloaded
    url = template.format(query=quote_plus(keyword)) if "{query}" in template else template
    url = apply_year_url(url, site, getattr(args, "year_from", ""), getattr(args, "year_to", ""))
    owns_driver = driver is None
    driver = driver or make_driver(output, args.headless, args.attach,
                                   proxy_bypass_from_args(args),
                                   profile=getattr(args, "profile", None))
    try:
        pace(site)
        driver.get(url)
        if args.headed:
            wake(driver)
        submitted = True
        if "{query}" not in template:
            # Some services publish only a search form -- Web of Science keeps
            # the query inside a server session -- so the site's own control is
            # the only way to run the search.
            submitted = submit_search_form(driver, site, keyword)
        if getattr(args, "public_only", False) and cnki_verification_present(driver):
            raise _BrowserQueryError("站点要求验证，本次仅检索公开可访问的书目")
        if not getattr(args, "public_only", False) and not wait_for_verification(
                driver, args.verify_timeout, not args.headless):
            LOG.warning("[%s] 验证未完成或已超时，跳过当前关键词: %s", site, keyword)
            return 0
        if site == "cnki":
            # CNKI uses page_load_strategy=none and renders the result table
            # asynchronously after verification.  Source controls belong to
            # that rendered result page; probing them before the table exists
            # makes a valid page look like it has no checkboxes.
            if not wait_for_cnki_results(driver, timeout=max(10, args.verify_timeout // 12)):
                LOG.warning("CNKI 验证后未等到结果表，当前页面: %s", driver.current_url)
                return 0
            if not apply_cnki_ranking(driver):
                LOG.error("来源类别未确认全选，跳过当前关键词下载: %s", keyword)
                return 0
            if not wait_for_cnki_results(driver):
                LOG.warning("来源筛选后未等到 CNKI 结果表，当前页面: %s", driver.current_url)
                return 0
        else:
            result_timeout = max(1, int(getattr(args, "result_timeout", 12)))
            access_gate = browser_access_gate(driver, site)
            if access_gate:
                LOG.warning("[%s] 当前页面被识别为 %s，解析结果可能为空；请使用 --headed/--attach 完成登录或验证",
                            site, access_gate)
            wait_started = time.monotonic()
            found = wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
            waited = time.monotonic() - wait_started
            # Ask whether the site was reached before reporting on what it
            # returned: "no result links" printed above the real cause reads as
            # "the site has nothing", which is the opposite of the truth.
            page_error = browser_page_error(driver)
            if page_error:
                LOG.warning("[%s] 浏览器未能加载目标站点（%s），跳过当前关键词；"
                            "如果是 VPN/代理，请检查节点是否可用", site, page_error)
                if not found:
                    # Nothing to parse and nothing to page through: carrying on
                    # only spends the rest of the budget scraping the error page.
                    raise _BrowserQueryError(message("浏览器未能加载目标站点（%s）", page_error))
            elif not found:
                gate = browser_access_gate(driver, site)
                if gate == "login":
                    if (SITE_PROFILES.get(site) or {}).get("access") == "institution-login":
                        raise _BrowserQueryError("需要机构登录，请使用已授权的 --profile DIR")
                    raise _BrowserQueryError("站点要求登录")
                if gate:
                    raise _BrowserQueryError(message("站点访问受限（%s）", gate))
                if not submitted:
                    raise _BrowserQueryError("站点搜索表单未能完成提交")
                # Report what was actually spent, not the budget: a gated page
                # returns as soon as the settle branch classifies it, so
                # "在 12 秒内未发现" read as though 12 seconds had been burned
                # when the real number was three.
                LOG.warning("[%s] 等了 %.1f 秒仍未见结果链接（预算 %s 秒），当前页面: %s",
                            site, waited, result_timeout, driver.current_url)
            if site == "wanfang" and found:
                applied = apply_wanfang_facets(driver)
                if applied:
                    # Every facet click re-queries the server and rebuilds the
                    # list, so the cards read afterwards belong to the subset.
                    wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
                if apply_year_facets(driver, site, args.year_from, args.year_to):
                    wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
                if apply_wanfang_ranking(driver):
                    # Wanfang re-renders the list from the server response, so the
                    # cards captured before the sort belong to the old order.
                    wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
            elif site == "cqvip" and found:
                if apply_year_facets(driver, site, args.year_from, args.year_to):
                    wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
                if apply_cqvip_ranking(driver):
                    wait_for_site_results(driver, site, timeout=result_timeout,
                                          require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
        rows = _collect_rows(driver, site, args)
        if not rows and not submitted:
            raise _BrowserQueryError("站点搜索表单未能完成提交")
        if getattr(args, "retry_titles", False):
            # Same gate as the API leg and the fallback chain: a retry looks for
            # one known paper, so a card with a different title is not an answer.
            matched = [row for row in rows
                       if _title_matches(keyword, row.get("title", ""))]
            if rows and not matched:
                LOG.warning("[%s] 读取到 %s 条结果但标题都不符，已丢弃: %s",
                            site, len(rows), keyword)
            rows = matched
        if getattr(args, "skip_seen", False):
            rows = _skip_seen_rows(rows, site)
        if getattr(args, "public_only", False):
            for row in rows:
                row["pdf_url"] = ""
        LOG.info("[%s] 读取到 %s 条候选结果", site, len(rows))
        persist_rows(rows, output, site, keyword, getattr(args, "metadata_file", "results.jsonl"))
        if args.no_pdf:
            # CNKI reads extra candidates only to compensate for PDF failures;
            # metadata-only runs must still honor the requested limit.
            index_seen(rows, site)
            return min(len(rows), args.limit)
        if getattr(args, "public_only", False):
            downloaded = recover_unfinished(None, rows, args, output, site, keyword)
            record_outcomes(rows, output, site, keyword)
            return downloaded
        if site == "cnki" and rows and not any(row.get("citation_count", 0) > 0 for row in rows):
            LOG.error("CNKI 未返回任何被引数字，拒绝按未验证顺序下载: %s", keyword)
            record_outcomes(rows, output, site, keyword)
            return 0
        if site in DETAIL_DOWNLOAD_SITES:
            downloaded = download_cnki_rows(driver, rows, output, args, site)
            if rows and not any(_pdf_ok(row) for row in rows):
                # "Nothing at all" is the honest warning.  Comparing the count
                # against --limit flagged a re-run over papers already on disk as
                # a failure and sent them to the fallback sites for nothing.
                LOG.warning("[%s] 未能取得任何全文，候选结果或可访问 PDF 不足: %s", site, keyword)
            downloaded += recover_unfinished(driver, rows, args, output, site, keyword)
            record_outcomes(rows, output, site, keyword)
            return downloaded
        downloaded = 0
        sessions = {}
        for row in rows:
            pdf_url = row.get("pdf_url") or ""
            key = "direct" if host_bypassed(pdf_url) else "proxy"
            if key not in sessions:
                sessions[key] = browser_session(driver, pdf_url)
            result = download_pdf(row, output, sessions[key], timeout=args.download_timeout)
            downloaded += result.get("status") == "downloaded"
            if downloaded >= args.limit:
                break
        downloaded += recover_unfinished(driver, rows, args, output, site, keyword)
        record_outcomes(rows, output, site, keyword)
        return downloaded
    finally:
        if owns_driver and not args.attach and not (args.headed and args.keep_browser):
            try:
                driver.quit()
            except WebDriverException:
                pass


def _check_semantic_scholar_credentials() -> tuple[bool, str]:
    """One request against the API site; report what the service said.

    A key does not widen the limit (the published introductory rate is 1 RPS,
    below the anonymous shared pool); it makes the quota exclusive.  What this
    checks is that the service accepts us at all, and names which mode answered.
    """
    session = _api_session()
    if session is None:
        return False, "requests 未安装"
    url = SEMANTIC_SCHOLAR_SEARCH_URL
    params = {"query": "deep learning", "limit": 1, "fields": "title"}
    try:
        response = session.get(url, params=params, timeout=20)
    except requests.RequestException as exc:
        return False, f"网络请求失败: {exc}"
    mode = "API key" if runtime.SEMANTIC_SCHOLAR_API_KEY else "匿名"
    if response.status_code == 200:
        try:
            total = response.json().get("total")
        except ValueError:
            total = None
        return True, f"{mode}请求成功（命中 {total} 条）"
    if response.status_code in {401, 403}:
        return False, (f"{mode}被拒绝（HTTP {response.status_code}）"
                       + ("：key 无效或已撤销" if runtime.SEMANTIC_SCHOLAR_API_KEY else ""))
    return False, f"{mode}返回 HTTP {response.status_code}"


def _check_session_site_credentials(site: str, profile: str | None,
                                    attach: str | None) -> tuple[bool, str]:
    """Open the site the way a real run would and report the gate it lands on.

    Both of these are institutional-subscription products: a personal account
    signs in successfully and still lands back on the login page, which is why
    this reports the page rather than guessing at the account's entitlements.
    """
    output = runtime._DEBUG_DIR
    driver = None
    try:
        driver = make_driver(output, headless=False, attach=attach, profile=profile)
    except (RuntimeError, WebDriverException) as exc:
        return False, f"浏览器启动失败: {exc}"
    try:
        template = SITES[site]
        target = template.format(query="deep learning") if "{query}" in template else template
        driver.get(target)
        # page_load_strategy="none" means get() returns before the page exists,
        # so asking the gate on the next line answered about a blank page and
        # every site came back "未读到结果" -- including the ones that were
        # plainly sitting on a login form.  Wait for the page first, then
        # classify what it turned out to be.
        found = wait_for_site_results(driver, site, timeout=12,
                                      require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
        gate = browser_access_gate(driver, site)
        rows = 0
        if found and not gate:
            try:
                rows = len(extract(driver, site, 5, sort=False))
            except Exception:
                rows = 0
        if gate:
            return False, f"停在 {gate}（{driver.current_url[:90]}）—— 登录未生效或账号无订阅"
        if rows:
            return True, f"可读到 {rows} 条结果"
        return False, f"未读到结果（页面: {driver.current_url[:90]}）"
    except (OSError, WebDriverException) as exc:
        return False, f"检查过程出错: {exc}"
    finally:
        if driver is not None and not attach:
            try:
                driver.quit()
            except WebDriverException:
                pass


_PROBE_SCRIPT = """
const count = (selector) => document.querySelectorAll(selector).length;
return {
  url: location.href,
  title: document.title,
  ready: document.readyState,
  chars: document.documentElement.outerHTML.length,
  links: count("a[href]"),
  searchInputs: count("input[type='search'],input[type='text'],input:not([type])"),
  passwordFields: count("input[type='password']"),
  selects: count("select"),
  listboxes: count("[role='listbox']"),
  sortControls: count("[class*='sort'],[data-ta*='sort'],[aria-label*='sort'],[aria-label*='Sort']"),
  filterControls: count("[class*='filter'],[class*='facet'],[data-ta*='filter']"),
};
"""


def _probe_one_site(driver, site: str, template: str, keyword: str) -> dict:
    """Load one site and report what the page offers, without using any of it."""
    started = time.monotonic()
    report: dict = {"site": site, "templated": "{query}" in template}
    try:
        url = template.format(query=quote_plus(keyword)) if "{query}" in template else template
        driver.get(url)
    except WebDriverException as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"[:160]
        return report
    # Same wait the crawl uses, so a page that is slow for the crawl is slow here.
    try:
        report["found"] = wait_for_site_results(driver, site, timeout=12,
                                                require_href=site not in SITES_WITHOUT_RESULT_ANCHORS)
    except WebDriverException as exc:
        report["found"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"[:160]
    report["seconds"] = round(time.monotonic() - started, 1)
    report["page_error"] = browser_page_error(driver)
    report["gate"] = browser_access_gate(driver, site)
    try:
        report.update(driver.execute_script(_PROBE_SCRIPT) or {})
    except WebDriverException:
        pass
    try:
        report["rows"] = len(extract(driver, site, 5, sort=False))
    except Exception:
        report["rows"] = 0
    return report


def probe_sites(args) -> int:
    """Report what each selected site actually offers a browser today.

    The capability matrix in the README was written by hand, from probes that
    have since been archived.  This is that same work as a command, so the next
    site redesign shows up as output instead of as a mystery.

    It reports what is on the page -- search inputs, sort and filter controls,
    result links, the gate it lands on -- and deliberately does not *use* any of
    them.  Acting on controls is what the crawl does, with all of its waiting
    and verification; a second implementation here would be a second thing to
    keep correct.
    """
    items = selected_sites(args.sites)
    output = Path(args.output).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    headless = not args.headed
    reports = []
    print_message("站点能力探测：只加载页面并统计控件，不提交搜索、不下载。\n")
    for name, template in items:
        print(f"--- {name} ---")
        driver = None
        try:
            driver = make_driver(output, headless, args.attach,
                                 proxy_bypass_from_args(args),
                                 profile=getattr(args, "profile", None))
            report = _probe_one_site(driver, name, template, "deep learning")
        except (RuntimeError, WebDriverException) as exc:
            report = {"site": name, "error": f"{type(exc).__name__}: {exc}"[:160]}
        finally:
            if driver is not None and not args.attach:
                try:
                    driver.quit()
                except WebDriverException:
                    pass
        reports.append(report)
        for key in ("found", "page_error", "gate", "chars", "links", "searchInputs",
                    "passwordFields", "selects", "listboxes", "sortControls",
                    "filterControls", "rows", "seconds", "error"):
            if key in report and report[key] not in (None, "", 0, False):
                print(f"    {key}: {report[key]}")

    target = output / "site-probe.json"
    try:
        target.write_text(json.dumps(reports, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        print_message("\n结果已写入: %s", target)
    except OSError as exc:
        LOG.warning("探测结果写入失败: %s", exc)
    return 0


def apply_config_defaults(parser, argv) -> None:
    """Apply a TOML defaults file before the real parse.

    A run needs eight or nine flags that rarely change; this lets them live in a
    file.  Command-line flags still win, because the file sets *defaults*, not
    overrides -- which is why the parse happens twice: once to find out where
    the file is, once for real.
    """
    if tomllib is None:
        return
    probe, _ = parser.parse_known_args(argv)
    path = str(getattr(probe, "config", "") or "").strip()
    if not path:
        return
    try:
        with open(path, "rb") as handle:
            data = tomllib.load(handle)
    except OSError as exc:
        parser.error(console_text("--config 打不开: %s", exc))
    except ValueError as exc:  # tomllib.TOMLDecodeError subclasses this
        parser.error(console_text("--config 不是合法 TOML: %s", exc))
    # Accept both a [defaults] table and bare top-level keys, so a one-line file
    # does not need ceremony.
    section = data.get("defaults", data)
    if not isinstance(section, dict):
        parser.error(console_text("--config 的 [defaults] 必须是一个表"))
    known = {action.dest for action in parser._actions}  # noqa: SLF001
    settings = {}
    for key, value in section.items():
        dest = str(key).replace("-", "_")
        if dest in known:
            settings[dest] = value
        else:
            LOG.warning("--config 忽略了不认识的键: %s", key)
    if settings:
        parser.set_defaults(**settings)
        LOG.info("已从 %s 读取 %s 项默认值", path, len(settings))


def check_credentials(args) -> int:
    """Check access to the public Semantic Scholar API."""
    ok, detail = _check_semantic_scholar_credentials()
    print(f"[{console_text('可用' if ok else '不可用')}] Semantic Scholar API: {console_text(detail)}")
    return 0 if ok else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] and argv[0] in ("search", "history", "library"):
        from web.search_cli import main as search_main

        return search_main(argv)
    parser = argparse.ArgumentParser(
        description=console_text("多站点学术搜索爬虫（断点去重、PDF 下载、可连接已有 Edge）"),
        epilog=console_text("简洁检索用 search，查看本机记录用 history 或 library。"),
    )
    parser.add_argument("--version", action="version",
                        version=f"scholarspider {__version__}")
    parser.add_argument("--keyword", action="append", help=console_text("搜索关键词；可重复指定"))
    parser.add_argument("--keywords", nargs="+", help=console_text("一次指定多个关键词"))
    parser.add_argument("--interactive", action="store_true",
                        help=console_text("在终端输入关键词后运行检索"))
    parser.add_argument(
        "--retry-titles", action="store_true",
        help=console_text("把每个 --keyword 当作论文标题：只保留标题匹配的检索结果（供界面「重试」使用）"))
    parser.add_argument("--search-field", default="keyword", help=console_text("搜索栏名称，供自定义站点模板记录"))
    parser.add_argument("--sites", default="all", help=console_text("逗号分隔站点名，或 all"))
    parser.add_argument("--output", default="./papers", help=console_text("保存文件夹"))
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--pages", type=int, default=0,
                        help=console_text("最多翻页数；0=自动翻到凑满 --limit 或站点没有下一页"))
    parser.add_argument("--year-from", default="", metavar="YYYY",
                        help=console_text("只看该年及以后发表的论文；站点支持年份筛选时点击其自身控件"))
    parser.add_argument("--year-to", default="", metavar="YYYY",
                        help=console_text("只看该年及以前发表的论文"))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--verify-timeout", type=int, default=180)
    parser.add_argument("--result-timeout", type=int, default=12,
                        help=console_text("等待动态搜索结果的秒数"))
    parser.add_argument("--settle", type=float, default=0, help=console_text("兼容旧参数；默认不额外等待"))
    parser.add_argument("--detail-settle", type=float, default=0, help=console_text("兼容旧参数；默认不额外等待"))
    parser.add_argument("--download-timeout", type=int, default=30,
                        help=console_text("浏览器下载停滞多久才放弃的秒数；文件仍在增长就一直等，"
                             "CNKI 实测一篇约需 105 秒"))
    parser.add_argument("--metadata-file", default="results.jsonl",
                        help=console_text("在输出目录追加标准化元数据 JSONL；传空字符串可关闭"))
    parser.add_argument("--export", choices=EXPORT_FORMATS, default="",
                        help=console_text("运行结束后把元数据导出为参考文献文件（bibtex/ris/csv）"))
    parser.add_argument("--export-existing", choices=EXPORT_FORMATS, default="",
                        metavar="FORMAT",
                        help=console_text("不抓取，只把 --output 目录里已有的元数据导出为参考文献文件"))
    parser.add_argument("--extract-text", action="store_true",
                        help=console_text("（已默认开启，此参数保留以保持兼容性）运行结束后为输出目录里的每个 PDF 生成同名 .txt（需要 pypdf）"))
    parser.add_argument("--expand-citations", type=int, default=0, metavar="N",
                        help=console_text("运行结束后顺着已收集论文的参考文献，再多下 N 篇开放获取全文（走 OpenAlex）"))
    parser.add_argument("--order-by-history", action="store_true",
                        help=console_text("配合 --index：回退站点按历史成功率排序，而不是固定顺序"))
    parser.add_argument("--probe-sites", action="store_true",
                        help=console_text("只加载每个站点并统计它提供了哪些控件（搜索/排序/筛选），不抓取"))
    parser.add_argument("--config", metavar="FILE", default="",
                        help=console_text("从 TOML 文件读取默认值。命令行参数优先。见 docs/spider.example.toml"))
    parser.add_argument("--browser-only", action="store_true",
                        help=console_text("禁用 arXiv/PubMed/Semantic Scholar API，强制使用浏览器"))
    parser.add_argument("--no-pdf", action="store_true")
    parser.add_argument("--headed", action="store_true", help=console_text("显示浏览器；默认无头运行"))
    parser.add_argument("--close-browser", action="store_true", help=console_text("任务结束时关闭可见浏览器"))
    parser.add_argument("--keep-browser", action="store_true", help=console_text("任务结束后保留浏览器；默认自动退出"))
    parser.add_argument("--attach", metavar="HOST:PORT", help=console_text("连接已经启动的 Edge，例如 127.0.0.1:9222"))
    parser.add_argument("--profile", metavar="DIR",
                        help=console_text("Edge 用户数据目录；在 --headed 下登录一次，cookie 之后长期有效"))
    parser.add_argument("--s2-api-key", metavar="KEY",
                        help=console_text("Semantic Scholar API key，等价于设置环境变量 S2_API_KEY"))
    parser.add_argument("--check-credentials", action="store_true",
                        help=console_text("检查 Semantic Scholar 公开 API 的可用性"))
    parser.add_argument("--index", metavar="FILE", default="",
                        help=console_text("本地 SQLite 索引：跨运行记下见过的论文与各站点成功率（省略则不建索引）"))
    parser.add_argument("--skip-seen", action="store_true",
                        help=console_text("配合 --index：跳过索引里已经见过的论文，用于增量抓取"))
    parser.add_argument("--min-interval", type=float, default=0.0, metavar="SECONDS",
                        help=console_text("同一站点两次请求之间的最小间隔秒数（默认 0，即不节流）"))
    parser.add_argument("--fallback-sites", default=",".join(FALLBACK_SITE_ORDER),
                        help=console_text("逗号分隔的回退站点；拿不到全文时按标题到这些站点重找"))
    parser.add_argument("--no-fallback", action="store_true", help=console_text("关闭跨站点回退"))
    parser.add_argument("--no-oa-fallback", action="store_true", help=console_text("关闭开放获取兜底"))
    parser.add_argument("--fallback-limit", type=int, default=0,
                        help=console_text("每次运行最多为多少篇未下载的论文尝试回退；0 表示全部"))
    parser.add_argument("--proxy-bypass", default=",".join(DEFAULT_PROXY_BYPASS),
                        help=console_text("逗号分隔的域名通配；访问这些域名时绕过系统代理"))
    parser.add_argument("--no-proxy-bypass", action="store_true",
                        help=console_text("关闭代理绕行，完全沿用系统代理设置"))
    # Configure logging before anything logs: the CLI overrides below announce
    # themselves, and an announcement swallowed here looks like a dead flag.
    configure_console_logging()
    apply_config_defaults(parser, argv)
    args = parser.parse_args(argv)
    args.public_only = True
    # The key has to be in place before anything asks the API site a question,
    # and --check-credentials asks exactly that, so it is resolved first.
    if args.s2_api_key:
        runtime.SEMANTIC_SCHOLAR_API_KEY = args.s2_api_key.strip()
        LOG.info("已从命令行启用 Semantic Scholar API key")
    if args.probe_sites:
        # Like --check-credentials, this answers a question about the sites
        # rather than fetching a keyword, so it must not require one.
        return probe_sites(args)
    if args.export_existing:
        # Same reasoning: the run it exports from already happened.
        return export_existing(args)
    if args.check_credentials:
        # Deliberately ahead of the keyword requirement: this mode answers a
        # question about the account, and asking for a keyword first would make
        # it look like it needed one.
        return check_credentials(args)
    if args.min_interval and args.min_interval > 0:
        runtime.SITE_MIN_INTERVAL = float(args.min_interval)
        LOG.info("同一站点两次请求之间至少间隔 %.1f 秒", runtime.SITE_MIN_INTERVAL)
    if args.index:
        global INDEX_PATH
        INDEX_PATH = Path(args.index).expanduser().resolve()
        LOG.info("本地索引: %s", INDEX_PATH)
    elif args.skip_seen:
        parser.error(console_text("--skip-seen 需要同时给 --index"))
    # A blank keyword is not a search: the sites would either submit an empty
    # form or return everything, and the run looks like a slow, confusing crawl
    # instead of the usage error it is.  Strip before checking so
    # ``--keyword " "`` (easy to produce from a shell variable) is caught too.
    args.keywords = [value.strip() for value in
                     (args.keyword or []) + (args.keywords or [])
                     if value and value.strip()]
    if args.interactive and not args.keywords:
        try:
            keyword = input(console_text("请输入检索关键词：")).strip()
        except EOFError:
            parser.error(console_text("未收到检索关键词"))
        except KeyboardInterrupt:
            print()
            return 130
        if keyword:
            args.keywords = [keyword]
    if not args.keywords:
        parser.error(console_text("至少需要一个非空的 --keyword 或 --keywords"))
    args.fallback_sites = () if args.no_fallback else tuple(
        site.strip() for site in (args.fallback_sites or "").split(",") if site.strip())
    args.oa_fallback = not args.no_oa_fallback
    # Compare as plain strings: two four-digit years order correctly, and
    # rejecting anything else keeps a stray "2020-2024" from silently matching
    # every year.
    for name in ("year_from", "year_to"):
        value = str(getattr(args, name) or "").strip()
        if value and not re.fullmatch(r"(?:19|20)\d{2}", value):
            parser.error(console_text("%s 需要 4 位年份，例如 2020", "--" + name.replace("_", "-")))
        setattr(args, name, value)
    if args.attach:
        args.headed, args.headless = True, False
    else:
        args.headless = not args.headed
    output = Path(args.output).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    items = selected_sites(args.sites)
    # CNKI answers a headless browser with a page that has no result table in
    # it: same keyword, one minute apart, headless returned a 147,535-byte shell
    # whose #gridTable never appeared in 70 seconds, while headed rendered
    # 273,506 bytes and 20 linked rows in 8.  The other headless-only difference
    # (images blocked) was tested separately and changed nothing.  CNKI is also
    # the fallback of first resort for Chinese papers, and every Chinese site
    # that would route there needs a visible session anyway, so switching the
    # whole run is enough to keep both the site and its safety net.  A window
    # appearing uninvited is alarming, hence the line that says why.
    if args.headless and not args.attach and any(name == "cnki" for name, _ in items):
        LOG.warning("CNKI 不向无头浏览器返回结果表，本次运行改用显示窗口（等同 --headed）")
        args.headed, args.headless = True, False
    # Keep one visible session for inspection. For multiple visible sites,
    # close each completed session to avoid accumulating desktop windows.
    args.keep_browser = args.headed and args.keep_browser and not args.close_browser

    # A visible/attached browser is deliberately single-threaded and reused
    # by the selected site loop, preventing repeated desktop popups.
    outcomes = []

    def record(site, keyword, count=None, error=None):
        if error is not None:
            LOG.warning("[%s] 检索失败: %s", site, error)
        else:
            template = ("[%s] 关键词「%s」读取 %s 个（未下载 PDF）" if args.no_pdf
                        else "[%s] 关键词「%s」下载 %s 个")
            print_message(template, site, keyword, count)
        outcomes.append({"site": site, "query": keyword, "count": count,
                         "error": str(error) if error is not None else ""})

    if args.headed:
        try:
            shared_driver = make_driver(output, args.headless, args.attach,
                                        proxy_bypass_from_args(args),
                                        profile=args.profile)
        except RuntimeError as exc:
            parser.error(console_text(exc))
        try:
            for keyword in args.keywords:
                for item in items:
                    try:
                        record(item[0], keyword, crawl_one(*item, keyword, args, output, shared_driver))
                    except (_ApiQueryError, _BrowserQueryError) as exc:
                        record(item[0], keyword, error=exc)
        finally:
            if not args.keep_browser and not args.attach:
                try:
                    shared_driver.quit()
                except WebDriverException:
                    pass
    else:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            # Keep the site and keyword beside each future.  as_completed yields
            # futures, not the arguments that produced them, so without this map
            # a multi-site run prints a column of anonymous "下载完成: 3 个" lines
            # and neither a person nor the web UI can tell which site delivered.
            pending = {pool.submit(crawl_one, *item, keyword, args, output): (item[0], keyword)
                       for keyword in args.keywords for item in items}
            for future in as_completed(pending):
                site, keyword = pending[future]
                try:
                    record(site, keyword, future.result())
                except Exception as exc:
                    record(site, keyword, error=exc)
    if args.export:
        export_records(output, args.export, args.metadata_file or "results.jsonl")
    written = write_pdf_text(output)
    if written:
        LOG.info("已为 %s 个 PDF 生成文本", written)
    if getattr(args, "expand_citations", 0):
        session = _api_session()
        seeds = collect_run_rows(output)
        expanded = expand_citations(seeds, output, session,
                                    args.expand_citations)
        if expanded:
            # Only the new rows: persist_rows appends, and the seeds are already
            # in the file this read them from.
            persist_rows(expanded, output, "openalex-citations", "citation-graph",
                         args.metadata_file or "results.jsonl")
            index_rows(expanded, "openalex-citations")
    try:
        (output / "run-summary.json").write_text(
            json.dumps({"no_pdf": args.no_pdf, "outcomes": outcomes}, ensure_ascii=False, indent=2)
            + "\n", encoding="utf-8")
    except OSError as exc:
        LOG.warning("运行摘要写入失败: %s", exc)
    if outcomes and all(entry["count"] is None for entry in outcomes):
        print_message("所有检索任务均失败。输出目录: %s", output)
        return 1
    print_message("完成：PDF 保存目录: %s", output)


if __name__ == "__main__":
    # The return value carries a result for the one mode that has one
    # (--check-credentials).  Dropping it made that mode always exit 0, so a
    # script gating on it could never tell a blocked route from a working one.
    raise SystemExit(main())


# 这两个名字的**归属是 spider.runtime**，不能在门面上再绑一份值——那是快照，
# main() 改了写的一方、读的一方还在用旧值，表现是「命令行参数静默失效」。
# __getattr__ 让 `import academic_spider as spider; spider.SEMANTIC_SCHOLAR_API_KEY`
# 每次读到的都是当前值；要**写**请写 `spider.runtime.SEMANTIC_SCHOLAR_API_KEY`
# （`tests/test_packaging.py::LiveGlobalTests` 锁着这条）。
_LIVE_GLOBALS = frozenset({"SEMANTIC_SCHOLAR_API_KEY", "SITE_MIN_INTERVAL"})


def __getattr__(name):
    if name in _LIVE_GLOBALS:
        return getattr(runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

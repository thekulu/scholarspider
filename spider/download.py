"""
download 层。由拆包时从 academic_spider.py 切出，主程序再把名字导出。
"""
from __future__ import annotations

import ctypes
import hashlib
import html
import os
import re
import time
from pathlib import Path
from threading import Lock
from urllib.parse import urljoin, urlparse

from web.localization import print_message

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
    # 不在导入时 raise：导出、索引等不需要浏览器的功能要能正常运行。
    # make_driver() 在实际要启动浏览器时会检查 webdriver is None 并报清楚的错。
    class WebDriverException(Exception):  # type: ignore[no-redef]
        """占位：让 `except WebDriverException` 仍然是一句合法代码。"""

    By = Keys = ActionChains = WebDriverWait = None  # type: ignore[assignment]
    NoSuchWindowException = TimeoutException = WebDriverException  # type: ignore[assignment]
    StaleElementReferenceException = WebDriverException  # type: ignore[assignment]
    webdriver = None

try:
    import pypdf
except ImportError:
    pypdf = None

try:
    import requests
except ImportError:
    requests = None

from .runtime import (
    _BROWSER_ERROR_CODE,
    _ERROR_PAGE_MAX_CHARS,
    _OUTPUT_DOWNLOAD_LOCK,
    BROWSER_ERROR_MARKERS,
    _claim_title,
    already_downloaded,
    safe_name,
)
from .slider import solve_cnki_slider
from .util import LOG, canonical_url

# A local proxy that also routes domestic academic sites through an overseas
# node makes them unreachable (ERR_CONNECTION_CLOSED). Bypass the system proxy
# for the Chinese sites we crawl, leaving overseas sites proxied.
DEFAULT_PROXY_BYPASS = (
    "*.cnki.net",
    "*.cnki.com.cn",
    "*.wanfangdata.com.cn",
    "*.cqvip.com",
    "*.chaoxing.com",
    "*.nstl.gov.cn",
)


# Sites whose result list carries no file URL at all: the paper exists only
# behind a control on the detail page, so the browser must open it and click.
DETAIL_DOWNLOAD_SITES = frozenset({"cnki", "wanfang", "cqvip"})


# Verified against live detail pages: Wanfang exposes its download action as
# <a class="download buttonItem"> whose label is only "下载", and CQVIP as
# <div class="group-button-css download">.  The generic text probe cannot see
# either one's intent on its own, so each site's own control is matched first.
SITE_DOWNLOAD_SELECTORS = {
    "wanfang": ("a.download.buttonItem", "a.download"),
    "cqvip": (".group-button-css.download", ".group-button-css.zcps"),
}


_DOWNLOAD_WALL_MARKERS = (
    ("transaction", "站点要求付费或机构授权，机构账号可能已过期"),
    ("forceLogin", "站点要求登录"),
    ("authorization", "站点要求机构登录"),
)


_HIDDEN_CONTROL_JS = r"""
const node = (arguments[0] || [])
  .map(selector => document.querySelector(selector))
  .find(found => found);
if (!node) return '';
const text = (node.innerText || node.textContent || '').replace(/\s+/g, ' ').trim();
return text.slice(0, 20) + ' | ' + String(node.className || '').slice(0, 70);
"""


_INTERNAL_TARGET_PREFIXES = ("edge://", "chrome://")


_PAGE_LOAD_SCRIPT = """
return {ready: document.readyState,
        htmlLen: document.documentElement.outerHTML.length};
"""


# A page this small is still the redirect or the challenge, not the article.
_PAGE_MIN_HTML = 5000


# What a rendered article page knows about its own file.  The meta tag is the
# deliberate signal and is used first; plenty of publishers do not set it and
# only link the file from the body, where the /PDF style link is the article's
# own and an off-site .pdf is usually somebody's cited paper.
_PAGE_PDF_SCRIPT = """
const meta = document.querySelector("meta[name='citation_pdf_url']");
if (meta && meta.content) return meta.content;
const here = location.origin;
const links = Array.from(document.querySelectorAll("a[href]"))
  .map(a => a.href)
  .filter(h => h && h.toLowerCase().includes("pdf"));
const same = links.filter(h => h.startsWith(here));
return (same[0] || links[0] || "");
"""


def _close_internal_targets(driver) -> int:
    """Close browser-owned page targets the spider's own clicks left alive.

    Only browser-internal pages qualify. Under ``--attach`` the target list
    also holds the user's own tabs, and those are never ours to close.
    """
    closed = 0
    try:
        targets = driver.execute_cdp_cmd("Target.getTargets", {}).get("targetInfos", [])
    except WebDriverException:
        return closed
    for target in targets:
        target_id = target.get("targetId")
        url = target.get("url") or ""
        if not target_id or target.get("type") != "page":
            continue
        if not url.startswith(_INTERNAL_TARGET_PREFIXES):
            continue
        if _close_page_target(driver, target_id):
            closed += 1
    return closed


def _close_page_target(driver, handle: str) -> bool:
    """Close one page target, falling back to WebDriver when CDP declines."""
    if not handle:
        return False
    try:
        driver.execute_cdp_cmd("Target.closeTarget", {"targetId": handle})
        return True
    except WebDriverException:
        pass
    try:
        driver.switch_to.window(handle)
        driver.close()
        return True
    except WebDriverException:
        return False


def _download_name_matches(path: Path, title: str) -> bool:
    """Does this file look like the download that was asked for?

    Edge writes whatever name the site suggests, and those carry the paper's
    title. A new PDF that overlaps this title nowhere is somebody else's
    download finishing late -- the previous paper's, once its tab was closed --
    and filing it under this title would put the wrong paper on disk.
    """
    if len(title) < 4:
        return True
    name = path.name
    for size in (8, 6, 4):
        if size > len(title):
            continue
        for start in range(0, len(title) - size + 1):
            if title[start:start + size] in name:
                return True
    return False


def _pdf_url_from_page(driver, url: str, timeout: int) -> str:
    """Ask the browser which file on this page is the paper.

    OpenAlex hands back a DOI or a landing page whenever it has no direct file,
    and those pages are built for people: the file sits behind a link, not at a
    guessable address.  Measured on mededu.jmir.org, a plain request to the DOI,
    to the article page and to its /PDF link all answer 202 with a zero-byte
    body, while the same page in a browser renders fully and names its file.  So
    the browser reads the page and the caller downloads what it names.

    Waiting on both ``readyState`` and the length of the DOM matters: during the
    DOI redirect the page reports ``loading`` with 1317 characters for the first
    ten seconds, and a sleep alone would scrape that husk.
    """
    try:
        driver.get(url)
    except WebDriverException as exc:
        LOG.warning("[开放获取] 无法打开副本页面 %s: %s", url, str(exc)[:120])
        return ""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = driver.execute_script(_PAGE_LOAD_SCRIPT) or {}
        except WebDriverException:
            return ""
        if (state.get("ready") in {"interactive", "complete"}
                and state.get("htmlLen", 0) >= _PAGE_MIN_HTML):
            break
        time.sleep(0.3)
    else:
        LOG.warning("[开放获取] 副本页面没有渲染出来: %s", url)
        return ""
    try:
        found = str(driver.execute_script(_PAGE_PDF_SCRIPT) or "").strip()
    except WebDriverException:
        return ""
    if not found.startswith("http"):
        return ""
    return found


def _point_downloads_at(driver, folder: Path) -> bool:
    """Ask Edge to put this call's download somewhere of its own.  It says no.

    Kept as the record of a dead end, because it looks like it should work and
    costs hours every time somebody tries it again.

    The folder that is actually in force is the one ``make_driver`` wrote into
    the browser's prefs; both ``Page.setDownloadBehavior`` and
    ``Browser.setDownloadBehavior`` accept a new path, report no error, and then
    leave the file in that same prefs folder anyway -- measured twice, with the
    1.9 MB ``mededu-2026-1-e84266.pdf.crdownload`` sitting in ``output`` while
    the waiting leg stared at an empty private folder for ten seconds and gave
    up.  Passing an absolute path, as ``make_driver`` does, changes nothing.

    So a download cannot be given a folder of its own, and two concurrent crawls
    cannot be told apart by where their files land.  They are kept apart by
    ``_OUTPUT_DOWNLOAD_LOCK`` instead.
    """
    try:
        driver.execute_cdp_cmd("Page.setDownloadBehavior",
                               {"behavior": "allow",
                                "downloadPath": str(Path(folder).resolve())})
    except WebDriverException:
        return False
    return True


def browser_access_gate(driver, site: str) -> str:
    """Classify a login/verification page instead of reporting it as empty.

    A ``登录`` link in a public site header is navigation, not a wall, so the
    body checks only fire on auth-form wording or on a real password field.
    """
    try:
        body = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
        url = (driver.current_url or "").lower()
    except WebDriverException:
        return ""
    url_checks = (
        ("captcha", "captcha"), ("verify", "verification"),
        ("login", "login"), ("signin", "login"), ("sign-in", "login"),
        ("passport", "login"), ("access.clarivate.com", "institution-login"),
        ("auth=", "institution-login"),
    )
    for marker, label in url_checks:
        if marker in url:
            return label
    body_checks = (
        ("institutional access", "institution-login"),
        ("institution login", "institution-login"),
        ("sign in with", "login"),
        ("验证码", "captcha"), ("请完成验证", "verification"),
        ("滑动验证", "verification"),
    )
    for marker, label in body_checks:
        if marker in body:
            return label
    try:
        password_fields = driver.find_elements(By.CSS_SELECTOR, "input[type='password']")
    except WebDriverException:
        password_fields = []
    if password_fields and ("登录" in body or "log in" in body):
        return "login"
    return ""


def browser_page_error(driver) -> str:
    """Return a marker when the page is not the page that was asked for.

    Two families qualify.  Chromium writes its own error page, and the fixed
    list missed the code this project actually meets: Google Scholar behind a
    dead proxy reports ``ERR_CONNECTION_TIMED_OUT``, which is not
    ``ERR_TIMED_OUT``, so the page was treated as a page that loaded and the
    site was reported as "has no such paper" instead of "was never reached".  A
    shape match on a short page closes that gap for every code not seen yet.

    A WAF does the same thing with a page it writes itself, which is why the
    same list carries its markers too -- measured: cqvip answers with 412 and
    178 characters, scopus with a Cloudflare interstitial.
    """
    try:
        body = driver.find_element(By.TAG_NAME, "body").text or ""
    except WebDriverException:
        return ""
    if not isinstance(body, str):
        return ""
    for marker in BROWSER_ERROR_MARKERS:
        if marker in body:
            return marker
    if len(body) <= _ERROR_PAGE_MAX_CHARS:
        found = _BROWSER_ERROR_CODE.search(body)
        if found:
            return found.group(0)
    return ""


def browser_session(driver, url: str = ""):
    """Build a requests session carrying the browser cookies.

    Domestic hosts refuse the local proxy - the same reason make_driver hands
    Edge a --proxy-bypass-list - so a session aimed at one stops reading the
    WinINET proxy settings.
    """
    if requests is None:
        return None
    session = requests.Session()
    if url and host_bypassed(url):
        session.trust_env = False
    try:
        for cookie in driver.get_cookies():
            session.cookies.set(cookie["name"], cookie["value"], domain=cookie.get("domain"))
    except WebDriverException:
        pass
    return session


def cleanup_partial_downloads(output: Path, title: str) -> None:
    """Remove Edge temporary files belonging to one paper only."""
    prefix = safe_name(title)
    for suffix in (".crdownload", ".crd"):
        for path in output.glob(f"{prefix}*.pdf{suffix}"):
            try:
                path.unlink()
            except OSError:
                pass


def close_detail_tabs(driver, main_handle: str, result_url: str = "",
                      return_handle: bool = False, detail_handle: str = ""):
    """Close the detail tab this spider opened, switch to results, send Esc.

    ``detail_handle`` is the tab :func:`open_detail_and_click_pdf` opened, and
    it is the only tab that is ours to close: under ``--attach`` the browser
    also holds the user's own tabs, which "every page target except the result
    page" used to take down with it. Without a handle, only browser-internal
    targets are cleaned up.
    """
    def find_result_handle():
        try:
            handles = set(driver.window_handles)
        except WebDriverException:
            return None
        if main_handle in handles:
            return main_handle
        try:
            targets = driver.execute_cdp_cmd("Target.getTargets", {}).get("targetInfos", [])
        except WebDriverException:
            targets = []
        base = result_url.split("#", 1)[0] if result_url else ""
        for target in targets:
            target_id = target.get("targetId")
            target_url = target.get("url") or ""
            if target_id not in handles or target.get("type") != "page":
                continue
            if (base and target_url.startswith(base)) or "/kns8s/defaultresult/" in target_url:
                return target_id
        return None

    active = find_result_handle()
    if not active and result_url:
        try:
            driver.switch_to.new_window("tab")
            driver.get(result_url)
            active = driver.current_window_handle
        except WebDriverException:
            active = None
    if not active:
        return False

    # CDP closes renderer targets without waiting for Edge's tab/window UI.
    # This is materially faster than switching into a PDF/detail tab and
    # calling WebDriver.close() first. Exactly one of them is ours.
    if detail_handle and detail_handle != active:
        _close_page_target(driver, detail_handle)
        # CDP is best-effort: under load the target can survive the command.
        # Closing the one handle we own through WebDriver is deterministic and
        # still never touches a user tab.
        try:
            if detail_handle in driver.window_handles:
                driver.switch_to.window(detail_handle)
                driver.close()
        except WebDriverException:
            pass

    try:
        driver.switch_to.window(active)
        # The result page is active as soon as this switch succeeds. Send Esc
        # before any optional cleanup of lingering downloads-hub targets.
        esc_sent = dismiss_download_bar(driver)
        if not esc_sent:
            LOG.warning("结果页已恢复，但 Esc 未确认发送")
        LOG.info("详情页已关闭，已返回结果页，继续下一篇")
    except WebDriverException:
        return False

    # Remove browser-internal targets CDP left alive (usually
    # edge://downloads-hub) after Esc has already been delivered. This cleanup
    # cannot delay the keypress, and it never touches a user tab.
    if _close_internal_targets(driver):
        try:
            driver.switch_to.window(active)
        except WebDriverException:
            pass
    return active if return_handle else True


def cnki_verification_present(driver) -> bool:
    """Detect both redirected and in-place CNKI verification overlays."""
    try:
        current = (driver.current_url or "").lower()
        if "/verify/" in current:
            return True
        elements = driver.find_elements(By.CSS_SELECTOR, ".verifybox,.verify-img-panel,.verify-move-block")
        return isinstance(elements, (list, tuple)) and bool(elements)
    except WebDriverException:
        return False


def dismiss_download_bar(driver) -> bool:
    """Send Escape after returning to the result page to dismiss Edge UI."""
    sent = False
    try:
        driver.execute_cdp_cmd(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Escape", "code": "Escape",
             "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
        )
        driver.execute_cdp_cmd(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Escape", "code": "Escape",
             "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27},
        )
        sent = True
    except WebDriverException:
        pass
    if ActionChains is not None and Keys is not None:
        try:
            ActionChains(driver).send_keys(Keys.ESCAPE).perform()
            sent = True
        except WebDriverException:
            pass
    # Selenium targets the page renderer, while Edge's download shelf is
    # browser chrome. Post Escape to the existing Edge top-level window too,
    # without bringing the window to the foreground or opening a new one.
    if hasattr(ctypes, "windll"):
        try:
            user32 = ctypes.windll.user32
            WM_KEYDOWN, WM_KEYUP, VK_ESCAPE = 0x0100, 0x0101, 0x1B
            callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def visit(hwnd, _lparam):
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                if "Microsoft Edge" in title.value:
                    user32.PostMessageW(hwnd, WM_KEYDOWN, VK_ESCAPE, 0)
                    user32.PostMessageW(hwnd, WM_KEYUP, VK_ESCAPE, 0)
                    nonlocal sent
                    sent = True
                    return False
                return True

            user32.EnumWindows(callback_type(visit), 0)
        except Exception:
            pass
    if sent:
        LOG.info("已向结果页发送 Esc，关闭 Edge 下载栏")
    return sent


_ARXIV_PDF_LOCK = Lock()
_ARXIV_PDF_NEXT = 0.0


def _request_arxiv_pdf(session, url: str, timeout: int):
    global _ARXIV_PDF_NEXT
    with _ARXIV_PDF_LOCK:
        time.sleep(max(0.0, _ARXIV_PDF_NEXT - time.monotonic()))
        _ARXIV_PDF_NEXT = time.monotonic() + 15
        return session.get(url, timeout=timeout, stream=True, allow_redirects=False,
                           headers={"User-Agent": "ScholarSpider/1.0"})


def download_pdf(row: dict, output: Path, session, timeout: int = 30, *, public_only: bool = False):
    if not session or not row.get("pdf_url"):
        return row
    existing = already_downloaded(output, row["title"])
    if existing is not None:
        # Nothing to fetch, but the caller still needs a path and a status it
        # can count -- otherwise re-running a finished keyword reports zero
        # downloads and hands the paper to the fallback sites for nothing.
        row["pdf_path"], row["status"] = str(existing), "already_downloaded"
        LOG.info("跳过已下载论文: %s", row["title"])
        return row
    if public_only:
        url = urlparse(row["pdf_url"])
        if (url.scheme not in {"http", "https"} or url.netloc.lower() not in {"arxiv.org", "export.arxiv.org"}
                or not re.fullmatch(r"/pdf/(?:[a-zA-Z][a-zA-Z.-]*/)?\d{4,7}(?:\.\d{4,5})?(?:v\d+)?(?:\.pdf)?", url.path)):
            row["status"] = "link_only"
            return row
        pdf_url = url._replace(scheme="https", path=url.path.removesuffix(".pdf"), query="", fragment="").geturl()
    if not _claim_title(row["title"]):
        # Another site in this run is already fetching this paper.  Leaving the
        # status at "found" is honest: this caller did not fetch it, and the
        # claim holder will decide what lands on disk.
        LOG.info("同一篇论文已在本次运行中认领，跳过重复下载: %s", row["title"])
        return row
    try:
        LOG.info("开始请求 PDF 文件: %s", row["title"])
        response = (_request_arxiv_pdf(session, pdf_url, timeout) if public_only else
                    session.get(row["pdf_url"], timeout=timeout, stream=True, headers={"User-Agent": "Mozilla/5.0"}))
        if public_only and 300 <= response.status_code < 400:
            response.close()
            row["status"] = "link_only"
            return row
        if response.status_code >= 400:
            # Record why.  results.jsonl is written before any download runs, so
            # leaving the status at "found" makes a failed run indistinguishable
            # from a successful one once the console log is gone.
            LOG.warning("PDF 请求返回 HTTP %s: %s", response.status_code, row["title"])
            row["status"] = f"http_error: {response.status_code}"
            return row
        first = next(response.iter_content(65536), b"")
        if not first.startswith(b"%PDF"):
            LOG.warning("PDF 响应不是 PDF 文件: %s", row["title"])
            row["status"] = "not_a_pdf"
            return row
        target = output / f"{safe_name(row['title'])}.pdf"
        # While this file is being written, no browser leg may be taking a
        # snapshot of the folder and concluding that a brand-new PDF is the file
        # its own click produced.
        with _OUTPUT_DOWNLOAD_LOCK:
            with target.open("wb") as handle:
                handle.write(first)
                for chunk in response.iter_content(65536):
                    handle.write(chunk)
        row["pdf_path"], row["status"] = str(target), "downloaded"
    except Exception as exc:
        LOG.warning("PDF 下载请求失败 [%s]: %s", row.get("title", ""), exc)
        row["status"] = f"download_error: {str(exc)[:100]}"
    return row


def download_wall(driver, keep_handle: str) -> str:
    """Name the gate a site opened instead of the file, when it opened one.

    Wanfang answers an unentitled download with a transaction page and CQVIP
    hides the control entirely, so "no file appeared" needs a reason attached
    before the operator can tell a paywall from a broken selector.
    """
    try:
        handles = list(driver.window_handles)
    except WebDriverException:
        return ""
    try:
        for handle in handles:
            if handle == keep_handle:
                continue
            try:
                driver.switch_to.window(handle)
                url = driver.current_url or ""
            except WebDriverException:
                continue
            for marker, reason in _DOWNLOAD_WALL_MARKERS:
                if marker.lower() in url.lower():
                    return reason
    finally:
        try:
            driver.switch_to.window(keep_handle)
        except WebDriverException:
            pass
    return ""


def extract_pdf_text(path: Path, max_chars: int = 400000) -> str:
    """Plain text of a PDF, or "" when it cannot be read.

    Two cases return "" on purpose rather than failing a run that already has
    its PDFs: pypdf is an optional dependency, and a scanned PDF has no text
    layer at all -- the file is still a perfectly good download without one.
    """
    if pypdf is None:
        return ""
    try:
        reader = pypdf.PdfReader(str(path))
        chunks: list[str] = []
        total = 0
        for page in reader.pages:
            text = page.extract_text() or ""
            chunks.append(text)
            total += len(text)
            if total >= max_chars:
                break
        return "\n".join(chunks).strip()
    except Exception:
        return ""


def hidden_download_control(driver, selectors) -> str:
    """Describe a site download control that exists but cannot be clicked.

    An unauthenticated CQVIP page still renders "PDF下载" -- it just carries a
    ``hidden`` class and a 0x0 box.  Reporting that distinction tells the
    operator to log in instead of suspecting a broken selector.
    """
    if not selectors:
        return ""
    try:
        return driver.execute_script(_HIDDEN_CONTROL_JS, list(selectors)) or ""
    except WebDriverException:
        return ""


def host_bypassed(url: str, bypass=None) -> bool:
    """True when the URL's host is reached directly instead of via the proxy."""
    if bypass is None:
        bypass = DEFAULT_PROXY_BYPASS
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    for pattern in bypass or ():
        suffix = str(pattern).lstrip("*").lstrip(".").lower()
        if suffix and (host == suffix or host.endswith("." + suffix)):
            return True
    return False


def make_driver(download_dir: Path, headless: bool, attach: str | None,
                proxy_bypass=DEFAULT_PROXY_BYPASS, profile: str | None = None):
    if webdriver is None:
        raise RuntimeError("请先安装 selenium: pip install selenium")
    options = webdriver.EdgeOptions()
    options.page_load_strategy = "none"
    if headless:
        options.add_argument("--headless=new")
    if profile and not attach:
        # A fixed user-data-dir is what makes "log in once" work: the session
        # cookies survive between runs, which is the whole point for CQVIP,
        # Web of Science and Scopus.  It is skipped when attaching, because that
        # browser was started elsewhere with its own profile.
        profile_dir = Path(profile).expanduser().resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        options.add_argument("--user-data-dir=" + str(profile_dir))
        LOG.info("使用持久化浏览器配置目录: %s", profile_dir)
    bypass = [host for host in (proxy_bypass or ()) if host]
    if bypass:
        bypass_list = ";".join(["<local>"] + bypass)
        proxy_server = system_proxy_server()
        # Edge only honours --proxy-bypass-list alongside an explicit
        # --proxy-server, so pass the WinINET proxy through explicitly.
        if proxy_server:
            options.add_argument("--proxy-server=" + proxy_server)
            LOG.info("系统代理 %s 已确认；对 %d 个国内站点域名绕过代理",
                     proxy_server, len(bypass))
        options.add_argument("--proxy-bypass-list=" + bypass_list)
    # 容器里没有 user namespace，Chromium 的沙箱起不来，表现是
    # "session not created: Chrome instance exited"——实测 Edge 155 在容器里直接跑
    # `--headless=new --dump-dom` 是能出结果的，只差这两个开关。
    #
    # 这是**显式选择**：镜像里设 SPIDER_NO_SANDBOX=1，默认绝不加。拿沙箱换
    # 「容器里能跑」是个真实的取舍，不该由库替所有人做决定。
    # --disable-dev-shm-usage 同理：容器默认 /dev/shm 只有 64MB，Chromium 会在
    # 那里崩，这个开关让它改用 /tmp。
    if os.environ.get("SPIDER_NO_SANDBOX"):
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        LOG.info("SPIDER_NO_SANDBOX 已设置：关闭浏览器沙箱（只应在容器里使用）")
    prefs = {
        "download.default_directory": str(download_dir.resolve()),
        "download.prompt_for_download": False,
        "download.directory_upgrade": True,
        "plugins.always_open_pdf_externally": True,
    }
    # Images are disabled only for background runs. CAPTCHA widgets are image
    # based, so visible/attached sessions must keep them enabled.
    if headless:
        prefs["profile.managed_default_content_settings.images"] = 2
    options.add_experimental_option("prefs", prefs)
    if attach:
        options.add_experimental_option("debuggerAddress", attach)
    try:
        driver = webdriver.Edge(options=options)
    except WebDriverException as exc:
        if attach:
            raise RuntimeError(
                f"无法连接 Edge 调试端口 {attach}。请先在 PowerShell 启动：\n"
                'msedge.exe --remote-debugging-port=9222 '
                '--user-data-dir="$env:TEMP\\scholarspider-edge"\n'
                "然后重新运行 --attach 127.0.0.1:9222"
            ) from exc
        raise
    try:
        driver.execute_cdp_cmd(
            "Page.setDownloadBehavior",
            {"behavior": "allow", "downloadPath": str(download_dir.resolve())},
        )
    except WebDriverException:
        pass
    return driver


def open_background_tab(driver) -> str:
    """Create a Selenium tab without restoring a minimized Edge window."""
    before = set(driver.window_handles)
    try:
        target = driver.execute_cdp_cmd("Target.createTarget", {"url": "about:blank", "background": True})
        target_id = target.get("targetId")
    except WebDriverException:
        target_id = None
        driver.switch_to.new_window("tab")
        return driver.current_window_handle
    def new_handle(d):
        handles = set(d.window_handles)
        if target_id in handles:
            return target_id
        new_handles = handles - before
        return next(iter(new_handles), False)

    try:
        handle = WebDriverWait(driver, 5, poll_frequency=0.05).until(new_handle)
    except Exception as exc:
        raise WebDriverException("创建论文详情标签页失败") from exc
    driver.switch_to.window(handle)
    return handle


def open_detail_and_click_pdf(driver, row: dict, args) -> tuple[str, str, str]:
    """Open one paper in a new tab and click its exact PDF download button.

    Returns ``(result_handle, pdf_url, detail_handle)``. The detail handle is
    handed back so that cleanup closes exactly the tab this spider opened --
    under ``--attach`` the browser also holds the user's own tabs, and they
    are not ours to close.
    """
    main_handle = driver.current_window_handle
    detail_handle = open_background_tab(driver)
    driver.get(row["url"])
    if not wait_for_verification(driver, args.verify_timeout, not args.headless):
        return main_handle, "", detail_handle
    site_selectors = list(SITE_DOWNLOAD_SELECTORS.get(row.get("site", ""), ()))

    def find_pdf_button(d):
        # CNKI changes the button tag/class between result templates. Search
        # the rendered text in JS, then return the actual visible element so
        # Selenium performs the same user-facing click.
        return d.execute_script(
            """
            const siteNode = (arguments[0] || [])
              .map(selector => document.querySelector(selector))
              .find(node => node && node.getClientRects().length > 0);
            if (siteNode) return siteNode;
            const nodes = [...document.querySelectorAll(
              'a,button,[role="button"],.btn-dlcaj,[class*="pdf"],[class*="download"]'
            )];
            return nodes.find(node => {
              const text = (node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
              return node.getClientRects().length > 0 &&
                ((text.includes('PDF') && text.includes('\\u4e0b\\u8f7d')) ||
                 text.includes('PDF\\u4e0b\\u8f7d') || text.includes('\\u4e0b\\u8f7dPDF'));
            }) || false;
            """,
            site_selectors,
        )

    try:
        # A detail page without an entitled PDF action is common on CNKI
        # (newspaper, conference, or subscription-only records). Do not spend
        # eight seconds polling every such row before moving on.
        pdf_button = WebDriverWait(driver, 3, poll_frequency=0.05).until(find_pdf_button)
    except Exception:
        pdf_button = None
    if pdf_button is None:
        hidden = hidden_download_control(driver, site_selectors)
        if hidden:
            LOG.warning("详情页下载控件存在但不可点击（%s），通常需要登录: %s", hidden, row["title"])
        else:
            LOG.warning("详情页未找到 PDF下载控件: %s", row["title"])
        return main_handle, "", detail_handle
    raw_values = [
        pdf_button.get_attribute("href") or "",
        pdf_button.get_attribute("data-href") or "",
        pdf_button.get_attribute("data-url") or "",
        pdf_button.get_attribute("onclick") or "",
        driver.execute_script("return arguments[0].outerHTML", pdf_button) or "",
    ]
    href = ""
    for raw in raw_values:
        raw = html.unescape(raw)
        match = re.search(r"(?:https?://|/)[^'\"\s<>]+", raw)
        if not match:
            continue
        token = match.group(0)
        if token.startswith("/") and not re.search(r"pdf|download|caj|fulltext|file", raw, re.I):
            continue
        candidate = urljoin(row["url"], token).rstrip("'\")").replace("\\u0026", "&")
        if candidate.startswith(("http://", "https://", "data:")):
            href = canonical_url(candidate)
            break
    LOG.info("点击 PDF下载: %s", row["title"])
    # Always perform the visible button action. When a direct URL is exposed,
    # download_pdf() will additionally use the authenticated browser cookies
    # so Edge's download/virus-scan bubble cannot block the workflow.
    detail_url = driver.current_url
    try:
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", pdf_button)
        WebDriverWait(driver, 1, poll_frequency=0.05).until(
            lambda d: d.execute_script("return document.readyState") in ("interactive", "complete")
            and pdf_button.is_enabled()
        )
    except Exception:
        pass
    driver.execute_script(
        "window.open = function(u){ window.location.href = u; }; arguments[0].setAttribute('target', '_self');",
        pdf_button,
    )
    before_handles = set(driver.window_handles)
    try:
        pdf_button.click()
    except WebDriverException:
        if ActionChains is not None:
            try:
                ActionChains(driver).move_to_element(pdf_button).click().perform()
            except WebDriverException:
                pass
        driver.execute_script("arguments[0].click();", pdf_button)
    # Some CNKI detail templates expose the button before its click handler
    # is attached. Give the first click a short chance to change the page;
    # otherwise dispatch one automatic retry instead of waiting for a manual
    # click. This check also covers buttons that expose a direct href.
    def click_started(d):
        try:
            return set(d.window_handles) != before_handles or d.current_url != detail_url
        except WebDriverException:
            return True

    try:
        WebDriverWait(driver, 0.4, poll_frequency=0.05).until(click_started)
    except Exception:
        try:
            retry_button = find_pdf_button(driver)
            if retry_button:
                try:
                    retry_button.click()
                except WebDriverException:
                    if ActionChains is not None:
                        try:
                            ActionChains(driver).move_to_element(retry_button).click().perform()
                        except WebDriverException:
                            pass
                    driver.execute_script("arguments[0].click();", retry_button)
                LOG.info("首次点击未触发下载，已自动重试 PDF下载: %s", row["title"])
        except WebDriverException:
            pass
    # CNKI may present a slider in-place after the first click instead of
    # redirecting to /verify/. Solve it before returning to the download loop.
    if cnki_verification_present(driver):
        if not wait_for_verification(driver, args.verify_timeout, not args.headless):
            return main_handle, "", detail_handle
    # The visible button is the authoritative download action. Keep a
    # possible URL only as a fallback after the browser download is checked;
    # CNKI often exposes an HTML detail URL in href/data-url.
    if href:
        row["_fallback_pdf_url"] = href
    return main_handle, "__BROWSER_PDF_DOWNLOAD__", detail_handle


def proxy_bypass_from_args(args) -> tuple[str, ...]:
    """Resolve the effective proxy-bypass host list from CLI arguments."""
    if getattr(args, "no_proxy_bypass", False):
        return ()
    raw = getattr(args, "proxy_bypass", None)
    if raw is None:
        return DEFAULT_PROXY_BYPASS
    return tuple(part.strip() for part in str(raw).split(",") if part.strip())


def system_proxy_server() -> str:
    """Read the WinINET proxy as a single --proxy-server value.

    Returns "" when no explicit proxy is configured, or when a PAC script is
    in charge (in that case Edge keeps using the PAC and we only add bypasses).
    """
    try:
        import winreg
    except ImportError:
        return ""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        ) as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "").strip()
            try:
                pac = str(winreg.QueryValueEx(key, "AutoConfigURL")[0] or "").strip()
            except OSError:
                pac = ""
    except OSError:
        return ""
    if pac or not enabled or not server:
        return ""
    # ProxyServer may be a per-scheme list like "http=host:80;https=host:443".
    first = server.split(";")[0].strip()
    if "=" in first:
        first = first.split("=", 1)[1].strip()
    return first if "://" in first else "http://" + first


def wait_for_browser_pdf(driver, output: Path, title: str, before: set[Path],
                         timeout: int, match_name: bool = True) -> Path | None:
    """Wait for Edge to finish the transfer it just started.

    Edge writes ``<name>.pdf.crdownload`` while the bytes are arriving and
    renames it once the last one is in. A short wait therefore does not mean the
    site said no -- it means the file is still coming, and tearing the detail
    tab down at that moment aborts a download that was going to succeed.

    ``timeout`` is therefore the stall tolerance, not a total budget: while the
    partial file keeps growing the deadline keeps being pushed out, so a
    throttled site gets however long it needs and only a transfer that has
    stopped moving is given up on. A refused download writes no partial file at
    all, and is detected by a much shorter startup window instead of waiting the
    full stall budget for bytes that were never coming.

    Measured on CNKI: a 1.7 MB office PDF takes ~105 seconds to arrive, while a
    refused one reports nothing within seconds.

    ``match_name`` is the guard that keeps a late file from the previous paper
    out of this one's slot, and it works because Chinese sites name their files
    after the paper. A publisher abroad names them after its own article id
    (``mededu-2026-1-e84266.pdf``), where the title test would reject the very
    file that was asked for -- the open-access route passes ``match_name=False``
    for exactly those, having obtained the URL from the page itself.
    """
    refused: set[Path] = set()
    previous: dict[Path, tuple[int, int]] = {}
    pdf_progress = False

    def find_finished_pdf(_driver):
        nonlocal previous, pdf_progress
        pdf_progress = False
        candidates = [path for path in output.glob("*.pdf") if path not in before]
        valid = []
        current: dict[Path, tuple[int, int]] = {}
        for path in candidates:
            try:
                info = path.stat()
                if info.st_size < 5:
                    continue
                with path.open("rb") as handle:
                    if handle.read(5) != b"%PDF-":
                        continue
                stamp = (info.st_size, info.st_mtime_ns)
                current[path] = stamp
                # Edge can expose the final name before it releases the file.
                if previous.get(path) == stamp:
                    valid.append(path)
                elif (previous.get(path, (0, 0))[0] != info.st_size
                      and (not match_name or _download_name_matches(path, title))):
                    pdf_progress = True
            except OSError:
                continue
        previous = current
        if valid:
            # Only this paper's file counts: the previous paper's download can
            # land in the same folder after its tab was closed, and taking it
            # would file the wrong PDF under this title.
            mine = ([path for path in valid if _download_name_matches(path, title)]
                    if match_name else valid)
            for path in valid:
                if path not in mine and path not in refused:
                    refused.add(path)
                    LOG.warning("忽略文件名对不上本篇的 PDF: %s（在等: %s）", path.name, title)
            if mine:
                source = max(mine, key=lambda path: current[path][1])
                target = output / f"{safe_name(title)}.pdf"
                if source != target:
                    if target.exists():
                        target = output / f"{safe_name(title)}_{hashlib.sha1(str(source).encode()).hexdigest()[:8]}.pdf"
                    try:
                        source.replace(target)
                    except OSError as exc:
                        # Another site's crawl can still hold the file it just
                        # finished (measured: WinError 32 while three API sites
                        # ran at once).  That is a race, not a paper this run
                        # obtained, so report the miss instead of letting the
                        # exception take the whole site task down.
                        LOG.warning("无法归位下载好的 PDF（可能被并发任务占用）: %s", exc)
                        return None
                return target
        return False

    def partial_downloads() -> list[Path]:
        # A publisher's own name for the file shares nothing with the title, so
        # in that mode the partial has to be recognised by its suffix alone --
        # it is the only transfer this call started.
        prefix = f"{safe_name(title)}*" if match_name else "*"
        found: list[Path] = []
        for suffix in (".crdownload", ".crd"):
            found.extend(output.glob(f"{prefix}.pdf{suffix}"))
        return found

    def partial_size() -> int:
        total = 0
        for path in partial_downloads():
            try:
                total += path.stat().st_size
            except OSError:
                continue
        return total

    # One clock, not two. A download that is coming may still take its time to
    # write the first byte -- eleven seconds, measured -- so "nothing yet" is
    # not evidence of a refusal and does not get a shorter budget than a stall.
    # Every new byte resets the deadline; when it runs out, the partial size
    # tells the two cases apart for the log.
    started = False
    deadline = time.monotonic() + timeout
    last_size = partial_size()
    while True:
        result = find_finished_pdf(driver)
        if result:
            cleanup_partial_downloads(output, title)
            return result
        size = partial_size()
        now = time.monotonic()
        if pdf_progress:
            deadline = now + timeout
        if size and size != last_size:
            if not started:
                started = True
                LOG.info("浏览器下载中，等文件落盘: %s", title)
            last_size = size
            deadline = now + timeout
        elif now >= deadline:
            if size:
                LOG.warning("浏览器下载停滞在 %d 字节，放弃: %s", size, title)
            else:
                LOG.warning("浏览器没有写出任何文件，放弃: %s（在等: %s）",
                            title, timeout)
            return None
        time.sleep(0.2)


def wait_for_verification(driver, timeout: int, headed: bool) -> bool:
    if not cnki_verification_present(driver):
        return True
    if solve_cnki_slider(driver, timeout=timeout):
        print_message("CNKI OpenCV 滑块验证已完成，继续下载。")
        return True
    if not headed:
        print_message("检测到验证页面，但当前是无头模式；请使用 --headed 或 --attach 连接浏览器。")
        return False
    print_message("检测到验证页面，请在浏览器中手动完成验证；完成后将自动继续。")
    try:
        WebDriverWait(driver, timeout, poll_frequency=0.1).until(
            lambda d: not cnki_verification_present(d)
        )
        LOG.info("验证已完成，继续处理当前页面: %s", driver.current_url)
        print_message("验证已完成，继续下载。")
        return True
    except Exception:
        try:
            LOG.warning("验证等待超时: url=%s title=%s", driver.current_url, driver.title)
        except WebDriverException:
            LOG.warning("验证等待超时且浏览器会话已断开")
        return False


def wake(driver):
    """Activate the current tab without opening another browser window."""
    try:
        driver.switch_to.window(driver.current_window_handle)
        driver.execute_cdp_cmd("Page.bringToFront", {})
        driver.maximize_window()
        # Selenium/CDP activates the tab, but Windows may still leave Edge
        # behind another application. Bring an existing Edge top-level window
        # forward without launching a second browser process.
        if hasattr(ctypes, "windll"):
            user32 = ctypes.windll.user32
            callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

            def visit(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                title = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title, 512)
                if "Microsoft Edge" in title.value:
                    user32.ShowWindow(hwnd, 9)
                    user32.SetForegroundWindow(hwnd)
                    return False
                return True

            user32.EnumWindows(callback_type(visit), 0)
    except WebDriverException:
        pass


def write_pdf_text(output: Path, overwrite: bool = False) -> int:
    """Write a ``.txt`` beside every PDF that does not have one yet.

    Side-by-side rather than in a sub-directory so a paper and its text stay
    together when the folder is moved.  Returns how many were written.
    """
    if pypdf is None:
        LOG.warning("未安装 pypdf，跳过文本提取（pip install pypdf）")
        return 0
    written = 0
    for pdf in sorted(output.glob("*.pdf")):
        target = pdf.with_suffix(".txt")
        if target.exists() and not overwrite:
            continue
        text = extract_pdf_text(pdf)
        if not text:
            LOG.info("未提取到文本（可能是扫描件）: %s", pdf.name)
            continue
        try:
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            LOG.warning("文本写入失败 %s: %s", target.name, exc)
            continue
        written += 1
    return written

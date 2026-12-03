"""
fallback 层。由拆包时从 academic_spider.py 切出，主程序再把名字导出。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import quote, urlparse

from . import runtime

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

try:
    import requests
except ImportError:
    requests = None

from .download import _pdf_url_from_page, browser_session, download_pdf, wait_for_browser_pdf
from .runtime import (
    _CJK_CHAR,
    _LATIN_CHAR,
    _OUTPUT_DOWNLOAD_LOCK,
    _THROTTLED_HOSTS,
    CROSSREF_LOOKUP,
    MAX_CITATION_SEEDS,
    OPENALEX_SEARCH,
    OPENALEX_SEARCH_SIZE,
    OPENALEX_WORK,
    _chunks,
    _looks_like_pdf,
    _pdf_ok,
    _retry_after_seconds,
    _title_matches,
    already_downloaded,
)
from .util import LOG

# The endpoint is a constant rather than a literal so it can be pointed at a
# local stand-in.  The three credential-gated routes cannot be exercised
# without an entitlement, so the only way to test the key header and the
# response parsing is to answer them locally; see tests/fake_sites.py.
SEMANTIC_SCHOLAR_SEARCH_URL = "https://api.semanticscholar.org/graph/v1/paper/search"


def _api_get(session, url: str, params: dict, timeout: int = 20, attempts: int = 4):
    """GET an API endpoint, backing off when the service rate-limits.

    Semantic Scholar throttles anonymous callers from a pool shared by every
    unauthenticated request, and answers 429 while that pool is under pressure
    -- measured here as three 429s inside eight seconds for a single keyword.

    A key does not raise the ceiling.  The published introductory limit for a
    key is **1 request per second**, which is lower than the anonymous pool's
    headline rate; what it buys is a quota that no other caller can consume,
    not a bigger one.  Either way the retries below are what turn a transient
    throttle into a normal result instead of an empty keyword.

    **一个主机被限流到放弃之后，整次运行不再问它**（`_THROTTLED_HOSTS`）。
    浏览器腿早有 `args.unreachable_sites` 做同一件事；API 腿缺了这一层，于是
    同一个 429 会在每一篇论文上重付一遍。实测 OpenAlex 的 `Retry-After: 60`
    让每篇论文白等 240 秒——pubmed 275 秒、researchgate 270 秒，其中 240 秒
    是纯等待。熔断按**主机**而不是「API 腿」整体记录：Crossref 好好的，不该
    因为 OpenAlex 被限流而一起停掉。
    """
    host = urlparse(url).netloc
    if host in _THROTTLED_HOSTS:
        # 抛的是 requests.RequestException 的子类，和 `raise_for_status()` 同一族，
        # 所以每一处调用方本来就有的 `except (OSError, ValueError,
        # requests.RequestException)` 都能接住——不需要改任何调用点。
        raise requests.RequestException(f"{host} 本次运行已因限流放弃，跳过")
    delay = 2.0
    last_error = None
    for attempt in range(attempts):
        try:
            response = session.get(url, params=params, timeout=timeout)
        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 >= attempts:
                raise
            time.sleep(delay)
            delay *= 2
            continue
        if response.status_code in {429, 503}:
            if attempt + 1 < attempts:
                wait = _retry_after_seconds(response, delay)
                LOG.info("API 限流 HTTP %s，%.0f 秒后重试: %s",
                         response.status_code, wait, url)
                time.sleep(wait)
                delay = max(delay * 2, wait)
                continue
            _THROTTLED_HOSTS.add(host)
            LOG.warning("API 端点持续限流，本次运行不再请求 %s（后续论文直接跳过这一腿）",
                        host)
            response.raise_for_status()
        response.raise_for_status()
        return response
    if last_error is not None:
        raise last_error
    return None


def _api_session():
    if requests is None:
        return None
    session = requests.Session()
    session.headers.update({
        "User-Agent": "scholarspider/1.0 (academic metadata client)",
        "Accept": "application/json, application/xml, text/xml;q=0.9, */*;q=0.8",
    })
    if runtime.SEMANTIC_SCHOLAR_API_KEY:
        session.headers["x-api-key"] = runtime.SEMANTIC_SCHOLAR_API_KEY
    return session


def _crossref_doi(title: str, session) -> str:
    """Ask Crossref for a DOI, accepting only a confident title match."""
    try:
        response = _api_get(session, CROSSREF_LOOKUP,
                            {"query.bibliographic": title, "rows": 3, "select": "DOI,title"},
                            timeout=20, attempts=2)
        items = (response.json().get("message") or {}).get("items") or []
    except (OSError, ValueError, requests.RequestException) as exc:
        LOG.warning("[开放获取] Crossref 反查失败: %s", exc)
        return ""
    for item in items:
        titles = item.get("title") or [""]
        if _title_matches(title, titles[0] if titles else ""):
            return item.get("DOI") or ""
    return ""


def _fetch_open_access_pdf(driver, output: Path, title: str, pdf_url: str, args) -> Path | None:
    """Download the file the page named, holding the output folder while doing it."""
    with _OUTPUT_DOWNLOAD_LOCK:
        before = {path for path in output.glob("*.pdf")}
        try:
            driver.get(pdf_url)
        except WebDriverException as exc:
            LOG.warning("[开放获取] 浏览器无法打开文件链接: %s", str(exc)[:120])
            return None
        # match_name=False: the publisher's file name shares nothing with the
        # title, so the title test would reject the very file that was asked for.
        # The lock is what makes the weaker test safe.
        return wait_for_browser_pdf(driver, output, title, before,
                                    args.download_timeout, match_name=False)


def _open_access_pdf_url(payload: dict) -> str:
    """Pick the most downloadable open-access URL from an OpenAlex work.

    Ranked: a repository file first (arXiv, PMC, an institutional archive --
    publisher-hosted OA PDFs answer a bare request with 403), then any other
    location's file, and a bare landing page last, because the browser can still
    follow that one to the file.  Within a class, a file-shaped URL wins.
    """
    ranked = []
    for location in payload.get("locations") or []:
        pdf_url = location.get("pdf_url")
        if not (location.get("is_oa") and pdf_url):
            continue
        source_type = (location.get("source") or {}).get("type") or ""
        ranked.append((0 if source_type == "repository" else 1, pdf_url))
    oa_url = (payload.get("open_access") or {}).get("oa_url") or ""
    if oa_url and _looks_like_pdf(oa_url):
        ranked.append((2, oa_url))
    if not ranked:
        return ""
    ranked.sort(key=lambda item: (item[0], 0 if _looks_like_pdf(item[1]) else 1))
    return ranked[0][1]


def _open_access_via_browser(driver, output: Path, probe: dict, oa_url: str, args):
    """Fetch an open-access copy the way a reader would, not the way a script does.

    A refusing copy is refused by a bot filter, not by an entitlement, and the
    answer to a bot filter is the browser.  The page names its file, Edge
    downloads it, and the partial-file clock in ``wait_for_browser_pdf`` gives a
    slow publisher however long it actually needs.
    """
    title = (probe.get("title") or "").strip()
    pdf_url = _pdf_url_from_page(driver, oa_url, args.download_timeout)
    if pdf_url:
        LOG.info("[开放获取] 页面上找到文件链接，改用浏览器下载: %s", pdf_url)
        landed = _fetch_open_access_pdf(driver, output, title, pdf_url, args)
        if landed:
            return {"status": "downloaded", "pdf_path": str(landed)}
    # Either the page named no file or the file never arrived.  Copying the
    # browser's cookies into a request is what is left, and it is still worth
    # one shot on the hosts that only check a referrer.
    LOG.info("[开放获取] 直接请求未成功，改用浏览器重试: %s", oa_url)
    return download_pdf(probe, output, browser_session(driver, oa_url),
                        timeout=args.download_timeout)


def _openalex_doi(row: dict) -> str:
    """The DOI a row already carries, if any.

    Deliberately not resolved through Crossref by title: that costs a request
    per paper and can answer with a different work, which would silently grow
    the citation graph from the wrong starting point.

    ``quality_tags`` is one of the places a row carries its DOI: PubMed records
    the publisher DOI there (``PubMed, DOI:10.1159/...``) and leaves ``doi``
    empty, so looking only at ``doi``/``url``/``pdf_url`` made citation
    expansion skip an entire PubMed-only run with "没有可用的 DOI".
    """
    for key in ("doi", "url", "pdf_url", "quality_tags"):
        found = re.search(r"10\.\d{4,9}/[^\s\"'<>,;]+", str(row.get(key) or ""))
        if found:
            return found.group(0).rstrip(".")
    return ""


def driver_alive(driver) -> bool:
    """Tell whether the browser session can still be driven.

    Once a session dies every later ``driver`` call raises, so the recovery
    passes ask once up front instead of failing once per paper per site.
    """
    if driver is None:
        return False
    try:
        # Touching a property is the probe: a dead session raises here and
        # nowhere earlier, which is exactly what "is it still drivable" means.
        _ = driver.window_handles
    except WebDriverException:
        return False
    return True


def expand_citations(rows, output: Path, session, limit: int) -> list[dict]:
    """Download open-access full texts of the works the collected rows cite.

    A literature review is built by following references, not by asking one
    keyword of ten sites.  This walks exactly one step: ask OpenAlex what the
    collected works cite, keep the ones that are open access, fetch them.

    One step only, on purpose.  Recursing would turn a bounded keyword run into
    an unbounded crawl of the citation graph -- a different tool with a
    different cost profile.  Papers without a DOI are skipped rather than
    resolved by title, because a wrong starting point poisons every step that
    follows it.
    """
    if session is None or limit <= 0:
        return []
    seeds = []
    for row in rows:
        doi = _openalex_doi(row)
        if doi and doi not in seeds:
            seeds.append(doi)
    if not seeds:
        LOG.info("[引用扩展] 已收集的论文里没有可用的 DOI，跳过")
        return []

    referenced: list[str] = []
    for doi in seeds[:MAX_CITATION_SEEDS]:
        try:
            response = _api_get(session, OPENALEX_WORK + quote(doi),
                                params={"select": "referenced_works"}, timeout=20)
            for work in (response.json() or {}).get("referenced_works") or []:
                if work not in referenced:
                    referenced.append(work)
        except (OSError, ValueError, requests.RequestException) as exc:
            LOG.info("[引用扩展] 取 %s 的参考文献失败: %s", doi, exc)
            continue
    if not referenced:
        LOG.info("[引用扩展] %s 篇种子论文没有可用的参考文献记录", len(seeds))
        return []
    LOG.info("[引用扩展] %s 篇种子论文共引用 %s 篇，取其中开放获取的",
             len(seeds), len(referenced))

    ids = [item.rsplit("/", 1)[-1] for item in referenced if item]
    candidates: list[dict] = []
    for batch in _chunks(ids, 50):
        try:
            response = _api_get(session, OPENALEX_SEARCH, params={
                "filter": "openalex_id:" + "|".join(batch),
                "per-page": len(batch),
                "select": "id,display_name,doi,open_access,locations",
            }, timeout=30)
            candidates.extend((response.json() or {}).get("results") or [])
        except (OSError, ValueError, requests.RequestException) as exc:
            LOG.info("[引用扩展] 批量查询失败: %s", exc)
            continue

    downloaded: list[dict] = []
    for work in candidates:
        if len(downloaded) >= limit:
            break
        pdf_url = _open_access_pdf_url(work)
        title = " ".join(str(work.get("display_name") or "").split())
        if not pdf_url or not title:
            continue
        if already_downloaded(output, title) is not None:
            continue
        row = {
            "site": "openalex-citations", "title": title,
            "url": work.get("doi") or "", "authors": "", "date": "",
            "abstract": "", "citation_count": 0,
            "quality_tags": "OpenAlex 引文", "pdf_url": pdf_url,
            "status": "found", "recovered_by": "citation-graph",
        }
        fetched = download_pdf(row, output, session, timeout=60)
        if _pdf_ok(fetched):
            downloaded.append(dict(fetched, status="open-access",
                                   recovered_by="citation-graph"))
    LOG.info("[引用扩展] 从参考文献里取得 %s 篇开放获取全文", len(downloaded))
    return downloaded


def open_access_download(rows: list[dict], args, output: Path, driver=None) -> list[dict]:
    """Try a legal open-access copy for rows no site would hand over.

    Only unfinished rows are considered, a DOI already on the row beats a title
    lookup, and resolve_open_access() refuses any hit whose title does not match
    -- so a miss never becomes the wrong file.  A copy that refuses a plain
    request is not necessarily closed: the hosters put a bot filter in front of
    their files, so the browser takes over and downloads what the page names.
    """
    if not getattr(args, "oa_fallback", False):
        return []
    recovered = []
    session = None
    pending = [row for row in rows
               if not _pdf_ok(row) and not row.get("_oa_tried")]
    # Open access costs one API lookup per paper, so the sites' fallback budget
    # does not apply here: every unfinished paper gets a chance at a legal copy.
    for row in pending:
        title = (row.get("title") or "").strip()
        if not title:
            continue
        row["_oa_tried"] = True
        if session is None:
            session = _api_session()
        if session is None:
            return recovered
        oa_url = resolve_open_access(title, row.get("doi") or "", session)
        if not oa_url:
            continue
        # Say so before the download: a 403 from the hoster afterwards is then
        # readable as "the copy exists but refused us", not "nothing was tried".
        LOG.info("[开放获取] 找到合法副本，尝试下载: %s -> %s", title, oa_url)
        probe = dict(row, pdf_url=oa_url)
        result = download_pdf(probe, output, session, timeout=args.download_timeout)
        if not _pdf_ok(result) and driver_alive(driver):
            # The copy is behind a bot filter rather than a paywall: let the
            # browser reach the page and Edge fetch the file the page names.
            result = _open_access_via_browser(driver, output, probe, oa_url, args)
        if _pdf_ok(result):
            row["status"] = "open-access"
            row["open_access_url"] = oa_url
            row["open_access_path"] = result.get("pdf_path", "")
            recovered.append(dict(
                probe, status="open-access", recovered_by="open-access",
                open_access_url=oa_url, open_access_path=result.get("pdf_path", "")))
            LOG.info("[开放获取] 已取得合法全文: %s", title)
    return recovered


def openalex_recover(title: str, output: Path, session) -> dict | None:
    """Recover a title's full text through OpenAlex, without a browser.

    This exists because the configured browser fallback is
    ``cnki,google-scholar``: Chinese papers have CNKI and Latin-script papers
    have Google Scholar, and when Scholar is unreachable -- measured: 21 seconds
    of ``ERR_CONNECTION_TIMED_OUT`` per title in one run, a plain 0-result page
    in the next -- Latin-script papers have no route left.  An API leg costs a
    second or two and cannot be blocked by a WAF.

    The trap is that ``search`` is a relevance search, not a title lookup:
    measured, a query for a specific breast-imaging paper returned
    "Identification of molecular apocrine breast tumours by microarray analysis"
    as its top hit.  So a result is accepted only when ``_title_matches`` clears
    MIN_TITLE_SIMILARITY -- the same gate the browser fallback uses, because a
    wrong full text is worse than a missing one.  Chinese titles are skipped for
    the same reason ``resolve_open_access`` skips them: OpenAlex does not index
    them, so the call would only return lookalikes.
    """
    if session is None or not title:
        return None
    if _CJK_CHAR.search(title) and not _LATIN_CHAR.search(title):
        return None
    try:
        response = _api_get(session, OPENALEX_SEARCH, params={
            "search": title,
            "per-page": OPENALEX_SEARCH_SIZE,
            "select": "id,display_name,doi,open_access,locations",
        }, timeout=20)
        results = (response.json() or {}).get("results") or []
    except (OSError, ValueError, requests.RequestException) as exc:
        LOG.info("[回退] OpenAlex 查询失败: %s", exc)
        return None
    for work in results:
        candidate = " ".join(str(work.get("display_name") or "").split())
        if not _title_matches(title, candidate):
            continue
        pdf_url = _open_access_pdf_url(work)
        if not pdf_url:
            LOG.info("[回退] OpenAlex 命中但无开放获取全文: %s", candidate[:60])
            return None
        LOG.info("[回退] OpenAlex 命中（相似度达标）: %s", candidate[:60])
        row = {
            "site": "openalex", "title": candidate,
            "url": work.get("doi") or "", "authors": "", "date": "",
            "abstract": "", "citation_count": 0,
            "quality_tags": "OpenAlex", "pdf_url": pdf_url, "status": "found",
        }
        fetched = download_pdf(row, output, session, timeout=60)
        if _pdf_ok(fetched):
            return fetched
        return None
    return None


def resolve_open_access(title: str, doi: str = "", session=None) -> str:
    """Return a legal open-access PDF URL for a paywalled paper, or "".

    OpenAlex is the source: no key and no registration.  A DOI comes from the
    row when the site supplied one, otherwise Crossref resolves it by title --
    and either way the answered work must still match the requested title before
    its URL is trusted.  Chinese titles are skipped outright: the earlier probe
    found a 404 for a real CNKI DOI and unrelated hits when searching by title.
    """
    if not title:
        return ""
    if _CJK_CHAR.search(title):
        # Probe result: a real CNKI DOI answered 404 from OpenAlex, and a title
        # search returned unrelated papers -- so this route is not worth a call.
        LOG.info("[开放获取] 中文文献跳过开放获取查询: %s", title)
        return ""
    session = session or _api_session()
    if session is None:
        return ""
    if not doi:
        doi = _crossref_doi(title, session)
    if not doi:
        LOG.info("[开放获取] 未能确认这篇论文的 DOI（标题过于宽泛或未被 Crossref 收录）: %s", title)
        return ""
    try:
        response = _api_get(session, OPENALEX_WORK + quote(doi),
                            {"select": "title,open_access,locations"}, timeout=20, attempts=2)
        payload = response.json()
    except (OSError, ValueError, requests.RequestException) as exc:
        LOG.warning("[开放获取] OpenAlex 查询失败 %s: %s", doi, exc)
        return ""
    if not _title_matches(title, payload.get("title") or ""):
        LOG.warning("[开放获取] OpenAlex 返回的标题与原文不一致，拒绝使用: %s", title)
        return ""
    access = payload.get("open_access") or {}
    if not access.get("is_oa"):
        LOG.info("[开放获取] 这篇论文没有开放获取版本: %s", title)
        return ""
    return _open_access_pdf_url(payload)

"""
runtime 层。由拆包时从 academic_spider.py 切出，主程序再把名字导出。
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

try:
    from . import index as spider_index
except ImportError:
    spider_index = None



BROWSER_ERROR_MARKERS = (
    "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_RESET", "ERR_NAME_NOT_RESOLVED",
    "ERR_INTERNET_DISCONNECTED", "ERR_TIMED_OUT", "ERR_CONNECTION_TIMED_OUT",
    "ERR_CONNECTION_REFUSED", "ERR_ADDRESS_UNREACHABLE", "ERR_EMPTY_RESPONSE",
    "ERR_PROXY_CONNECTION_FAILED", "ERR_NETWORK_CHANGED", "ERR_CERT_",
    "This site can’t be reached", "This site can't be reached",
    # A Chinese-locale Edge renders the same page in Chinese, so the English
    # codes above are not the whole of it.
    "无法访问此页面", "响应时间太长", "检查代理和防火墙",
    # A WAF answers with a page of its own, and that page loads like any other:
    # cqvip returns "412 Precondition Failed" as 178 characters of text and
    # scopus serves a Cloudflare interstitial.  Neither carries an ERR_ code, so
    # both were accepted as rendered result pages and the run reported "the site
    # has no more results" for a site that never answered a single request.
    "412 Precondition Failed", "Precondition Failed",
    "Attention Required!", "Sorry, you have been blocked",
    "Cloudflare Ray ID", "Access restricted", "fault filter abort",
)


# Wanfang and CQVIP answer an unentitled download with a paywall, yet the very
# same paper is often legally open elsewhere.  These lookups only trust a hit
# whose title still matches the request, because a wrong full text is worse
# than a missing one.
CROSSREF_LOOKUP = "https://api.crossref.org/works"


GENERIC_RESULT_SELECTORS = (
    "a.result-title", "a.title", "a.item-title", ".result-item a",
    ".search-result a", "article a", "h3 a", "h2 a",
)


# Auto paging stops here even when --limit is larger: past a handful of pages a
# site starts rate-limiting, and a short run beats a blocked one.
MAX_AUTO_PAGES = 10


MAX_CITATION_SEEDS = 20


MAX_YEAR_FACETS = 6


MIN_TITLE_SIMILARITY = 0.86


OPENALEX_SEARCH = "https://api.openalex.org/works"


OPENALEX_SEARCH_SIZE = 5


OPENALEX_WORK = "https://api.openalex.org/works/doi:"


SEMANTIC_SCHOLAR_API_KEY = os.environ.get("S2_API_KEY", "").strip()


SITES = {
    # Keep the kns8 entry path. The 302 to kns8s is what initialises the result
    # session -- it appends korder= and makes the source-category panel render.
    # Jumping straight to kns8s lands on the same page but leaves that panel
    # unrendered, and apply_cnki_ranking then finds zero source controls.
    "cnki": "https://kns.cnki.net/kns8/defaultresult/index?kw={query}",
    "wanfang": "https://s.wanfangdata.com.cn/paper?q={query}",
    "cqvip": "https://www.cqvip.com/search?k={query}",
    "baidu-scholar": "https://xueshu.baidu.com/s?wd={query}",
    "google-scholar": "https://scholar.google.com/scholar?q={query}",
    "pubmed": "https://pubmed.ncbi.nlm.nih.gov/?term={query}",
    "arxiv": "https://arxiv.org/search/?query={query}&searchtype=all",
    "semantic-scholar": "https://www.semanticscholar.org/search?q={query}",
    "researchgate": "https://www.researchgate.net/search/publication?q={query}",
    "web-of-science": "https://www.webofscience.com/wos/woscc/basic-search",
    "scopus": "https://www.scopus.com/results/results.uri?sort=plf-f&src=s&sot=b&sdt=b&sl={query}",
}


# Sites whose result cards expose no anchors at all: readiness and extraction
# both key off the card container, never a link.
SITES_WITHOUT_RESULT_ANCHORS = frozenset({"wanfang"})


# Keep the short, stable ``cnki`` key for backwards compatibility while also
# accepting the site's public host when it is supplied to ``--sites``.
SITE_ALIASES = {
    "kns.cnki.net": "cnki",
}


SITE_CARD_FIELD_SELECTORS = {
    "wanfang": {"authors": [".item-author", ".author", ".authors"],
                 "date": [".item-date", ".date", ".publish-date"],
                 "abstract": [".item-abstract", ".abstract", ".summary"],
                 "quality_tags": [".item-source", ".source", ".journal"]},
    "cqvip": {"authors": [".author", ".authors", ".writer"],
               "date": [".date", ".publish-time"],
               "abstract": [".abstract", ".summary", ".intro"],
               "quality_tags": [".source", ".journal", ".type"]},
    # .gs_a carries authors, year and venue on one line and .gs_fl is just a
    # toolbar of links, so the tag list stays empty here and the venue is filled
    # in by _refine_scholar_metadata.
    "google-scholar": {"authors": [".gs_a"], "date": [".gs_a"],
                         "abstract": [".gs_rs"], "quality_tags": []},
    "pubmed": {"authors": [".authors-list", ".full-view"],
                "date": [".docsum-journal-citation"],
                "abstract": [".docsum-snippet", ".abstract"],
                "quality_tags": [".docsum-journal-citation"]},
    "arxiv": {"authors": [".authors"], "date": [".is-size-7"],
               "abstract": [".abstract"], "quality_tags": [".primary-subject"]},
    "semantic-scholar": {"authors": ["[data-test-id*='author']", ".authors"],
                           "date": ["[data-test-id*='date']", ".year"],
                           "abstract": ["[data-test-id*='abstract']", ".snippet"],
                           "quality_tags": ["[data-test-id*='venue']", ".venue"]},
    "researchgate": {"authors": [".nova-legacy-v-person-inline-item__fullname",
                                  "[itemprop='author'] [itemprop='name']",
                                  "[class*='author']"],
                       "date": [".nova-legacy-v-publication-item__meta-data-item span",
                                ".nova-legacy-v-publication-item__meta-right li span"],
                       "abstract": ["[class*='abstract']", "[class*='snippet']"],
                       "quality_tags": [".nova-legacy-v-publication-item__badge",
                                        "[class*='badge']"]},
    "web-of-science": {"authors": ["[data-ta='author']", "[class*='author']"],
                        "date": ["[data-ta='date']", "[class*='date']"],
                        "abstract": ["[data-ta='abstract']", "[class*='abstract']"],
                        "quality_tags": ["[data-ta='source']", "[class*='journal']"]},
    "scopus": {"authors": ["[class*='author']"], "date": ["[class*='date']"],
                "abstract": ["[class*='abstract']"], "quality_tags": ["[class*='source']"]},
}


# --- request pacing ------------------------------------------------------
#
# Nothing here is a response to an observed block: measured behaviour is that
# the sites answer at full speed.  It is there because a multi-keyword,
# multi-page run against ten sites issues a lot of requests in a burst, and a
# site that starts refusing would look exactly like a site that has nothing --
# the failure mode this project has spent the most effort learning to tell
# apart.  Default 0 keeps every existing command byte-identical.
SITE_MIN_INTERVAL = 0.0


# The public result cards are intentionally kept separate from the generic
# fallback selectors.  These profiles let the parser keep useful metadata
# when a site changes the surrounding layout, while the browser workflow can
# still report a clear access/verification state for restricted services.
SITE_PROFILES = {
    "cnki": {
        "mode": "browser",
        "access": "verification-prone",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "quality_tags", "pdf_url"),
        # Only verified controls are listed here; the browser workflow drives
        # each one through the site's own rendered widgets.
        "controls": {
            "sort": "被引降序（apply_cnki_ranking 先全选来源类别再切换排序）",
            "filter": "来源类别 7 项一键全选：北大核心/CSSCI/CSCD/WJCI/AMI/EI/SCI",
            "download": "详情页 PDF下载控件（open_detail_and_click_pdf）",
        },
    },
    "wanfang": {
        "mode": "browser",
        "access": "login-or-public",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "quality_tags", "pdf_url"),
        "controls": {
            "sort": "被引频次（.sort-area .sort-item，apply_wanfang_ranking）",
            "filter": "7 维 facet：获取范围/资源类型/年份/语种/来源数据库/作者/机构（apply_wanfang_facets）",
            "download": "详情页 a.download.buttonItem，href 指向 oss.wanfangdata.com.cn/file/download/perio_{id}.aspx",
        },
        # 实测：机构 IP 被识别（zky_shgdyjy）但该刊不在已购清单，点击下载 302 到
        # my.wanfangdata.com.cn/user/transaction，页面写明「您的机构账号已过期」，￥3.00/篇。
        "entitlement": "机构订阅或按篇付费（实测跳转交易页）",
    },
    "cqvip": {
        "mode": "browser",
        "access": "verification-prone",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "quality_tags", "pdf_url"),
        "controls": {
            "sort": "被引量（.conditionCss，apply_cqvip_ranking）",
            "filter": "语种/类型/获取类型/年份/学科/核心收录六维 + 二次检索",
            "download": "详情页 .group-button-css.download（文本「PDF下载」）",
        },
        # 实测：未登录时 .download / .zcps / .zxyd 三个控件都带 hidden 类，
        # display:none、0x0；页面上唯一可点的 .group-button-css 是「职称评审材料」。
        "entitlement": "登录且该刊有全文权限（实测控件 display:none）",
    },
    "baidu-scholar": {
        "mode": "browser",
        "access": "verification-prone",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "pdf_url"),
        "entitlement": "部分条目可免费下载，多数跳转出版方",
    },
    "google-scholar": {
        "mode": "browser",
        "access": "verification-prone",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "pdf_url"),
    },
    "pubmed": {
        "mode": "api-first",
        "access": "public-api",
        "api": "pubmed",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "pdf_url"),
    },
    "arxiv": {
        "mode": "api-first",
        "access": "public-api",
        "api": "arxiv",
        "metadata": ("title", "authors", "date", "abstract", "pdf_url"),
    },
    "semantic-scholar": {
        "mode": "api-first",
        "access": "public-api",
        "api": "semantic-scholar",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "pdf_url"),
    },
    "researchgate": {
        "mode": "browser",
        "access": "login-or-verification",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "pdf_url"),
    },
    "web-of-science": {
        "mode": "browser",
        "access": "institution-login",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "quality_tags", "pdf_url"),
    },
    "scopus": {
        "mode": "browser",
        "access": "institution-login",
        "metadata": ("title", "authors", "date", "abstract", "citation_count", "quality_tags", "pdf_url"),
    },
}


SITE_RESULT_SELECTORS = {
    "wanfang": (
        # Wanfang renders result cards as Vue components whose title is a
        # span, not an anchor, so the card container is the readiness signal.
        ".normal-list", ".periodical-list",
    ),
    "cqvip": ("a.title", ".search-result a"),
    "baidu-scholar": ("div.result h3 a", "div.sc_default_result h3 a", "h3.t a"),
    "google-scholar": ("div.gs_ri h3 a", "h3.gs_rt a"),
    "pubmed": ("article.full-docsum a.docsum-title", "a.docsum-title"),
    "arxiv": ("li.arxiv-result p.title a", "li.arxiv-result a[href*='/abs/']"),
    "semantic-scholar": ("a[data-test-id='title-link']", "a[href*='/paper/']"),
    "researchgate": (
        # ResearchGate renders its result titles as nova-legacy anchors whose
        # href is a *relative* path with no leading slash, so the usual
        # "*/publication/*" test never matches; the itemprop microdata is the
        # stable hook. Order matters: the same publication URL also appears on
        # a "Source" link earlier in the card, and extract() keeps the first
        # title it sees for a URL, so the precise selector must run first.
        "[itemprop='headline'] a",
        ".nova-legacy-v-publication-item__title a",
        "a[href*='publication/']",
    ),
    "web-of-science": ("a[href*='/wos/woscc/full-record/']", "[data-ta='item-title'] a"),
    "scopus": ("a[href*='record/display.uri']", "a[href*='/record/']"),
}


# A Chromium error page always carries its own code, and the list above can only
# ever hold the ones seen so far.  Matching the shape instead covers the rest --
# only on a page short enough to be an error page, because prose about network
# errors in a real article would otherwise trip it.
_BROWSER_ERROR_CODE = re.compile(r"ERR_[A-Z][A-Z_]{4,}")


_CJK_CHAR = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


# Titles this run has already committed to fetching.  Two sites in one run can
# hold the same paper -- they share one output directory -- and the disk check
# alone is not enough to stop both from fetching it: between one thread's
# "nothing on disk" and the moment its bytes land, the other thread gets the
# same answer and downloads the same file.  A claim closes that window without
# serialising the transfers themselves.
_CLAIMED_TITLES: set[str] = set()


# Diagnostic dumps go here rather than beside the program.  A failing CNKI run
# saves the rendered DOM so a selector regression can be read instead of guessed
# at, but those files used to be written into the current directory -- which is
# the workspace root -- so every failure scattered `cnki_debug_*.html` and
# `cnki_debug_*.txt` over the top level.  One directory keeps them together.
_DEBUG_DIR = Path("out") / "debug"


_ERROR_PAGE_MAX_CHARS = 2000


_LAST_REQUEST_AT: dict[str, float] = {}


_LATIN_CHAR = re.compile(r"[A-Za-z]")


# Page furniture that sits beside a real title and is itself an anchor: arXiv's
# "▽ More" expander, the bare arXiv id on its list-title line, and the pdf /
# source action links.  A record built from one of these passes every later check
# while carrying no paper, so they are refused at the door.
_NON_TITLE_TEXT = re.compile(
    r"^\s*(?:[\u25bd\u25bc\u25b3\u25b2]\s*)?(?:more|less|pdf|ps|other|download|"
    r"full\s*text|全文|abstract|摘要|cited\s*by|related\s*papers?|all\s+versions|"
    r"arxiv:\s*[\w.\-/]+)\s*$",
    re.IGNORECASE)


# Every write into the output folder is serialised, because one of the readers of
# that folder cannot tell files apart by name.
#
# ``wait_for_browser_pdf`` decides what to adopt by "which PDF was not here when
# this call started".  That test is a lie while another crawl is writing to the
# same folder, and the open-access leg has no second test to fall back on -- the
# publisher names its file ``mededu-2026-1-e84266.pdf``, which shares nothing
# with the paper's title, so the title check CNKI relies on would reject the very
# file that was asked for.  Measured with three API sites at once: this leg
# adopted the neighbour's finished PDF, the rename died on
# ``[WinError 32] 另一个程序正在使用此文件``, and that paper was lost -- neither
# downloaded nor written to ``unfinished.jsonl``.
#
# So the browser legs hold this from the snapshot through adoption, and
# ``download_pdf`` holds it while it writes a file the browser legs could
# otherwise mistake for their own.  Reentrant because the CNKI path already holds
# it and reaches ``download_pdf`` from inside.
_OUTPUT_DOWNLOAD_LOCK = threading.RLock()


_PACE_LOCK = threading.Lock()


# 被限流到放弃的 API 主机，**整次运行共享**。
#
# 「网络层失败要熔断，不能按论文重付时间」这条原则早就应用在浏览器腿上
# （`args.unreachable_sites`），但 API 腿一直没有：`_api_get` 每次都老老实实按
# `Retry-After` 重试，而同一个主机的限流在整个进程里没有任何记忆。
#
# 实测（真站点矩阵，2026-10-12）：OpenAlex 全程回 429 且 `Retry-After: 60`，
# 于是 `60 + 60 + 120 = 240` 秒被烧在**每一篇论文**上——pubmed 275 秒、
# semantic-scholar 270 秒、researchgate 270 秒、web-of-science 258 秒，
# 其中 240 秒是纯等待。而设计文档写的是「OA 腿是秒级」。
#
# 一个主机一旦放弃，本次运行不再问它；换进程（`web/server.py` 每个任务是独立
# 子进程）自然重置。
#
# 用**可变集合**而不是会重绑定的变量：`from .runtime import _THROTTLED_HOSTS`
# 拿到的是同一个对象，各层 `.add()` / `in` 都看得见（见 AGENTS.md 的活全局规则）。
_THROTTLED_HOSTS: set[str] = set()


# A PDF already on disk counts as a win: the goal is the paper, not the
# download.  Kept in one set because four call sites compare against it.
# Statuses that mean the PDF is already on local disk: a direct download, a
# re-run finding it there, and the two recovery routes.  Leaving the recovery
# ones out made a rescued paper look missing -- it landed in unfinished.jsonl
# (and would be re-fetched) even though its file was sitting in the output dir.
_PDF_OK_STATUSES = frozenset({"downloaded", "already_downloaded",
                              "fallback", "open-access"})


_PDF_URL_HINT = re.compile(r"\.pdf($|[?#])|/pdf($|[?#])", re.I)


def _chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def _citation_number(value: str) -> int:
    match = re.search(r"(?:cited by|citations?|被引|引用)[^0-9]{0,20}(\d[\d,]*)", value or "", re.I)
    if not match:
        return 0
    return int(match.group(1).replace(",", ""))


def _claim_key(title: str) -> str:
    """Identity of a title for claim purposes, or "" when it cannot be one.

    Uses the index fingerprint when the index module is available: it already
    normalises punctuation, case and spacing.  ``safe_name`` does not -- it is a
    file-name helper, and it turns "Deep Learning for X" and "deep learning, for
    X!" into two different keys, which would let two sites claim the same paper.
    """
    text = (title or "").strip()
    if not text:
        return ""
    if spider_index is not None:
        return spider_index.fingerprint(text)
    return safe_name(text).lower()


def _claim_title(title: str) -> bool:
    """True when this caller is the one that gets to fetch ``title``.

    The claim is per-run and in-memory on purpose: it says "someone in this
    process is already on it", which is exactly the case the disk check misses.
    A later run still finds the finished file through ``already_downloaded``.
    """
    key = _claim_key(title)
    if not key:
        # A blank title cannot be recognised as anyone's, so it must not block
        # another paper -- a shared placeholder key would let the first blank
        # title claim all of them.
        return True
    with _OUTPUT_DOWNLOAD_LOCK:
        if key in _CLAIMED_TITLES:
            return False
        _CLAIMED_TITLES.add(key)
        return True


def _is_ui_text(title: str) -> bool:
    """True when a "title" is really a control label from the page."""
    return bool(_NON_TITLE_TEXT.match((title or "").strip()))


def _looks_like_pdf(url: str) -> bool:
    """True when a URL points at a file rather than at a landing page."""
    return bool(url) and bool(_PDF_URL_HINT.search(url))


def _pdf_ok(result) -> bool:
    return (result or {}).get("status") in _PDF_OK_STATUSES


def _retry_after_seconds(response, fallback: float) -> float:
    """Honour a ``Retry-After`` header when the service sends one.

    A throttling service usually says how long to wait; guessing a shorter
    interval just spends another request against the same limit.  The header
    may also be an HTTP date, which is not worth parsing here -- anything that
    is not a plain number of seconds falls back to the caller's value.
    """
    try:
        value = response.headers.get("Retry-After", "")
    except Exception:
        return fallback
    try:
        return max(fallback, min(float(str(value).strip()), 60.0))
    except (TypeError, ValueError):
        return fallback


def _text_content(element) -> str:
    """Flatten an ElementTree node without preserving markup."""
    return " ".join("".join(element.itertext()).split()) if element is not None else ""


def _title_matches(left: str, right: str) -> bool:
    """True when two titles name the same work, judged by token overlap."""
    a, b = _title_tokens(left), _title_tokens(right)
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= MIN_TITLE_SIMILARITY


def _title_tokens(value: str) -> set:
    """Tokenise a title into comparable units: CJK bigrams, or latin words."""
    text = re.sub(r"[\s\W_]+", " ", (value or "").lower(), flags=re.UNICODE).strip()
    if not text:
        return set()
    if _CJK_CHAR.search(text):
        packed = re.sub(r"\s+", "", text)
        if len(packed) < 2:
            return {packed} if packed else set()
        return {packed[i:i + 2] for i in range(len(packed) - 1)}
    return {word for word in text.split() if len(word) > 1}


def already_downloaded(output: Path, title: str) -> Path | None:
    """The PDF on disk for this title, in whichever name shape produced it.

    ``download_pdf`` writes ``<title>.pdf`` and used to fall back to
    ``<title>_<urlhash>.pdf`` whenever the plain name was taken, so a run that
    never checked first left the same paper on disk twice under two names.  Both
    shapes count as "have it"; the digest is validated against the stem so a
    different paper whose title merely starts with this one is not mistaken for
    it.
    """
    stem = safe_name(title)
    if not stem:
        return None
    exact = output / f"{stem}.pdf"
    if exact.exists():
        return exact
    wanted = re.compile(rf"^{re.escape(stem)}(?:_[0-9a-f]{{8}})?\.pdf$", re.I)
    for path in sorted(output.glob(f"{stem}*.pdf")):
        if wanted.match(path.name):
            return path
    return None


def debug_dump(name: str, text: str) -> None:
    """Save a diagnostic dump under ``out/debug/``."""
    try:
        _DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        (_DEBUG_DIR / name).write_text(text, encoding="utf-8")
    except Exception:
        pass


def pace(site: str) -> None:
    """Sleep just enough that requests to one site are at least N seconds apart."""
    if SITE_MIN_INTERVAL <= 0:
        return
    while True:
        with _PACE_LOCK:
            now = time.monotonic()
            last = _LAST_REQUEST_AT.get(site, 0.0)
            wait = SITE_MIN_INTERVAL - (now - last)
            if wait <= 0:
                _LAST_REQUEST_AT[site] = now
                return
        time.sleep(min(wait, SITE_MIN_INTERVAL))


def safe_name(value: str) -> str:
    return (re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value).strip(" .") or "paper")[:160]

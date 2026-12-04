"""Serve the local search page, metadata APIs and browser job events."""
from __future__ import annotations

import argparse
import html
import json
import logging
import mimetypes
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from spider.search.relevance import complementary_query, matches_core_concepts
from spider.search.relevance import (
    has_topic_evidence as _has_topic_evidence,
)
from spider.search.relevance import (
    mixed_topic_query as _mixed_topic_query,
)
from spider.search.relevance import (
    relevance_score as _relevance_score,
)
from spider.search.results import (
    clean_doi as _clean_doi,
)
from spider.search.results import (
    merge_batches,
)
from spider.search.results import (
    title_key as _topic_key,
)

if __package__:
    from .collections_store import (
        DamagedCollections,
        read_collections,
        restore_collections,
        update_collections,
    )
    from .localization import (
        LOG_FRAME_PREFIX,
        LocalizedFormatter,
        Message,
        configure_console_logging,
        console_text,
        english_detail,
        message,
    )
else:
    from collections_store import (
        DamagedCollections,
        read_collections,
        restore_collections,
        update_collections,
    )
    from localization import (
        LOG_FRAME_PREFIX,
        LocalizedFormatter,
        Message,
        configure_console_logging,
        console_text,
        english_detail,
        message,
    )

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def open_page(url: str) -> None:
    """Open the user's default browser. No forced Edge app window."""
    webbrowser.open(url)

# 「是不是一个 checkout」不能用「旁边有没有 academic_spider.py」判断——装好的
# wheel 里它也在 site-packages 下（它是个顶层 py-module），于是两种布局看起来
# 一样，`out/` 就落进了解释器的库目录。pyproject.toml 才是只有源码树才有的东西。
CHECKOUT = (ROOT / "pyproject.toml").is_file()
# 子进程的 cwd 与运行目录都以它为准：checkout 时是仓库根，装好后是用户当前目录。
# 装好后还往 site-packages 里写论文是错的——那是解释器的地方，不是用户的。
WORK_ROOT = ROOT if CHECKOUT else Path.cwd()


def _spider_script() -> Path:
    """Where `academic_spider.py` actually is.

    In a checkout it sits next to this package.  In an installed wheel both are
    top-level modules in site-packages, so the same expression resolves -- but
    only if we look there; assuming a checkout layout is how a `pip install`
    build ends up "working" while every crawl fails with a missing file.
    """
    checkout = ROOT / "academic_spider.py"
    if checkout.is_file():
        return checkout
    import academic_spider  # noqa: F401 - imported for its __file__, not its names
    return Path(academic_spider.__file__).resolve()


SPIDER = _spider_script()

LOG = logging.getLogger("web")

# The launcher does not want to make the user choose a port, but a port can be
# taken (most often by this app's own previous window).  Scan a short range
# rather than failing with a traceback; an explicit --port is still honored.
DEFAULT_PORT = 8765
PORT_SCAN = 20
# Protocol 10 shares the final result merge with the CLI. The launcher must replace
# older services before serving the current frontend.
WEB_PROTOCOL_VERSION = 13
BROWSER_SEARCH_SITES = {"cnki", "wanfang", "cqvip"}
PAGE_OPEN_TIMEOUT = 45
PAGE_RECONNECT_TIMEOUT = 30
PAGE_CLOSE_DELAY = 3


class _Server(ThreadingHTTPServer):
    """HTTP server whose "port already in use" actually means in use.

    ``HTTPServer`` sets ``allow_reuse_address = 1`` for POSIX restart
    convenience.  On Windows ``SO_REUSEADDR`` means "let another process share
    my port", so a second instance binds successfully instead of failing -- the
    scan could never see an occupied 8765, and the two servers would split
    incoming connections.  Bind exclusively on Windows; keep the POSIX
    behaviour so a restart does not have to wait out TIME_WAIT.
    """

    allow_reuse_address = os.name != "nt"
    daemon_threads = True
    close_with_page = False
    closing = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.page_open_deadline = float("inf")
        self.pages: dict[str, tuple[queue.Queue | None, float]] = {}

    def _active_pages(self, now):
        """Keep the service available while a page is opening or reconnecting."""
        for page, (_, deadline) in list(self.pages.items()):
            if now >= deadline:
                del self.pages[page]
        return bool(self.pages) or now < self.page_open_deadline

    def _watch_pages(self):
        while True:
            with _RUN_LOCK:
                with _LOCK:
                    if self.closing:
                        return
                    if not self._active_pages(time.monotonic()):
                        self.closing = True
                        break
            time.sleep(0.25)
        LOG.info("检索页面已关闭，正在停止服务")
        self.shutdown()

    def handle_error(self, request, client_address):
        """Shutdown closes SSE sockets; a browser reset is not an app error."""
        error = sys.exc_info()[1]
        if isinstance(error, (ConnectionResetError, ConnectionAbortedError,
                              BrokenPipeError)):
            return
        super().handle_error(request, client_address)

# A run writes into its own directory under here, so two runs never race over
# one `results.jsonl` and the previous one stays browsable.
DEFAULT_RUNS_DIR = WORK_ROOT / "out" / "web-runs"

# Site metadata for the picker.  Kept here rather than parsed out of the spider
# because the page needs to describe a site *before* choosing it -- including
# what it is known to do -- and that is editorial, not derived.
SITES = [
    {"name": "cnki", "label": "知网", "region": "cn", "access": "public",
     "note": "使用 Edge 搜索论文元数据", "tags": ["中文"]},
    {"name": "wanfang", "label": "万方", "region": "cn", "access": "public",
     "note": "使用 Edge 搜索论文元数据", "tags": ["中文"]},
    {"name": "cqvip", "label": "维普", "region": "cn", "access": "public",
     "note": "使用 Edge 搜索论文元数据", "tags": ["中文"]},
    {"name": "arxiv", "label": "arXiv", "region": "intl", "access": "open",
     "note": "接口检索，秒级返回", "tags": ["英文", "预印本"]},
    {"name": "pubmed", "label": "PubMed", "region": "intl", "access": "open",
     "note": "PMC 开放获取", "tags": ["英文", "医学"]},
    {"name": "semantic-scholar", "label": "Semantic Scholar", "region": "intl",
     "access": "key", "note": "匿名限流较紧，可配 key", "tags": ["英文"]},
]

ACCESS_LABEL = {
    "public": "公开",
    "open": "开放接口",
    "key": "可选 key",
}


# --------------------------------------------------------------------------
# jobs


@dataclass
class Job:
    """One child process and everything known about it."""

    id: str
    kind: str                      # run | probe | credentials
    argv: list[str]
    output: Path
    title: str = ""
    status: str = "running"        # running | done | failed | stopped
    returncode: int | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    lines: list[dict] = field(default_factory=list)
    # Per-site progress, filled from the log lines as they come past.  The page
    # shows one row per site, and "what is happening to each of them" is the
    # question a multi-site crawl actually raises.
    sites: dict = field(default_factory=dict)
    error: str = ""
    owns_process_tree: bool = False

    def public(self, since: int = 0) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "status": self.status,
            "returncode": self.returncode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": round((self.finished_at or time.time()) - self.started_at, 1),
            "output": str(self.output),
            "sites": self.sites,
            "error": self.error,
            "line_count": len(self.lines),
            "lines": self.lines[since:],
            "lines_from": since,
        }


_LOCK = threading.Lock()
_JOBS: dict[str, Job] = {}
_CURRENT: Job | None = None
# The job that finished most recently.  Kept because a page opened *after* a run
# still needs its per-site results: without this the progress cards show every
# site as "进行中 0 / 0" even though the run is over and the numbers are known.
_LAST_JOB: Job | None = None
_SUBSCRIBERS: set[queue.Queue] = set()
# One crawl at a time.  The sites share a browser profile and an output
# directory, so two concurrent runs would fight over both -- and the person
# watching has only one attention span anyway.
_RUN_LOCK = threading.Lock()


def publish(event: dict) -> None:
    """Fan one event out to every open page; never let a slow page block a run."""
    with _LOCK:
        targets = list(_SUBSCRIBERS)
    for target in targets:
        try:
            target.put_nowait(event)
        except queue.Full:
            pass


class _PageLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        self.english_formatter = LocalizedFormatter("%(levelname)s %(message)s")
        self.lines: deque[dict] = deque(maxlen=500)
        self.sequence = 0

    def emit(self, record):
        text = self.format(record)
        english = self.english_formatter.english(record)
        with _LOCK:
            self.sequence += 1
            line = {"id": self.sequence, "t": record.created, "text": text, "en": english}
            self.lines.append(line)
        publish({"type": "service-log", "line": line})


# --------------------------------------------------------------------------
# log parsing
#
# Progress is parsed from the original Chinese line. The English rendering is
# carried separately for each page to select independently.

_SITE_ROW = re.compile(r"\[(?P<site>[a-z0-9-]+)\]")
# The two legs word this differently: the browser sites say "候选结果" and the
# API sites say "结构化结果".  Matching only the first left every API site
# showing 0 candidates in a run that had actually read two.
_CANDIDATES = re.compile(r"读取到\s*(\d+)\s*条(?:候选|结构化)结果")
_DOWNLOADED = re.compile(r"关键词「[^」]*」[^0-9]*(\d+)\s*个")
_PDF_SAVED = re.compile(r"PDF 已保存")
_SKIPPED = re.compile(r"跳过已下载")
_INSTITUTION = re.compile(r"需要机构登录")
_UNREACHABLE = re.compile(r"未能加载目标站点|不可达|已确认不可达")
_SEARCH_FAILED = re.compile(r"\] 检索失败: (.+)")


def parse_progress(job: Job, line: str) -> None:
    """Update per-site state from one log line, when it says something."""
    match = _SITE_ROW.search(line)
    if not match:
        return
    name = match.group("site")
    if name not in {site["name"] for site in SITES}:
        return
    state = job.sites.setdefault(name, {"candidates": 0, "downloaded": 0,
                                        "state": "working", "detail": ""})
    found = _CANDIDATES.search(line)
    if found:
        state["candidates"] = int(found.group(1))
        state["state"] = "found" if state["candidates"] else "empty"
    found = _DOWNLOADED.search(line)
    if found and state["state"] not in {"blocked", "failed"}:
        count = int(found.group(1))
        field = "candidates" if "未下载 PDF" in line else "downloaded"
        state[field] = count
        state["state"] = "done" if count else "empty"
    if _PDF_SAVED.search(line):
        state["state"] = "done"
    if _SKIPPED.search(line):
        state["detail"] = "已存在，跳过"
    if _INSTITUTION.search(line):
        state["state"] = "blocked"
        state["detail"] = "需要机构登录"
    if _UNREACHABLE.search(line):
        state["state"] = "blocked"
        state["detail"] = "站点不可达"
    failed = _SEARCH_FAILED.search(line)
    if failed:
        state["state"] = "failed"
        state["detail"] = failed.group(1)
    publish({"type": "site", "job": job.id, "site": name, "state": state})


# --------------------------------------------------------------------------
# running the child


def _child_env() -> dict:
    env = dict(os.environ)
    # Without this the child's Chinese output arrives as mojibake on Windows,
    # and the log lines are the entire progress signal.
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["SCHOLARSPIDER_LOG_FRAMES"] = "1"
    return env


def _tail(job: Job, process: subprocess.Popen) -> None:
    """Read the child's output line by line and finish the job when it exits."""
    try:
        assert process.stdout is not None
        for raw in process.stdout:
            line = raw.rstrip("\n")
            entry = {"t": time.time(), "text": line}
            if line.startswith(LOG_FRAME_PREFIX):
                try:
                    frame = json.loads(line.removeprefix(LOG_FRAME_PREFIX))
                except ValueError:
                    frame = None
                if isinstance(frame, dict) and all(isinstance(frame.get(key), str)
                                                   for key in ("text", "en")):
                    entry.update(text=frame["text"], en=frame["en"])
                    line = frame["text"]
            job.lines.append(entry)
            publish({"type": "log", "job": job.id, "line": entry, "index": len(job.lines) - 1})
            parse_progress(job, line)
        process.wait()
    except Exception as exc:  # noqa: BLE001 - a tail failure must still finish the job
        job.error = f"读取子进程输出失败: {exc}"
    finally:
        job.returncode = process.returncode
        job.finished_at = time.time()
        if job.status == "running":
            job.status = "done" if process.returncode == 0 else "failed"
        if job.status == "failed" and not job.error:
            job.error = f"子进程退出码 {process.returncode}"
        with _LOCK:
            global _CURRENT, _LAST_JOB
            if _CURRENT is job:
                _CURRENT = None
            _procs.pop(job.id, None)
            _LAST_JOB = job
        # Two lines that are always true and always useful at the end.
        status_zh = {"done": "已完成", "failed": "失败", "stopped": "已停止"}
        template = "—— %s（%s 秒，退出码 %s）——"
        summary = message(template, message(status_zh.get(job.status, job.status)),
                          job.public()["elapsed"], job.returncode)
        job.lines.append({"t": time.time(), "text": str(summary), "en": summary.english})
        publish({"type": "job", "job": job.id, "job_state": job.public()})
        publish({"type": "finished", "job": job.id, "status": job.status})


def stop_job(job: Job) -> bool:
    """Ask the child to stop.  Returns whether there was anything to stop."""
    if job.status != "running":
        return False
    job.status = "stopped"
    publish({"type": "log", "job": job.id,
             "line": {"t": time.time(), "text": "—— 收到停止请求，正在终止子进程 ——"}})
    try:
        with _LOCK:
            _JOBS[job.id] = job
        process = _procs.get(job.id)
        if process is not None:
            if not job.owns_process_tree:
                process.terminate()
            elif os.name == "nt":
                stopped = subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    creationflags=NO_WINDOW, capture_output=True, timeout=5, check=False,
                )
                if stopped.returncode and process.poll() is None:
                    process.terminate()
            elif process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
    except Exception as exc:  # noqa: BLE001
        job.error = str(exc)
    return True


# pid -> process, so stop_job can reach the handle.  Kept beside _JOBS rather
# than on the dataclass so that public() stays JSON-safe.
_procs: dict[str, subprocess.Popen] = {}


# --------------------------------------------------------------------------
# results


def _safe_name(value: str) -> str:
    """The rule ``academic_spider.safe_name`` uses for the file it writes.

    Duplicated deliberately: importing the spider here would pull Selenium and
    OpenCV into a server whose only job is to list files.  If the spider's
    naming rule changes, this is the one line that has to follow it.
    """
    return (re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", value).strip(" .") or "paper")[:160]


TOPIC_TIMEOUT = 12
TOPIC_SOURCES = ("openalex", "crossref", "arxiv", "pubmed",
                 "europepmc", "openreview", "semantic-scholar",
                 "hal", "zenodo", "nber", "inspire", "ads", "doaj",
                 "openaire", "zbmath",
                 "venue:nature", "venue:science", "venue:cell", "venue:nejm",
                 "venue:lancet", "venue:jama", "venue:prl", "venue:aer",
                 "venue:cvpr", "venue:iccv", "venue:eccv", "venue:neurips", "venue:icml",
                 "venue:iclr", "venue:acl", "acl-index",
                 "cvf-index", "pmlr-index", "eric")
# Chinese records live in OpenAlex/Crossref; the rest index Latin text only.
TOPIC_CHINESE_SOURCES = ("openalex", "crossref")
DEFAULT_TOPIC_SOURCES = (*TOPIC_CHINESE_SOURCES, "arxiv")


class TopicSearchError(RuntimeError):
    """Every selected source failed; the page should say so instead of showing 0."""


class _TopicCancelled(RuntimeError):
    pass


_TOPIC_CANCEL_EVENT: ContextVar[threading.Event | None] = ContextVar("topic_cancel", default=None)
_TOPIC_PARTIAL_ERRORS: ContextVar[list[Exception] | None] = ContextVar("topic_partial_errors", default=None)
_TOPIC_EVENTS: dict[str, tuple[float, threading.Event]] = {}


def _topic_event(search_id: str) -> threading.Event:
    now = time.monotonic()
    with _LOCK:
        for key, (started, _) in list(_TOPIC_EVENTS.items()):
            if now - started > 180:
                del _TOPIC_EVENTS[key]
        current = _TOPIC_EVENTS.get(search_id)
        event = current[1] if current else threading.Event()
        _TOPIC_EVENTS[search_id] = (now, event)
        return event


def _check_topic_cancelled() -> None:
    event = _TOPIC_CANCEL_EVENT.get()
    if event is not None and event.is_set():
        raise _TopicCancelled("检索已停止")


def _topic_pause(seconds: float) -> None:
    event = _TOPIC_CANCEL_EVENT.get()
    if event is None:
        time.sleep(seconds)
    elif event.wait(seconds):
        raise _TopicCancelled("检索已停止")


def _http_text(url: str, *, data: bytes | None = None,
               headers: dict | None = None,
               timeout: int = TOPIC_TIMEOUT) -> str:
    _check_topic_cancelled()
    request = urllib.request.Request(
        url,
        data=data,
        headers=headers or {"User-Agent": "ScholarSpider/1.0",
                            "Accept": "application/json"},
    )
    if urlparse(url).netloc == "api.openalex.org" and (key := os.environ.get("OPENALEX_API_KEY", "").strip()):
        request.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8")
    _check_topic_cancelled()
    return text


def _http_json(url: str, timeout: int = TOPIC_TIMEOUT):
    return json.loads(_http_text(url, timeout=timeout))


SUGGEST_SEEDS = (
    "大语言模型", "大语言模型在医学影像中的应用", "深度学习", "医学影像分割",
    "自然语言处理", "计算机视觉", "多模态学习", "强化学习", "知识图谱",
    "图神经网络", "联邦学习", "可解释人工智能", "因果推断", "推荐系统",
    "时间序列预测", "单细胞测序", "蛋白质结构预测", "癌症免疫治疗",
    "阿尔茨海默病", "公共卫生", "气候变化", "碳中和", "数字经济",
    "教育技术", "供应链管理", "用户行为", "large language models",
    "deep learning", "machine learning", "medical image segmentation",
    "causal inference", "graph neural networks",
    "federated learning", "explainable AI", "protein structure prediction",
    "recommender systems", "time series forecasting",
)


def suggest_topics(query: str) -> list[dict]:
    """Cheap autocomplete: local research terms + OpenAlex topic names.

    Chinese queries stay local because OpenAlex topics are English; sending a
    Chinese string there returns loosely related English clusters.
    """
    text = query.strip()
    if not text:
        return []
    lowered = text.lower()
    items: list[dict] = []
    seen: set[str] = set()

    def add(label: str, hint: str = "") -> None:
        label = label.strip()
        key = label.lower()
        if label and key not in seen:
            seen.add(key)
            items.append({"text": label, "hint": hint})

    for seed in SUGGEST_SEEDS:
        if lowered in seed.lower():
            add(seed, "研究主题")

    if re.search(r"[A-Za-z]", text):
        try:
            data = _http_json(
                "https://api.openalex.org/autocomplete/topics?"
                + urlencode({"q": text, "per-page": 6}), timeout=4)
            for row in data.get("results") or []:
                add(str(row.get("display_name") or ""),
                    "OpenAlex · %s works" % (row.get("works_count") or "?"))
        except Exception as exc:  # noqa: BLE001 -- suggestions are optional
            LOG.debug("主题补全失败: %s", exc)
    return items[:8]


def _inverted_abstract(index) -> str:
    """OpenAlex stores abstracts as word -> positions; rebuild the sentence."""
    if not isinstance(index, dict):
        return ""
    slots = []
    for word, positions in index.items():
        for position in positions or []:
            slots.append((int(position), str(word)))
    slots.sort(key=lambda item: item[0])
    return " ".join(word for _, word in slots)


def _plain_abstract(value) -> str:
    """Crossref returns JATS/HTML; strip tags for the list UI."""
    text = html.unescape(str(value or ""))
    text = re.sub(r"</?[a-zA-Z][\w:.-]*(?:\s+[^<>]*?)?\s*/?>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


_OPENALEX_PAGE_SIZE = 200
_OPENALEX_MAX_PAGES = 5


def _openalex_page(topic: str, page: int, years: tuple[str, str] = ("", "")) -> tuple[list[dict], bool]:
    # OpenAlex's polite pool is what keeps a shared IP out of the 429 bucket.
    # A real contact address can be supplied with OPENALEX_MAILTO.
    contact = os.environ.get("OPENALEX_MAILTO", "scholarspider@example.com").strip()
    params = {
        "search": topic,
        "per-page": _OPENALEX_PAGE_SIZE,
        "page": page,
        "mailto": contact,
        "select": "id,title,publication_year,cited_by_count,doi,type,language,"
                  "authorships,best_oa_location,primary_location,abstract_inverted_index",
    }
    date_filter = _date_filter(years, "from_publication_date", "to_publication_date")
    if date_filter:
        params["filter"] = date_filter
    url = "https://api.openalex.org/works?" + urlencode(params)
    payload = None
    for attempt in range(3):
        try:
            payload = _http_json(url)
            break
        except Exception as exc:  # noqa: BLE001 -- OpenAlex is burst-limited
            if attempt == 2:
                raise
            LOG.debug("OpenAlex 429/失败，重试: %s", exc)
            delay = 1.2 * (attempt + 1)
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code != 429 and exc.code < 500:
                    raise
                try:
                    delay = max(delay, float(exc.headers.get("Retry-After", "")))
                except (AttributeError, ValueError):
                    pass
                if delay > TOPIC_TIMEOUT:
                    raise
            _topic_pause(delay)
    if payload is None:
        raise RuntimeError("OpenAlex 请求失败")
    items = payload.get("results") or []
    rows = []
    offset = (page - 1) * _OPENALEX_PAGE_SIZE
    for index, item in enumerate(items, start=offset):
        if str(item.get("title") or "").strip():
            row = _openalex_item_row(item)
            row["source_rank"] = index
            rows.append(row)
    more = len(items) >= _OPENALEX_PAGE_SIZE and page < _OPENALEX_MAX_PAGES
    return rows, more


def _add_core_candidates(rows: list[dict], query: str, fetch) -> list[dict]:
    try:
        candidates = fetch(query)
    except _TopicCancelled:
        raise
    except Exception as exc:
        errors = _TOPIC_PARTIAL_ERRORS.get()
        if errors is not None:
            errors.append(exc)
        return rows
    # Supplemental candidates must cover the core concepts. Ranking still
    # uses the complete user query and the primary candidates' source order.
    for rank, candidate in enumerate(candidates, start=_OPENALEX_PAGE_SIZE):
        if matches_core_concepts(query, candidate):
            candidate["source_rank"] = rank
            rows.append(candidate)
    return rows


def _openalex_search_page(topic: str, page: int, years: tuple[str, str]) -> tuple[list[dict], bool]:
    rows, more = _openalex_page(topic, page, years)
    extra = complementary_query(topic)
    if extra and (page == 2 or (page == 1 and not more)):
        _add_core_candidates(rows, extra, lambda query: _openalex_page(query, 1, years)[0])
    return rows, more


def _openalex_rows(topic: str, years: tuple[str, str] = ("", "")) -> list[dict]:
    rows: list[dict] = []
    for page in range(1, _OPENALEX_MAX_PAGES + 1):
        try:
            batch, more = _openalex_search_page(topic, page, years)
        except _TopicCancelled:
            raise
        except Exception as exc:  # a later page can fail after results are already available
            errors = _TOPIC_PARTIAL_ERRORS.get()
            if not rows or errors is None:
                raise
            errors.append(exc)
            break
        rows.extend(batch)
        if not more:
            break
    return rows


def _openalex_item_row(item: dict) -> dict:
    location = item.get("primary_location") or {}
    source = location.get("source") or {}
    best = item.get("best_oa_location") or {}
    authors = [(entry.get("author") or {}).get("display_name")
               for entry in item.get("authorships") or []]
    return {
        "title": _plain_abstract(item.get("title")),
        "site": "openalex",
        "language": item.get("language") or "",
        "date": str(item.get("publication_year") or ""),
        "citation_count": int(item.get("cited_by_count") or 0),
        "type": str(item.get("type") or ""),
        "venue": html.unescape(str(source.get("display_name") or "")),
        "authors": "; ".join(name for name in authors if name),
        "url": location.get("landing_page_url") or item.get("doi") or "",
        "doi": item.get("doi") or "",
        "abstract": _inverted_abstract(item.get("abstract_inverted_index")),
        "pdf_url": best.get("pdf_url") or (location.get("pdf_url") if location.get("is_oa") else "") or "",
        "openalex_id": str(item.get("id") or ""),
        "status": "found",
    }


def _date_filter(years: tuple[str, str], lower_field: str, upper_field: str) -> str:
    lower, upper = years
    return ",".join(part for part in (
        f"{lower_field}:{lower}-01-01" if lower else "",
        f"{upper_field}:{upper}-12-31" if upper else "",
    ) if part)


def browser_search_args(keywords: list[str], sites: list[str], output: Path,
                        limit: int, years: tuple[str, str]) -> list[str]:
    argv = [f"--keyword={keyword.strip()}" for keyword in keywords]
    argv += ["--sites", ",".join(dict.fromkeys(sites)), "--limit", str(limit),
             "--output", str(output), "--headed", "--workers", "1", "--no-pdf",
             "--profile", str(WORK_ROOT / "out" / "web-browser-profile")]
    for option, year in zip(("--year-from", "--year-to"), years, strict=True):
        if year:
            argv += [option, year]
    return argv


def _valid_years(years: tuple[str, str]) -> bool:
    lower, upper = years
    return (all(not year or re.fullmatch(r"(?:19|20)\d{2}", year) for year in years)
            and (not lower or not upper or lower <= upper))


def _crossref_rows(topic: str, years: tuple[str, str] = ("", ""), *,
                   core_lookup: bool = False) -> list[dict]:
    title_query = re.match(r"^gw\s*-?\s*\d{6}[a-z]?\s*:?\s+(?:observation|detection|discovery)\s+of\b",
                           topic, re.I)
    params = {
        "query.title" if title_query or any(years) or core_lookup else "query": topic,
        "rows": 250 if core_lookup else 1000,
        "select": "title,original-title,issued,published-print,is-referenced-by-count,DOI,URL,link,license,abstract,type,"
                  "container-title,author,relation",
    }
    if core_lookup:
        params.update(sort="is-referenced-by-count", order="desc")
    date_filter = _date_filter(years, "from-pub-date", "until-pub-date")
    if date_filter:
        params["filter"] = date_filter
    mailto = os.environ.get("CROSSREF_MAILTO", "").strip()
    if mailto:
        params["mailto"] = mailto
    url = "https://api.crossref.org/works?" + urlencode(params)
    try:
        # Tests and callers may already provide a JSON helper; use it first so
        # the source stays replaceable, then fall back to the retrying fetch.
        payload = _http_json(url)
    except Exception:
        payload = None
    if payload is None:
        for attempt in range(3):
            try:
                _check_topic_cancelled()
                request = urllib.request.Request(url, headers={
                    "User-Agent": "ScholarSpider/1.0"
                                  + (f" (mailto:{mailto})" if mailto else ""),
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(request, timeout=TOPIC_TIMEOUT) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 2:
                    retry_after = exc.headers.get("Retry-After")
                    try:
                        delay = max(1.0, float(retry_after)) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    _topic_pause(delay)
                    continue
                raise
    if payload is None:
        raise RuntimeError("Crossref 请求失败")
    items = (payload.get("message") or {}).get("items") or []
    return [row for item in items if (row := _crossref_item_row(item))["title"]]


def _crossref_search(topic: str, years: tuple[str, str] = ("", "")) -> list[dict]:
    rows = _crossref_rows(topic, years) if any(years) else _crossref_rows(topic)
    if extra := complementary_query(topic):
        for rank, row in enumerate(rows):
            row.setdefault("source_rank", rank)
        _add_core_candidates(rows, extra, lambda query: _crossref_rows(query, years, core_lookup=True))
    return rows


def _crossref_open_pdf(item: dict) -> str:
    # Crossref also lists subscription and text-mining PDF endpoints.
    if not any(re.match(r"https?://creativecommons\.org/(licenses|publicdomain)/",
                        entry.get("URL") or "", re.I)
               for entry in item.get("license") or []):
        return ""
    return next((link.get("URL") or "" for link in item.get("link") or []
                 if link.get("content-type") == "application/pdf"), "")


def _crossref_item_row(item: dict) -> dict:
    titles = item.get("title") or [""]
    title = titles if isinstance(titles, str) else titles[0]
    original_titles = item.get("original-title") or []
    if isinstance(original_titles, str):
        original_titles = [original_titles]
    issued = (item.get("issued") or {}).get("date-parts") or [[]]
    printed = (item.get("published-print") or {}).get("date-parts") or [[]]
    parts = printed if item.get("type") == "journal-article" and printed[0] else issued
    authors = [entry.get("name") or " ".join(
        entry.get(field) or "" for field in ("given", "family")).strip()
        for entry in item.get("author") or []]
    doi = f"https://doi.org/{item['DOI']}" if item.get("DOI") else ""
    relations = item.get("relation") or {}
    related_dois = [
        _clean_doi(link["id"]).casefold()
        for name in ("is-preprint-of", "has-preprint", "is-version-of", "has-version")
        for link in relations.get(name) or []
        if link.get("id-type") == "doi" and link.get("id")
    ]
    return {
        "title": _plain_abstract(title),
        "original_title": " ".join(filter(None, map(_plain_abstract, original_titles))),
        "site": "crossref",
        "language": item.get("language") or "",
        "date": str(parts[0][0]) if parts[0] else "",
        "citation_count": int(item.get("is-referenced-by-count") or 0),
        "type": str(item.get("type") or ""),
        "venue": html.unescape(str((item.get("container-title") or [""])[0])),
        "authors": "; ".join(name for name in authors if name),
        "url": item.get("URL") or doi,
        "doi": doi,
        "related_dois": related_dois,
        "abstract": _plain_abstract(item.get("abstract")),
        "pdf_url": _crossref_open_pdf(item),
        "status": "found",
    }


def _doi_topic_rows(doi: str, source: str) -> list[dict]:
    try:
        if source == "crossref":
            item = _http_json("https://api.crossref.org/works/" + quote(doi, safe="/"))
            row = _crossref_item_row(item.get("message") or {})
        else:
            url = "https://api.openalex.org/works/https://doi.org/" + quote(doi, safe="")
            row = _openalex_item_row(_http_json(url))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise
    if row["title"] and _clean_doi(row["doi"]).casefold() == doi:
        return [row]
    return []


def _europepmc_rows(topic: str) -> list[dict]:
    url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urlencode({
        "query": topic, "format": "json", "pageSize": 1000, "resultType": "core",
    })
    payload = _http_json(url)
    rows = []
    for item in (payload.get("resultList") or {}).get("result") or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        pmcid = str(item.get("pmcid") or "")
        pdf_url = ""
        for link in ((item.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
            if str(link.get("documentStyle") or "").lower() == "pdf":
                pdf_url = str(link.get("url") or "")
                break
        if not pdf_url and pmcid:
            pdf_url = f"https://europepmc.org/articles/{pmcid}?pdf=render"
        doi = str(item.get("doi") or "")
        rows.append({
            "title": title, "site": "europepmc",
            "date": str(item.get("pubYear") or ""),
            "citation_count": int(item.get("citedByCount") or 0),
            "authors": str(item.get("authorString") or "").rstrip("."),
            "abstract": str(item.get("abstractText") or ""),
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": (f"https://europepmc.org/article/{item.get('source') or 'MED'}/"
                    f"{item.get('id') or item.get('pmid') or ''}") if (item.get("id") or item.get("pmid")) else "",
            "pdf_url": pdf_url, "status": "found",
        })
    return rows


def _content_value(value):
    if isinstance(value, dict):
        return value.get("value")
    return value


_OPENREVIEW_LOCK = threading.Lock()


def _openreview_rows(topic: str, venue: str = "") -> list[dict]:
    # OpenReview rate-limits concurrent callers; serialise generic + venue
    # requests instead of letting them race and turn into "source unavailable".
    with _OPENREVIEW_LOCK:
        return _openreview_rows_unlocked(topic, venue)


def _openreview_rows_unlocked(topic: str, venue: str = "") -> list[dict]:
    params = {"term": topic, "limit": 100}
    if venue:
        params["venue"] = venue
    url = "https://api2.openreview.net/notes/search?" + urlencode(params)
    payload = None
    for attempt in range(3):
        try:
            payload = _http_json(url)
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)
    payload = payload or {}
    rows = []
    for item in payload.get("notes") or []:
        content = item.get("content") or {}
        title = str(_content_value(content.get("title")) or "").strip()
        if not title:
            continue
        note_id = str(item.get("id") or "")
        authors = _content_value(content.get("authors")) or []
        if isinstance(authors, list):
            authors = ", ".join(str(name) for name in authors)
        pdf_path = str(_content_value(content.get("pdf")) or "")
        pdf_url = (f"https://openreview.net{pdf_path}" if pdf_path.startswith("/")
                   else (pdf_path or (f"https://openreview.net/pdf?id={note_id}" if note_id else "")))
        timestamp = item.get("pdate") or item.get("cdate") or 0
        year = time.strftime("%Y", time.gmtime(timestamp / 1000)) if timestamp else ""
        venue = str(_content_value(content.get("venue")) or
                    _content_value(content.get("venueid")) or "").strip()
        rows.append({
            "title": title, "site": "openreview", "venue": venue,
            "date": year,
            "citation_count": None, "authors": str(authors),
            "abstract": str(_content_value(content.get("abstract")) or ""),
            "doi": "", "url": f"https://openreview.net/forum?id={note_id}" if note_id else "",
            "pdf_url": pdf_url, "status": "found",
        })
    return rows


def _semantic_scholar_rows(topic: str) -> list[dict]:
    # The /search endpoint shares a tiny anonymous pool and returns 429 often;
    # /search/bulk is served from a separate path and is noticeably steadier.
    url = "https://api.semanticscholar.org/graph/v1/paper/search/bulk?" + urlencode({
        "query": topic,
        "fields": "title,year,citationCount,externalIds,openAccessPdf,abstract,url,authors",
    })
    try:
        payload = _http_json(url, timeout=20)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_after = exc.headers.get("Retry-After", "")
            hint = f"，建议 {retry_after} 秒后再试" if retry_after else "，请稍后再试"
            raise RuntimeError(
                f"Semantic Scholar 请求频率超限（HTTP 429）{hint}。"
            ) from exc
        raise
    rows = []
    for item in (payload.get("data") or [])[:100]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        doi = str((item.get("externalIds") or {}).get("DOI") or "")
        pdf = (item.get("openAccessPdf") or {}).get("url") or ""
        authors = ", ".join(str(author.get("name") or "")
                            for author in item.get("authors") or [])
        rows.append({
            "title": title, "site": "semantic-scholar",
            "date": str(item.get("year") or ""),
            "citation_count": int(item.get("citationCount") or 0),
            "authors": authors, "abstract": str(item.get("abstract") or ""),
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": str(item.get("url") or ""), "pdf_url": str(pdf),
            "status": "found",
        })
    return rows


def _hal_rows(topic: str) -> list[dict]:
    url = "https://api.archives-ouvertes.fr/search/?" + urlencode({
        "q": topic, "rows": 100, "wt": "json",
        "fl": "title_s,authFullName_s,producedDateY_i,citationCount_i,"
              "doiId_s,uri_s,abstract_s,fileMain_s",
    })
    payload = _http_json(url)
    rows = []
    for item in (payload.get("response") or {}).get("docs") or []:
        title = item.get("title_s") or []
        title = title[0] if isinstance(title, list) and title else str(title or "")
        if not str(title).strip():
            continue
        authors = item.get("authFullName_s") or []
        if isinstance(authors, list):
            authors = ", ".join(str(name) for name in authors)
        abstract = item.get("abstract_s") or []
        if isinstance(abstract, list):
            abstract = " ".join(str(part) for part in abstract)
        doi = str(item.get("doiId_s") or "")
        rows.append({
            "title": str(title).strip(), "site": "hal",
            "date": str(item.get("producedDateY_i") or ""),
            "citation_count": int(item.get("citationCount_i") or 0),
            "authors": str(authors), "abstract": str(abstract),
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": str(item.get("uri_s") or ""),
            "pdf_url": str(item.get("fileMain_s") or ""),
            "status": "found",
        })
    return rows


def _zenodo_rows(topic: str) -> list[dict]:
    # Unauthenticated requests are capped at size=25; fetch up to 4 pages.
    PAGE_SIZE = 25
    TARGET = 100
    rows: list[dict] = []
    page = 1
    while len(rows) < TARGET:
        url = "https://zenodo.org/api/records?" + urlencode(
            {"q": topic, "size": PAGE_SIZE, "sort": "mostrecent", "page": page})
        payload = _http_json(url)
        items = (payload.get("hits") or {}).get("hits") or []
        if not items:
            break
        for item in items:
            metadata = item.get("metadata") or {}
            title = str(metadata.get("title") or "").strip()
            if not title:
                continue
            creators = metadata.get("creators") or []
            authors = ", ".join(
                str(creator.get("name") or "")
                for creator in creators if isinstance(creator, dict)
            )
            pdf_url = ""
            for file_info in (item.get("files") or []):
                link = (file_info.get("links") or {}).get("self") or ""
                if str(link).lower().endswith(".pdf") or "pdf" in str(file_info.get("key", "")).lower():
                    pdf_url = str(link)
                    break
            doi = str(metadata.get("doi") or item.get("doi") or "")
            rows.append({
                "title": title, "site": "zenodo",
                "date": str(metadata.get("publication_date") or ""),
                "citation_count": None, "authors": authors,
                "abstract": _plain_abstract(metadata.get("description") or ""),
                "doi": f"https://doi.org/{doi}" if doi else "",
                "url": str((item.get("links") or {}).get("self_html") or ""),
                "pdf_url": pdf_url, "status": "found",
            })
        if len(items) < PAGE_SIZE:
            break  # last page
        page += 1
    return rows


def _native_rows(source: str, query: str, years: tuple[str, str] = ("", "")) -> list[dict]:
    """Use the same arXiv and PubMed adapters as the CLI."""
    from academic_spider import api_search

    rows = (api_search(source, query, 200, *years, quick=True) if source == "arxiv"
            else api_search(source, query, 1000, *years))
    for row in rows:
        if row.get("author_names"):
            row["authors"] = "; ".join(row["author_names"])
    return rows


def _nber_rows(topic: str) -> list[dict]:
    url = "https://www.nber.org/api/v1/working_page_listing/contentType/working_paper/_/_/search?" + urlencode(
        {"q": topic})
    payload = _http_json(url, timeout=15)
    rows = []
    for item in (payload.get("results") or [])[:100]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        authors = "; ".join(
            re.sub(r"<[^>]+>", "", str(author)).strip()
            for author in item.get("authors") or [] if str(author).strip())
        date = str(item.get("displaydate") or "")
        year = re.search(r"(19|20)\d{2}", date)
        link = str(item.get("url") or "")
        rows.append({
            "title": title, "site": "nber",
            "date": year.group(0) if year else "",
            "citation_count": None, "authors": authors,
            "abstract": str(item.get("abstract") or ""),
            "doi": "", "url": f"https://www.nber.org{link}" if link.startswith("/") else link,
            "pdf_url": "", "type": "working-paper", "venue": "NBER Working Paper",
            "status": "found",
        })
    return rows


def _inspire_rows(topic: str) -> list[dict]:
    url = "https://inspirehep.net/api/literature?" + urlencode({
        "q": topic, "size": 100, "sort": "mostcited",
        "fields": "titles,authors,publication_info,dois,arxiv_eprints,"
                  "citation_count,abstracts",
    })
    payload = _http_json(url, timeout=20)
    rows = []
    for hit in ((payload.get("hits") or {}).get("hits") or [])[:100]:
        meta = hit.get("metadata") or {}
        titles = meta.get("titles") or []
        title = ""
        if titles and isinstance(titles[0], dict):
            title = str(titles[0].get("title") or "").strip()
        if not title:
            continue
        authors = "; ".join(
            str(author.get("full_name") or "").strip()
            for author in meta.get("authors") or [] if author.get("full_name"))
        years = meta.get("publication_info") or []
        year = str(years[0].get("year") or "") if years else ""
        dois = meta.get("dois") or []
        doi = str(dois[0].get("value") or "") if dois else ""
        arxivs = meta.get("arxiv_eprints") or []
        arxiv = str(arxivs[0].get("value") or "") if arxivs else ""
        abstracts = meta.get("abstracts") or []
        abstract = str(abstracts[0].get("value") or "") if abstracts else ""
        rows.append({
            "title": title, "site": "inspire",
            "date": year,
            "citation_count": int(meta.get("citation_count") or 0),
            "authors": authors, "abstract": abstract,
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": f"https://inspirehep.net/literature/{hit.get('id')}"
                   if hit.get("id") else (f"https://doi.org/{doi}" if doi else ""),
            "pdf_url": f"https://arxiv.org/pdf/{arxiv}" if arxiv else "",
            "type": "article", "venue": "INSPIRE-HEP",
            "status": "found",
        })
    return rows


def _ads_rows(topic: str) -> list[dict]:
    token = os.environ.get("ADS_API_TOKEN", "").strip()
    if not token:
        raise RuntimeError("ADS 需要环境变量 ADS_API_TOKEN")
    url = "https://api.adsabs.harvard.edu/v1/search/query?" + urlencode({
        "q": topic, "rows": 100,
        "fl": "title,author,year,doi,citation_count,abstract,bibcode",
    })
    payload = json.loads(_http_text(url, timeout=20, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json",
    }))
    docs = (payload.get("response") or {}).get("docs") or []
    rows = []
    for item in docs[:100]:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        authors = "; ".join(str(name) for name in item.get("author") or [])
        bibcode = str(item.get("bibcode") or "")
        doi = str(item.get("doi") or "")
        rows.append({
            "title": title, "site": "ads", "date": str(item.get("year") or ""),
            "citation_count": int(item.get("citation_count") or 0),
            "authors": authors, "abstract": str(item.get("abstract") or ""),
            "doi": doi, "url": f"https://ui.adsabs.harvard.edu/abs/{bibcode}/abstract"
                   if bibcode else "", "pdf_url": "",
            "type": "article", "venue": "ADS", "status": "found",
        })
    return rows


def _doaj_rows(topic: str) -> list[dict]:
    url = "https://doaj.org/api/search/articles/" + quote(topic, safe="") + "?" + urlencode(
        {"pageSize": 100})
    payload = json.loads(_http_text(url, timeout=20, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/157.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }))
    rows = []
    for item in (payload.get("results") or [])[:100]:
        bib = item.get("bibjson") or {}
        title = str(bib.get("title") or "").strip()
        if not title:
            continue
        authors = "; ".join(
            str(author.get("name") or "").strip()
            for author in bib.get("author") or [] if author.get("name"))
        journal = bib.get("journal") or {}
        links = bib.get("link") or []
        fulltext = next((str(link.get("url") or "") for link in links
                         if str(link.get("type") or "") == "fulltext"), "")
        identifiers = bib.get("identifier") or []
        doi = next((str(ident.get("id") or "") for ident in identifiers
                    if str(ident.get("type") or "").lower() == "doi"), "")
        rows.append({
            "title": title, "site": "doaj", "date": str(bib.get("year") or ""),
            "citation_count": None, "authors": authors,
            "abstract": str(bib.get("abstract") or ""),
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": fulltext, "pdf_url": fulltext if fulltext.lower().endswith(".pdf") else "",
            "type": "article", "venue": str(journal.get("title") or "DOAJ"),
            "status": "found",
        })
    return rows


VENUE_ALIASES = {
    "cs": ["cvpr", "iccv", "eccv", "neurips", "nips", "icml", "iclr",
           "association for computational linguistics", "emnlp", "aaai", "ijcai"],
    "medicine": ["new england journal", "n engl j med", "lancet", "jama",
                 "bmj", "nature medicine", "cell"],
    "physics": ["physical review letters", "phys rev lett", "nature physics",
                "astrophysical journal", "apj", "mnras", "monthly notices"],
    "econ": ["american economic review", "aer", "quarterly journal of economics",
             "qje", "journal of political economy", "jpe", "econometrica",
             "review of economic studies", "restud"],
    "chemistry": ["nature chemistry", "journal of the american chemical society",
                  "jacs", "angewandte"],
    "materials": ["nature materials", "advanced materials"],
    "earth": ["nature geoscience", "earth and planetary science letters", "epsl"],
}


def _venue_matches(venue: str, pack: str) -> bool:
    text = str(venue or "").lower()
    return any(alias in text for alias in VENUE_ALIASES.get(pack, []))


VENUE_SOURCES = {
    "nature": ("Nature", "Nature", True),
    "science": ("Science", "Science", True),
    "cell": ("Cell", "Cell", True),
    "nejm": ("NEJM", "New England Journal of Medicine", True),
    "lancet": ("Lancet", "The Lancet", True),
    "jama": ("JAMA", "JAMA", True),
    "prl": ("Physical Review Letters", "Physical Review Letters", True),
    "aer": ("AER", "American Economic Review", True),
    "cvpr": ("CVPR", "IEEE/CVF Conference on Computer Vision and Pattern Recognition", False),
    "iccv": ("ICCV", "International Conference on Computer Vision", False),
    "eccv": ("ECCV", "European Conference on Computer Vision", False),
    "neurips": ("NeurIPS", "Neural Information Processing Systems", False),
    "icml": ("ICML", "International Conference on Machine Learning", False),
    "iclr": ("ICLR", "International Conference on Learning Representations", False),
    "acl": ("ACL", "Association for Computational Linguistics", False),
}


def _venue_source_rows(topic: str, key: str) -> list[dict]:
    # Built local indexes take priority; fall back to live Crossref.
    try:
        try:
            from venue_index import ACL_DB, CVF_DB, PMLR_DB, journal_db, search_acl, search_index
        except ImportError:
            from web.venue_index import (
                ACL_DB,
                CVF_DB,
                PMLR_DB,
                journal_db,
                search_acl,
                search_index,
            )
        if key in ("cvpr", "iccv", "eccv") and CVF_DB.exists():
            rows = search_index(CVF_DB, topic, f"venue:{key}", venue_prefix=f"{key.upper()} ")
            if rows:
                return rows
        if key == "icml" and PMLR_DB.exists():
            rows = search_index(PMLR_DB, topic, "venue:icml")
            if rows:
                return rows
        if key == "acl" and ACL_DB.exists():
            rows = search_acl(topic)
            for row in rows:
                row["site"] = "venue:acl"
            if rows:
                return rows
        db = journal_db(key)
        if db.exists():
            rows = search_index(db, topic, f"venue:{key}")
            if rows:
                for row in rows:
                    row["pdf_url"] = ""
                return rows
    except Exception as exc:  # noqa: BLE001
        LOG.warning("本地会议/期刊索引读取失败 %s: %s", key, exc)
    name, query, exact = VENUE_SOURCES[key]
    params = {
        "query": topic, "rows": 1000,
        "query.container-title": query,
        "select": "title,issued,is-referenced-by-count,DOI,URL,link,license,abstract,type,container-title,author",
    }
    mailto = os.environ.get("CROSSREF_MAILTO", "").strip()
    if mailto:
        params["mailto"] = mailto
    payload = _http_json("https://api.crossref.org/works?" + urlencode(params), timeout=20)
    rows = []
    target = re.sub(r"[^a-z0-9]+", " ", query.lower()).strip()
    for item in (payload.get("message") or {}).get("items") or []:
        container = " ".join(item.get("container-title") or []).strip()
        folded = re.sub(r"[^a-z0-9]+", " ", container.lower()).strip()
        if exact:
            if folded != target:
                continue
        else:
            pos = folded.find(target)
            if pos < 0:
                continue
            tail = folded[pos + len(target):].strip()
            if tail.startswith("and ") or "workshop" in tail:
                continue
        title = str((item.get("title") or [""])[0] or "").strip()
        if not title:
            continue
        doi = str(item.get("DOI") or "")
        pdf_url = _crossref_open_pdf(item)
        authors = "; ".join(
            f"{a.get('given', '')} {a.get('family', '')}".strip()
            for a in item.get("author") or [])[:400]
        rows.append({
            "title": title, "site": f"venue:{key}", "venue": container or name,
            "date": str((item.get("issued", {}).get("date-parts") or [[""]])[0][0] or ""),
            "citation_count": int(item.get("is-referenced-by-count") or 0),
            "authors": authors, "abstract": _plain_abstract(item.get("abstract")),
            "doi": f"https://doi.org/{doi}" if doi else "",
            "url": item.get("URL") or (f"https://doi.org/{doi}" if doi else ""),
            "pdf_url": pdf_url, "type": str(item.get("type") or "article"),
            "status": "found",
        })
    if key in ("iclr", "neurips"):
        try:
            official = (_openreview_rows(topic, "ICLR") if key == "iclr"
                        else _openreview_rows(topic))
            seen = {row.get("doi") or str(row.get("title", "")).lower() for row in rows}
            for row in official:
                venue_text = str(row.get("venue", "")).lower()
                if not _venue_matches(venue_text, "cs"):
                    continue
                if any(word in venue_text for word in
                       ("withdrawn", "submitted", "workshop", "rejected")):
                    continue
                row_key = row.get("doi") or str(row.get("title", "")).lower()
                if row_key in seen:
                    continue
                seen.add(row_key)
                row["site"] = f"venue:{key}"
                rows.append(row)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("OpenReview 官方 venue 失败: %s", exc)
    rows.sort(key=lambda row: (row.get("citation_count") or 0), reverse=True)
    return rows


def _eric_rows(topic: str) -> list[dict]:
    url = "https://api.ies.ed.gov/eric/?" + urlencode({
        "search": topic, "format": "json", "rows": 100,
        "fields": "id,title,author,publicationdateyear,description,url,source",
    })
    payload = _http_json(url, timeout=20)
    rows = []
    for item in (payload.get("response") or {}).get("docs") or []:
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        rows.append({
            "title": title, "site": "eric", "venue": str(item.get("source") or "ERIC"),
            "date": str(item.get("publicationdateyear") or ""),
            "citation_count": None, "authors": str(item.get("author") or ""),
            "abstract": str(item.get("description") or ""),
            "doi": "", "url": str(item.get("url") or ""), "pdf_url": "",
            "type": "article", "status": "found",
        })
    return rows


def _openaire_rows(topic: str) -> list[dict]:
    import html as _html

    def _first(value):
        if isinstance(value, list):
            return value[0] if value else {}
        return value if isinstance(value, dict) else {}
    url = "https://api.openaire.eu/search/publications?" + urlencode({
        "keywords": topic, "format": "json", "size": 100,
    })
    payload = _http_json(url, timeout=20)
    result = ((payload.get("response") or {}).get("results") or {}).get("result") or []
    if isinstance(result, dict):
        result = [result]
    rows = []
    for item in result:
        entity = (((item.get("metadata") or {}).get("oaf:entity") or {})
                  .get("oaf:result") or {})
        raw_title = entity.get("title") or []
        raw_title = raw_title if isinstance(raw_title, list) else [raw_title]
        title = _html.unescape(str((raw_title[0] or {}).get("$") or "")).strip()
        if not title:
            continue
        creators = entity.get("creator") or []
        creators = creators if isinstance(creators, list) else [creators]
        authors = ", ".join(
            _html.unescape(str((c or {}).get("$") or "")).strip() for c in creators
        ).strip(", ")
        pids = entity.get("pid") or []
        pids = pids if isinstance(pids, list) else [pids]
        doi = ""
        for pid in pids:
            if (pid or {}).get("@classid") == "doi":
                doi = str((pid or {}).get("$") or "")
                break
        url = f"https://doi.org/{doi}" if doi else "https://explore.openaire.eu/"
        children = (entity.get("children") or {}).get("result") or []
        children = children if isinstance(children, list) else [children]
        for child in children:
            inst = _first((child or {}).get("instance"))
            if (_first(inst.get("url")) or {}).get("$"):
                url = str((_first(inst.get("url")) or {}).get("$"))
                break
        rows.append({
            "title": title, "site": "openaire",
            "venue": "OpenAIRE", "date": str((_first(entity.get("dateofacceptance"))).get("$") or "")[:10],
            "citation_count": None, "authors": authors,
            "abstract": _html.unescape(str((_first(entity.get("description"))).get("$") or "")),
            "doi": doi, "url": url, "pdf_url": "",
            "type": "article", "status": "found",
        })
    return rows


def _zbmath_rows(topic: str) -> list[dict]:
    url = "https://api.zbmath.org/v1/document/_search?" + urlencode({
        "search_string": topic, "results_per_page": 100,
    })
    payload = _http_json(url, timeout=20)
    rows = []
    for item in payload.get("result") or []:
        title_obj = item.get("title") or {}
        title = str(title_obj.get("title") or title_obj.get("original") or "").strip()
        if not title:
            continue
        authors_obj = (item.get("contributors") or {}).get("authors") or []
        authors = ", ".join(str(a.get("name") or "") for a in authors_obj).strip(", ")
        links = item.get("links") or []
        doi = ""
        for link in links:
            if link.get("type") == "doi":
                doi = str(link.get("identifier") or "")
                break
        source = (item.get("source") or {}).get("source") or "zbMATH"
        rows.append({
            "title": title, "site": "zbmath",
            "venue": str(source)[:160], "date": str(item.get("year") or ""),
            "citation_count": None, "authors": authors,
            "abstract": "", "doi": doi,
            "url": str(item.get("zbmath_url") or ""), "pdf_url": "",
            "type": "article", "status": "found",
        })
    return rows


def _source_rows(source: str, query: str) -> list[dict]:
    if source == "openalex":
        rows = _openalex_rows(query)
    elif source == "crossref":
        rows = _crossref_search(query)
    elif source == "europepmc":
        rows = _europepmc_rows(query)
    elif source == "openreview":
        rows = _openreview_rows(query)
    elif source == "semantic-scholar":
        rows = _semantic_scholar_rows(query)
    elif source == "hal":
        rows = _hal_rows(query)
    elif source == "zenodo":
        rows = _zenodo_rows(query)
    elif source == "acl-index":
        try:
            from venue_index import search_acl
        except ImportError:
            from web.venue_index import search_acl
        rows = search_acl(query)
    elif source == "cvf-index":
        try:
            from venue_index import CVF_DB, search_index
        except ImportError:
            from web.venue_index import CVF_DB, search_index
        rows = search_index(CVF_DB, query, "cvf-index")
    elif source == "pmlr-index":
        try:
            from venue_index import PMLR_DB, search_index
        except ImportError:
            from web.venue_index import PMLR_DB, search_index
        rows = search_index(PMLR_DB, query, "pmlr-index")
    elif source == "eric":
        rows = _eric_rows(query)
    elif source == "openaire":
        rows = _openaire_rows(query)
    elif source == "zbmath":
        rows = _zbmath_rows(query)
    elif source.startswith("venue:"):
        rows = _venue_source_rows(query, source.split(":", 1)[1])
    elif source == "nber":
        rows = _nber_rows(query)
    elif source == "inspire":
        rows = _inspire_rows(query)
    elif source == "ads":
        rows = _ads_rows(query)
    elif source == "doaj":
        rows = _doaj_rows(query)
    else:
        rows = _native_rows(source, query)
    for index, row in enumerate(rows):
        row.setdefault("source_rank", index)
    return rows


def topic_search(topic: str, sources: list[str] | None = None, *,
                 openalex_page: int | None = None, years: tuple[str, str] = ("", ""),
                 cancel_event: threading.Event | None = None) -> dict:
    """Search language-appropriate sources once, then merge and rank.

    English queries go to all Latin-indexed APIs; Chinese queries go to the
    two APIs that actually index Chinese records (OpenAlex/Crossref) and skip
    arXiv/PubMed/Semantic Scholar/HAL/Zenodo instead of asking them a question
    they cannot answer.  Browser sites are handled by the caller in parallel.
    """
    selected = [name for name in (sources or ["openalex", "crossref"])
                if name in TOPIC_SOURCES]
    if not selected:
        raise TopicSearchError("没有可用的检索来源")

    cjk = bool(re.search(r"[㐀-鿿]", topic))
    latin = bool(re.search(r"[A-Za-z]", topic))
    language = "zh" if cjk and not latin else "en" if latin and not cjk else "mixed"
    skipped: list[str] = []
    doi = query_doi(topic)
    if doi or language == "zh":
        allowed = [name for name in selected if name in TOPIC_CHINESE_SOURCES]
        skipped = [name for name in selected if name not in TOPIC_CHINESE_SOURCES]
    else:
        allowed = selected
    if not allowed and not doi:
        raise TopicSearchError("中文主题请选择 OpenAlex 或 Crossref")

    query = _mixed_topic_query(topic) if language == "mixed" and cjk and latin and not doi else topic
    queries = ({"zh": topic} if language == "zh"
               else {"en": topic} if language == "en"
               else {"zh": topic, "en": query})
    tasks = [(name, query) for name in allowed]
    batches: list[list[dict]] = []
    source_errors: dict[str, str] = {}
    source_errors_en: dict[str, str] = {}
    source_counts: dict[str, int] = {name: 0 for name in allowed}
    source_status: dict[str, str] = {}
    next_page = None

    def run(task):
        token = _TOPIC_CANCEL_EVENT.set(cancel_event)
        errors: list[Exception] = []
        partial_token = _TOPIC_PARTIAL_ERRORS.set(errors)
        try:
            source, rows, error, following_page = run_source(task)
            return source, rows, error or (errors[0] if errors else None), following_page
        finally:
            _TOPIC_PARTIAL_ERRORS.reset(partial_token)
            _TOPIC_CANCEL_EVENT.reset(token)

    def run_source(task):
        source, query = task
        for attempt in (1, 2):
            _check_topic_cancelled()
            try:
                if doi:
                    return source, _doi_topic_rows(doi, source), None, None
                if source == "openalex" and openalex_page is not None:
                    batch, more = _openalex_search_page(query, openalex_page, years)
                    return source, batch, None, openalex_page + 1 if more else None
                if any(years) and source in TOPIC_CHINESE_SOURCES:
                    batch = _openalex_rows(query, years) if source == "openalex" else _crossref_search(query, years)
                    for rank, row in enumerate(batch):
                        row.setdefault("source_rank", rank)
                    return source, batch, None, None
                if any(years) and source in {"arxiv", "pubmed"}:
                    batch = _native_rows(source, query, years)
                    for rank, row in enumerate(batch):
                        row.setdefault("source_rank", rank)
                    return source, batch, None, None
                return source, _source_rows(source, query), None, None
            except Exception as exc:  # noqa: BLE001 -- one source down is not fatal
                limited = isinstance(exc, urllib.error.HTTPError) and exc.code == 429
                if (attempt == 1 and source not in ("ads", "arxiv", "pubmed")
                        and not (source == "openalex" and limited)
                        and (openalex_page is None or doi)):
                    _topic_pause(1.2 if source == "semantic-scholar" else 0.4)
                    continue
                return source, [], exc, None

    if tasks:
        # The webpage already sends one HTTP request per source. Keep those
        # calls in their request threads so closing the app can end them.
        if len(tasks) == 1:
            results = [run(tasks[0])]
        else:
            with ThreadPoolExecutor(max_workers=min(8, len(tasks))) as pool:
                results = list(pool.map(run, tasks))
        for source, batch, error, following_page in results:
            if not doi:
                batch = [row for row in batch if _has_topic_evidence(query, row)]
            source_counts[source] = source_counts.get(source, 0) + len(batch)
            source_status[source] = ("partial" if batch else "failed") if error else "complete"
            if error:
                source_errors[source] = str(error)
                source_errors_en[source] = english_detail(error)
                LOG.warning("主题检索来源失败 %s: %s", source, error)
            if batch:
                for row in batch:
                    row["relevance"] = 100.0 if doi else _relevance_score(query, row)
                batches.append(batch)
            if following_page is not None:
                next_page = following_page

    if source_errors and len(source_errors) == len(tasks) and not any(batches):
        raise TopicSearchError(Message(
            "；".join(f"{name}: {detail}" for name, detail in source_errors.items()),
            " | ".join(f"{name}: {detail}" for name, detail in source_errors_en.items()),
        ))

    result_rows = merge_batches(batches)

    return {
        "output": "",
        "topic": topic,
        "language": language,
        "queries": queries,
        "sources": allowed,
        "skipped_sources": skipped,
        "source_counts": source_counts,
        "source_status": source_status,
        "source_errors": source_errors,
        "source_errors_en": source_errors_en,
        **({"next_page": next_page} if openalex_page is not None else {}),
        "pdfs": [],
        "rows": result_rows,
        "no_pdf": True,
        "exports": [],
        "counts": {"pdf": 0, "unfinished": 0},
        "total_size": 0,
        "years": {},
        "by_site": {},
        "duplicates": [],
        "has_index": False,
    }


_DOI_LINK = r"https?://(?:dx\.)?doi\.org/"
_DOI_PREFIX = rf"({_DOI_LINK}|\bdoi\s*[:：]\s*)"
_DOI_TOKEN = r"(10\.[0-9]{4,9}(?:/|%2f)[^\s。；，）］】」』”’]+)"
_DOI_CLOSERS = {")": "(", "]": "[", "}": "{"}


def query_doi(topic: str) -> str:
    """Read one DOI from an identifier, resolver URL or pasted citation."""
    explicit = re.findall(_DOI_PREFIX + _DOI_TOKEN, topic, re.I)
    if not explicit:
        bare = re.fullmatch(_DOI_TOKEN, topic.strip(" \t\r\n(（[［【{「『\"“'‘。；，）］】」』”’"), re.I)
        explicit = [("", bare[1])] if bare else []
    identifiers = set()
    for prefix, token in explicit:
        if re.fullmatch(_DOI_LINK, prefix, re.I):
            token = unquote(re.split(r"[?#]", token, maxsplit=1)[0])
        token = token.rstrip(".,;，。；\"”'’")
        while token and token[-1] in _DOI_CLOSERS:
            closing = token[-1]
            opening = _DOI_CLOSERS[closing]
            if token.count(closing) <= token.count(opening):
                break
            token = token[:-1].rstrip(".,;")
        if re.fullmatch(r"10\.[0-9]{4,9}/\S+", token):
            identifiers.add(token.casefold())
    return identifiers.pop() if len(identifiers) == 1 else ""


def _oa_from_openalex(work: dict) -> str:
    locations = [work.get("best_oa_location"), work.get("primary_location")]
    locations.extend(work.get("locations") or [])
    for candidate in locations:
        if isinstance(candidate, dict) and candidate.get("pdf_url") and candidate.get("is_oa") is not False:
            return str(candidate["pdf_url"])
    return ""


def _europepmc_doi_pdf(doi: str) -> str:
    """Europe PMC often holds a green-OA copy of a subscription article."""
    url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?" + urlencode({
        "query": f'DOI:"{doi}"', "format": "json", "pageSize": 1,
        "resultType": "core",
    })
    payload = _http_json(url, timeout=8)
    for item in (payload.get("resultList") or {}).get("result") or []:
        for link in ((item.get("fullTextUrlList") or {}).get("fullTextUrl") or []):
            if str(link.get("documentStyle") or "").lower() == "pdf":
                return str(link.get("url") or "")
        pmcid = str(item.get("pmcid") or "")
        if pmcid:
            return f"https://europepmc.org/articles/{pmcid}?pdf=render"
    return ""


_LINK_CACHE: dict[str, tuple[float, dict]] = {}
_LINK_LOCK = threading.RLock()
_LINK_TTL = 3600.0
_LINK_RETRY_TTL = 60.0


def _add_download_option(options: list[dict], seen: set[str], label: str,
                         url: str, kind: str, source: str = "") -> None:
    url = str(url or "").strip()
    if not url or url in seen:
        return
    seen.add(url)
    options.append({"label": label, "url": url, "kind": kind, "source": source})


def _download_options_from_openalex(work: dict, options: list[dict],
                                    seen: set[str]) -> None:
    locations = []
    for key in ("best_oa_location", "primary_location"):
        value = work.get(key)
        if isinstance(value, dict):
            locations.append(value)
    locations.extend(item for item in work.get("locations") or []
                     if isinstance(item, dict))
    for location in locations:
        source = location.get("source") or {}
        source_name = str(source.get("display_name") or "")
        source_type = str(source.get("type") or "").lower()
        pdf_url = str(location.get("pdf_url") or "")
        landing = str(location.get("landing_page_url") or "")
        if pdf_url and location.get("is_oa") is not False:
            if source_type == "repository" or location.get("is_oa"):
                kind = "repository"
                label = "机构库 PDF" if source_type == "repository" else "开放 PDF"
            else:
                kind = "pdf"
                label = "PDF"
            _add_download_option(options, seen, label, pdf_url, kind, source_name)
        if landing and (location.get("is_oa") or source_type == "repository"):
            _add_download_option(
                options, seen,
                "机构库页面" if source_type == "repository" else "开放页面",
                landing, "landing", source_name)
    access = work.get("open_access") or {}
    _add_download_option(options, seen, "开放获取", str(access.get("oa_url") or ""),
                         "landing", "OpenAlex")


def _openalex_work_for(doi: str, title: str) -> dict:
    contact = os.environ.get("OPENALEX_MAILTO", "scholarspider@example.com").strip()
    if doi:
        url = ("https://api.openalex.org/works/https://doi.org/"
               + quote(doi, safe="") + "?" + urlencode({"mailto": contact}))
        try:
            return _http_json(url, timeout=10)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("OpenAlex DOI 渠道查询失败 %s: %s", doi, exc)
    if title:
        url = "https://api.openalex.org/works?" + urlencode({
            "search": title, "per-page": 5, "mailto": contact,
            "select": "id,title,doi,open_access,best_oa_location,primary_location,locations",
        })
        try:
            payload = _http_json(url, timeout=10)
        except Exception as exc:  # noqa: BLE001
            LOG.debug("OpenAlex 标题渠道查询失败: %s", exc)
            return {}
        from difflib import SequenceMatcher
        target = _topic_key(title)
        for item in payload.get("results") or []:
            if SequenceMatcher(None, target, _topic_key(
                    str(item.get("title") or ""))).ratio() >= 0.9:
                return item
    return {}


def _unpaywall_options(doi: str, options: list[dict], seen: set[str]) -> None:
    email = os.environ.get("UNPAYWALL_EMAIL", "").strip()
    if not doi or not email:
        return
    url = f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?" + urlencode(
        {"email": email})
    try:
        payload = _http_json(url, timeout=8)
    except Exception as exc:  # noqa: BLE001
        LOG.debug("Unpaywall 查询失败: %s", exc)
        return
    for key in ("best_oa_location", "first_oa_location"):
        location = payload.get(key) or {}
        if not isinstance(location, dict):
            continue
        pdf = str(location.get("url_for_pdf") or "")
        page = str(location.get("url") or "")
        host = str(location.get("host_type") or "")
        if pdf:
            _add_download_option(
                options, seen,
                "机构库 PDF" if host == "repository" else "开放 PDF",
                pdf, "repository" if host == "repository" else "pdf", "Unpaywall")
        if page:
            _add_download_option(options, seen, "开放页面", page, "landing", "Unpaywall")


def download_links(doi: str = "", title: str = "", url: str = "") -> dict:
    """Collect legal download/landing channels for one paper.

    It does not download anything and never touches paywalled files: it only
    asks metadata services where a legal copy lives.
    """
    clean = _clean_doi(doi)
    key = clean.lower() if clean else "title:" + _topic_key(title)
    now = time.time()
    with _LINK_LOCK:
        cached = _LINK_CACHE.get(key)
        if cached:
            lifetime = (_LINK_TTL if any(item["kind"] in {"pdf", "repository"}
                                         for item in cached[1]["options"])
                        else _LINK_RETRY_TTL)
            if now - cached[0] < lifetime:
                return cached[1]

    options: list[dict] = []
    seen: set[str] = set()
    if clean:
        _add_download_option(options, seen, "DOI 原文",
                             f"https://doi.org/{clean}", "doi", "DOI")
    with ThreadPoolExecutor(max_workers=3 if clean else 1) as pool:
        work_task = pool.submit(_openalex_work_for, clean, title)
        if clean:
            pmc_task = pool.submit(_europepmc_doi_pdf, clean)
            oa_options: list[dict] = []
            unpaywall_task = pool.submit(_unpaywall_options, clean, oa_options, set())
        work = work_task.result()
        if clean:
            pmc = pmc_task.result()
            unpaywall_task.result()
    if work:
        _download_options_from_openalex(work, options, seen)
    if clean:
        _add_download_option(options, seen, "Europe PMC", pmc, "pdf", "Europe PMC")
        for item in oa_options:
            _add_download_option(options, seen, item["label"], item["url"],
                                 item["kind"], item["source"])
    if url:
        _add_download_option(options, seen, "来源页面", url, "landing", "来源网站")

    rank = {"pdf": 0, "repository": 1, "landing": 2, "doi": 3}
    options.sort(key=lambda item: rank.get(item["kind"], 9))
    result = {"options": options, "checked_at": now}
    with _LINK_LOCK:
        _LINK_CACHE[key] = (now, result)
    return result


def find_fulltext(doi: str = "", title: str = "") -> dict:
    """Resolve one row's missing PDF through OpenAlex, by DOI then by title.

    This is intentionally a single metadata lookup, not a crawl: the row button
    must answer in a second or two, and a miss is a normal result.
    """
    clean = _clean_doi(doi)
    if clean:
        try:
            work = _http_json(
                "https://api.openalex.org/works/doi:" + quote(clean, safe="")
                + "?select=best_oa_location,primary_location,locations")
            found = _oa_from_openalex(work)
            if found:
                return {"found": True, "pdf_url": found, "via": "OpenAlex DOI"}
        except Exception as exc:  # noqa: BLE001 -- fall through to title
            LOG.warning("OpenAlex DOI 全文查询失败 %s: %s", clean, exc)
        try:
            found = _europepmc_doi_pdf(clean)
            if found:
                return {"found": True, "pdf_url": found, "via": "Europe PMC DOI"}
        except Exception as exc:  # noqa: BLE001
            LOG.debug("Europe PMC DOI 全文查询失败 %s: %s", clean, exc)

    if title:
        try:
            from difflib import SequenceMatcher
            target = _topic_key(title)
            for row in _openalex_rows(title):
                if row.get("pdf_url") and SequenceMatcher(
                        None, target, _topic_key(str(row.get("title") or ""))).ratio() >= 0.9:
                    return {"found": True, "pdf_url": row["pdf_url"],
                            "via": "OpenAlex 标题"}
        except Exception as exc:  # noqa: BLE001
            LOG.warning("OpenAlex 标题全文查询失败 %s: %s", title, exc)
    return {"found": False, "pdf_url": "", "via": ""}


def run_records(output: Path) -> dict:
    """Everything the page shows about a finished run's output directory.

    The two JSONL files answer different questions and neither is complete on
    its own: ``results.jsonl`` is written *before* any download, so every row in
    it says ``found``; ``unfinished.jsonl`` is written *after* and holds only
    the papers that never landed.  Merging by title and then asking the disk
    settles it -- measured: a run that downloaded its PDF perfectly still
    reported one "未取得全文" until this checked the file itself.
    """
    pdfs = []
    on_disk: set[str] = set()
    for path in sorted(output.glob("*.pdf")):
        try:
            stat = path.stat()
        except OSError:
            continue
        on_disk.add(path.stem)
        text = path.with_suffix(".txt")
        pdfs.append({
            "name": path.name,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "has_text": text.exists(),
            "url": f"/api/file/{quote(path.name)}?dir={quote(str(output))}",
        })

    merged: dict[str, dict] = {}
    for name in ("results.jsonl", "unfinished.jsonl"):
        # unfinished.jsonl is read second, so its later, truer status wins.
        for row in _read_jsonl(output / name):
            record = {key: value for key, value in row.items()
                      if not str(key).startswith("_")}
            key = (record.get("title") or "").strip() or f"（无标题 {len(merged)}）"
            merged[key] = {**merged.get(key, {}), **record}

    rows = list(merged.values())
    ranks: dict[tuple[str, str], int] = {}
    for row in rows:
        title = (row.get("title") or "").strip()
        if row.get("status") not in PDF_OK and title and _safe_name(title) in on_disk:
            row["status"] = "downloaded"
            row["note"] = "磁盘上已有文件"
        site = str(row.get("site") or "")
        topic = str(row.get("query") or "")
        if site in BROWSER_SEARCH_SITES and topic:
            rank_key = (site, topic)
            row["source_rank"] = ranks.get(rank_key, 0)
            ranks[rank_key] = row["source_rank"] + 1
            row["relevance"] = _relevance_score(topic, row)

    # Fill in the real title for each file.  Publishers name their own files --
    # PubMed hands back "2153-8174-27-9-49404" -- so the list is unreadable
    # unless the metadata says which paper that was.
    by_stem = {_safe_name((row.get("title") or "").strip()): row.get("title", "")
               for row in rows if (row.get("title") or "").strip()}
    for pdf in pdfs:
        stem = Path(pdf["name"]).stem
        if stem in by_stem:
            pdf["title"] = by_stem[stem]

    mode = {}
    try:
        mode = json.loads((output / "run-mode.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    no_pdf = bool(isinstance(mode, dict) and mode.get("no_pdf"))

    return {
        "output": str(output),
        "pdfs": pdfs,
        "rows": rows,
        "no_pdf": no_pdf,
        "exports": sorted(p.name for p in output.glob("references.*")),
        "counts": {
            "pdf": len(pdfs),
            "unfinished": sum(1 for row in rows if row.get("status") not in PDF_OK),
        },
        "total_size": sum(pdf["size"] for pdf in pdfs),
        "years": _year_histogram(rows),
        "by_site": _by_site(rows),
        "duplicates": _duplicates(rows),
        "has_index": (output / "spider-index.db").exists(),
    }


def _year_of(row: dict) -> str:
    """The four digits a row's date starts with, or "" when it has none."""
    match = re.search(r"(1[89]\d{2}|20\d{2})", str(row.get("date") or ""))
    return match.group(1) if match else ""


def _year_histogram(rows: list[dict]) -> dict:
    """Year -> how many papers, for the little bar chart on the results page."""
    histogram: dict[str, int] = {}
    for row in rows:
        year = _year_of(row)
        if year:
            histogram[year] = histogram.get(year, 0) + 1
    return dict(sorted(histogram.items()))


def _by_site(rows: list[dict]) -> dict:
    """Per-site tallies taken from the metadata, not from the live log.

    The log only knows about a run this server started; a directory browsed
    later still has to answer "which site actually produced these".
    """
    summary: dict[str, dict] = {}
    for row in rows:
        site = str(row.get("site") or "").strip()
        if not site:
            continue
        entry = summary.setdefault(site, {"found": 0, "downloaded": 0})
        entry["found"] += 1
        if row.get("status") in PDF_OK:
            entry["downloaded"] += 1
    return summary


def _duplicates(rows: list[dict]) -> list[dict]:
    """Titles that more than one site offered.

    Not an error -- the fallback chain deliberately re-looks a paper up
    elsewhere -- but worth surfacing, because it is also what "the same paper
    came back from three sites" looks like, and that is what the local index
    exists to collapse.
    """
    groups: dict[str, list[str]] = {}
    for row in rows:
        title = (row.get("title") or "").strip()
        site = str(row.get("site") or "").strip()
        if title and site:
            groups.setdefault(title, [])
            if site not in groups[title]:
                groups[title].append(site)
    return [{"title": title, "sites": sites}
            for title, sites in groups.items() if len(sites) > 1]


# Kept in step with academic_spider._PDF_OK_STATUSES; duplicated so the web
# layer does not import the spider (and its Selenium import) just to read four
# strings.
PDF_OK = {"downloaded", "already_downloaded", "fallback", "open-access"}


def _read_jsonl(path: Path) -> list[dict]:
    out = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out


# --------------------------------------------------------------------------
# HTTP


class Handler(BaseHTTPRequestHandler):
    server_version = "scholarspider"
    protocol_version = "HTTP/1.1"

    # -- helpers ----------------------------------------------------------

    def log_message(self, fmt, *args):
        LOG.debug("%s - %s", self.address_string(), fmt % args)

    def _json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message, "error_en": english_detail(message)}, status)

    def _file(self, path: Path, download: bool = False) -> None:
        if not path.is_file():
            self._error(404, "文件不存在")
            return
        try:
            data = path.read_bytes()
        except OSError as exc:
            self._error(500, f"读取失败: {exc}")
            return
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if download:
            self.send_header(
                "Content-Disposition",
                f"attachment; filename*=UTF-8''{quote(path.name)}")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return value if isinstance(value, dict) else {}

    def _discard_body(self) -> None:
        """Drain a rejected request body before closing the connection.

        Windows turns an unread request body into ``ConnectionAbortedError``
        on the client instead of letting it read the 415/403 response.
        """
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            try:
                self.rfile.read(length)
            except OSError:
                pass

    # -- routing ----------------------------------------------------------

    def _is_local_request(self) -> bool:
        host = self.headers.get("Host") or ""
        try:
            hostname = urlparse("//" + host).hostname
            origin = self.headers.get("Origin")
            return (self.client_address[0] in {"127.0.0.1", "::1"}
                    and hostname in {"127.0.0.1", "localhost", "::1"}
                    and (not origin or urlparse(origin).netloc == host))
        except ValueError:
            return False

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's naming
        if not self._is_local_request():
            return self._error(403, "请通过本机页面访问 ScholarSpider")
        route = urlparse(self.path)
        path = route.path
        query = parse_qs(route.query)
        try:
            if path == "/api/sites":
                return self._json({"sites": SITES, "access_labels": ACCESS_LABEL})
            if path == "/api/state":
                return self._json({**_state(),
                                   "close_with_page": getattr(self.server, "close_with_page", False)})
            if path == "/api/launcher":
                return self._json({"web_protocol": WEB_PROTOCOL_VERSION,
                                   "runs_dir": str(DEFAULT_RUNS_DIR),
                                   "running": _current_job() is not None,
                                   "close_with_page": getattr(self.server, "close_with_page", False)})
            if path == "/api/collections":
                return self._collections()
            if path == "/api/results":
                return self._json(_results_for(query))
            if path == "/api/suggest":
                return self._suggest(query)
            if path == "/api/stream":
                return self._stream(query)
            if path == "/api/file":
                return self._serve_file(query)
            if path.startswith("/api/file/"):
                return self._serve_file(
                    {"name": [unquote(path[len("/api/file/"):])],
                     "dir": query.get("dir", [""])})
            return self._static(path)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - one bad request must not kill the thread
            LOG.exception("请求处理失败: %s", path)
            try:
                self._error(500, str(exc))
            except Exception:  # noqa: BLE001
                pass

    def do_POST(self):  # noqa: N802
        if not self._is_local_request():
            self._discard_body()
            return self._error(403, "请通过本机页面访问 ScholarSpider")
        route = urlparse(self.path)
        try:
            if route.path == "/api/topic":
                return self._topic_search(self._body())
            if route.path == "/api/topic/merge":
                return self._merge_topic_results()
            if route.path == "/api/collections":
                return self._collections(self._body())
            if route.path == "/api/topic/cancel":
                body = self._body()
                search_id = str(body.get("search_id") or "")
                if not re.fullmatch(r"[a-f0-9]{32}", search_id):
                    return self._error(400, "检索编号无效")
                _topic_event(search_id).set()
                return self._json({"cancelled": True})
            if route.path == "/api/run":
                return self._start_run()
            if route.path == "/api/fulltext":
                return self._fulltext(self._body())
            if route.path == "/api/links":
                return self._links(self._body())
            if route.path == "/api/shutdown":
                return self._shutdown()
            if route.path == "/api/launcher/open":
                page = str(self._body().get("page") or "")
                if page and not re.fullmatch(r"[0-9a-f-]{36}", page):
                    return self._error(400, "页面编号无效")
                with _LOCK:
                    ready = self.server.close_with_page and not self.server.closing
                    if ready:
                        deadline = time.monotonic() + PAGE_OPEN_TIMEOUT
                        if page:
                            self.server.pages[page] = (None, deadline)
                            self.server.page_open_deadline = 0
                        else:
                            self.server.page_open_deadline = deadline
                return self._json({"ready": ready}, 200 if ready else 409)
            if route.path == "/api/page/close":
                page = str(self._body().get("page") or "")
                with _LOCK:
                    if page in self.server.pages:
                        channel, _ = self.server.pages[page]
                        self.server.pages[page] = (channel, time.monotonic() + PAGE_CLOSE_DELAY)
                return self._json({"ok": True})
            self._discard_body()
            return self._error(404, "未知接口")
        except Exception as exc:  # noqa: BLE001
            LOG.exception("POST 处理失败: %s", route.path)
            try:
                self._error(500, str(exc))
            except Exception:  # noqa: BLE001
                pass


    # -- handlers ---------------------------------------------------------

    @staticmethod
    def _valid_collection_entries(name, entries, mode="merge"):
        def valid_entry(item):
            if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]:
                return False
            if mode == "remove":
                return True
            if name == "library":
                row = item.get("row")
                tags = item.get("tags", [])
                return (isinstance(row, dict) and isinstance(tags, list)
                        and all(isinstance(tag, str) for tag in tags)
                        and isinstance(item.get("note", ""), str))
            sources = item.get("sources")
            browser = item.get("browserSites", [])
            years = item.get("years", ["", ""])
            return (isinstance(item.get("query"), str)
                    and isinstance(sources, list) and all(isinstance(source, str) for source in sources)
                    and isinstance(browser, list)
                    and all(isinstance(site, str) and site in BROWSER_SEARCH_SITES for site in browser)
                    and isinstance(years, list) and len(years) == 2
                    and all(isinstance(year, str) for year in years) and _valid_years(tuple(years)))

        return isinstance(entries, list) and all(map(valid_entry, entries))

    def _collections(self, body=None):
        path = DEFAULT_RUNS_DIR.parent / "collections.json"
        if body is None:
            try:
                return self._json(read_collections(path))
            except DamagedCollections:
                return self._error(409, "收藏和历史文件已损坏。请在收藏夹中恢复备份。")
            except (OSError, ValueError):
                return self._error(500, "读取本机收藏数据失败")

        if "backup" in body:
            backup = body["backup"]
            if (not isinstance(backup, dict) or type(backup.get("version")) is not int
                    or backup["version"] != 1
                    or not all(self._valid_collection_entries(name, backup.get(name))
                               for name in ("library", "searches"))):
                return self._error(400, "收藏备份格式无效")
            try:
                return self._json(restore_collections(path, backup))
            except (OSError, ValueError):
                return self._error(500, "写入本机收藏数据失败")

        name = body.get("collection")
        mode = body.get("mode")
        if name not in ("library", "searches") or mode not in ("merge", "save", "remove"):
            return self._error(400, "收藏操作无效")
        entries = body.get("entries", [])
        if not self._valid_collection_entries(name, entries, mode):
            return self._error(400, "收藏记录格式无效")
        try:
            return self._json(update_collections(path, name, mode, entries))
        except (OSError, ValueError):
            return self._error(500, "写入本机收藏数据失败")

    def _run_dir(self, query) -> Path | None:
        return _safe_dir((query.get("dir") or [""])[0])


    def _static(self, path: str):
        # Serve anything under static/ -- including the js/ module tree -- but
        # never outside it.  The guard is resolve-then-compare, not "trust the
        # name": the front end is a directory now, so stripping directories off
        # (the old Path(path).name) would 404 every module while index.html
        # still loaded fine, which looks like "the page is broken" with no clue.
        relative = unquote(path).lstrip("/")
        target = STATIC_DIR / relative if relative else STATIC_DIR / "index.html"
        try:
            target = target.resolve()
            target.relative_to(STATIC_DIR.resolve())
        except (ValueError, OSError):
            return self._error(404, "没有这个页面")
        if not target.is_file():
            return self._error(404, "没有这个页面")
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{kind}; charset=utf-8"
                         if kind.startswith("text") or kind.endswith("javascript")
                         else kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, query):
        """Server-Sent Events: log lines and state, pushed as they happen."""
        since = 0
        job_id = (query.get("job") or [""])[0]
        try:
            since = int((query.get("since") or ["0"])[0])
        except ValueError:
            since = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        channel: queue.Queue = queue.Queue(maxsize=1000)
        managed_page = (getattr(self.server, "close_with_page", False)
                        and query.get("page") == ["1"])
        page = (query.get("page_id") or [""])[0]
        if not re.fullmatch(r"[0-9a-f-]{36}", page):
            page = str(uuid.uuid4())
        with _LOCK:
            if managed_page and self.server.closing:
                self.close_connection = True
                return
            if managed_page:
                self.server.pages[page] = (channel, float("inf"))
                self.server.page_open_deadline = 0
            _SUBSCRIBERS.add(channel)
            page_log = getattr(self.server, "page_log", None)
            service_lines = list(page_log.lines) if page_log else []
        try:
            if service_lines:
                _send_event(self, {"type": "service-history", "lines": service_lines})
            # Replay what already happened, so a page opened mid-run is not
            # blind to the first half of it -- and a page opened *after* a run
            # still gets the finished job's per-site numbers, which is why
            # _LAST_JOB exists.
            current = _lookup(job_id) or _current_job() or _last_job()
            if current is not None:
                _send_event(self, {"type": "job", "job": current.id,
                                   "job_state": current.public(since)})
            ping_interval = 1 if managed_page else 15
            while not getattr(self.server, "closing", False):
                try:
                    event = channel.get(timeout=ping_interval)
                    _send_event(self, event)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with _LOCK:
                _SUBSCRIBERS.discard(channel)
                if managed_page:
                    current = self.server.pages.get(page)
                    if current and current[0] is channel:
                        self.server.pages[page] = (
                            channel, min(current[1], time.monotonic() + PAGE_RECONNECT_TIMEOUT))
            self.close_connection = True

    def _serve_file(self, query):
        name = (query.get("name") or [""])[0]
        directory = (query.get("dir") or [""])[0]
        if not name:
            return self._error(400, "缺少 name")
        base = _safe_dir(directory)
        if base is None:
            return self._error(400, "目录不在允许范围内")
        target = (base / name).resolve()
        # The resolved path must still be inside the run directory: a name like
        # "../../AGENTS.md" would otherwise read anything on disk.
        if base not in target.parents and target.parent != base:
            return self._error(400, "路径越界")
        download = (query.get("download") or ["0"])[0] in ("1", "true")
        return self._file(target, download=download)

    def _merge_topic_results(self):
        if int(self.headers.get("Content-Length") or 0) > 32 * 1024 * 1024:
            self.close_connection = True
            return self._error(413, "检索结果太大")
        batches = self._body().get("batches")
        if not isinstance(batches, list) or any(
            not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch)
            for batch in batches
        ):
            return self._error(400, "检索结果格式不对")
        try:
            return self._json({"rows": merge_batches(batches)})
        except (TypeError, ValueError, KeyError):
            return self._error(400, "检索结果格式不对")

    def _topic_search(self, body):
        topic = str(body.get("topic") or "").strip()
        if not topic:
            return self._error(400, "请填写研究主题")
        if len(topic) > 200:
            return self._error(400, "研究主题太长")
        sources = body.get("sources")
        if isinstance(sources, str):
            sources = [part for part in sources.split(",") if part]
        if sources is not None and not isinstance(sources, list):
            return self._error(400, "来源格式不对")
        if isinstance(sources, list):
            sources = [str(name) for name in sources if str(name) in TOPIC_SOURCES]
            if not sources:
                return self._error(400, "请至少选择一个来源")
        page = body.get("openalex_page")
        if page is not None and (
                sources != ["openalex"] or type(page) is not int
                or not 1 <= page <= _OPENALEX_MAX_PAGES):
            return self._error(400, "OpenAlex 页码无效")
        years = tuple(str(body.get(key) or "").strip() for key in ("year_from", "year_to"))
        if not _valid_years(years):
            return self._error(400, "年份范围无效")
        status = 200
        search_id = str(body.get("search_id") or "")
        if search_id and not re.fullmatch(r"[a-f0-9]{32}", search_id):
            return self._error(400, "检索编号无效")
        cancel_event = _topic_event(search_id) if search_id else None
        try:
            options = {}
            if page is not None:
                options["openalex_page"] = page
            if any(years):
                options["years"] = years
            if cancel_event is not None:
                options["cancel_event"] = cancel_event
            result = topic_search(topic, sources, **options)
        except _TopicCancelled:
            status = 409
            result = {"error": "检索已停止"}
        except Exception as exc:  # noqa: BLE001 -- one bad search must not kill the thread
            if not isinstance(exc, TopicSearchError):
                LOG.exception("主题检索失败: %s", topic)
            status = 502
            detail = str(exc).lower()
            if "429" in detail or "too many requests" in detail:
                result = {"error": "来源限流（HTTP 429），请稍后再试"}
            elif "timed out" in detail or "timeout" in detail:
                result = {"error": "来源响应超时，请稍后再试"}
            else:
                result = {"error": "在线检索暂时不可用，请稍后再试"}
        if "error" in result:
            result["error_en"] = english_detail(result["error"])
        try:
            self._json(result, status)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _suggest(self, query):
        text = str((query.get("q") or [""])[0]).strip()
        if len(text) < 1:
            return self._json({"items": []})
        return self._json({"items": suggest_topics(text)})

    def _fulltext(self, body):
        doi = str(body.get("doi") or "").strip()
        title = str(body.get("title") or "").strip()
        if not doi and not title:
            return self._error(400, "缺少 DOI 或标题")
        try:
            return self._json(find_fulltext(doi, title))
        except Exception:  # noqa: BLE001 -- network/API failure is expected
            LOG.exception("查找全文渠道失败: doi=%s title=%s", doi, title)
            return self._error(502, "查找全文渠道暂时不可用，请稍后再试")

    def _links(self, body):
        doi = str(body.get("doi") or "").strip()
        title = str(body.get("title") or "").strip()
        url = str(body.get("url") or "").strip()
        if not doi and not title:
            return self._error(400, "缺少 DOI 或标题")
        try:
            return self._json(download_links(doi, title, url))
        except Exception:  # noqa: BLE001 -- network/API failure is expected
            LOG.exception("获取下载链接失败: doi=%s title=%s", doi, title)
            return self._error(502, "获取下载链接暂时不可用，请稍后再试")


    def _start_run(self):
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip()
        if content_type != "application/json":
            self._discard_body()
            return self._error(415, "检索任务只接受 JSON 请求")
        body = self._body()
        keywords = body.get("keywords")
        sites = body.get("sites")
        if (not isinstance(keywords, list) or not 1 <= len(keywords) <= 20
                or not all(isinstance(item, str) and 0 < len(item.strip()) <= 200
                           for item in keywords)):
            return self._error(400, "请填写 1 至 20 个检索关键词")
        if (not isinstance(sites, list) or not sites
                or not all(isinstance(site, str) and site in BROWSER_SEARCH_SITES for site in sites)):
            return self._error(400, "请选择有效的浏览器检索来源")
        limit = body.get("limit", 10)
        if type(limit) is not int or not 1 <= limit <= 100:
            return self._error(400, "每站点条数须为 1 至 100")
        years = tuple(str(body.get(key) or "").strip() for key in ("year_from", "year_to"))
        if not _valid_years(years):
            return self._error(400, "年份范围无效")
        with _RUN_LOCK:
            if getattr(self.server, "closing", False):
                return self._error(503, "本地服务正在退出")
            if _current_job() is not None:
                return self._error(409, "浏览器检索正在运行，请等待完成")
            output = _new_run_dir(f"{keywords[0]}-{uuid.uuid4().hex[:8]}")
            argv = browser_search_args(keywords, sites, output, limit, years)
            job = _launch("run", argv, output, "浏览器文献检索")
        if job.status == "failed" and job.returncode is None:
            return self._error(500, job.error)
        return self._json({"job": job.public()}, 202)


    def _shutdown(self):
        """Retain the local endpoint for launcher upgrades and scripts."""
        # A plain HTML form can POST cross-origin without a preflight; requiring
        # JSON plus a same-host Origin keeps a random web page from stopping the
        # local app.  Same-origin fetches may omit Origin, which is fine.
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self._discard_body()
            return self._error(415, "退出接口只接受 JSON 请求")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
            self._discard_body()
            return self._error(403, "只允许本机页面退出")
        self._discard_body()
        with _RUN_LOCK:
            current = _current_job()
            if current is not None and current.status == "running":
                return self._error(409, "正在检索，请等待完成")
            with _LOCK:
                self.server.closing = True
            self._json({"ok": True})
            threading.Timer(0.2, self.server.shutdown).start()


def _launch(kind: str, argv: list[str], output: Path, title: str) -> Job:
    job = Job(id=uuid.uuid4().hex[:12], kind=kind, argv=argv, output=output,
              title=title, owns_process_tree=True)
    output.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-X", "utf8", "-u", str(SPIDER), *argv]
    LOG.info("启动 %s: %s", kind, " ".join(cmd))
    try:
        process = subprocess.Popen(
            cmd, cwd=str(WORK_ROOT), env=_child_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        job.status = "failed"
        job.error = f"无法启动子进程: {exc}"
        job.finished_at = time.time()
        with _LOCK:
            _JOBS[job.id] = job
        return job
    with _LOCK:
        _JOBS[job.id] = job
        _procs[job.id] = process
        global _CURRENT
        _CURRENT = job
    publish({"type": "job", "job": job.id, "job_state": job.public()})
    threading.Thread(target=_tail, args=(job, process), daemon=True).start()
    return job


def _send_event(handler: Handler, event: dict) -> None:
    body = json.dumps(event, ensure_ascii=False)
    handler.wfile.write(f"data: {body}\n\n".encode("utf-8"))
    handler.wfile.flush()


def _lookup(job_id: str) -> Job | None:
    with _LOCK:
        return _JOBS.get(job_id)


def _current_job() -> Job | None:
    with _LOCK:
        return _CURRENT


def _last_job() -> Job | None:
    with _LOCK:
        return _LAST_JOB


def _state() -> dict:
    job = _current_job() or _last_job()
    return {
        "current": job.public() if job else None,
        "web_protocol": WEB_PROTOCOL_VERSION,
        "running": _current_job() is not None,
        "runs_dir": str(DEFAULT_RUNS_DIR),
    }


def _results_for(query) -> dict:
    directory = (query.get("dir") or [""])[0]
    if directory:
        base = _safe_dir(directory)
        if base is None:
            return {"error": "目录不在允许范围内", "pdfs": [], "rows": [],
                    "counts": {"pdf": 0, "unfinished": 0}}
        return run_records(base)
    job = _current_job()
    target = job.output if job else None
    if target is None and DEFAULT_RUNS_DIR.is_dir():
        target = max(
            (path for path in DEFAULT_RUNS_DIR.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            default=None,
        )
    if target is None:
        return {"output": "", "pdfs": [], "rows": [],
                "counts": {"pdf": 0, "unfinished": 0}}
    return run_records(target)


def _safe_dir(value: str) -> Path | None:
    """Resolve a client-supplied directory, or None if it is outside the runs root."""
    if not value:
        return None
    try:
        candidate = Path(value).resolve()
    except (OSError, ValueError):
        return None
    root = DEFAULT_RUNS_DIR.resolve()
    if candidate == root or root in candidate.parents:
        return candidate
    return None


def _new_run_dir(prefix: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    clean = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", prefix)[:40].strip("-") or "run"
    return DEFAULT_RUNS_DIR / f"{stamp}-{clean}"


# --------------------------------------------------------------------------


def _bind_server(host: str, port: int | None):
    """Bind the HTTP server, choosing a free port when none was requested.

    A double-clicked launcher must not die on "address already in use": the
    usual cause is this app's own previous window (or a stale browser tab), and
    the person using it has no way to read a traceback.  With an explicit
    ``--port`` the request is honored exactly -- silently moving a port that a
    script or a bookmark depends on would be worse -- and a busy one is reported
    as a sentence instead.
    """
    if port is not None:
        try:
            return _Server((host, port), Handler)
        except OSError as exc:
            LOG.error("端口 %s 无法监听（%s）。可能已经有一个界面在运行；"
                      "请直接打开 http://%s:%s/ ，或用 --port 换一个端口。",
                      port, exc, host, port)
            return None
    last_error = None
    for candidate in range(DEFAULT_PORT, DEFAULT_PORT + PORT_SCAN):
        try:
            return _Server((host, candidate), Handler)
        except OSError as exc:
            last_error = exc
    LOG.error("端口 %s–%s 都被占用（%s）。请关掉占用者，或用 --port 指定端口。",
              DEFAULT_PORT, DEFAULT_PORT + PORT_SCAN - 1, last_error)
    return None


def _auto_build_indexes() -> None:
    """Build missing indexes and check for new conference editions."""
    try:
        try:
            from venue_index import (
                ACL_DB,
                JOURNAL_NAMES,
                build_acl,
                build_cvf,
                build_eccv,
                build_journals,
                build_pmlr,
                journal_db,
            )
        except ImportError:
            from web.venue_index import (
                ACL_DB,
                JOURNAL_NAMES,
                build_acl,
                build_cvf,
                build_eccv,
                build_journals,
                build_pmlr,
                journal_db,
            )
    except Exception as exc:  # noqa: BLE001
        LOG.warning("本地索引模块不可用，跳过自动构建: %s", exc)
        return
    jobs = [("CVF", build_cvf), ("PMLR", build_pmlr), ("ECCV", build_eccv)]
    if not ACL_DB.exists():
        jobs.append(("ACL", build_acl))
    if any(not journal_db(key).exists() for key in JOURNAL_NAMES):
        jobs.append(("期刊", build_journals))
    for name, build in jobs:
        try:
            build()
            LOG.info("本地索引检查完成：%s", name)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("本地索引构建失败（%s）：%s", name, exc)


def _refresh_indexes_until_stopped(stopped: threading.Event) -> None:
    while not stopped.is_set():
        _auto_build_indexes()
        stopped.wait(24 * 60 * 60)


def main(argv=None) -> int:
    global DEFAULT_RUNS_DIR
    parser = argparse.ArgumentParser(description=console_text("scholarspider 的本地网页界面"))
    parser.add_argument("--host", choices=("127.0.0.1", "localhost"), default="127.0.0.1",
                        help=console_text("本机监听地址"))
    parser.add_argument("--port", type=int, default=None,
                        help=console_text("端口（默认从 8765 起找第一个空闲端口）"))
    parser.add_argument("--runs-dir", default=str(DEFAULT_RUNS_DIR),
                        help=console_text("抓取输出根目录"))
    parser.add_argument("--open", action="store_true", help=console_text("启动后打开浏览器"))
    parser.add_argument("--close-with-page", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    configure_console_logging()

    DEFAULT_RUNS_DIR = Path(args.runs_dir).expanduser().resolve()
    DEFAULT_RUNS_DIR.mkdir(parents=True, exist_ok=True)

    if not STATIC_DIR.is_dir():
        LOG.error("找不到界面文件: %s", STATIC_DIR)
        return 2

    server = _bind_server(args.host, args.port)
    if server is None:
        return 2
    server.daemon_threads = True
    server.close_with_page = args.open or args.close_with_page
    page_log = _PageLogHandler()
    server.page_log = page_log
    LOG.addHandler(page_log)
    port = server.server_address[1]
    url = f"http://{args.host}:{port}/"
    LOG.info("界面已启动: %s", url)
    LOG.info("输出目录: %s", DEFAULT_RUNS_DIR)
    LOG.info("关闭最后一个检索页面后退出" if server.close_with_page else "按 Ctrl+C 结束")
    stopped = threading.Event()
    threading.Thread(target=_refresh_indexes_until_stopped, args=(stopped,), daemon=True).start()
    if args.open:
        threading.Timer(0.6, lambda: open_page(url)).start()
    if server.close_with_page:
        server.page_open_deadline = time.monotonic() + PAGE_OPEN_TIMEOUT
        threading.Thread(target=server._watch_pages, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("正在退出")
    finally:
        stopped.set()
        with _LOCK:
            for _, event in _TOPIC_EVENTS.values():
                event.set()
        with _RUN_LOCK:
            server.closing = True
            current = _current_job()
            if current is not None:
                with _LOCK:
                    process = _procs.get(current.id)
                stop_job(current)
                if process is not None:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        server.server_close()
        LOG.removeHandler(page_log)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

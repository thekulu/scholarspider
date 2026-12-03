"""把每个站点的结果页读成行。

这些函数收一个 driver、调 ``execute_script``，然后拿回来的东西做规范化：重建
详情页 URL、从标签条里抠日期、清洗作者名、去重、限量。它们**不需要浏览器就能
测**——``tests/test_parsers.py`` 就是拿一个假 driver 喂真实形状的数据。

这也是站点改版时最先静默坏掉的一层：解析器坏掉不抛异常，它返回零行，而零行读
起来像「这个站点没有这篇论文」。
"""
from __future__ import annotations

import json
import re
from urllib.parse import urljoin, urlparse

# selenium 在这个项目里是**可选**的：`academic_spider.py` 用
# `except ImportError: webdriver = None` 包住它，测试里也到处是
# `skipIf(spider.webdriver is None, "selenium 未安装")`。所以这里不能硬 import——
# 硬 import 会让 `import academic_spider` 在没有 selenium 的机器上直接失败，
# 那些 skip 条件就永远走不到，因为模块根本 import 不进来。
#
# 没装 selenium 时这些函数不可能被调用（没有 driver 可传），所以只要让 `except`
# 子句能正常书写即可：一个真的 Exception 子类，外加两个 None 占位。
try:
    from selenium.common.exceptions import WebDriverException
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError:  # pragma: no cover - 只在没装 selenium 的环境里走到
    class WebDriverException(Exception):  # type: ignore[no-redef]
        """占位：让 `except WebDriverException` 仍然是一句合法代码。"""

    By = None  # type: ignore[assignment]
    WebDriverWait = None  # type: ignore[assignment]

from .util import LOG, canonical_url

WANFANG_DETAIL_BASE = "https://d.wanfangdata.com.cn/"


# Wanfang result cards carry no anchors at all: the title is a span that the
# page turns into a click handler, and the record id lives in a hidden span.
# The detail URL therefore has to be rebuilt from that id
# (``periodical_dqwlxb202607001`` -> ``/periodical/dqwlxb202607001``).
_WANFANG_CARDS_JS = """
const cards = Array.from(document.querySelectorAll('.normal-list, .periodical-list'));
const pick = (node, sel) => { const el = node.querySelector(sel); return el ? el.textContent.trim() : ''; };
const all = (node, sel) => Array.from(node.querySelectorAll(sel)).map(el => el.textContent.trim());
return cards.map(card => ({
  title: pick(card, '.title-area .title'),
  ident: pick(card, '.title-id-hidden'),
  authors: all(card, '.author-area .authors'),
  essayType: pick(card, '.author-area .essay-type'),
  journal: pick(card, '.author-area .periodical-title'),
  tags: all(card, '.author-area .core-periodical-item'),
  stats: all(card, '.title-area .stat-item'),
  abstract: pick(card, '.abstract-area'),
  keywords: all(card, '.keywords-area .keywords-list')
}));
"""


_WANFANG_DATE = re.compile(r"^\d{4}\s*年(?:\s*\d+\s*期)?$")


def _wanfang_detail_url(ident: str) -> str:
    """Rebuild a Wanfang detail URL from its hidden record id.

    The id is ``kind_tail``; both halves are required.  ``kind`` used to go
    unchecked, so ``_12345`` produced ``...perio//12345`` -- a URL that looks
    usable and that the fallback chain would then try to visit.
    """
    value = (ident or "").strip()
    kind, separator, tail = value.partition("_")
    if not kind or not separator or not tail:
        return ""
    return f"{WANFANG_DETAIL_BASE}{kind}/{tail}"


def _wanfang_count(stats, label: str) -> int:
    """Pull ``被引 12`` / ``下载 340`` style counters out of a card."""
    for item in stats or []:
        if label in item:
            match = re.search(r"(\d+)", item)
            if match:
                return int(match.group(1))
    return 0


def extract_wanfang(driver, limit: int) -> list[dict]:
    """Read Wanfang cards, which expose no anchors for the generic parser."""
    try:
        cards = driver.execute_script(_WANFANG_CARDS_JS) or []
    except WebDriverException as exc:
        LOG.warning("万方结果卡片读取失败: %s", exc)
        return []
    rows = []
    seen = set()
    for card in cards:
        # 卡片脚本理论上不做 null，但真出现过空位；cqvip 那条路上一直有这个
        # 守卫，万方没有，于是一个空位会让整站解析抛 AttributeError——而它只
        # 捕获 WebDriverException，异常会一路冒到调用方，把整次抓取打断。
        if not card:
            continue
        title = " ".join((card.get("title") or "").split())
        url = _wanfang_detail_url(card.get("ident") or "")
        if not title or not url or url in seen:
            continue
        seen.add(url)
        names = [name for name in card.get("authors") or [] if name]
        authors = [name for name in names if not _WANFANG_DATE.match(name)]
        dates = [name for name in names if _WANFANG_DATE.match(name)]
        stats = card.get("stats") or []
        tags = [tag for tag in card.get("tags") or [] if tag]
        essay_type = (card.get("essayType") or "").strip()
        if essay_type:
            tags.append(essay_type)
        journal = (card.get("journal") or "").strip()
        if journal:
            tags.append(journal)
        rows.append({
            "site": "wanfang", "title": title, "url": url,
            "authors": ", ".join(dict.fromkeys(authors)),
            "date": dates[0] if dates else "",
            "abstract": " ".join((card.get("abstract") or "").split()),
            "citation_count": _wanfang_count(stats, "被引"),
            "quality_tags": ", ".join(dict.fromkeys(tags)),
            "pdf_url": "", "status": "found",
        })
        if len(rows) >= limit:
            break
    return rows


WANFANG_SORT_LABEL = "被引频次"


_CQVIP_CARD_JS = r"""
return Array.from(document.querySelectorAll('.content-arrange .item')).map(card => {
  const link = card.querySelector('a.title');
  if (!link) return null;
  const authors = Array.from(card.querySelectorAll('.firstLine .a-name')).map(span => {
    let text = '';
    for (const node of span.childNodes) {
      if (node.nodeType === 3) {
        text += node.textContent;
      } else if (node.nodeType === 1 && !node.classList.contains('el-popover')) {
        text += node.textContent || '';
      }
    }
    return text.replace(/\s+/g, ' ').trim();
  }).filter(Boolean);
  const firstLine = card.querySelector('.firstLine');
  return {
    href: link.getAttribute('href') || '',
    title: (link.textContent || '').replace(/\s+/g, ' ').trim(),
    authors: authors,
    line: firstLine ? (firstLine.textContent || '').replace(/\s+/g, ' ').trim() : ''
  };
});
"""


_CQVIP_JOURNAL = re.compile(r"《([^》]+)》")


_CQVIP_DATE = re.compile(r"(\d{4})\s*年第\s*(\d+)\s*期")


_CQVIP_TYPE = re.compile(r"【([^】]+)】")


_CQVIP_INDEX_MARKS = ("北大核心", "CSCD", "CSSCI", "CSTPCD", "WJCI", "AMI", "卓越期刊", "SCI", "EI", "CA")


def _cqvip_tags(line: str) -> str:
    """Rebuild CQVIP's tag strip from the flat first-line text."""
    tags: list[str] = []
    journal = _CQVIP_JOURNAL.search(line)
    if journal:
        tags.append(f"《{journal.group(1)}》")
    tags.extend(_CQVIP_TYPE.findall(line))
    for mark in _CQVIP_INDEX_MARKS:
        if mark in line:
            tags.append(mark)
    return ", ".join(dict.fromkeys(tags))


_CQVIP_AUTHOR_AFFIL = re.compile(r"\s*\d+(?:\s*,\s*\d+)*$")


def _cqvip_clean_authors(names) -> list[str]:
    """Drop the institution superscripts CQVIP glues onto author names."""
    cleaned: list[str] = []
    for name in names:
        value = _CQVIP_AUTHOR_AFFIL.sub("", (name or "").strip()).strip()
        if value:
            cleaned.append(value)
    return cleaned


def extract_cqvip(driver, limit: int) -> list[dict]:
    """Read CQVIP result cards.

    CQVIP keeps the title in ``a.title`` but flattens authors, source journal,
    index marks and issue into one ``.firstLine`` strip; every author also
    carries a hidden ``.el-popover`` tooltip whose ``.author-info`` block would
    otherwise be mistaken for card metadata, so authors are read only through
    ``a.author-name .a-name-dotted``.
    """
    try:
        WebDriverWait(driver, 8, poll_frequency=0.05).until(
            lambda d: d.find_elements(By.CSS_SELECTOR, "a.title")
        )
    except Exception:
        return []
    try:
        raw = driver.execute_script(_CQVIP_CARD_JS) or []
    except WebDriverException:
        return []
    rows: list[dict] = []
    seen: set[str] = set()
    for card in raw:
        if not card:
            continue
        href = (card.get("href") or "").strip()
        title = (card.get("title") or "").strip()
        if not href or not title:
            continue
        url = canonical_url(urljoin("https://www.cqvip.com/", href))
        if url in seen:
            continue
        seen.add(url)
        line = card.get("line") or ""
        date = _CQVIP_DATE.search(line)
        rows.append({
            "site": "cqvip",
            "title": title,
            "url": url,
            "authors": ", ".join(_cqvip_clean_authors(card.get("authors") or [])),
            "date": f"{date.group(1)}年第{date.group(2)}期" if date else "",
            "tags": "",
            "quality_tags": _cqvip_tags(line),
            "abstract": "",
            "citation_count": 0,
            "pdf_url": "",
            "status": "found",
        })
        if len(rows) >= limit:
            break
    return rows


CQVIP_SORT_LABEL = "被引量"


_CQVIP_SORT_SELECTOR = ".conditionCss"


def extract_structured_rows(driver, site: str, limit: int) -> list[dict]:
    """Extract JSON-LD scholarly records embedded by modern result pages."""
    try:
        scripts = driver.execute_script(
            "return [...document.querySelectorAll('script[type=\"application/ld+json\"]')].map(x => x.textContent);"
        )
    except WebDriverException:
        return []
    if not isinstance(scripts, list):
        return []
    base_url = driver.current_url
    host = urlparse(base_url).netloc.lower()
    records = []

    def visit(value):
        if isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, dict):
            graph = value.get("@graph")
            if graph:
                visit(graph)
            if value.get("itemListElement"):
                visit(value["itemListElement"])
            if value.get("headline") or value.get("name") or value.get("articleBody"):
                records.append(value)

    for raw in scripts:
        try:
            visit(json.loads(raw))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    rows, seen = [], set()
    for record in records:
        title = " ".join(str(record.get("headline") or record.get("name") or "").split())
        url = canonical_url(urljoin(base_url, str(record.get("url") or "")))
        if not title or not url or url in seen:
            continue
        if urlparse(url).netloc.lower() != host and ".pdf" not in url.lower():
            continue
        author = record.get("author") or []
        if isinstance(author, dict):
            author = [author]
        elif isinstance(author, str):
            # schema.org 允许 author 直接是文本。当成字符串去迭代会逐字符拆开，
            # 出来的是「J, u, s, t, ...」——不报错，只是变成了垃圾，所以必须有
            # 这条分支，而不是靠运气。
            author = [author]
        authors = ", ".join(
            str(item.get("name", "")) if isinstance(item, dict) else str(item)
            for item in author if item
        )
        encoding = record.get("encoding") or {}
        pdf_url = encoding.get("contentUrl", "") if isinstance(encoding, dict) else ""
        citation = record.get("citationCount") or record.get("citation", 0)
        try:
            citation = int(re.sub(r"[^0-9]", "", str(citation)) or 0)
        except ValueError:
            citation = 0
        seen.add(url)
        rows.append({"site": site, "title": title, "url": url, "authors": authors,
                     "date": str(record.get("datePublished") or ""),
                     "abstract": " ".join(str(record.get("description") or record.get("articleBody") or "").split()),
                     "citation_count": citation,
                     "quality_tags": str(record.get("keywords") or record.get("isPartOf") or ""),
                     "pdf_url": pdf_url, "status": "found", "source": "json-ld"})
        if len(rows) >= limit:
            break
    return rows

"""Local ACL Anthology index.

The Anthology does not expose a stable keyword-search API, but it publishes
``anthology.bib``.  Build it once into SQLite/FTS5, then query it like any other
source.  Only metadata is stored; PDFs remain on aclanthology.org.
"""
from __future__ import annotations

import gzip
import html
import io
import json
import re
import sqlite3
import urllib.request
import zipfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlencode, urljoin

if __package__:
    from .localization import Message, english_detail, message
    from .provider_limits import read_response
    from .source_catalog import VENUES
else:
    from localization import Message, english_detail, message
    from provider_limits import read_response
    from source_catalog import VENUES

ROOT = Path(__file__).resolve().parent.parent
INDEX_DIR = ROOT / "out" / "index"
BIB_PATH = INDEX_DIR / "acl-anthology.bib"
DB_PATH = INDEX_DIR / "acl.sqlite3"
ACL_BIB_URL = "https://aclanthology.org/anthology.bib"
PMLR_DB = INDEX_DIR / "pmlr.sqlite3"
CVF_DB = INDEX_DIR / "cvf.sqlite3"
ACL_DB = DB_PATH

JOURNAL_NAMES = {
    source.removeprefix("venue:"): venue["title"] for source, venue in VENUES.items() if venue.get("cache")
}
JOURNAL_ISSN = {
    source.removeprefix("venue:"): venue["issn"] for source, venue in VENUES.items() if venue.get("cache")
}


def journal_db(key: str) -> Path:
    return INDEX_DIR / f"journal-{key}.sqlite3"


def build_journals(limit: int = 1000) -> dict[str, int]:
    import json
    import urllib.parse
    counts = {}
    for key, name in JOURNAL_NAMES.items():
        params = {
            "rows": limit,
            "select": "title,author,issued,DOI,URL,link,container-title,is-referenced-by-count",
        }
        issn = JOURNAL_ISSN.get(key)
        if issn:
            params["filter"] = f"issn:{issn}"
            params["sort"] = "published"
            params["order"] = "desc"
        else:
            params["query.container-title"] = name
        url = "https://api.crossref.org/works?" + urllib.parse.urlencode(params)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "ScholarSpider/1.0"})
            payload = json.loads(read_response(request, timeout=30))
        except Exception:
            counts[key] = 0
            continue
        rows = []
        folded_name = re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()
        for item in (payload.get("message") or {}).get("items") or []:
            container = " ".join(item.get("container-title") or []).strip()
            folded = re.sub(r"[^a-z0-9]+", " ", container.lower()).strip()
            if not issn and folded != folded_name:
                continue
            title = str((item.get("title") or [""])[0] or "").strip()
            if not title:
                continue
            doi = str(item.get("DOI") or "")
            pdf = ""
            for link in item.get("link") or []:
                if str(link.get("content-type") or "").lower() == "application/pdf":
                    pdf = str(link.get("URL") or "")
                    break
            authors = "; ".join(
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in item.get("author") or [])
            rows.append({
                "key": doi or title, "title": title, "authors": authors,
                "venue": container, "year": str(
                    (item.get("issued", {}).get("date-parts") or [[""]])[0][0] or ""),
                "url": item.get("URL") or (f"https://doi.org/{doi}" if doi else ""),
                "pdf_url": pdf, "doi": f"https://doi.org/{doi}" if doi else "",
            })
        counts[key] = _write_db(journal_db(key), rows)
    return counts


def _clean(value: str) -> str:
    value = re.sub(r"\\[a-zA-Z]+", " ", value or "")
    value = value.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", value).strip()


def _field(body: str, name: str) -> str:
    match = re.search(
        rf"(?<![A-Za-z]){name}\s*=\s*(?:\"([^\"]*)\"|\{{(.*?)\}})",
        body, flags=re.I | re.S)
    if not match:
        return ""
    value = match.group(1) if match.group(1) is not None else (match.group(2) or "")
    return _clean(value)


def parse_bib(text: str) -> list[dict]:
    rows = []
    for block in re.split(r"\n(?=@)", text):
        header = re.match(r"@\w+\{([^,]+),(.*)", block, flags=re.S)
        if not header:
            continue
        key, body = header.group(1), header.group(2)
        title = _field(body, "title")
        if not title:
            continue
        rows.append({
            "key": key.strip(),
            "title": title,
            "authors": _field(body, "author").replace(" and ", "; "),
            "venue": _field(body, "booktitle") or _field(body, "journal"),
            "year": _field(body, "year"),
            "url": _field(body, "url"),
            "doi": _field(body, "doi"),
        })
    return rows


def build_acl(force: bool = False) -> int:
    INDEX_DIR.mkdir(parents=True, exist_ok=True)
    if force or not BIB_PATH.exists():
        request = urllib.request.Request(
            ACL_BIB_URL, headers={"User-Agent": "ScholarSpider/1.0"})
        with urllib.request.urlopen(request, timeout=120) as response:
            BIB_PATH.write_bytes(response.read())
    rows = parse_bib(BIB_PATH.read_text(encoding="utf-8", errors="replace"))
    if not rows:
        raise RuntimeError("ACL 文献索引没有可用记录")
    tmp = DB_PATH.with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    db.execute("""CREATE TABLE papers (
        id INTEGER PRIMARY KEY, key TEXT, title TEXT, authors TEXT,
        venue TEXT, year TEXT, url TEXT, doi TEXT)""")
    db.execute("""CREATE VIRTUAL TABLE papers_fts USING fts5(
        title, authors, venue, content='papers', content_rowid='id')""")
    db.executemany(
        "INSERT INTO papers VALUES (NULL,?,?,?,?,?,?,?)",
        [(r["key"], r["title"], r["authors"], r["venue"], r["year"],
          r["url"], r["doi"]) for r in rows])
    db.execute("""INSERT INTO papers_fts(rowid,title,authors,venue)
                  SELECT id,title,authors,venue FROM papers""")
    db.commit()
    db.close()
    tmp.replace(DB_PATH)
    return len(rows)


def search_acl(topic: str, limit: int = 50, *, main_conference: bool = False) -> list[dict]:
    if not DB_PATH.exists():
        raise RuntimeError("ACL 本地索引正在构建，请稍后重试")
    terms = re.findall(r"[\w\u3400-\u9fff]+", topic)
    if not terms:
        return []
    query = " OR ".join(f'"{term}"' for term in terms)
    db = sqlite3.connect(DB_PATH)
    try:
        rows = db.execute("""
            SELECT p.title,p.authors,p.venue,p.year,p.url,p.doi
            FROM papers_fts f JOIN papers p ON p.id=f.rowid
            WHERE papers_fts MATCH ?
              AND (NOT ? OR (
                  p.venue LIKE '%annual meeting of the association for computational linguistics%'
                  AND p.venue NOT LIKE '%workshop%'))
            ORDER BY bm25(papers_fts) LIMIT ?
        """, (query, main_conference, limit)).fetchall()
    finally:
        db.close()
    return [{
        "title": title, "site": "acl-index", "venue": venue,
        "date": year, "citation_count": None, "authors": authors,
        "abstract": "", "doi": f"https://doi.org/{doi}" if doi else "",
        "url": url or (f"https://doi.org/{doi}" if doi else ""),
        "pdf_url": "", "type": "article", "status": "found",
    } for title, authors, venue, year, url, doi in rows]


def _create_papers_tables(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS papers (
        id INTEGER PRIMARY KEY, key TEXT, title TEXT, authors TEXT,
        venue TEXT, year TEXT, url TEXT, pdf_url TEXT, doi TEXT)""")
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
        title, authors, venue, content='papers', content_rowid='id')""")


def _insert_papers(db: sqlite3.Connection, rows: list[dict]) -> None:
    previous_id = db.execute("SELECT coalesce(max(id),0) FROM papers").fetchone()[0]
    db.executemany(
        "INSERT INTO papers VALUES (NULL,?,?,?,?,?,?,?,?)",
        [(r.get("key", ""), r.get("title", ""), r.get("authors", ""),
          r.get("venue", ""), r.get("year", ""), r.get("url", ""),
          r.get("pdf_url", ""), r.get("doi", "")) for r in rows])
    db.execute("""INSERT INTO papers_fts(rowid,title,authors,venue)
                  SELECT id,title,authors,venue FROM papers WHERE id > ?""", (previous_id,))


def _write_db(db_path: Path, rows: list[dict]) -> int:
    if not rows:
        return 0
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = db_path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with closing(sqlite3.connect(tmp)) as db, db:
        _create_papers_tables(db)
        _insert_papers(db, rows)
    tmp.replace(db_path)
    return len(rows)


def _fetch_bytes(url: str, timeout: int) -> bytes:
    request = urllib.request.Request(
        url, headers={
            "User-Agent": "ScholarSpider/1.0",
            "Accept": "application/vnd.github+json",
            "Accept-Encoding": "gzip",
        })
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = response.read()
        return gzip.decompress(data) if response.headers.get("Content-Encoding") == "gzip" else data


def _fetch(url: str, timeout: int = 60) -> str:
    return _fetch_bytes(url, timeout).decode("utf-8", errors="replace")


def _strip_tags(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def parse_pmlr(html: str, venue: str) -> list[dict]:
    rows = []
    for block in re.findall(r'<div class="paper">(.*?)</div>', html, flags=re.S):
        title_match = re.search(r'<p class="title">(.*?)</p>', block, flags=re.S)
        if not title_match:
            continue
        title = _strip_tags(title_match.group(1))
        authors_match = re.search(r'<span class="authors">(.*?)</span>', block, flags=re.S)
        authors = _strip_tags(authors_match.group(1)) if authors_match else ""
        pdf_match = re.search(r'href="([^"]+\.pdf)"', block)
        abs_match = re.search(r'href="(https://proceedings\.mlr\.press/[^"]+\.html)"', block)
        rows.append({
            "key": abs_match.group(1) if abs_match else title,
            "title": title, "authors": authors, "venue": venue,
            "year": re.search(r"(20\d{2})", venue).group(1) if re.search(r"(20\d{2})", venue) else "",
            "url": abs_match.group(1) if abs_match else "",
            "pdf_url": pdf_match.group(1) if pdf_match else "", "doi": "",
        })
    return rows


PMLR_VOLUMES = {
    "v235": "ICML 2024", "v202": "ICML 2023", "v162": "ICML 2022",
    "v139": "ICML 2021", "v119": "ICML 2020",
}
PMLR_ROOT = "https://proceedings.mlr.press/"
PMLR_CATALOG = "https://api.github.com/search/repositories?" + urlencode({
    "q": "org:mlresearch ICML in:description", "per_page": 100,
})


def _pmlr_volumes(payload: dict) -> dict[str, str]:
    volumes = {}
    for item in payload["items"]:
        volume = item.get("name", "")
        description = item.get("description") or ""
        match = re.fullmatch(r"Proceedings of ICML (20\d{2})", description, flags=re.I)
        if match and re.fullmatch(r"v\d+", volume) and int(match[1]) >= 2020:
            volumes[volume] = f"ICML {match[1]}"
    if not volumes or payload.get("incomplete_results"):
        raise RuntimeError("PMLR 会议卷目录未返回完整记录")
    return {**PMLR_VOLUMES, **volumes}


def _pmlr_catalog_volumes(catalog: str) -> dict[str, str]:
    items = re.findall(r'<li\b[^>]*>\s*<a\b[^>]*href=["\']/?(v\d+)/?["\'][^>]*>'
                       r'.*?</a>(.*?)</li>', catalog, flags=re.I | re.S)
    return _pmlr_volumes({"items": [
        {"name": volume, "description": _strip_tags(description)}
        for volume, description in items
    ]})


def _pmlr_source_rows(data: bytes, volume: str, venue: str) -> list[dict]:
    rows = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if not re.fullmatch(r"[^/]+/_posts/[^/]+\.md", name):
                continue
            _, _, fields = archive.read(name).decode("utf-8").partition("---\n")
            fields, _, _ = fields.partition("\n---")
            paper_id = re.search(r"^id: ([A-Za-z0-9_-]+)$", fields, re.M)
            title = re.search(r"^title: (.+(?:\n  [^\n]+)*)", fields, re.M)
            if not paper_id or not title:
                raise RuntimeError(message("PMLR %s 论文元数据缺少标题或编号：%s", volume, name))
            authors = re.search(r"^bibtex_author: (.+(?:\n  [^\n]+)*)", fields, re.M)
            pdf = re.search(r"^pdf: (https://[^\s]+)", fields, re.M)
            url = f"{PMLR_ROOT}{volume}/{paper_id[1]}.html"
            rows.append({
                "key": url, "title": _strip_tags(title[1].strip("'")),
                "authors": _strip_tags(authors[1]).replace(" and ", "; ") if authors else "",
                "venue": venue, "year": venue[-4:], "url": url, "pdf_url": pdf[1] if pdf else "",
            })
    return rows


def _fetch_pmlr_volume(volume: str, venue: str) -> list[dict]:
    source = f"https://api.github.com/repos/mlresearch/{volume}/zipball/gh-pages"
    return _pmlr_source_rows(_fetch_bytes(source, 30), volume, venue)


CVF_ROOT = "https://openaccess.thecvf.com/"
ECCV_CATALOG = "https://www.ecva.net/papers.php"


def _cvf_pages(catalog: str) -> dict[str, str]:
    pages = {}
    pattern = r'<a\b[^>]*\bhref=["\']/?((CVPR|ICCV)(20\d{2}))["\'][^>]*>\s*Main Conference\s*</a>'
    for key, venue, year in re.findall(pattern, catalog, re.I):
        if int(year) >= 2023:
            pages[f"{venue.upper()} {year}"] = f"{CVF_ROOT}{key.upper()}?day=all"
    if not pages:
        raise RuntimeError("CVF 主会目录未返回可用记录")
    return pages


def parse_cvf(html: str, venue: str) -> list[dict]:
    rows = []
    pattern = (r'<dt class="ptitle"><br><a href="([^"]+)">(.*?)</a></dt>'
               r'\s*<dd>(.*?)</dd>')
    for href, title_html, body in re.findall(pattern, html, flags=re.S):
        title = _strip_tags(title_html)
        if not title:
            continue
        authors = ", ".join(re.findall(r'name="query_author" value="([^"]+)"', body))
        url = "https://openaccess.thecvf.com" + href if href.startswith("/") else href
        pdf_url = _cvf_pdf(url)
        rows.append({
            "key": url, "title": title, "authors": authors, "venue": venue,
            "year": venue[-4:], "url": url, "pdf_url": pdf_url, "doi": "",
        })
    return rows


def _cvf_pdf(url: str) -> str:
    return url.replace("/html/", "/papers/").replace("_paper.html", "_paper.pdf")


def _parse_eccv(catalog: str) -> dict[str, list[dict]]:
    editions: dict[str, list[dict]] = {}
    paper_pattern = (
        r'<dt class="ptitle">\s*<br>\s*<a href=["\']?([^"\'\s>]+)["\']?>(.*?)</a>'
        r"\s*</dt>\s*<dd>(.*?)</dd>\s*<dd>(.*?)</dd>"
    )
    for href, title, authors, links in re.findall(paper_pattern, catalog, flags=re.S):
        match = re.match(r"papers/eccv_(20\d{2})/papers_ECCV/", href)
        if not match or int(match[1]) < 2024:
            continue
        venue = f"ECCV {match[1]}"
        url = urljoin(ECCV_CATALOG, href)
        pdf = re.search(r"""href=["']([^"']+\.pdf)["']""", links)
        editions.setdefault(venue, []).append({
            "key": url, "title": _strip_tags(title), "authors": _strip_tags(authors),
            "venue": venue, "year": match[1], "url": url,
            "pdf_url": urljoin(ECCV_CATALOG, pdf[1]) if pdf else "",
        })
    return editions


def _indexed_editions(db: sqlite3.Connection) -> set[str]:
    return {row[0] for row in db.execute("SELECT DISTINCT venue FROM papers")}


def _missing_editions(db_path: Path, editions: dict) -> dict:
    if not db_path.exists():
        return editions
    with closing(sqlite3.connect(db_path)) as db:
        tables = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'papers'").fetchone()
        present = _indexed_editions(db) if tables else set()
    return {venue: item for venue, item in editions.items() if venue not in present}


def _append_editions(db_path: Path, batches: dict[str, list[dict]]) -> int:
    if not batches:
        return 0
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        _create_papers_tables(db)
        present = _indexed_editions(db)
        rows = [row for venue, batch in batches.items() if venue not in present for row in batch]
        _insert_papers(db, rows)
    return len(rows)


def _build_editions(db_path: Path, editions: dict[str, str], fetch) -> int:
    count = 0
    errors = []
    for venue, address in _missing_editions(db_path, editions).items():
        try:
            batch = fetch(address, venue)
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile) as error:
            errors.append(Message(f"{venue}: {error}", f"{venue}: {english_detail(error)}"))
            continue
        if batch:
            count += _append_editions(db_path, {venue: batch})
        else:
            errors.append(message("%s 未返回可用记录", venue))
    if errors:
        raise RuntimeError(Message(" | ".join(errors), " | ".join(error.english for error in errors)))
    return count


def build_pmlr() -> int:
    volumes = _pmlr_volumes(json.loads(_fetch(PMLR_CATALOG, timeout=15)))
    return _build_editions(PMLR_DB, {venue: volume for volume, venue in volumes.items()},
                           _fetch_pmlr_volume)


def search_index(db_path: Path, topic: str, site: str, limit: int = 50,
                 *, venue_prefix: str = "") -> list[dict]:
    if not db_path.exists():
        raise RuntimeError(f"{site} 本地索引正在构建，请稍后重试")
    terms = re.findall(r"[\w\u3400-\u9fff]+", topic)
    if not terms:
        return []
    query = " OR ".join(f'"{term}"' for term in terms)
    db = sqlite3.connect(db_path)
    try:
        rows = db.execute("""
            SELECT p.title,p.authors,p.venue,p.year,p.url,p.pdf_url,p.doi
            FROM papers_fts f JOIN papers p ON p.id=f.rowid
            WHERE papers_fts MATCH ? AND coalesce(p.venue, '') LIKE ?
            ORDER BY bm25(papers_fts) LIMIT ?
        """, (query, f"{venue_prefix}%", limit)).fetchall()
    finally:
        db.close()
    return [{
        "title": title, "site": site, "venue": venue, "date": year,
        "citation_count": None, "authors": authors, "abstract": "",
        "doi": doi or "", "url": url,
        "pdf_url": _cvf_pdf(pdf_url) if pdf_url and pdf_url.startswith(CVF_ROOT) else pdf_url,
        "type": "article", "status": "found",
    } for title, authors, venue, year, url, pdf_url, doi in rows]


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "build-acl":
        count = build_acl(force="--force" in sys.argv)
        print(f"ACL 索引已构建：{count} 条 -> {DB_PATH}")
    elif len(sys.argv) > 1 and sys.argv[1] == "build-pmlr":
        count = build_pmlr()
        print(f"PMLR 索引已构建：{count} 条 -> {PMLR_DB}")
    elif len(sys.argv) > 1 and sys.argv[1] == "build-journals":
        counts = build_journals()
        print("期刊索引已构建：" + ", ".join(f"{k}={v}" for k, v in counts.items()))
    else:
        raise SystemExit("Usage: python -m web.venue_index build-acl|build-pmlr|build-journals")

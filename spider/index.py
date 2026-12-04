"""A local SQLite index of everything the spider has seen.

The run outputs are per-run files -- ``rows.jsonl`` and ``unfinished.jsonl`` --
so the only thing that survives to the next run is the PDFs on disk.  That
makes three questions unanswerable: "did an earlier run already fetch this
paper", "which fallback sites actually pay off", and anything that spans runs.

This module keeps one small database next to the output and answers them.

The index is a *cache of the run outputs*, never the source of truth: deleting
it loses history, not data.  Every writer is defensive -- a locked or corrupt
database must never fail a crawl that already downloaded its PDFs, which is why
:func:`connect` returns ``None`` instead of raising on a broken path.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_INDEX_NAME = "spider-index.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    fingerprint    TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    site           TEXT,
    url            TEXT,
    authors        TEXT,
    date           TEXT,
    abstract       TEXT,
    citation_count INTEGER DEFAULT 0,
    status         TEXT,
    first_seen     TEXT,
    last_seen      TEXT
);
CREATE TABLE IF NOT EXISTS site_runs (
    site        TEXT NOT NULL,
    keyword     TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    seconds     REAL,
    candidates  INTEGER DEFAULT 0,
    downloaded  INTEGER DEFAULT 0,
    unfinished  INTEGER DEFAULT 0,
    PRIMARY KEY (site, keyword, started_at)
);
CREATE INDEX IF NOT EXISTS papers_site ON papers(site);
CREATE INDEX IF NOT EXISTS runs_site ON site_runs(site);
"""

# Titles differ between sites in punctuation, spacing and case; the fingerprint
# has to ignore all three or the same paper indexes as two.
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)

# Statuses that mean the PDF is on disk.  Kept in step with
# academic_spider._PDF_OK_STATUSES; duplicated rather than imported so this
# module stays usable (and testable) on its own.
_PDF_OK_STATUSES = frozenset({"downloaded", "already_downloaded",
                              "fallback", "open-access"})

# A metadata-only run (``--no-pdf``) records that a title was seen without
# claiming anything about the PDF.  It is kept out of the success rates: a site
# was never asked for the file, so counting it as a failed download would rank
# a working site below one that has simply never been tried.
METADATA_ONLY_STATUS = "metadata-only"


def fingerprint(title: str) -> str:
    """A stable key for a title, used to recognise the same paper across sites."""
    normalised = _NON_WORD.sub("", (title or "").lower())
    if not normalised:
        return ""
    return hashlib.sha1(normalised.encode("utf-8")).hexdigest()[:16]


def connect(path) -> sqlite3.Connection | None:
    """Open (and create) the index, returning ``None`` if it cannot be opened.

    A crawl that has already downloaded its PDFs must not fail because a cache
    file is unreadable, so every caller treats ``None`` as "no index this run".
    """
    if path is None:
        return None
    try:
        conn = sqlite3.connect(str(path), timeout=10)
        conn.executescript(SCHEMA)
        return conn
    except sqlite3.Error:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_papers(conn, rows, site: str) -> int:
    """Upsert every row of one site's run.  Returns how many were written.

    ``first_seen`` is preserved on conflict so "when did this paper first show
    up" stays true; ``last_seen`` and the mutable metadata are refreshed.
    """
    if conn is None:
        return 0
    written = 0
    stamp = _now()
    try:
        for row in rows:
            title = (row.get("title") or "").strip()
            key = fingerprint(title)
            if not key:
                continue
            conn.execute(
                """
                INSERT INTO papers (fingerprint, title, site, url, authors, date,
                                    abstract, citation_count, status,
                                    first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    site           = excluded.site,
                    url            = excluded.url,
                    authors        = excluded.authors,
                    date           = excluded.date,
                    abstract       = excluded.abstract,
                    citation_count = MAX(papers.citation_count,
                                         excluded.citation_count),
                    status         = excluded.status,
                    last_seen      = excluded.last_seen
                """,
                (key, title, site, row.get("url", ""), row.get("authors", ""),
                 row.get("date", ""), row.get("abstract", ""),
                 int(row.get("citation_count") or 0), row.get("status", ""),
                 stamp, stamp),
            )
            written += 1
        conn.commit()
    except sqlite3.Error:
        return written
    return written


def record_seen(conn, rows, site: str) -> int:
    """Remember that a metadata-only run saw these titles.

    Only new fingerprints are inserted; a title an earlier run already recorded
    keeps its status, because ``--no-pdf`` never asked for the file and must not
    erase the fact that a PDF was downloaded before.  A later download run uses
    :func:`record_papers`, whose upsert does refresh the status.
    """
    if conn is None:
        return 0
    written = 0
    stamp = _now()
    try:
        for row in rows:
            title = (row.get("title") or "").strip()
            key = fingerprint(title)
            if not key:
                continue
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO papers
                    (fingerprint, title, site, url, authors, date, abstract,
                     citation_count, status, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (key, title, site, row.get("url", ""), row.get("authors", ""),
                 row.get("date", ""), row.get("abstract", ""),
                 int(row.get("citation_count") or 0), METADATA_ONLY_STATUS,
                 stamp, stamp),
            )
            written += cursor.rowcount > 0
        conn.commit()
    except sqlite3.Error:
        return written
    return written


def record_site_run(conn, site: str, keyword: str, started_at: str,
                    seconds: float, candidates: int = 0, downloaded: int = 0,
                    unfinished: int = 0) -> None:
    """One row per site per keyword, so success rates can be computed later."""
    if conn is None:
        return
    try:
        conn.execute(
            "INSERT OR REPLACE INTO site_runs "
            "(site, keyword, started_at, seconds, candidates, downloaded, unfinished) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (site, keyword, started_at, float(seconds), int(candidates),
             int(downloaded), int(unfinished)),
        )
        conn.commit()
    except sqlite3.Error:
        pass


def seen_fingerprints(conn) -> set[str]:
    """Every title the index has ever recorded."""
    if conn is None:
        return set()
    try:
        return {row[0] for row in conn.execute("SELECT fingerprint FROM papers")}
    except sqlite3.Error:
        return set()


def site_success_rates(conn) -> dict[str, float]:
    """Fraction of each site's recorded papers that ended with a PDF on disk.

    Derived from the papers table rather than from a per-run table: the question
    the fallback order needs answered is "does going to this site pay off", and
    the paper-level tally answers it without a second table to keep fed.

    Metadata-only rows are excluded: no download was attempted for them, so
    counting them as failures would punish a site for a survey run.

    A site with no history is absent rather than guessed at, so callers keep
    their configured order for anything not yet measured.
    """
    if conn is None:
        return {}
    try:
        rows = conn.execute(
            "SELECT site, COUNT(*), "
            "SUM(CASE WHEN status IN (?,?,?,?) THEN 1 ELSE 0 END) "
            "FROM papers WHERE site IS NOT NULL AND site != '' "
            "AND COALESCE(status, '') != ? GROUP BY site",
            tuple(sorted(_PDF_OK_STATUSES)) + (METADATA_ONLY_STATUS,),
        ).fetchall()
    except sqlite3.Error:
        return {}
    return {site: (wins or 0) / total for site, total, wins in rows if total}


def load_rows(path: Path) -> list[dict]:
    """Read a ``rows.jsonl`` file, skipping lines that are not objects."""
    rows: list[dict] = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows

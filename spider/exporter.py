"""把一次运行的元数据写成参考文献文件。

BibTeX / RIS / CSV，外加 ``--export-existing``：对一次已经发生的运行导出，不抓取。
这个模式由结果页的导出按钮驱动。
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from .util import LOG

EXPORT_FORMATS = ("bibtex", "ris", "csv")


_YEAR_IN_TEXT = re.compile(r"(?<![0-9])(?:19[0-9]{2}|[2-9][0-9]{3})(?![0-9])")


# What a row's status says about the paper being safely on disk.  The export
# keeps one row per paper and wants the row whose download actually worked,
# because that row carries the path of a PDF the reader can open.
_EXPORT_STATUS_RANK = {
    "downloaded": 4, "already_downloaded": 4,
    "fallback": 3, "open-access": 3,
    "found": 1,
}


_EXPORT_COLUMNS = ("authors", "title", "date", "citation_count", "quality_tags",
                   "site", "url", "pdf_path", "status", "query")


def _year_of(value) -> str:
    match = _YEAR_IN_TEXT.search(str(value or ""))
    return match.group(0) if match else ""


def _bibtex_escape(value) -> str:
    """Flatten one field: a brace would end the entry, and a lone backslash
    would swallow whatever follows it."""
    text = str(value or "").replace("\\", "/").replace("{", "(").replace("}", ")")
    return " ".join(text.split())


def _bibtex_authors(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parts = [part.strip() for part in re.split(r"[;；]", text) if part.strip()]
    if len(parts) == 1:
        parts = [part.strip() for part in re.split(r"[,，]", text) if part.strip()]
    return " and ".join(_bibtex_escape(part) for part in parts)


def _bibtex_key(row: dict, index: int) -> str:
    """A cite key that stays the same between runs: first author, year, and the
    row's position, so two exports of one dataset agree."""
    first = re.split(r"[,，;；\s]+", str(row.get("authors") or "").strip())[0] if row.get("authors") else ""
    first = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", first)[:12] or "ref"
    return f"{first}{_year_of(row.get('date')) or '0000'}{index:03d}"


def _bibtex_entry(row: dict, index: int) -> str:
    fields = (
        ("title", _bibtex_escape(row.get("title"))),
        ("author", _bibtex_authors(row.get("authors"))),
        ("year", _year_of(row.get("date"))),
        ("url", row.get("url")),
        ("abstract", _bibtex_escape(row.get("abstract"))),
        ("keywords", _bibtex_escape(row.get("quality_tags"))),
        ("note", " ".join(f"{row.get('site', '')} {row.get('date', '')}".split())),
    )
    body = ",\n".join(f"  {name} = {{{value}}}"
                      for name, value in fields if str(value or "").strip())
    return f"@article{{{_bibtex_key(row, index)},\n{body}\n}}"


def _ris_entry(row: dict) -> str:
    lines = ["TY  - JOUR", f"TI  - {row.get('title') or ''}"]
    for author in re.split(r"[;；,，]", str(row.get("authors") or "")):
        author = author.strip()
        if author:
            lines.append(f"AU  - {author}")
    year = _year_of(row.get("date"))
    if year:
        lines.append(f"PY  - {year}")
    for tag, field in (("UR", "url"), ("AB", "abstract"), ("KW", "quality_tags")):
        value = " ".join(str(row.get(field) or "").split())
        if value:
            lines.append(f"{tag}  - {value}")
    lines.append("ER  -")
    return "\n".join(lines) + "\n"


def _export_rank(record: dict) -> int:
    status = str(record.get("status") or "").split(":", 1)[0].strip()
    return _EXPORT_STATUS_RANK.get(status, 0)


def export_records(output: Path, fmt: str, filename: str = "results.jsonl") -> Path | None:
    """Turn a run's JSONL into a citation file.

    One row per paper, not per sighting: the same title found on three sites is
    one reference, and the row kept is the one whose download actually worked,
    because that row is the one carrying the path of a PDF on disk.
    """
    fmt = (fmt or "").strip().lower()
    if fmt not in EXPORT_FORMATS:
        LOG.warning("不支持的导出格式: %s（可选: %s）", fmt, ", ".join(EXPORT_FORMATS))
        return None
    source = output / filename
    if not source.exists():
        LOG.warning("没有可导出的元数据文件: %s", source)
        return None
    best: dict[str, dict] = {}
    for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        title = str(record.get("title") or "").strip()
        if not title:
            continue
        key = re.sub(r"\s+", "", title).casefold()
        current = best.get(key)
        if current is None or _export_rank(record) > _export_rank(current):
            best[key] = record
    if not best:
        LOG.warning("元数据文件没有可导出的条目: %s", source)
        return None
    ordered = sorted(best.values(),
                     key=lambda row: (_year_of(row.get("date")), str(row.get("title") or "")),
                     reverse=True)
    target = output / {"bibtex": "references.bib", "ris": "references.ris",
                       "csv": "references.csv"}[fmt]
    if fmt == "bibtex":
        body = "\n\n".join(_bibtex_entry(row, index) for index, row in enumerate(ordered, start=1))
        target.write_text(body + "\n", encoding="utf-8")
    elif fmt == "ris":
        target.write_text("".join(_ris_entry(row) for row in ordered), encoding="utf-8")
    else:
        with target.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(_EXPORT_COLUMNS), extrasaction="ignore")
            writer.writeheader()
            for record in ordered:
                writer.writerow({name: record.get(name, "") for name in _EXPORT_COLUMNS})
    LOG.info("已导出 %s 条文献到 %s", len(ordered), target)
    return target


def collect_run_rows(output: Path) -> list[dict]:
    """Every row this run left behind, merged across the output's jsonl files.

    The metadata file is one name shared by every site in a concurrent run, so
    it holds only whichever site wrote last; the unfinished list is appended to
    and accumulates.  Reading both and de-duplicating by title gets a usable
    seed set for citation expansion without changing either file's contract.
    """
    rows: list[dict] = []
    seen: set[str] = set()
    for path in sorted(output.glob("*.jsonl")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            title = (row.get("title") or "").strip()
            if title and title not in seen:
                seen.add(title)
                rows.append(row)
    return rows


def export_existing(args) -> int:
    """Export a previous run's metadata, without crawling anything.

    Deciding "I want BibTeX of what I fetched yesterday" is a normal thing to
    want, and before this the only way to get it was to run the crawl again for
    the side effect.  Failures are reported rather than swallowed: the caller
    asked for a specific file.
    """
    output = Path(args.output).expanduser().resolve()
    if not output.is_dir():
        LOG.error("目录不存在: %s", output)
        return 2
    target = export_records(output, args.export_existing,
                            args.metadata_file or "results.jsonl")
    if target is None:
        LOG.error("在 %s 里没有可导出的元数据（需要非空的 results.jsonl）", output)
        return 1
    LOG.info("已导出: %s", target)
    return 0

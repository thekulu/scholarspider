"""Normalize and merge paper records across public sources."""

import re
from datetime import date

FIRST_SEARCH_YEAR = 1900
STARTUP_YEAR = date.today().year


def valid_year_range(years: tuple[str, str], *, latest: int = STARTUP_YEAR) -> bool:
    lower, upper = years
    return (all(not year or (re.fullmatch(r"[0-9]{4}", year)
                            and FIRST_SEARCH_YEAR <= int(year) <= latest) for year in years)
            and (not lower or not upper or lower <= upper))


def title_key(title: str) -> str:
    return re.sub(r"\W+", "", title.lower())


def clean_doi(value: str | None) -> str:
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", (value or "").strip(), flags=re.I)


_VERSION_FIELDS = ("doi", "title", "url", "pdf_url", "type", "date")
_PUBLISHED_TYPES = {"article", "journal-article", "proceedings-article", "conference-paper"}
_PREPRINT_DOI = re.compile(r"^10\.(?:2139/ssrn\.|48550/arxiv\.|3386/w\d+\b)", re.I)


def _preprint(row: dict) -> bool:
    return (row.get("type") in {"preprint", "posted-content"}
            or bool(_PREPRINT_DOI.search(clean_doi(row.get("doi") or ""))))


def _published(row: dict) -> bool:
    return row.get("type") in _PUBLISHED_TYPES and not _preprint(row)


def _version_identity(row: dict) -> str:
    first = str(row.get("authors") or "").split(";", 1)[0].split()
    return title_key(row.get("title") or "") + ":" + first[-1].casefold() if first else ""


def _publication_year(row: dict) -> int:
    match = re.search(r"(?<![0-9])(?:19[0-9]{2}|[2-9][0-9]{3})(?![0-9])", str(row.get("date") or ""))
    return int(match[0]) if match else 0


def filter_years(rows: list[dict], years: tuple[str, str]) -> list[dict]:
    if not any(years):
        return rows
    lower, upper = (int(value) if value else None for value in years)
    return [row for row in rows if (year := _publication_year(row))
            and (lower is None or year >= lower) and (upper is None or year <= upper)]


def rank_key(row: dict) -> tuple:
    title = str(row.get("title") or "")
    return -float(row.get("relevance") or 0), -int(row.get("citation_count") or 0), title.casefold(), title


def merge_batches(batches: list[list[dict]]) -> list[dict]:
    """Merge DOI, explicitly linked versions, and unambiguous title/author matches."""
    rows: dict[str, dict] = {}
    for batch in batches:
        merge_rows(rows, [dict(row) for row in batch])
    aliases: dict[str, str] = {}
    identities: dict[str, list[str]] = {}
    for key, row in rows.items():
        if not key.startswith("doi:"):
            continue
        for doi in row.get("related_dois") or []:
            aliases.setdefault("doi:" + clean_doi(doi).casefold(), key)
        if identity := _version_identity(row):
            if _published(row):
                identities.setdefault(identity, []).append(key)
    for key in list(rows):
        row = rows.get(key)
        if not row or not key.startswith("doi:"):
            continue
        explicit = [name for name in (
            aliases.get(key), *("doi:" + clean_doi(doi).casefold() for doi in row.get("related_dois") or []),
        ) if name != key and name in rows]
        candidates = set(explicit)
        if not candidates and _preprint(row):
            year = _publication_year(row)
            candidates = {
                name for name in identities.get(_version_identity(row), [])
                if year and name in rows and (published_year := _publication_year(rows[name]))
                and abs(year - published_year) <= 5
            }
        if len(candidates) != 1:
            continue
        other_key = candidates.pop()
        other = rows[other_key]
        if _published(other) and not _published(row):
            key, other_key, row, other = other_key, key, other, row
        versions = {}
        for version in [*(row.get("versions") or []), *(other.get("versions") or []), row, other]:
            version_doi = clean_doi(version["doi"]).casefold()
            versions.setdefault(version_doi, {field: version.get(field) for field in _VERSION_FIELDS})
        row["versions"] = list(versions.values())
        # Merge metadata through the same DOI path while retaining the published DOI.
        merge_rows(rows, [{**other, "doi": row["doi"], "date": ""}])
        rows.pop(other_key)
    return sorted(rows.values(), key=rank_key)


def merge_rows(rows: dict[str, dict], batch: list[dict]) -> None:
    for row in batch:
        title = title_key(str(row.get("title") or ""))
        if not title:
            continue
        doi = clean_doi(str(row.get("doi") or "")).casefold()
        key = f"doi:{doi}" if doi else title
        existing = rows.get(key)
        if existing is None:
            rows[key] = row
            continue
        if not existing.get("pdf_url") and row.get("pdf_url"):
            existing["pdf_url"] = row["pdf_url"]
        if not existing.get("url") and row.get("url"):
            existing["url"] = row["url"]
        if not existing.get("abstract") and row.get("abstract"):
            existing["abstract"] = row["abstract"]
        if not existing.get("original_title") and row.get("original_title"):
            existing["original_title"] = row["original_title"]
        if not existing.get("authors") and row.get("authors"):
            existing["authors"] = row["authors"]
        if not existing.get("language") and row.get("language"):
            existing["language"] = row["language"]
        if row.get("venue") and str(row.get("site") or "").startswith("venue:"):
            existing["venue"] = row["venue"]
        if not existing.get("type") and row.get("type"):
            existing["type"] = row["type"]
        if not existing.get("venue") and row.get("venue"):
            existing["venue"] = row["venue"]
        if (row.get("site") == "crossref" and row.get("type") == "journal-article"
                and row.get("date") and row.get("doi")
                and clean_doi(row["doi"]).casefold()
                == clean_doi(existing.get("doi") or "").casefold()):
            existing["date"] = row["date"]
        if row.get("source_rank") is not None:
            try:
                existing["source_rank"] = min(
                    int(existing.get("source_rank", 10 ** 6)),
                    int(row["source_rank"]))
            except (TypeError, ValueError):
                pass
        citations = [
            value for value in (
                existing.get("citation_count"), row.get("citation_count"))
            if value is not None
        ]
        existing["citation_count"] = max(citations) if citations else None
        if "relevance" in row:
            existing["relevance"] = max(float(existing.get("relevance") or 0), float(row["relevance"]))
        if row.get("related_dois"):
            existing["related_dois"] = list(dict.fromkeys([
                *(existing.get("related_dois") or []), *row["related_dois"],
            ]))

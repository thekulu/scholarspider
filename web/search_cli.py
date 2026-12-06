"""Terminal access to the same topic search and collections as the web app."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from functools import cache
from pathlib import Path

from spider.search.results import (
    FIRST_SEARCH_YEAR,
    STARTUP_YEAR,
    clean_doi,
    filter_years,
    rank_key,
    valid_year_range,
)

from . import server
from .collections_store import (
    DamagedCollections,
    DeletionChanged,
    read_collections,
    restore_collections,
    update_collections,
)
from .localization import Message, configure_console_logging, console_text
from .source_catalog import API_PRESETS, PACK_VENUES, VENUES

SORT_FIELDS = ("relevance", "date", "cited", "jif", "title")
_TYPE_ALIASES = {
    "article": "journal-article", "journal article": "journal-article",
    "conference article": "proceedings-article", "conference-paper": "proceedings-article",
    "conference paper": "proceedings-article", "posted-content": "preprint",
    "book chapter": "book-chapter", "working paper": "working-paper", "review-article": "review",
}


def _type(value) -> str:
    name = str(value or "").strip().lower()
    return _TYPE_ALIASES.get(name, name or "unknown")


def _language(row: dict) -> str:
    reported = re.split("[-_]", str(row.get("language") or "").strip().lower(), maxsplit=1)[0]
    if reported in {"zho", "chi", "cmn", "yue"}:
        return "zh"
    if reported and reported not in {"eng", "und", "mul", "unknown"}:
        return reported
    if reported != "eng":
        for text in (str(row.get("title") or ""), f"{row.get('abstract')} {row.get('authors')}"):
            if re.search(r"[\u3400-\u9fff]", text):
                return "zh"
            if re.search(r"[A-Za-z]", text):
                break
    return "en"


def _venue_key(value) -> str:
    return re.sub(r"[\W_]+", " ", str(value or "").lower()).strip()


@cache
def _venue_metrics() -> dict:
    directory = server.STATIC_DIR / "js"
    return json.loads((directory / "venue-metrics.json").read_text(encoding="utf-8"))


@cache
def _journal_impacts() -> dict:
    metrics = _venue_metrics()["journalImpact"]
    return {_venue_key(VENUES[key]["title"]): metric for key, metric in metrics.items()}


def _journal_impact(row: dict) -> dict:
    if _type(row.get("type")) in {"preprint", "working-paper", "proceedings-article"}:
        return {}
    name = row.get("venue") or VENUES.get(row.get("site"), {}).get("title")
    return _journal_impacts().get(_venue_key(name), {})


@cache
def _venue_choices(selected: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    choices = []
    selected_name = _venue_key(selected)
    display_names = _venue_metrics()["names"]
    for key, venue in VENUES.items():
        names = tuple(_venue_key(venue[field]) for field in ("title", "label"))
        if selected == key or selected_name in names or selected_name == _venue_key(display_names.get(key)):
            choices.append((key, names))
    return tuple(choices)


def _matches_venue(row: dict, selected: str) -> bool:
    name = _venue_key(row.get("venue"))
    if name == _venue_key(selected):
        return True
    for key, names in _venue_choices(selected):
        if row.get("site") == key or name in names:
            return True
        if re.search("proceedings|conference|symposium", name) and any(
            len(alias) > 3 and f" {alias} " in f" {name} " for alias in names
        ):
            return True
    return False


def _sort_items(items: list[dict], value_for, descending: bool) -> list[dict]:
    known, missing = [], []
    for item in items:
        value = value_for(item)
        if value is None or value == "":
            missing.append(item)
        else:
            known.append((value, item))
    known.sort(key=lambda item: item[0], reverse=descending)
    return [item for _, item in known] + missing


def _sort_results(rows: list[dict], field: str, direction: str | None) -> list[dict]:
    descending = direction == "desc" if direction else field != "title"

    def title_key(row):
        title = str(row.get("title") or "")
        return title.casefold(), title

    if field == "relevance":
        ordered = sorted(rows, key=rank_key)
        return ordered if descending else ordered[::-1]
    value_for = {
        "date": lambda row: row.get("date"),
        "cited": lambda row: int(row["citation_count"]) if row.get("citation_count") is not None else None,
        "jif": lambda row: _journal_impact(row).get("value"),
        "title": lambda row: title_key(row) if row.get("title") else None,
    }[field]
    return _sort_items(sorted(rows, key=title_key), value_for, descending)


def _search_view(rows: list[dict], args) -> list[dict]:
    query = getattr(args, "filter", "").strip().lower()
    language = getattr(args, "language", None)
    if language is None:
        chinese_ui = os.environ.get("SCHOLARSPIDER_LANG") in {"zh", "zh-CN"}
        language = "all" if getattr(args, "json", False) or chinese_ui else "en"
    venue = getattr(args, "venue", None)
    kind = getattr(args, "type", None)
    only_pdf = getattr(args, "pdf", False)
    matches = [row for row in rows if (
        (language == "all" or _language(row) == language)
        and (not venue or _matches_venue(row, venue))
        and (not kind or _type(row.get("type")) == _type(kind))
        and (not only_pdf or row.get("pdf_url"))
        and (not query or query in " ".join(str(row[key]) for key in (
            "title", "authors", "venue", "abstract"
        ) if row.get(key)).lower())
    )]
    return _sort_results(matches, getattr(args, "sort", "relevance"), getattr(args, "direction", None))


def _write_ris(path: Path, rows: list[dict]) -> None:
    kinds = {"proceedings-article": "CPAPER", "preprint": "UNPB", "book": "BOOK",
             "book-chapter": "CHAP", "thesis": "THES", "dissertation": "THES"}
    records = []
    for row in rows:
        kind = kinds.get(_type(row.get("type")), "UNPB" if row.get("site") == "arxiv" else "JOUR")
        year = re.search(r"(?<![0-9])(?:19[0-9]{2}|[2-9][0-9]{3})(?![0-9])", str(row.get("date") or ""))
        authors = row.get("authors") or ""
        if isinstance(authors, str):
            authors = re.split(r"\s*;\s*|\s+and\s+", authors, flags=re.I)
        fields = [("TY", kind), ("TI", row.get("title")), ("PY", year[0] if year else None),
                  ("JO", row.get("venue") or row.get("site")), ("DO", clean_doi(row.get("doi"))),
                  ("UR", row.get("pdf_url") or row.get("url")), ("AB", row.get("abstract")),
                  *(("AU", author) for author in authors)]
        lines = [f"{tag}  - {value}" for tag, raw in fields if (value := " ".join(str(raw or "").split()))]
        records.append("\n".join([*lines, "ER  -", ""]))
    path.write_text("\n".join(records), encoding="utf-8")


def _paper_key(row: dict) -> str:
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", str(row.get("doi") or ""), flags=re.I)
    if doi.strip():
        return f"doi:{doi.strip().lower()}"
    title = re.sub(r"[^a-z0-9_㐀-鿿]", "", str(row.get("title") or "").lower())
    return f"title:{title}"


def _history(path: Path) -> list[dict]:
    entries = sorted(read_collections(path)["searches"],
                     key=lambda entry: str(entry.get("savedAt") or ""), reverse=True)
    unique = {}
    for entry in entries:
        if query := entry["query"].strip():
            unique.setdefault(query.lower(), entry)
    return list(unique.values())


def _collection_view(path: Path, name: str, args) -> list[dict]:
    query = args.filter.strip().lower()
    if name == "searches":
        entries = [entry for entry in _history(path) if query in entry["query"].lower()]
        field = "query" if args.sort == "title" else "savedAt"
        return _sort_items(entries, lambda entry: str(entry.get(field) or "").casefold(), args.direction != "asc")
    entries = [entry for entry in read_collections(path)[name] if (
        (args.in_group is None or entry.get("group") == args.in_group)
        and (args.tag is None or args.tag in entry.get("tags", []))
        and (not query or query in " ".join(str(value or "") for value in (
            *(entry["row"].get(key) for key in ("title", "authors", "venue", "abstract")),
            entry.get("note"), *entry.get("tags", []),
        )).lower())
    )]
    if args.sort in {"date", "cited", "jif", "title"}:
        by_row = {id(entry["row"]): entry for entry in entries}
        return [by_row[id(row)] for row in _sort_results([entry["row"] for entry in entries], args.sort, args.direction)]
    return _sort_items(entries, lambda entry: entry.get("savedAt"), args.direction != "asc")


def _print_history(entries: list[dict]) -> None:
    for number, entry in enumerate(entries, 1):
        sources = ", ".join([*entry.get("sources", []), *entry.get("browserSites", [])])
        years = entry.get("years", [])
        details = [part for part in (sources, "–".join(years) if any(years) else "") if part]
        print(f"{number}. {entry['query']}" + (f" · {' · '.join(details)}" if details else ""))
    if not entries:
        print(console_text("还没有检索记录。"))


def _print_library(entries: list[dict]) -> None:
    if not entries:
        print(console_text("收藏夹是空的。"))
    for number, entry in enumerate(entries, 1):
        row = entry["row"]
        details = [entry.get("group"), ", ".join(entry.get("tags", []))]
        title = row.get("title") or entry["key"]
        print(" · ".join([f"{number}. {title}", *(value for value in details if value)]))
        if link := row.get("pdf_url") or row.get("url") or row.get("doi"):
            print(f"  {link}")


def _edit_collection(args, parser: argparse.ArgumentParser, path: Path, name: str) -> int:
    if args.undo:
        batches = read_collections(path).get("deleted", {}).get(name, [])
        if not batches:
            print(console_text("没有可撤销的删除"))
            return 0
        update_collections(path, name, "undo", [{"key": batches[-1]["id"]}])
        print(console_text("已提交撤销"))
        return 0
    if args.clear:
        selected = read_collections(path)[name]
    else:
        entries = _collection_view(path, name, args)
        if any(not 1 <= number <= len(entries) for number in args.delete):
            parser.error(console_text("列表编号无效"))
        selected = [entries[number - 1] for number in dict.fromkeys(args.delete)]
    if not selected:
        return 0
    if not args.yes:
        print(console_text("删除 %s 项？[y/N] ", len(selected)), file=sys.stderr, end="", flush=True)
        reply = sys.stdin.readline().strip().lower()
        if reply not in {"y", "yes"}:
            print(console_text("已取消删除"), file=sys.stderr)
            return 0
    update_collections(path, name, "remove", [{"key": entry["key"]} for entry in selected])
    return 0


def _strategy(args, parser: argparse.ArgumentParser, path: Path) -> int:
    entries = read_collections(path).get("strategies", [])
    if args.name is None:
        for entry in sorted(entries, key=lambda entry: entry["key"]):
            print(f"{entry['name']} · {entry['query']} · {', '.join(entry['sources'])}")
        return 0
    name = args.name.strip()
    if not name:
        parser.error(console_text("请输入策略名称"))
    key = name.lower()
    if args.delete:
        update_collections(path, "strategies", "remove", [{"key": key}])
        return 0
    if args.from_history is not None:
        history = _history(path)
        if not 1 <= args.from_history <= len(history):
            parser.error(console_text("历史记录编号无效"))
        entry = history[args.from_history - 1]
        sources = _replay_sources(entry) or list(server.DEFAULT_TOPIC_SOURCES)
        update_collections(path, "strategies", "save", [{
            "key": key, "name": name, "query": entry["query"], "sources": sources,
            "years": entry.get("years", ["", ""]),
        }])
        return 0
    match = next((entry for entry in entries if entry["key"] == key), None)
    if match is None:
        parser.error(console_text("找不到这个检索策略"))
    return _replay(match, parser, path)


def _replay_sources(entry: dict) -> list[str]:
    saved = entry.get("sources", [])
    sources = [site for site in saved if site in server.TOPIC_SOURCES]
    if entry.get("browserSites"):
        print(console_text("历史中的浏览器来源已停用，改用公开学术接口"))
    elif len(sources) != len(saved):
        print(console_text("历史中的部分来源已停用，已改用可用的公开学术接口"))
    else:
        return sources
    return sources or list(server.TOPIC_CHINESE_SOURCES)


def _replay(entry: dict, parser: argparse.ArgumentParser, path: Path) -> int:
    sources = _replay_sources(entry)
    lower, upper = entry.get("years", ["", ""])
    replay = argparse.Namespace(query=entry["query"], sites=",".join(sources) if sources else None,
                                year_from=lower, year_to=upper, limit=20, save=None)
    return _search(replay, parser, path)


def _search(args, parser: argparse.ArgumentParser, path: Path) -> int:
    as_json = getattr(args, "json", False)
    diagnostics = sys.stderr if as_json else sys.stdout
    try:
        query = args.query
        if query is None:
            print(console_text("请输入研究主题："), end="", file=diagnostics, flush=True)
            query = input()
        query = query.strip()
    except EOFError:
        parser.error(console_text("未收到检索词"))
    if not query:
        parser.error(console_text("检索词不能为空"))

    years = (args.year_from, args.year_to)
    if not valid_year_range(years):
        parser.error(console_text("起止年份须在 %s 至 %s 之间，且起始年份不能晚于截止年份",
                                  FIRST_SEARCH_YEAR, STARTUP_YEAR))

    sources = list(server.DEFAULT_TOPIC_SOURCES)
    if subject := getattr(args, "subject", None):
        sources = list(dict.fromkeys([*API_PRESETS[subject], *PACK_VENUES.get(subject, [])]))
        if os.environ.get("SCHOLARSPIDER_LANG") not in {"zh", "zh-CN"}:
            sources = [source for source in sources if source not in server.CHINESE_VENUES]
    if args.sites is not None:
        sources = list(dict.fromkeys(site.strip() for site in args.sites.split(",") if site.strip()))
        unknown = set(sources) - set(server.TOPIC_SOURCES)
        if not sources or unknown:
            parser.error(console_text("请选择开放检索来源：%s",
                                      ", ".join(sorted(unknown or server.DEFAULT_TOPIC_SOURCES))))
    exact_doi = bool(server.query_doi(query))
    if exact_doi:
        sources = [site for site in sources if site in server.TOPIC_CHINESE_SOURCES]
        sources = sources or list(server.TOPIC_CHINESE_SOURCES)

    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    try:
        update_collections(path, "searches", "save", [{
            "key": f"history:{query.lower()}", "query": query, "sources": sources, "savedAt": now,
            "years": list(years),
        }])
    except (OSError, ValueError) as error:
        print(console_text("无法保存这条历史记录 · %s", error), file=diagnostics)
    if exact_doi and not as_json:
        print(console_text("按 DOI 精确查找"))
    data = {"rows": [], "source_errors": {}}
    api_error = None
    if sources:
        try:
            data = server.topic_search(query, sources, years=years) if any(years) else server.topic_search(query, sources)
        except server.TopicSearchError as error:
            api_error = error
            print(console_text("操作失败 · %s", error), file=diagnostics)
    source_errors = data["source_errors"]
    source_status = data.setdefault("source_status", {})
    source_counts = data.setdefault("source_counts", {})
    matches = _search_view(filter_years(data["rows"], years), args)
    rows = matches[:args.limit]
    if not as_json:
        for index, row in enumerate(rows, 1):
            print(f"{index}. {row['title']}")
            details = [row.get("date"), row.get("venue"), row.get("site")]
            if impact := _journal_impact(row):
                details.append(f"JIF {impact['value']:.1f} ({impact['year']})")
            print("   " + " · ".join(str(value) for value in details if value))
            if link := row.get("pdf_url") or row.get("url") or row.get("doi"):
                print(f"   {link}")
        print(console_text("显示 %s / %s 篇论文", len(rows), len(matches)))
    for source, detail in source_errors.items():
        english = data.get("source_errors_en", {}).get(source, detail)
        status = source_status.get(source)
        message = "来源 %s 仅返回部分结果 · %s" if status == "partial" else "来源失败 %s · %s"
        print(console_text(message, source, Message(detail, english)), file=diagnostics)
    incomplete = bool(source_errors) or api_error is not None
    if not rows and not as_json:
        if data["rows"]:
            print(console_text("没有符合当前筛选的论文"))
        elif incomplete:
            for source, status in source_status.items():
                if status == "complete" and source_counts.get(source) == 0:
                    print(console_text("来源 %s 查询完成，没有命中", source))
            print(console_text("检索未完成"))
        elif exact_doi:
            print(console_text("未找到这个 DOI，请核对编号。"))
        else:
            print(console_text("没有找到论文"))

    if args.save is not None and (rows or not incomplete):
        if not 1 <= args.save <= len(rows):
            parser.error(console_text("--save 必须是当前清单里的论文序号"))
        row = rows[args.save - 1]
        update_collections(path, "library", "merge", [{
            "key": _paper_key(row), "row": row, "savedAt": now,
        }])
        print(console_text("已收藏 %s", row["title"]), file=diagnostics)
    if matches and (export := getattr(args, "ris", None)) is not None:
        _write_ris(export, matches)
        print(console_text("已导出 %s 条 RIS · %s", len(matches), export), file=diagnostics)
    if as_json:
        print(json.dumps({
            "rows": rows, "total": len(matches), "sources": data.get("sources", sources),
            "source_counts": source_counts, "source_status": source_status,
            "source_errors": source_errors, "source_errors_en": data.get("source_errors_en", {}),
            "skipped_sources": data.get("skipped_sources", []),
            "error": str(api_error) if api_error else "",
        }, ensure_ascii=False))
    return int(not data["rows"] and incomplete)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="scholarspider", description=console_text("检索学术论文"))
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search", help=console_text("按主题、论文标题或 DOI 检索"))
    search.add_argument("query", nargs="?", help=console_text("留空时交互输入"))
    source_options = search.add_mutually_exclusive_group()
    source_options.add_argument("--sites", help=console_text("逗号分隔的开放来源"))
    source_options.add_argument("--subject", choices=tuple(API_PRESETS), help=console_text("使用学科包的检索来源"))
    search.add_argument("--limit", type=int, default=20, help=console_text("最多在终端显示多少条"))
    search.add_argument("--year-from", default="", metavar="YEAR", help=console_text("起始出版年份"))
    search.add_argument("--year-to", default="", metavar="YEAR", help=console_text("截止出版年份"))
    search.add_argument("--filter", default="", metavar="TEXT", help=console_text("按文字筛选结果"))
    search.add_argument("--language", choices=("all", "en", "zh"),
                        help=console_text("筛选论文语言，英文界面默认显示英文论文"))
    search.add_argument("--venue", help=console_text("按刊会全名筛选结果"))
    search.add_argument("--type", help=console_text("按文献类型筛选，例如 journal-article"))
    search.add_argument("--pdf", action="store_true", help=console_text("只显示有开放 PDF 的论文"))
    search.add_argument("--sort", choices=SORT_FIELDS, default="relevance", help=console_text("结果排序字段"))
    search.add_argument("--direction", choices=("asc", "desc"), help=console_text("升序或降序"))
    search.add_argument("--ris", type=Path, metavar="FILE", help=console_text("将全部筛选结果导出为 RIS"))
    search.add_argument("--save", type=int, metavar="N", help=console_text("收藏显示清单中的第 N 篇"))
    search.add_argument("--json", action="store_true", help=console_text("以 JSON 输出检索结果"))
    history = commands.add_parser("history", help=console_text("查看检索历史"))
    library = commands.add_parser("library", help=console_text("查看收藏夹"))
    strategy = commands.add_parser("strategy", help=console_text("管理检索策略"))
    strategy.add_argument("name", nargs="?", help=console_text("运行指定名称的检索策略"))
    strategy_actions = strategy.add_mutually_exclusive_group()
    strategy_actions.add_argument("--from-history", type=int, metavar="N",
                                  help=console_text("将第 N 条历史保存为策略"))
    strategy_actions.add_argument("--delete", action="store_true", help=console_text("删除检索策略"))
    for collection in (history, library):
        actions = collection.add_mutually_exclusive_group()
        if collection is history:
            actions.add_argument("--rerun", type=int, metavar="N", help=console_text("重跑历史列表中的第 N 条"))
        else:
            actions.add_argument("--organize", type=int, nargs="+", metavar="N",
                                 help=console_text("整理指定编号的收藏"))
            actions.add_argument("--ris", type=Path, metavar="FILE", help=console_text("导出收藏为 RIS"))
            actions.add_argument("--backup", type=Path, metavar="FILE", help=console_text("备份收藏和检索历史"))
            actions.add_argument("--restore", type=Path, metavar="FILE", help=console_text("从备份恢复收藏和历史"))
        actions.add_argument("--delete", type=int, nargs="+", metavar="N",
                             help=console_text("删除列表中的第 N 项，可指定多个编号"))
        actions.add_argument("--clear", action="store_true", help=console_text("清空当前列表"))
        actions.add_argument("--undo", action="store_true", help=argparse.SUPPRESS)
        collection.add_argument("--yes", action="store_true", help=console_text("跳过本次删除确认"))
        collection.add_argument("--filter", default="", metavar="TEXT", help=console_text("按文字筛选列表"))
        fields = ("saved", "title") if collection is history else ("saved", *SORT_FIELDS[1:])
        collection.add_argument("--sort", choices=fields, default="saved", help=console_text("列表排序字段"))
        collection.add_argument("--direction", choices=("asc", "desc"), help=console_text("升序或降序"))
    library.add_argument("--in-group", metavar="NAME", help=console_text("按分组筛选收藏"))
    library.add_argument("--tag", help=console_text("按标签筛选收藏"))
    library.add_argument("--group", help=console_text("分组名称，空字符串表示移出分组"))
    library.add_argument("--add-tag", action="append", default=[], help=console_text("添加标签，可重复"))
    library.add_argument("--remove-tag", action="append", default=[], help=console_text("移除标签，可重复"))
    args = parser.parse_args(argv)
    configure_console_logging()
    path = server.DEFAULT_RUNS_DIR.parent / "collections.json"
    try:
        if args.command == "strategy":
            if args.name is None and (args.from_history is not None or args.delete):
                strategy.error(console_text("请输入策略名称"))
            return _strategy(args, strategy, path)
        if args.command == "library":
            if args.backup is not None:
                data = read_collections(path)
                backup = {name: data[name] for name in ("library", "searches", "strategies") if name in data}
                args.backup.write_text(json.dumps({"version": 1, **backup}, ensure_ascii=False, indent=2), encoding="utf-8")
                return 0
            if args.restore is not None:
                backup = json.loads(args.restore.read_text(encoding="utf-8-sig"))
                if not server.valid_collections_backup(backup):
                    library.error(console_text("收藏备份格式无效"))
                restore_collections(path, backup)
                return 0
            changes = {"addTags": args.add_tag, "removeTags": args.remove_tag}
            if args.group is not None:
                changes["group"] = args.group
            has_changes = args.group is not None or bool(args.add_tag or args.remove_tag)
            if bool(args.organize) != has_changes:
                library.error(console_text("请同时指定整理编号和分组或标签"))
            if args.organize:
                entries = _collection_view(path, "library", args)
                if any(not 1 <= number <= len(entries) for number in args.organize):
                    library.error(console_text("列表编号无效"))
                update_collections(path, "library", "organize", [
                    {"key": entries[number - 1]["key"], **changes} for number in args.organize
                ])
                return 0
        if args.command in ("history", "library") and (args.delete or args.clear or args.undo):
            if args.command == "history":
                return _edit_collection(args, history, path, "searches")
            return _edit_collection(args, library, path, "library")
        if args.command == "history":
            entries = _collection_view(path, "searches", args)
            if args.rerun is None:
                _print_history(entries)
            else:
                if not 1 <= args.rerun <= len(entries):
                    history.error(console_text("历史记录编号无效"))
                return _replay(entries[args.rerun - 1], history, path)
        elif args.command == "library":
            entries = _collection_view(path, "library", args)
            if args.ris is not None and entries:
                _write_ris(args.ris, [entry["row"] for entry in entries])
                print(console_text("已导出 %s 条 RIS · %s", len(entries), args.ris))
            else:
                _print_library(entries)
        else:
            if args.limit < 1:
                search.error(console_text("--limit 必须大于 0"))
            return _search(args, search, path)
    except DeletionChanged:
        print(console_text("最近的删除记录已变化，请刷新后重试"), file=sys.stderr)
        return 1
    except DamagedCollections:
        print(console_text("收藏和历史文件损坏。请用 library --restore FILE 恢复备份。"), file=sys.stderr)
        return 1
    except (OSError, ValueError, server.TopicSearchError) as error:
        print(console_text("操作失败 · %s", error))
        return 1
    except KeyboardInterrupt:
        print()
        return 130
    return 0

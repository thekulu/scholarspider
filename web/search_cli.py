"""Terminal access to the same topic search and collections as the web app."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from spider.search.results import filter_years, merge_batches, rank_key

from . import server
from .collections_store import read_collections, update_collections
from .localization import Message, configure_console_logging, console_text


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


def _print_history(entries: list[dict]) -> None:
    for number, entry in enumerate(entries, 1):
        sources = ", ".join([*entry.get("sources", []), *entry.get("browserSites", [])])
        years = entry.get("years", [])
        details = [part for part in (sources, "–".join(years) if any(years) else "") if part]
        print(f"{number}. {entry['query']}" + (f" · {' · '.join(details)}" if details else ""))
    if not entries:
        print(console_text("还没有检索记录。"))


def _print_library(path: Path) -> None:
    entries = read_collections(path)["library"]
    if not entries:
        print(console_text("收藏夹是空的。"))
    for entry in entries:
        row = entry["row"]
        print(row.get("title") or entry["key"])
        if link := row.get("pdf_url") or row.get("url") or row.get("doi"):
            print(f"  {link}")


def _search(args, parser: argparse.ArgumentParser, path: Path, browser_sites=()) -> int:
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
    if not server._valid_years(years):
        parser.error(console_text("年份范围无效"))

    sources = list(server.DEFAULT_TOPIC_SOURCES)
    if args.sites is not None:
        sources = list(dict.fromkeys(site.strip() for site in args.sites.split(",") if site.strip()))
        unknown = set(sources) - set(server.TOPIC_SOURCES)
        if (not sources and not browser_sites) or unknown:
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
            "years": list(years), "browserSites": list(browser_sites),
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
    browser_error = False
    if browser_sites:
        with tempfile.TemporaryDirectory(prefix="scholarspider-history-") as folder:
            output = Path(folder)
            flags = server.browser_search_args([query], list(browser_sites), output, 10, years)
            done = subprocess.run([sys.executable, "-m", server.CLI_MODULE, *flags], check=False)
            browser_error = done.returncode != 0
            browser_rows = server.run_records(output)["rows"]
            data["rows"] = merge_batches([data["rows"], browser_rows])
            try:
                outcomes = json.loads((output / "run-summary.json").read_text(encoding="utf-8"))["outcomes"]
            except (OSError, ValueError, KeyError):
                outcomes = []
                browser_error = True
            for outcome in outcomes:
                site = outcome["site"]
                count = outcome["count"]
                if count is None:
                    source_status[site] = "partial" if any(row.get("site") == site for row in browser_rows) else "failed"
                    source_errors[site] = outcome["error"]
                else:
                    source_status[site] = "complete"
                    source_counts[site] = count
    matches = filter_years(data["rows"], years)
    rows = sorted(matches, key=rank_key)[:args.limit]
    if not as_json:
        for index, row in enumerate(rows, 1):
            print(f"{index}. {row['title']}")
            details = [row.get("date"), row.get("venue"), row.get("site")]
            print("   " + " · ".join(str(value) for value in details if value))
            if link := row.get("pdf_url") or row.get("url") or row.get("doi"):
                print(f"   {link}")
        print(console_text("显示 %s / %s 篇论文", len(rows), len(matches)))
    for source, detail in source_errors.items():
        english = data.get("source_errors_en", {}).get(source, detail)
        status = source_status.get(source)
        message = "来源 %s 仅返回部分结果 · %s" if status == "partial" else "来源失败 %s · %s"
        print(console_text(message, source, Message(detail, english)), file=diagnostics)
    incomplete = bool(source_errors) or api_error is not None or browser_error
    if not rows and not as_json:
        if incomplete:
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
    if as_json:
        print(json.dumps({
            "rows": rows, "total": len(matches), "sources": data.get("sources", sources),
            "source_counts": source_counts, "source_status": source_status,
            "source_errors": source_errors, "error": str(api_error) if api_error else "",
        }, ensure_ascii=False))
    return int(not rows and incomplete)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="scholarspider", description=console_text("检索学术论文"))
    commands = parser.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search", help=console_text("按主题、论文标题或 DOI 检索"))
    search.add_argument("query", nargs="?", help=console_text("留空时交互输入"))
    search.add_argument("--sites", help=console_text("逗号分隔的开放来源"))
    search.add_argument("--limit", type=int, default=20, help=console_text("最多在终端显示多少条"))
    search.add_argument("--year-from", default="", metavar="YEAR", help=console_text("起始出版年份"))
    search.add_argument("--year-to", default="", metavar="YEAR", help=console_text("截止出版年份"))
    search.add_argument("--save", type=int, metavar="N", help=console_text("收藏显示清单中的第 N 篇"))
    search.add_argument("--json", action="store_true", help=console_text("以 JSON 输出检索结果"))
    history = commands.add_parser("history", help=console_text("查看检索历史"))
    history.add_argument("--rerun", type=int, metavar="N", help=console_text("重跑历史列表中的第 N 条"))
    commands.add_parser("library", help=console_text("查看收藏夹"))
    args = parser.parse_args(argv)
    configure_console_logging()
    path = server.DEFAULT_RUNS_DIR.parent / "collections.json"
    try:
        if args.command == "history":
            entries = _history(path)
            if args.rerun is None:
                _print_history(entries)
            else:
                if not 1 <= args.rerun <= len(entries):
                    history.error(console_text("历史记录编号无效"))
                entry = entries[args.rerun - 1]
                browser_sites = [site for site in entry.get("browserSites", []) if site in server.BROWSER_SEARCH_SITES]
                query = entry["query"]
                sources = [site for site in entry.get("sources", []) if site in server.TOPIC_SOURCES]
                lower, upper = entry.get("years", ["", ""])
                replay = argparse.Namespace(query=query, sites=",".join(sources) if sources or browser_sites else None,
                                            year_from=lower, year_to=upper, limit=20, save=None)
                return _search(replay, history, path, browser_sites)
        elif args.command == "library":
            _print_library(path)
        else:
            if args.limit < 1:
                search.error(console_text("--limit 必须大于 0"))
            return _search(args, search, path)
    except (OSError, ValueError, server.TopicSearchError) as error:
        print(console_text("操作失败 · %s", error))
        return 1
    except KeyboardInterrupt:
        print()
        return 130
    return 0

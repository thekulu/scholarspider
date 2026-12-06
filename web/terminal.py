"""Interactive terminal for the shared search and library commands."""

import argparse
import re
import shlex
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import search_cli as cli

HELP = """Type a research topic, paper title or DOI and press Enter.
Use /search "topic" [options] to choose sources and search options.

Commands
  /results [options]    Filter or sort the last search without sending it again
  /detail N             Show paper metadata and abstract
  /open N               Open the paper's source in your browser
  /pdf N                Open an available PDF or look up an open copy
  /save N [...]         Save one or more numbered results
  /export FILE          Export the current filtered results to RIS
  /sources              List source IDs and subject presets
  /history [options]    List, rerun or delete searches
  /library [options]    List, organize, delete, export, back up or restore papers
  /help [command]       Show available commands or help for a command
  /quit                 Exit ScholarSpider

Examples
  /search "Attention Is All You Need" --sites crossref,arxiv
  /results --sort jif --direction asc
  /results --year-from 2020 --language all --pdf
  /history --rerun 1
  /library --organize 1 2 --group "To read" --add-tag methods

Use Tab to complete commands, Up/Down to recall input, Ctrl+C to cancel,
and Ctrl+D on an empty prompt to exit. Use /search --help, /results --help,
/history --help or /library --help for the available options.
"""

COMMANDS = ("search", "results", "detail", "open", "pdf", "save", "export",
            "sources", "history", "library", "help", "quit")
SHARED = {"search", "sources", "history", "library"}


class Session:
    def __init__(self):
        self.candidates = []
        self.visible = []
        self.filtered = []
        self.has_search = False

    def receive_results(self, candidates, filtered, visible):
        self.candidates = candidates
        self.filtered = filtered
        self.visible = visible
        self.has_search = True

    def run(self, line):
        if not line.startswith("/"):
            return cli.main(["search", "--", line], on_results=self.receive_results)
        name, _, tail = line[1:].partition(" ")
        if name == "help":
            if tail.strip():
                return self.run(f"/{tail.strip()} --help")
            print(HELP)
            return
        lexer = shlex.shlex(tail, posix=True)
        lexer.whitespace_split = True
        lexer.commenters = lexer.escape = ""
        args = list(lexer)
        if name in SHARED:
            if name == "search" and not args:
                print('Usage: /search "topic" [options]')
                return
            return cli.main([name, *args], on_results=self.receive_results)
        parser = argparse.ArgumentParser(prog=f"/{name}")
        if name == "results":
            cli.add_result_options(parser)
            parser.add_argument("--year-from", default="", metavar="YEAR", help="Earliest publication year")
            parser.add_argument("--year-to", default="", metavar="YEAR", help="Latest publication year")
            parser.add_argument("--limit", default=20, type=int, help="Maximum displayed results")
        elif name in {"detail", "open", "pdf", "save"}:
            parser.add_argument("number", type=int, nargs="+" if name == "save" else 1,
                                help="Number shown in the result list")
        elif name == "export":
            parser.add_argument("file", type=Path, help="Destination RIS file")
        else:
            print(f"Unknown command: /{name}. Type /help.")
            return
        options = parser.parse_args(args)
        if not self.has_search:
            print("Search for a paper first.")
            return
        if name == "results":
            years = (options.year_from, options.year_to)
            if options.limit < 1 or not cli.valid_year_range(years):
                parser.error("Use a positive limit and a valid publication year range.")
            self.filtered = cli._search_view(cli.filter_years(self.candidates, years), options)
            self.visible = self.filtered[:options.limit]
            cli._print_results(self.visible)
            print(f"{len(self.visible)} / {len(self.filtered)} results")
            return
        if name == "export":
            if self.filtered:
                cli._write_ris(options.file, self.filtered)
                print(f"Exported {len(self.filtered)} records to {options.file}")
            else:
                print("No results to export.")
            return
        if any(not 1 <= number <= len(self.visible) for number in options.number):
            parser.error("Choose a number from the current results.")
        rows = [self.visible[number - 1] for number in dict.fromkeys(options.number)]
        if name == "save":
            now = datetime.now(timezone.utc).isoformat()
            cli.update_collections(cli.server.DEFAULT_RUNS_DIR.parent / "collections.json", "library", "merge", [
                {"key": cli._paper_key(row), "row": row, "savedAt": now} for row in rows
            ])
            print(f"Saved {len(rows)} paper(s).")
            return
        row = rows[0]
        if name == "detail":
            cli._print_results(rows)
            for value in (row.get("authors"), row.get("abstract")):
                if value:
                    print(value)
            return
        if name == "pdf":
            url = row.get("pdf_url") or cli.server.find_fulltext(
                row.get("doi") or "", row.get("title") or ""
            ).get("pdf_url")
        else:
            url = row.get("url") or row.get("doi")
        if url and urlsplit(url).scheme in {"http", "https"}:
            webbrowser.open(url)
        else:
            print("No link available.")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scholarspider tui", description="Interactive paper search",
                                     epilog=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.parse_args(argv)
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.completion import WordCompleter
        from prompt_toolkit.history import InMemoryHistory
        from prompt_toolkit.styles import Style
    except ImportError:
        print("Install ScholarSpider from this directory with: py -3 -m pip install .")
        return 1

    session = Session()
    prompt = PromptSession(
        history=InMemoryHistory(),
        completer=WordCompleter([f"/{name}" for name in COMMANDS], pattern=re.compile(r"[/\w-]+")),
        complete_while_typing=False,
        style=Style.from_dict({"prompt": "bold ansicyan", "bottom-toolbar": "bg:ansiblack ansiwhite"}),
    )
    print("ScholarSpider  /help")
    while True:
        try:
            line = prompt.prompt([("class:prompt", "scholarspider > ")],
                                 bottom_toolbar="Search  /results  /library  /history  /help").strip()
        except EOFError:
            return 0
        except KeyboardInterrupt:
            continue
        if line == "/quit":
            return 0
        if not line:
            continue
        try:
            session.run(line)
        except (KeyboardInterrupt, SystemExit):
            continue
        except (OSError, ValueError, cli.server.TopicSearchError) as error:
            print(f"ScholarSpider: {error}")

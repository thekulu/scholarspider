# ScholarSpider

[简体中文](README.md) | English

ScholarSpider is a local workspace for finding academic papers. Search across open sources such as OpenAlex, Crossref, and arXiv. Results appear as they arrive. You can filter and sort results, export citations, and download available open-access PDFs.

Search terms go to the selected sources. Your library and search history live in the project's `out/collections.json`. Earlier library entries and saved searches are available in the current version.

## Open the web app

On **64-bit Windows 10 or 11**, choose **Code → Download ZIP** on GitHub and extract the project. Open the extracted folder and double-click **ScholarSpider.exe**, the file with the spider icon. The launcher prepares its bundled Python environment on first use and opens the search page in a ScholarSpider window. Enter a research topic and select **Search**.

The web app defaults to English. Use **Language** and **Text size** in the top bar. Your browser or ScholarSpider window remembers both settings. Open **Help** to page through the guide or jump to a topic.

Use the window's **X** or **Close this page** in the footer to close the page. Select **Don't show again** and confirm to skip the reminder next time. You can restore it under **Help**. Closing the last ScholarSpider page stops the local service and any active search within a few seconds. Refreshing or closing one of several pages keeps the service running.

If the launcher reports that the WebView2 Runtime is missing, install it and reopen ScholarSpider. [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)

The launcher includes WebView2 SDK files. [Microsoft license](launcher/windows/WebView2-LICENSE.txt) · [Third-party notices](launcher/windows/WebView2-NOTICE.txt)

Expand **Run logs** below the search area to view search and local service logs. Changing the interface language also updates existing log entries. Third-party error details keep their original text.

## Search from a terminal

Install Python 3.11 or later and open PowerShell in the project folder. The terminal's `search` command uses the same public search APIs as the web app and shares its local history and library. [Download Python](https://www.python.org/downloads/)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install -r requirements.txt
py -3 academic_spider.py search "Attention Is All You Need"
py -3 academic_spider.py history
py -3 academic_spider.py history --rerun 1
py -3 academic_spider.py library
```

Give `search` a topic, paper title, or DOI, or leave the query blank for a prompt. Use `--year-from 2020 --year-to 2025` to limit publication years, `--sites pubmed` to choose a public API, `--limit 5` to show up to five papers, or `--save 1` to keep the first result.

The terminal defaults to English. To use Chinese in the current PowerShell session, run `$env:SCHOLARSPIDER_LANG = 'zh-CN'`.

`search` reports sources that failed or returned partial results. A completed search with no matches exits with code 0. An incomplete search with no papers to display exits with code 1.

The command-line options below cover batch searches, browser sources, and file export. For example, `py -3 academic_spider.py --keyword "lung cancer" --sites pubmed --limit 5 --no-pdf` writes records to `papers/results.jsonl`.

`run-summary.json` records the outcome for each source and keyword. A successful search with zero matches records `count: 0`. A failed search records `count: null` and an `error`. The command returns exit code 1 if every search fails.

## Find and use papers

1. Enter a research topic or paper title, such as `climate change adaptation` or `Attention Is All You Need`. You can also choose an example under **Help** to search immediately.
2. Select **Search**. Results appear as sources respond.
3. The English interface defaults to **English only** in the results. Select **All languages** to include papers in other languages. On narrow screens, open **Filters** to see language, year, text and PDF options.
4. Select a paper title to view its details. Use **PDF** to open an available copy or **Source** to visit the original record.
5. Use **Save** beside a paper, then open **Library** in the upper-right corner. **Search history** beside it keeps the most recent sources and year range for each query. Choose an entry to search again with those settings.
6. Open **Export** in the results and choose **Export RIS** to save the filtered list for Zotero. Choose **Export search record** to save the year range, source outcomes and list of papers.

Open **Actions** in the **Library** and choose **Export RIS** to export all saved papers. Before upgrading or moving to another computer, use the same menu to back up your library and history, then restore the backup in the new project. Restore adds missing entries and keeps the tags and notes of existing entries.

If the library and history file is damaged, import a valid backup from the same menu. ScholarSpider saves a copy of the damaged file under `out/collections.damaged-*.json`.

Refreshing the current tab restores the query, papers already received, and active filters. Open sources that had yet to respond are marked incomplete. Search again to retry them.

Changing the year range refreshes the search with sources that support year limits and filters the results. Journal articles use the issue year when that metadata is available.

If you know a paper's Digital Object Identifier (DOI), enter the identifier or its DOI link to look up that paper directly.

Queries written in Chinese search selected OpenAlex, Crossref, and Chinese browser sources. English queries can use sources such as arXiv and PubMed.

To search public records from CNKI, Wanfang, or VIP, open **Subjects** below the search box and select entries under **Browser sources**. ScholarSpider opens Edge and combines those records with the other results. Downloadable full text comes from public academic interfaces or copies marked open access.

## Network

| Sources | Access |
| --- | --- |
| OpenAlex, Crossref, OpenAIRE | Usually accessible directly |
| arXiv, PubMed, Europe PMC, Semantic Scholar, HAL, Zenodo | May require a VPN or proxy depending on your network |
| Public CNKI, Wanfang, and VIP records | Usually accessible directly |

A source that cannot connect reports its status while other sources can continue returning results.

Anonymous OpenAlex requests share a daily budget for the public IP address. If you have an OpenAlex API key, set `OPENALEX_API_KEY` before starting ScholarSpider. When OpenAlex is rate limited, existing pages remain available and sources such as Crossref keep searching.

## Sources

**Open APIs.** OpenAlex, Crossref, and arXiv are selected by default. You can also select PubMed, Europe PMC, OpenReview, Semantic Scholar, HAL, Zenodo, NBER, INSPIRE, DOAJ, OpenAIRE, zbMATH Open, and ERIC.

**Local indexes.** The web service builds missing indexes in the background. It covers ACL Anthology, CVPR and ICCV from 2023, ICML from 2020, ECCV from 2024, and Crossref records for journals including Nature, Science, Cell, and NEJM. It checks conference catalogues at launch and every 24 hours while running. Existing indexed papers stay searchable if a refresh fails.

**Browser sources.** CNKI, Wanfang, and VIP, when selected, provide public bibliographic records.

## Command-line options

| Option | Purpose |
| --- | --- |
| `--keyword TEXT` | Query text. Repeat for multiple queries. |
| `--sites LIST` | Comma-separated source names. Defaults to all supported public sources. |
| `--limit N` | Maximum records per source. Defaults to 20. |
| `--output DIR` | Output directory. Defaults to `./papers`. |
| `--year-from / --year-to` | Publication year range. |
| `--headed` | Show the browser window. |
| `--export FORMAT` | Export CSV, RIS, or BibTeX after searching. |

## Tests

Use `ScholarSpider.exe` or `academic_spider.py` from the project root. Build and verification scripts live in `scripts/`, sample configuration in `configs/`, and Windows launcher sources in `launcher/windows/`. The web assets live in `web/`. Both interfaces use the ranking and deduplication code in `spider/search/`. [Architecture](docs/architecture.md)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install -r requirements-dev.txt
.\scripts\run-tests.ps1
```

Run `./scripts/run-tests.ps1 -WithBrowser` with Edge installed to include browser tests. In a fresh Windows checkout, run `./scripts/verify-windows-launcher.ps1` to verify first launch, bundled dependencies, and the local web page.

### Check web search quality

Open ScholarSpider, then run the benchmark from the project folder. It requires Edge and the Python dependencies. Change `8765` if the app uses another port.

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 probes/benchmark_search_quality.py --port 8765
```

The benchmark uses the web interface and matches reference papers by DOI, arXiv ID, or PMID. It reports merged ranks, known duplicate versions among the first ten results, and ranks before and after year filtering. The top-ten hit rate uses the case's reference papers as its denominator. Use `--case staggered-did` to run a single case.

Add `--check` to verify the rank limits set by individual cases, exact DOI matches, and zero-hit searches. Exit code 1 means a check failed. Exit code 2 means a source failure or interrupted run left a check inconclusive.

Cases are in `probes/search_quality_cases.json`. Reports are written to `archive/runs/search-quality/`. Check `sourceCounts` and `sourceErrors` to compare source coverage and network errors across runs.

## Configuration

| Environment variable | Use |
| --- | --- |
| `OPENALEX_MAILTO` | Contact email for OpenAlex requests. |
| `ADS_API_TOKEN` | API token for NASA ADS. |

To use a TOML configuration for batch searches, make your own `spider.toml` from the example and add `--config spider.toml` to the command. [Example configuration](configs/spider.example.toml)

## Access and privacy

- ScholarSpider aggregates public metadata and open-access links and respects sign-in, verification, and subscription requirements.
- PDF availability depends on the source.
- The web app listens on `127.0.0.1`.

## License

MIT. [License text](LICENSE)

<div align="center">

# ScholarSpider

**在本机检索、整理和导出学术论文**<br>
Search, organize, and export academic papers from your desktop.

[![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-3975c6?style=flat-square)](#start) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-315a77?style=flat-square)](#terminal) [![MIT 许可证 / MIT License](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF%E8%AF%81%20%2F%20License-MIT-32795b?style=flat-square)](LICENSE)

**[中文](#zh) ｜ [快速开始](#start) · [AI 提示词](#ai) · [终端用法](#terminal) · [配置与测试](#reference)**<br>
**[English](#en) ｜ [Quick Start](#start-en) · [AI Prompts](#ai-en) · [Terminal Usage](#terminal-en) · [Configuration &amp; Tests](#reference)**

<a href="web/static/readme-banner.png"><img src="web/static/readme-banner.png" width="900" alt="ScholarSpider 的 Windows 界面展示论文检索结果、筛选、收藏和 PDF 入口 / ScholarSpider on Windows showing paper search results, filters, and Save and PDF actions"></a>

</div>

<a name="zh"></a>
<a name="start"></a>

## 快速开始

1. 在 **64 位 Windows 10 或 11** 上，从 [GitHub Releases](https://github.com/thekulu/scholarspider/releases/latest) 下载并运行 **ScholarSpider-Setup.exe**。
2. 安装完成后，从开始菜单打开 **ScholarSpider**。应用自带 Python。如果提示缺少 WebView2，请安装后重新打开。 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)
3. 输入主题、论文标题或 DOI。试试 `Attention Is All You Need`，或在 **Help** 里点击一个与你学科相关的示例。

也可下载 **Windows x64 ZIP**，解压整个文件夹后双击 **ScholarSpider.exe**。

### 用 Python 启动网页版

需要 Python 3.11 或更新版本。在 GitHub 仓库选择 **Code → Download ZIP**，解压源码，然后在解压后的项目目录打开 PowerShell，依次运行：

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install .
py -3 -m web.server --open
```

浏览器会自动打开 ScholarSpider。使用期间保持 PowerShell 窗口打开，结束时按 `Ctrl+C`。

> **首次启动默认英文界面。** 点顶栏 **Language → 简体中文** 可切换，应用会记住所选的界面语言。
>
> **网页和终端默认显示全部论文语言。** 英文界面把英文论文排在前面，简体中文界面把中文和英文论文排在前面。其他语言始终排在末尾。需要只看某种语言时，可使用网页的结果筛选或终端的 `--language`。

| 要做什么 | 在哪里操作 |
| --- | --- |
| **检索与筛选** | 从学科包选推荐来源，也可以跨学科勾选。结果会随 OpenAlex、Crossref、arXiv 等公开来源陆续返回。可按语言、年份、刊会全名和文献类型筛选，或只看有开放 PDF 的论文。 |
| **排序与阅读** | 按相关度、发表时间、被引次数、期刊影响因子或标题排序，用旁边的小按钮切换升降序。点标题看摘要和详情，有开放全文时可点 **PDF**。 |
| **收藏与导出** | 在 **收藏夹** 中编辑笔记、分组和标签。点 **选择** 后，可以勾选多篇一起整理或删除。用 **导出 → RIS** 把当前筛选结果导入 Zotero，也可以导出含来源状态和论文清单的检索记录。 |

<a name="ai"></a>

## 交给 AI

在 Codex、Claude Code 或 OpenCode 中打开 ScholarSpider 项目目录，复制下面任一段。 [English prompts](#ai-en)

### 帮我安装并验收

```text
请在当前项目目录安装并运行 ScholarSpider。先读 README.md，
按本机环境选择启动方式。在 64 位 Windows 上优先启动 ScholarSpider.exe。
如果需要手动启动，用 Python 3.11 或更新版本安装项目，再运行 python -m web.server --open。

用 DOI 10.1038/nature14539 验证检索，核对返回的论文标题和 DOI。
验收后告诉我可打开的本机地址、实际运行的命令和结果。
如果某个来源限流或超时，请标出来源和错误。
```

### 帮我检索论文

```text
请用 ScholarSpider 查找 2019 年以来研究交错处理与异质处理效应的
多期双重差分论文。用终端的 scholarspider search --json 查看论文和各来源状态，
从返回结果中挑 5 篇与问题最相关的论文。

给出题名、年份、刊会、DOI 或原文链接，并用一句话说明每篇的相关性。
遇到来源超时、限流或有效零命中时，分别说明实际情况。
```

<a name="terminal"></a>

## 用终端检索

在项目目录打开 PowerShell，使用 Python 3.11 或更新版本安装后启动。直接输入主题、论文标题或 DOI。终端和网页共用收藏与检索历史。

```powershell
py -3 -m pip install .
scholarspider
```

在交互界面输入 `/help` 查看操作。命令行参数见 `scholarspider --help`。

<details>
<summary>来源、历史与排障</summary>

- 默认选中 OpenAlex、Crossref 和 arXiv。中文主题可选 OpenAlex、Crossref 和支持中文的刊会来源。Crossref 对较长的纯中文主题和指定期刊优先匹配题名，零命中时补查书目。CVPR、ICCV、ECCV 和 NBER 的书目来自 Crossref，ACL Anthology 和 ICML 索引使用官方数据。
- 各搜索框分别记住近期用词。从 **历史记录** 打开条目，可用原来的来源和年份重跑。收藏批量选择时切换筛选会保留勾选，单条删除、删除所选和清空都可先确认。
- 刷新会恢复查询、已收到的论文和筛选条件。来源限流或超时时，已有结果仍可用，可在 **检索异常** 中重试失败来源。**Run logs** 可查看检索及本地服务日志，第三方错误详情保留原文。
- 双击启动时，关闭最后一个页面会结束本地服务和正在运行的检索。刷新或关闭其中一个页面时服务会继续。可在 **Help** 恢复已关闭的退出提醒和删除确认。
- 支持在标题和摘要中本地渲染常见 LaTeX 公式。收藏和检索历史存入 `out/collections.json`，检索词会发给选中的学术来源。

</details>

<a name="en"></a>

## English

<a name="start-en"></a>

### Start on Windows

On **64-bit Windows 10 or 11**, download and run **ScholarSpider-Setup.exe** from [GitHub Releases](https://github.com/thekulu/scholarspider/releases/latest). After installation, open **ScholarSpider** from the Start menu. Python is bundled. If prompted for WebView2, install it and reopen the app. [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)

For portable use, download the **Windows x64 ZIP**, extract the entire folder, and double-click **ScholarSpider.exe**.

Try `Attention Is All You Need`, paste a DOI, or choose an example under **Help**. Use **Text size** in the top bar to adjust the display.

#### Start the web app with Python

Requires Python 3.11 or later. In the GitHub repository, choose **Code → Download ZIP**, extract the source, and open PowerShell in the extracted project folder. Run these commands in order.

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install .
py -3 -m web.server --open
```

ScholarSpider opens in your browser. Keep PowerShell open while using the app and press `Ctrl+C` when you're done.

> **The app starts in English.** To switch to Simplified Chinese, choose **Language → 简体中文** in the top bar. The app remembers your choice.
>
> **The web app and terminal show papers in all languages by default.** English papers come first in the English interface. Chinese and English papers come first in the Simplified Chinese interface. Other languages always appear at the bottom. Use the web result filters or terminal `--language` to show a specific language.

| Task | Where to do it |
| --- | --- |
| **Search and filter** | Choose a subject preset or combine sources yourself. Filter results by language, year, full venue name, publication type, or PDF availability. |
| **Sort and read** | Sort by relevance, date, citations, journal impact factor, or title. Use the arrow button to reverse the order. Open a paper for its abstract and available full-text links. |
| **Save and export** | Use **Library** to keep papers, notes, groups, and tags. Choose **Select** to organize or delete several entries at once. Use **Export → RIS** for Zotero, or export the search record to keep the query, source outcomes, and paper list. |

<a name="ai-en"></a>

### Prompts for AI agents

Open the ScholarSpider folder in Codex, Claude Code, or OpenCode and paste one of these prompts.

**Set up and verify ScholarSpider**

```text
Set up and run ScholarSpider in this folder. Read README.md
and choose the startup method for this machine. On 64-bit Windows, start
ScholarSpider.exe. For manual setup, install with Python 3.11 or newer,
then run python -m web.server --open.

Search for DOI 10.1038/nature14539 and verify the returned title and DOI.
Report the local URL, the commands you actually ran, and the result.
If a source times out or rate-limits the search, report the source and error.
```

**Find papers on a research topic**

```text
Use ScholarSpider to find papers from 2019 onward on staggered treatment
adoption and heterogeneous treatment effects in difference-in-differences.
Use scholarspider search --json to inspect the papers and source outcomes, then select
the five most relevant papers from the returned results.

Give the title, year, venue, DOI or original link, and one sentence on
relevance for each paper. Report source timeouts, rate limits, and completed
searches with zero matches separately when they occur.
```

<a name="terminal-en"></a>

### Use the terminal

Open PowerShell in the project folder and install with Python 3.11 or later. Type a topic, paper title, or DOI to search. The terminal and web app share saved papers and search history.

```powershell
py -3 -m pip install .
scholarspider
```

Type `/help` in the session. Run `scholarspider --help` for command-line options.

<details>
<summary>Sources, history, and troubleshooting</summary>

- The default sources are OpenAlex, Crossref, and arXiv. For Chinese topics, use OpenAlex, Crossref, or a compatible Chinese venue. Crossref tries titles first for longer Chinese topics and journal-specific searches, then tries bibliographic fields if there are no matches. CVPR, ICCV, ECCV, and NBER records come from Crossref. The ACL Anthology and ICML indexes use official metadata.
- Web search fields keep their own recent terms. Open an entry in **Search history** to rerun it with the same sources and years. Changing filters keeps selected entries in the library. The app asks for confirmation when deleting one entry, the selection, or the entire list.
- Refreshing restores the query, results already received, and filters. If an API hits a rate limit or times out, you can keep using the results already returned and retry the affected source. Use **Run logs** to inspect the search and local service. Third-party errors keep their original text.
- When launched from the executable, closing the last page stops the service and any active search. Refreshing or closing one of several pages keeps it running. **Help** can restore both the exit reminder and deletion confirmation.
- The app renders common LaTeX formulas in titles and abstracts locally. It saves the library and search history in `out/collections.json` and sends search terms to the selected academic sources.

</details>

<a name="reference"></a>

## 配置与测试 · Configuration & tests

<details>
<summary>环境变量与批量默认配置 · Environment and batch defaults</summary>

| Variable | 用途 · Purpose |
| --- | --- |
| `OPENALEX_API_KEY` | 使用自己的 OpenAlex 配额 · Use your own OpenAlex quota |
| `OPENALEX_MAILTO` | OpenAlex 联系邮箱 · Contact email for OpenAlex |
| `CROSSREF_MAILTO` | Crossref 联系邮箱 · Contact email for Crossref |
| `ADS_API_TOKEN` | NASA ADS 接口令牌 · NASA ADS API token |

保存为 `spider.toml`，运行批量检索时传入 `--config spider.toml`。<br>
Save as `spider.toml` and pass `--config spider.toml` to a batch search.

```toml
sites = "arxiv,pubmed"
limit = 5
```

</details>

<details>
<summary>本地验收与 CI · Local verification and CI</summary>

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install ".[dev]"
py -3 -m ruff check .
py -3 -m mypy
node web/check_js.mjs
node --test tests/js/*.test.mjs
./scripts/run-tests.ps1 -WithBrowser
py -3 probes/probe_ui.py --fixture
```

- **Windows** · 在全新检出的目录运行 `./scripts/verify-windows-launcher.ps1`。 Run the launcher check in a fresh Windows checkout.
- **Search quality** · 启动网页后运行 `py -3 probes/benchmark_search_quality.py --port 8765 --interface both --check`，对照 DOI、排名和各来源的状态。 With the web app running, compare DOIs, ranking, and source outcomes. [基准案例 · Benchmark cases](probes/search_quality_cases.json)
- **GitHub Actions** · 可手动运行 **Tests** 工作流进行 Windows 验收。 Run the **Tests** workflow manually for the Windows checks. [工作流 · Workflow](.github/workflows/tests.yml)

</details>

---

本地服务监听 `127.0.0.1`。检索使用公开书目和开放获取链接，并遵守各来源的登录、验证和订阅要求。<br>
The service listens on `127.0.0.1`. Search uses public metadata and open-access links and respects each source's sign-in, verification, and subscription requirements.

[MIT License](LICENSE) · [WebView2 SDK license](launcher/windows/WebView2-LICENSE.txt) · [WebView2 notices](launcher/windows/WebView2-NOTICE.txt) · [Temml license](web/static/Temml-LICENSE.txt) · [↑ 返回顶部 / Back to top](#scholarspider)

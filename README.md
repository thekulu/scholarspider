<div align="center">

<img src="docs/readme-banner.png" width="100%" alt="ScholarSpider and a preview of its paper search interface">

# ScholarSpider

**在本机检索、收藏和导出学术论文**<br>
**Search, save, and export academic papers from your desktop**

[![Windows 10 / 11](https://img.shields.io/badge/Windows-10%20%2F%2011-3975c6?style=flat-square)](#zh) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-315a77?style=flat-square)](#en) [![MIT License](https://img.shields.io/badge/License-MIT-32795b?style=flat-square)](LICENSE)

**[简体中文](#zh) · [English](#en) · [配置与测试 / Configuration & Tests](#reference)**

</div>

<a name="zh"></a>

## 简体中文

ScholarSpider 同时查询 OpenAlex、Crossref、arXiv 等开放学术来源。结果随来源响应逐步显示，可按语言和年份筛选、打开可用的开放全文，或导出到 Zotero。

### 双击开始

在 **64 位 Windows 10 或 11** 上，在 GitHub 选择 **Code → Download ZIP**，解压整个项目，然后双击 **ScholarSpider.exe**。程序会准备内置 Python 并打开检索窗口。若启动时提示缺少 WebView2，安装运行时后再次双击。 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)

1. 输入主题、论文题名或 DOI，例如 `唐代边塞诗`。也可以从 **Help** 点击示例直接检索。
2. 点论文标题看详情。用 **PDF** 打开可用全文，或点 **原文** 前往来源页。
3. 点 **收藏**，之后从右上角打开 **收藏夹**。在 **历史记录** 中点一条，用原来的来源和年份再次检索。
4. 在结果区选 **导出 → RIS**，将当前筛选清单导入 Zotero。**导出检索记录** 会同时保存查询、来源状态和论文清单。

> 网页默认用英文，并默认显示英文论文。在顶栏用 **Language** 切换界面语言，用 **Text size** 调整字号。要在英文界面看中文论文，在结果筛选里选择 **All languages**。

<details>
<summary>关闭窗口、刷新与查看日志</summary>

- 关闭最后一个 ScholarSpider 页面后，本地服务和正在进行的检索会在几秒内退出。刷新或只关其中一个页面时，服务会继续运行。
- 刷新会找回当前检索词、已返回的论文和筛选条件。尚未返回的开放接口会标记为未完成。可重新检索。
- 在关闭提醒里勾选 **以后不再提示** 并确认关闭后，下次会直接退出。可在 **Help** 恢复提醒。
- 搜索框下的 **Run logs** 显示检索和本地服务日志。第三方错误详情保留原文。

</details>

### 用终端检索

安装 Python 3.11 或更新版本后，在项目目录打开 PowerShell。终端和网页共用开放来源、收藏和检索历史。 [下载 Python](https://www.python.org/downloads/)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install .
py -3 -m spider.academic_spider search "Attention Is All You Need"
```

安装后也可直接运行 `scholarspider search "Attention Is All You Need"`。用 `scholarspider history` 查看记录，`scholarspider history --rerun 1` 重跑第 1 条，`scholarspider library` 查看收藏。

<details>
<summary>终端选项、来源和备份</summary>

- `search` 支持按主题、题名或 DOI 查询。用 `--sites pubmed` 指定来源，`--year-from 2020 --year-to 2025` 限定年份，`--limit 5` 限制显示条数，`--save 1` 收藏第 1 条。正常零命中返回退出码 0，检索未完成且没有可显示的论文返回 1。
- 批量检索可重复传入 `--keyword`，用 `--no-pdf` 只保存书目，用 `--export csv`、`ris` 或 `bibtex` 导出。默认输出到 `papers/`，各站点的执行结果写在 `run-summary.json`。
- 在终端设置 `$env:SCHOLARSPIDER_LANG = 'zh-CN'` 可切换为简体中文。
- 网页默认勾选 OpenAlex、Crossref 和 arXiv。其他开放接口可在 **学科包** 中选择。查询知网、万方或维普的公开书目时，从同一处选择 **浏览器来源**。ACL Anthology、CVF、PMLR 和 ECCV 等本机索引在后台检查更新。
- 收藏和历史保存在项目的 `out/collections.json`，检索词会发送给选中的文献来源。换电脑或升级时，可在 **收藏夹 → 操作** 备份和恢复。恢复会保留已有条目的标签和笔记。损坏的原文件会另存为 `out/collections.damaged-*.json`。

</details>

[↑ 回到顶部](#scholarspider)

<a name="en"></a>

## English

ScholarSpider searches public academic sources such as OpenAlex, Crossref, and arXiv. Results appear as sources respond. Filter by language and year, open available open-access PDFs, or export citations to Zotero.

### Open the app

On **64-bit Windows 10 or 11**, choose **Code → Download ZIP** on GitHub, extract the whole project, and double-click **ScholarSpider.exe**. It prepares the bundled Python runtime and opens the search window. If prompted, install WebView2 and open the app again. [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)

1. Enter a topic, title, or DOI. You can also select a search example under **Help**.
2. Select a paper title for details. Choose **PDF** for an available full text or **Source** to visit the original record.
3. Use **Save** to keep a paper in your **Library**. Select an entry in **Search history** to search again with its last-used sources and years.
4. Choose **Export → RIS** to import the filtered list into Zotero. **Export search record** also saves the query, source outcomes, and paper list.

> The app starts in English and shows English papers by default. Use **Language** and **Text size** in the top bar. Choose **All languages** in the results filters to include papers in other languages.

<details>
<summary>Closing, refreshing, and viewing logs</summary>

- Closing the last ScholarSpider page stops the local service and any active search within a few seconds. Refreshing or closing one of several pages keeps the service running.
- Refresh restores the query, papers already received, and filters. Sources that had yet to respond are marked incomplete. Search again to retry them.
- Select **Don't show again** and confirm closing to skip future reminders. You can restore the reminder under **Help**.
- **Run logs** below the search box shows search and service activity. Third-party errors keep their original text.

</details>

### Search from a terminal

Install Python 3.11 or later and open PowerShell in the project folder. The terminal shares public search sources, library entries, and history with the web app. [Download Python](https://www.python.org/downloads/)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install .
py -3 -m spider.academic_spider search "Attention Is All You Need"
```

Once installed, you can also run `scholarspider search "Attention Is All You Need"`. Use `scholarspider history` to list searches, `scholarspider history --rerun 1` to repeat the first entry, or `scholarspider library` to list saved papers.

<details>
<summary>Terminal options, sources, and backups</summary>

- Give `search` a topic, title, or DOI. Set `--sites pubmed` to choose a source, `--year-from 2020 --year-to 2025` to limit years, `--limit 5` to limit displayed results, or `--save 1` to save the first paper. A completed search with no matches exits with code 0. An incomplete search with no displayed papers exits with code 1.
- For batch searches, repeat `--keyword`, use `--no-pdf` to save only records, or use `--export csv`, `ris`, or `bibtex`. The default output folder is `papers/`. Each source's outcome is recorded in `run-summary.json`.
- Set `$env:SCHOLARSPIDER_LANG = 'zh-CN'` in PowerShell to switch the terminal to Simplified Chinese.
- The web app selects OpenAlex, Crossref, and arXiv by default. Choose more APIs under **Subjects**, or select **Browser sources** to search public CNKI, Wanfang, and VIP records. The app refreshes local indexes such as ACL Anthology, CVF, PMLR, and ECCV in the background.
- Queries go to selected sources. Library entries and search history are stored in `out/collections.json`. To back them up or restore them, open **Library → Actions**. Restoring keeps existing tags and notes. The app saves any damaged original as `out/collections.damaged-*.json`.

</details>

[↑ Back to top](#scholarspider)

<a name="reference"></a>

## 配置与测试 · Configuration & Tests

| 环境变量 · Variable | 用途 · Purpose |
| --- | --- |
| `OPENALEX_API_KEY` | 使用自己的 OpenAlex 配额 · Use your own OpenAlex quota |
| `OPENALEX_MAILTO` | OpenAlex 联系邮箱 · Contact email for OpenAlex |
| `ADS_API_TOKEN` | NASA ADS 接口令牌 · NASA ADS API token |

如需批量检索配置，可复制示例为 `spider.toml`，运行时加 `--config spider.toml`。

For batch search defaults, copy the example to `spider.toml` and pass `--config spider.toml`. [配置示例 · Example configuration](configs/spider.example.toml)

```powershell
py -3 -m pip install ".[dev]"
./scripts/run-tests.ps1 -WithBrowser
./scripts/verify-windows-launcher.ps1
```

在新检出的 Windows 目录运行启动器验收。运行检索质量基准前，先启动网页，再运行 `py -3 probes/benchmark_search_quality.py --port 8765 --check`。

Run launcher verification in a fresh Windows checkout. Start the web app before running the benchmark with `py -3 probes/benchmark_search_quality.py --port 8765 --check`. [项目架构 · Architecture](docs/architecture.md) · [检索基准案例 · Benchmark cases](probes/search_quality_cases.json)

ScholarSpider 检索公开书目与开放获取链接，遵守来源的登录、验证和订阅要求。本地服务监听 `127.0.0.1`。

ScholarSpider searches public metadata and open-access links. It respects sign-in, verification, and subscription requirements. The local service listens on `127.0.0.1`.

[MIT License](LICENSE) · [WebView2 SDK 许可 · SDK license](launcher/windows/WebView2-LICENSE.txt) · [第三方声明 · Third-party notices](launcher/windows/WebView2-NOTICE.txt)

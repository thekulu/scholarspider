# ScholarSpider

简体中文 | [English](README.en.md)

本地学术检索工作台。输入研究主题，从 OpenAlex、Crossref、arXiv 等十几个开放接口同时查询，结果边返回边显示，可筛选、排序、导出参考文献，有开放全文时直接下载 PDF。

搜索请求发往选中的文献来源。收藏和检索历史保存在项目的 `out/collections.json`。旧版的收藏和保存过的检索也可以在新版里查看。

---

## 打开网页版

在 **64 位 Windows 10 / 11** 上，从 GitHub 的 **Code → Download ZIP** 下载整个项目并解压。打开解压后的项目文件夹，双击带蜘蛛图标的 **ScholarSpider.exe**。
首次启动会自动准备内置 Python，并在 ScholarSpider 窗口里打开网页。窗口使用 Microsoft Edge WebView2 Runtime。输入研究主题后点 **检索**。

点窗口右上角 **X** 或页脚 **关闭此页** 会显示同一个退出提醒。勾选 **以后不再提示** 并确认关闭后，下次会直接关闭。在 **怎么用** 中可以恢复提醒。关闭最后一个 ScholarSpider 页面后，服务会在几秒内停止，并结束正在进行的检索。刷新页面或只关闭其中一个页面时，服务会继续运行。

如果启动时提示缺少 WebView2，可安装 [Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)，然后再次双击启动。

启动器附带的 WebView2 SDK 文件适用 [Microsoft 许可](launcher/windows/WebView2-LICENSE.txt)及[第三方声明](launcher/windows/WebView2-NOTICE.txt)。

在搜索区下方展开 **Run logs**（运行日志），可查看检索和本地服务记录。切换界面语言时，已有日志和新的日志都会更新。第三方错误详情保留原文。

网页默认使用英文。用顶栏的 **Language**（语言）切换中英文，用 **Text size**（字体大小）调整字号。设置保存在当前浏览器或 ScholarSpider 窗口中。点 **Help**（怎么用）可翻页阅读使用指南，或从主题列表直接跳转。

## 在终端检索

安装 Python 3.11 或更高版本后，在项目目录打开 PowerShell。终端的 `search` 和网页使用同一套开放来源检索，共用本机历史记录和收藏夹。[Python 下载](https://www.python.org/downloads/)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install -r requirements.txt
py -3 academic_spider.py search "Attention Is All You Need"
py -3 academic_spider.py history
py -3 academic_spider.py history --rerun 1
py -3 academic_spider.py library
```

`search` 后可直接输入主题、论文名或 DOI。省略检索词时会提示输入。可用 `--year-from 2020 --year-to 2025` 限定出版年份，用 `--sites pubmed` 指定开放接口、用 `--limit 5` 限制显示条数、用 `--save 1` 收藏本次清单里的第 1 篇。

终端默认使用英文。需要中文时，在当前 PowerShell 运行 `$env:SCHOLARSPIDER_LANG = 'zh-CN'`。

`search` 会显示失败或只返回部分结果的来源。正常零命中时退出码为 0。检索未完成且没有可显示的论文时退出码为 1。

批量检索、浏览器来源和文件导出仍可通过下文的命令行参数使用。例如 `py -3 academic_spider.py --keyword "lung cancer" --sites pubmed --limit 5 --no-pdf` 会把书目写入 `papers/results.jsonl`。

`run-summary.json` 记录每个站点和关键词的结果。正常零命中的 `count` 是 0，失败时是 `null`，错误原因见 `error`。所有任务失败时，终端退出码为 1。

---

## 使用方法

1. **输入研究主题或论文标题**，例如 `唐代边塞诗` 或 `Attention Is All You Need`。也可以打开 **怎么用**，点击示例直接检索。中文示例仅在简体中文界面显示。
2. 点"检索"，结果边返回边显示
3. 英文界面默认筛选英文论文。要同时看中文和其他语言，在结果筛选区选择 **All languages**（全部语言）。窄屏下先点 **Filters**（结果筛选）。
4. 点论文标题查看详情。点 **PDF** 打开可用的开放全文，或点 **原文** 访问来源页。
5. 点论文旁的 **收藏**，之后从网页右上角打开 **收藏夹**。旁边的 **历史记录** 保存每个检索词最近一次使用的来源和年份，点一条即可恢复条件并检索
6. 打开结果区的 **导出** 菜单，选择 **导出 RIS** 将当前筛选结果导入 Zotero。选择 **导出检索记录** 可保存对应的年份、来源状态和论文清单。

打开 **收藏夹** 的 **操作** 菜单，选择 **导出 RIS** 可导出全部收藏。换电脑或升级前，可在同一菜单备份收藏和历史，并在新项目里恢复备份。恢复时会添加缺少的条目，已有条目的标签和笔记优先保留。

如果收藏和历史文件损坏，可在同一菜单导入有效备份。程序会把损坏的原文件另存到 `out/collections.damaged-*.json`。

刷新当前标签页时，网页会恢复检索词、已返回的论文和筛选条件。刷新前尚未返回的开放接口会标记为未完成，可重新检索。

年份筛选会按所选范围重新查询支持年份的开放来源，并筛选清单。资料可用时，期刊论文优先显示正式卷期年份。

如果已经知道论文的 DOI（数字对象标识符），可直接输入编号或 DOI 链接，查找对应的单篇论文。

纯中文主题搜索已勾选的 OpenAlex、Crossref 和中文浏览器站点。用英文关键词可以搜索 arXiv、PubMed 等英文来源。

需要查知网、万方或维普的公开书目信息时，打开搜索框下方的 **学科包**，在 **浏览器来源** 勾选站点。程序会打开 Edge，结果合并进同一清单。可下载全文来自公开学术接口提供或标记为开放获取的副本。

---

## 网络要求

| 来源 | 是否需要代理 |
|---|---|
| OpenAlex、Crossref、OpenAIRE | 通常可直连 |
| arXiv、PubMed、Europe PMC、Semantic Scholar、HAL、Zenodo | 通常需要 VPN/代理 |
| 知网、万方、维普的公开书目 | 通常可直连 |

没有代理时，英文来源会在界面提示"未连通"，不影响其余来源。

OpenAlex 匿名请求共用公网 IP 的日额度。已有自己的 API 密钥时，可设置环境变量 `OPENALEX_API_KEY` 后重启 ScholarSpider。遇到 OpenAlex 限流时，已返回的页面仍可查看，Crossref 等来源继续检索。

---

## 来源清单

**开放接口**：首次打开网页默认勾选 OpenAlex、Crossref 和 arXiv。可按需勾选 PubMed、Europe PMC、OpenReview、Semantic Scholar、HAL、Zenodo、NBER、INSPIRE、DOAJ、OpenAIRE、zbMATH Open、ERIC。

**本机索引**（首次启动在后台构建）：ACL Anthology、CVPR / ICCV（2023 年起）、ICML（2020 年起）、ECCV（2024 年起），以及 Nature、Science、Cell、NEJM 等期刊的 Crossref 记录。网页服务启动时检查会议目录，持续运行时每 24 小时再检查一次。网络或解析失败仍可检索已收录的论文。

**浏览器站点**（勾选后查询公开书目）：知网、万方、维普。

---

## 常用命令行参数

终端模式支持下列参数。脚本可用 `--keyword` 直接传入检索词。

| 参数 | 说明 |
|---|---|
| `--keyword TEXT` | 检索词（可多次指定） |
| `--sites LIST` | 逗号分隔的站点名，默认所有支持的公开来源 |
| `--limit N` | 每站点最多 N 条，默认 20 |
| `--output DIR` | 结果目录，默认 `./papers` |
| `--year-from / --year-to` | 年份范围 |
| `--headed` | 显示浏览器窗口 |
| `--export FORMAT` | 检索结束后导出 CSV、RIS 或 BibTeX |

---

## 测试

项目根目录提供 `ScholarSpider.exe` 和 `academic_spider.py` 两个入口。构建和验收脚本在 `scripts/`，示例配置在 `configs/`，Windows 启动器源码在 `launcher/windows/`。网页资源在 `web/`，网页和终端共用的排序与去重在 `spider/search/`。[架构](docs/architecture.md)

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 -m pip install -r requirements-dev.txt
.\scripts\run-tests.ps1
```

带真实浏览器的测试（需要 Edge）：

```powershell
./scripts/run-tests.ps1 -WithBrowser
```

在新检出的 Windows 目录运行 `./scripts/verify-windows-launcher.ps1` 可验证首次启动、内置依赖和本地网页。

### 复测网页检索质量

启动 ScholarSpider 后，在项目目录运行下列命令。需要 Edge 和已安装的 Python 项目依赖。若网页使用其他端口，替换 `8765`。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
py -3 probes/benchmark_search_quality.py --port 8765
```

基准通过真实网页检索，用预先登记的 DOI、arXiv ID 或 PMID 匹配代表论文。报告记录合并后排名、前十中已知的重复版本，以及年份筛选前后的排名。前十命中率以样例指定论文为分母。可用 `--case staggered-did` 单独复跑一个样例。

加上 `--check` 可验证样例指定的最高允许名次、DOI 精确命中和零命中。退出码 1 表示未达到预期。退出码 2 表示来源异常或运行中断导致至少一项无法判定。

样例保存在 `probes/search_quality_cases.json`，报告写入 `archive/runs/search-quality/`。逐来源查看 `sourceCounts` 和 `sourceErrors`，便于复跑时判断网络或来源覆盖的变化。

---

## 配置

可选环境变量：

| 变量 | 说明 |
|---|---|
| `OPENALEX_MAILTO` | OpenAlex 联系邮箱（提高稳定性） |
| `ADS_API_TOKEN` | NASA/ADS 接口令牌 |

可从示例复制一份 `spider.toml`，并在批量检索命令中加 `--config spider.toml`。[配置示例](configs/spider.example.toml)

---

## 注意事项

- 只聚合公开元数据和开放获取链接，不绕过登录、验证码或付费墙
- PDF 能否下载取决于来源，本工具不提供付费内容
- 应用仅监听 `127.0.0.1`，不对外暴露

---

## 许可

MIT License。[许可证全文](LICENSE)

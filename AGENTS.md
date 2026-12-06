# ScholarSpider 项目约定

## 工作区和验收

- 在 PowerShell 运行 Python 前设置 `$env:PYTHONIOENCODING='utf-8'`。乱码从 UTF-8 原始文件重读。
- 发现的缺陷应修复并实测。站点登录墙、付费墙等外部限制要记录实测证据，检查公开来源回退和开放获取渠道。
- 站点实测串行运行，使用 `--workers 1`。浏览器测试由 `SPIDER_BROWSER_TESTS=1` 启用。单元测试使用夹具和替身，避免实时外部请求。
- 日志和站点夹具应证明发生的行为。访问受限、站点超时和有效零命中要区分。
- 运行 `py -3 -m ruff check .`、`py -3 -m mypy` 和 `./scripts/run-tests.ps1 -WithBrowser`。覆盖率用测试脚本的 `-Coverage`。
- 前端修改还要通过 `node web/check_js.mjs`、`node --test tests/js/*.test.mjs` 和 `py -3 probes/probe_ui.py --port 8765`。启动器验收用新检出的目录运行 `./scripts/verify-windows-launcher.ps1`。

## 入口和目录

- 根目录的 `ScholarSpider.exe` 提供双击启动。`scholarspider` 和 `py -3 -m spider.academic_spider` 都运行 `spider/academic_spider.py`。构建及验收脚本在 `scripts/`，启动器源码在 `launcher/windows/`。
- `web/` 提供本地 HTTP 和静态页面。网页与终端 `search` 共用公开元数据检索，使用 `spider/search/` 的排序与去重。
- `probes/` 保留界面验收、检索质量基准和样例。检索基准报告写入 `out/tests/search-quality/`。
- 程序的失败转储走 `debug_dump`，写入 `out/debug/`。用户结果、收藏、历史及浏览器配置属于本地数据。

## 检索和全文

- 自动检索和索引更新只使用公开文档规定的学术接口、官方发布的书目文件或数据仓库。按来源规定的频率请求。遇到登录、验证码或付费墙时停止该来源。
- 中文主题用中文原词查询 OpenAlex、Crossref 和兼容的公开期刊书目接口。网页独立请求各来源，边返回边合并。OpenAlex 分页及部分失败要保留已拿到的行。
- 相关度结合标题、摘要、来源排名及引用数。DOI 按标识符精确查询。合并保留原文和可用开放版本，避免把同名异文合并。
- 知网、万方和维普的旧自动检索入口已停用。历史结果仍可读取，重跑历史时使用公开学术接口。
- 有开放 PDF 才展示对应链接。保留论文详情和内部 `/api/fulltext`、`/api/links`。开放获取回退需要验证标题匹配，引用扩展只走已有 DOI 的一层。
- CLI 的可选 SQLite 索引失败时仍允许普通检索。批量入口通过 arXiv 和 PubMed 的 API 增量获取书目。自动全文下载限于按规则访问 arXiv 的 PDF 端点。其他全文保留链接。

## 本地服务和界面

- 服务只供本机使用。保留 `_safe_dir`、`_serve_file` 和静态资源目录校验。Windows HTTP 不共享已占用端口。
- 双击入口启动并打开 WebView2。关闭最后一个页面后，服务和当前检索在几秒内退出。刷新及关闭其他页面时仍保留服务。关闭提醒与网页风格一致，勾选后在确认关闭时保存，可从帮助恢复。
- 网页和终端默认英文。中文可切换，网页语言变化要同步更新日志和默认结果语言筛选。语言、字号、主题及来源设置保存在浏览器，历史和收藏由网页与终端共用本地文件。
- 默认界面保留搜索、结果、运行日志和帮助。历史和收藏通过右上角打开。结果支持 RIS 导出。
- 学科包与已选来源摘要同一行。来源面板列出全部开放接口和刊会，支持跨学科勾选。切换学科包时只应用勾选预设。切换学科包或展开面板时结果区保持原位。在 1474、1180、1024 和 400 像素宽度检查 `source-strip` 高度和 `results-top` 位置。

## 开发注意事项

- `spider/academic_spider.py` 继续导出 `spider/` 中原有的名字。可重新赋值的全局用模块属性访问。Selenium 守卫导入。测试替换已搬迁的符号用 `tests/patch_helpers.py` 的 `patched()`。
- 注入的 JS 字符串不含裸换行。直接改站点选择器或等待逻辑时，用真实浏览器夹具验证。
- 来源限流时先遵守 `Retry-After`，缺失时使用有限退避。
- TOML 只设置默认值，命令行参数优先。显式指定的配置文件无效时报告错误。

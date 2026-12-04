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
- `probes/` 保持在根目录下。当前保留界面验收、检索质量基准和样例。历史脚本和旧证据归档至 `archive/`，运行报告放 `archive/runs/`，页面转储放 `archive/probe_data/`。有歧义的文件优先归档。
- 程序的失败转储走 `debug_dump`，写入 `out/debug/`。用户结果、收藏、历史及浏览器配置属于本地数据。

## 检索和全文

- 检索公开书目和开放获取来源。终端和网页均排除 Scopus、Web of Science 等需要机构授权的来源。遇到登录、验证码或付费墙时记录并使用公开来源，不能绕过。
- 中文主题用中文原词查询 OpenAlex、Crossref 以及用户明确选择的中文浏览器站点。英文查询使用所选兼容开放接口。网页独立请求各来源，边返回边合并。OpenAlex 分页及部分失败要保留已拿到的行。
- 相关度结合标题、摘要、来源排名及引用数。DOI 按标识符精确查询。合并保留原文和可用开放版本，避免把同名异文合并。
- 浏览器检索用独立 CLI 子进程，只收集元数据。CNKI 和万方需要有头模式。驱动使用 `page_load_strategy="none"`，检查错误页和访问限制要等页面就绪。CNKI 走自己的结果等待函数。
- 有开放 PDF 才展示对应链接。保留论文详情和内部 `/api/fulltext`、`/api/links`。开放获取回退需要验证标题匹配，引用扩展只走已有 DOI 的一层。
- CLI 的可选 SQLite 索引失败时仍允许普通检索。增量模式覆盖 API 和浏览器两条路径。下载认领使用标题指纹，浏览器文件等待按停滞判断，关闭标签只处理自身创建的页面。

## 本地服务和界面

- 服务只供本机使用。保留 `_safe_dir`、`_serve_file` 和静态资源目录校验。Windows HTTP 不共享已占用端口。
- 双击入口启动并打开 WebView2。关闭最后一个页面后，服务和当前检索在几秒内退出。刷新及关闭其他页面时仍保留服务。关闭提醒与网页风格一致，勾选后在确认关闭时保存，可从帮助恢复。
- 网页和终端默认英文。中文可切换，网页语言变化要同步更新日志和默认结果语言筛选。语言、字号、主题及来源设置保存在浏览器，历史和收藏由网页与终端共用本地文件。
- 默认界面保留搜索、结果、运行日志和帮助。历史和收藏通过右上角打开。结果支持 RIS 导出。
- 保持现有 UI。学科包与开放接口同一行，专属来源位于下方。切换任意学科包时两行保留高度，结果区不得位移。在 1474、1180 和 1024 像素宽度检查 `source-strip` 高度和 `results-top` 位置。

## 开发注意事项

- `spider/academic_spider.py` 继续导出 `spider/` 中原有的名字。可重新赋值的全局用模块属性访问。Selenium 守卫导入。测试替换已搬迁的符号用 `tests/patch_helpers.py` 的 `patched()`。
- 注入的 JS 字符串不含裸换行。直接改站点选择器或等待逻辑时，用真实浏览器夹具验证。
- Semantic Scholar 匿名调用用共享池，密钥账号初始配额为 1 RPS。先遵守 `Retry-After`，缺失时使用有限退避。
- TOML 只设置默认值，命令行参数优先。显式指定的配置文件无效时报告错误。

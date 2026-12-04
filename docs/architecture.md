# ScholarSpider 架构

## 入口与目录

| 位置 | 职责 |
| --- | --- |
| `ScholarSpider.exe`、`launcher/windows/` | Windows 双击入口及源码。首次运行展开内置 Python，通过 WebView2 打开本机页面。 |
| `spider/academic_spider.py` | 终端入口，处理批量检索、浏览器任务和导出。 |
| `spider/` | 站点检索、解析、下载和开放获取回退。 |
| `spider/search/` | 主题相关度、DOI 和论文版本合并、排序。 |
| `web/` | 本地服务、开放来源适配、索引和无构建静态界面。 |
| `docs/`、`scripts/`、`probes/`、`tests/` | 文档与配置示例、构建验收、检索基准和自动化用例。 |

## 检索如何运行

`scholarspider search` 通过 `web/search_cli.py` 执行搜索。网页逐来源调用 `/api/topic`，OpenAlex 的后续页到达后追加结果。每次需要合并多个来源或页面时，网页用 `/api/topic/merge` 调用和终端相同的 Python 合并函数。排序和去重规则由 `spider/search/results.py` 管理。

用户选用公开浏览器来源时，`/api/run` 启动串行 CLI 子进程。页面通过 `/api/stream` 接收进度与运行日志，通过 `/api/results` 取回书目并合并。主题检索的接口负责公开元数据，论文链接可指向原文或公开全文。

`web/venue_index.py` 管理本地会议和期刊索引。它从会议目录发现年份，按来源刷新本地数据。刷新失败时保留既有索引，零命中时仍可查询在线来源。

## 状态与退出

网页和终端通过 `web/collections_store.py` 共用 `out/collections.json` 里的检索历史和收藏。浏览器来源产生的书目放在 `out/web-runs/`，命令行批量运行的默认目录为 `papers/`。

本地服务通过页面连接跟踪窗口。关闭最后一页会触发短延时退出并清理子进程，刷新及其他仍打开的页面会保留服务。服务只允许访问静态目录及规定的运行目录。

## 开发和验证

`archive/` 存放历史诊断和排障记录。程序生成的诊断写入 `out/debug/`，开发工具的缓存放在 `out/tests/`。活跃基准留在 `probes/`。按 [README](../README.md) 安装开发依赖并运行测试，加入 `-WithBrowser` 可使用真实 Edge 执行浏览器夹具。启动器需在新检出的目录验证首次展开内置依赖和网页启动。

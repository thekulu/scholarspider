"""pytest 插件：把 Edge 的启动变成必炸，用来看清哪些用例没有门禁。

    $env:PYTHONPATH='tests'; py -3 -m pytest tests -q -p nogui_plugin

门禁齐全的话**一条都不该失败**：开了 `SPIDER_BROWSER_TESTS` 门禁的用例直接 skip，
没开的不该去开浏览器。实测（2026-10-12）默认套件 492 passed / 0 failed。

这个检查有来历：`test_cli_accepts_multiple_keywords_without_csv_output` 曾经只 patch 了
`crawl_one`，而 `--sites cnki` 会自动切有头、于是 `main()` **真的开了一个浏览器**——
在装了 Edge 的 Windows 上完全看不出来，在 ubuntu CI 和容器里直接
`SessionNotCreatedException`。所以「本机能跑」不等于「门禁齐全」，而默认套件会悄悄变慢
这件事没人会注意到。

实现要点：pytest 在收集之前加载 `-p` 插件，所以这里的替换发生在任何测试模块 import
`academic_spider` 之前；而 `spider/download.py` 用的是 `from selenium import webdriver`
（模块引用），调用时才取 `.Edge`，所以能盖住。插件需要 `tests/` 在 `sys.path` 上——
`tests/conftest.py` 已经做了这件事，但 conftest 加载晚于 `-p`，所以要显式给 PYTHONPATH。
"""

try:
    from selenium import webdriver as _webdriver
except ImportError:  # pragma: no cover - 没装 selenium 时本来就没有浏览器用例
    _webdriver = None

if _webdriver is not None:
    def _explode(*args, **kwargs):
        raise AssertionError(
            "这条用例真的去开了浏览器，却没有 SPIDER_BROWSER_TESTS 门禁——"
            "在没装 Edge 的机器（ubuntu CI / 干净容器）上会直接失败"
        )

    _webdriver.Edge = _explode

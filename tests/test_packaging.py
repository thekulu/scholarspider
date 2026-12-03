"""打包元数据与安装布局。

这一层测的不是功能，是**两份声明是否还说同一件事**。这类错误不会让任何一次抓取
失败，只会让装出来的人和写代码的人看到不一样的项目：

- `requirements.txt` 与 `pyproject.toml` 的依赖列表漂移 → 从 PyPI 装的人缺库；
- 版本号写两处 → 包装的是 0.2.0、`--version` 说 0.1.0；
- `web/static` 没进 wheel → 装好的 `scholarspider-web` 起得来但页面 404。
"""

import tomllib
import unittest
from pathlib import Path

from patch_helpers import patched

import academic_spider as spider
import web.server as web

ROOT = Path(__file__).resolve().parent.parent


def _pyproject() -> dict:
    with open(ROOT / "pyproject.toml", "rb") as handle:
        return tomllib.load(handle)


class MetadataTests(unittest.TestCase):
    def test_requirements_and_pyproject_declare_the_same_dependencies(self):
        # 两份清单写两个地方，迟早会漂。漂了的表现是「本地能跑、装完缺库」，
        # 而且缺的那次往往发生在别人机器上。
        declared = set()
        for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                declared.add(line)

        project = set(_pyproject()["project"]["dependencies"])
        self.assertEqual(project, declared,
                         f"只在一处: pyproject={project - declared} "
                         f"requirements={declared - project}")

    def test_the_version_lives_in_exactly_one_place(self):
        config = _pyproject()
        self.assertEqual(config["project"]["dynamic"], ["version"])
        attr = config["tool"]["setuptools"]["dynamic"]["version"]["attr"]
        module, _, name = attr.partition(".")
        self.assertEqual(module, "spider")
        self.assertEqual(name, "__version__")

    def test_the_entry_point_reports_the_packaged_version(self):
        self.assertEqual(spider.__version__, __import__("spider").__version__)
        self.assertTrue(spider.__version__.count(".") >= 1, spider.__version__)

    def test_both_console_scripts_are_declared_and_resolvable(self):
        scripts = _pyproject()["project"]["scripts"]
        self.assertEqual(scripts["scholarspider"], "academic_spider:main")
        self.assertEqual(scripts["scholarspider-web"], "web.server:main")
        self.assertTrue(callable(spider.main))
        self.assertTrue(callable(web.main))

    def test_the_wheel_would_ship_the_web_ui_and_the_spider_package(self):
        # 不装 web 的话 `pip install` 到的只有命令行，界面没了——而 README 是把
        # 界面当主要用法写的。
        include = _pyproject()["tool"]["setuptools"]["packages"]["find"]["include"]
        self.assertIn("spider*", include)
        self.assertIn("web*", include)
        modules = _pyproject()["tool"]["setuptools"]["py-modules"]
        self.assertIn("academic_spider", modules)
        self.assertIn("spider_index", modules)
        data = _pyproject()["tool"]["setuptools"]["package-data"]
        self.assertIn("static/js/*", data["web"])


class InstalledLayoutTests(unittest.TestCase):
    """界面自己找路：子进程脚本、静态目录、运行根目录都得在。"""

    def test_the_spider_script_the_server_will_run_exists(self):
        # `_launch` 拿 SPIDER 去起子进程。指向不存在的文件时表现是「任务启动后
        # 立刻失败」，而不是任何明显的配置错误。
        self.assertTrue(web.SPIDER.is_file(), web.SPIDER)
        self.assertEqual(web.SPIDER.name, "academic_spider.py")

    def test_the_static_tree_is_complete(self):
        self.assertTrue(web.STATIC_DIR.is_dir(), web.STATIC_DIR)
        self.assertTrue((web.STATIC_DIR / "index.html").is_file())
        self.assertTrue((web.STATIC_DIR / "style.css").is_file())
        self.assertGreaterEqual(len(list((web.STATIC_DIR / "js").glob("*.js"))), 12)

    def test_the_default_runs_dir_sits_under_the_working_root(self):
        # 装好后往 site-packages 里写论文是错的：那是解释器的地方，不是用户的。
        self.assertIn(web.WORK_ROOT, web.DEFAULT_RUNS_DIR.parents)
        self.assertTrue(web.DEFAULT_RUNS_DIR.name == "web-runs")

    def test_checkout_detection_uses_a_file_only_a_source_tree_has(self):
        # 不能用「旁边有没有 academic_spider.py」判断：装好的 wheel 里它也在
        # site-packages 下（它是顶层 py-module），两种布局看起来一样。
        self.assertEqual(web.CHECKOUT, (web.ROOT / "pyproject.toml").is_file())
        self.assertEqual(web.WORK_ROOT, web.ROOT if web.CHECKOUT else Path.cwd())


class LiveGlobalTests(unittest.TestCase):
    """会被重新赋值的全局：归属一个模块，读的一方必须看到当前值。

    拆包时最容易埋的雷就是这个。`from .runtime import SITE_MIN_INTERVAL` 拿的是
    **快照**；`main()` 里 `global SITE_MIN_INTERVAL; SITE_MIN_INTERVAL = ...` 改的是
    门面自己那份，而 `pace` 读的还是旧值——表现是 `--min-interval` 静默失效，
    不报错、不留痕。

    实测有两条这样的线：`SEMANTIC_SCHOLAR_API_KEY`（main 写、fallback 读）和
    `SITE_MIN_INTERVAL`（main 写、runtime.pace 读）。所以它们一律走模块属性。
    """

    def test_reading_the_facade_reflects_writes_to_the_owning_module(self):
        from spider import runtime

        with patched("SITE_MIN_INTERVAL", 7.5):
            self.assertEqual(runtime.SITE_MIN_INTERVAL, 7.5)
            self.assertEqual(spider.SITE_MIN_INTERVAL, 7.5)

    def test_the_api_key_is_read_through_the_module_not_a_copy(self):
        from spider import fallback, runtime

        with patched("SEMANTIC_SCHOLAR_API_KEY", "s3cret"):
            self.assertEqual(spider.SEMANTIC_SCHOLAR_API_KEY, "s3cret")
            self.assertEqual(runtime.SEMANTIC_SCHOLAR_API_KEY, "s3cret")
            # fallback 那次查找也必须拿到它——它是真正读这个 key 的一方。
            self.assertEqual(fallback.runtime.SEMANTIC_SCHOLAR_API_KEY, "s3cret")

    def test_the_facade_reads_it_live_instead_of_binding_a_copy(self):
        # 靠 PEP 562 的模块级 __getattr__ 提供读取，而不是 `from ... import` 一份值。
        # 一旦有人改回真正 import，副本问题就回来了，这条会失败。
        source = (ROOT / "academic_spider.py").read_text(encoding="utf-8")
        self.assertIn("_LIVE_GLOBALS", source)
        self.assertIn("def __getattr__(name):", source)
        self.assertNotIn("SEMANTIC_SCHOLAR_API_KEY,", source.split("__getattr__")[0][-800:])


class PatchHelperTests(unittest.TestCase):
    """`patched()` 必须给所有模块**同一个** mock。

    早先的实现给每个模块各建一个独立的 MagicMock，于是
    `with patched("_api_get") as get: get.return_value.json.return_value = {...}`
    只配置了门面那一个，真正被调用的是 `spider.fallback` 里那个——它返回一个没配过
    的 MagicMock，测试挂在 `re.search(..., <MagicMock>)` 上，看起来像实现坏了。
    """

    def test_one_mock_is_installed_on_every_module_that_has_the_name(self):
        from spider import fallback

        with patched("_api_get") as get:
            get.return_value.json.return_value = {"ok": True}
            self.assertIs(spider._api_get, fallback._api_get)
            self.assertEqual(fallback._api_get(None, "u", {}).json(), {"ok": True})

    def test_patching_a_moved_name_reaches_the_layer_that_calls_it(self):
        from spider import download

        with patched("wait_for_verification", return_value="stubbed"):
            self.assertEqual(download.wait_for_verification(None), "stubbed")
            self.assertEqual(spider.wait_for_verification(None), "stubbed")

    def test_an_unknown_name_is_an_error_rather_than_a_silent_no_op(self):
        # 打不上去的补丁等于没测；静默放过是最坏的结果。
        with self.assertRaises(AssertionError):
            with patched("no_such_function_anywhere"):
                pass


if __name__ == "__main__":
    unittest.main()

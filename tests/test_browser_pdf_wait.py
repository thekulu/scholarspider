"""浏览器下载的落盘等待。

这是全项目最容易出「静默错误」的一段：它的判据不是「拿到没拿到」，而是
「字节还在不在涨」。判错的两种后果都已经实测过：

* 判早了 —— CNKI 限速到 1.7 MB 要 ~105 秒，按总时长判死会把每一篇都拦在半路，
  留下 `.crdownload` 残骸；更糟的一次是 20:01:30 报放弃、20:01:31 那个 3055111
  字节的文件落盘，**PDF 就在输出目录里而运行结果说没拿到**。
* 判松了 —— 只按「新出现 + 头是 %PDF-」认，会把上一篇晚落盘的 PDF 改名成本篇的
  标题（实测把「企业数字化转型」存成了「卷积神经网络研究综述」）。

所以这里既测「什么时候放弃」，也测「认哪个文件」。

用可控时钟：真 sleep 的测试要么很慢，要么只能断言「睡过了」。
"""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from spider import download
from spider.download import wait_for_browser_pdf

TITLE = "卷积神经网络研究综述"
PDF_HEADER = b"%PDF-1.7\n% something\n"


class _Clock:
    """可控时钟；每次 sleep 都会先跑一次 on_sleep，用来模拟文件在增长。"""

    def __init__(self):
        self.now = 5000.0
        self.slept = []
        self.on_sleep = None

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        if self.on_sleep is not None:
            self.on_sleep(len(self.slept))
        self.now += seconds


class _Driver:
    """这个函数只把 driver 往下传，从不碰它——留个占位比传 None 更能暴露误用。"""

    def __getattr__(self, name):
        raise AssertionError(f"等待落盘不该访问 driver.{name}")


class WaitForBrowserPdfTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.output = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *, timeout=1, match_name=True, before=None, clock=None):
        clock = clock or _Clock()
        with mock.patch.object(download.time, "monotonic", clock.monotonic), \
                mock.patch.object(download.time, "sleep", clock.sleep):
            return wait_for_browser_pdf(_Driver(), self.output, TITLE,
                                        before or set(), timeout, match_name), clock

    def _write(self, name, body=PDF_HEADER):
        path = self.output / name
        path.write_bytes(body)
        return path

    def test_a_finished_pdf_is_renamed_to_the_title(self):
        self._write(f"{TITLE}_张三.pdf")
        result, _ = self._run()
        self.assertEqual(result, self.output / f"{TITLE}.pdf")
        self.assertTrue(result.exists())

    def test_a_file_that_is_not_a_pdf_is_ignored(self):
        # .pdf 后缀不等于 PDF；按后缀认会把半截 HTML 存成本篇全文。
        self._write(f"{TITLE}_张三.pdf", b"<html>not a pdf at all</html>")
        result, _ = self._run()
        self.assertIsNone(result)

    def test_a_tiny_file_is_ignored(self):
        # 小于 5 字节连头都读不全；`read(5)` 会短读。
        self._write(f"{TITLE}_张三.pdf", b"%PDF")
        result, _ = self._run()
        self.assertIsNone(result)

    def test_a_file_already_present_before_the_wait_is_not_claimed(self):
        # 上一次运行剩下的同名文件不该被认成「这次下到的」。
        existing = self._write(f"{TITLE}_张三.pdf")
        result, _ = self._run(before={existing})
        self.assertIsNone(result)

    def test_a_previous_papers_pdf_is_refused_when_the_name_does_not_match(self):
        self._write("企业数字化转型.pdf")
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            result, _ = self._run()
        self.assertIsNone(result)
        self.assertTrue(any("文件名对不上本篇" in line for line in logs.output), logs.output)

    def test_the_same_file_is_accepted_when_the_name_check_is_off(self):
        # 出版商用自己的文章号命名（mededu-2026-1-e84266.pdf），标题判据会把
        # 要下的那个文件自己拒掉——所以 OA 腿明确传 match_name=False。
        self._write("mededu-2026-1-e84266.pdf")
        result, _ = self._run(match_name=False)
        self.assertEqual(result, self.output / f"{TITLE}.pdf")

    def test_the_newest_matching_file_wins(self):
        self._write(f"{TITLE}_旧的.pdf", b"%PDF-1.7\n% old\n")
        import time as real_time
        real_time.sleep(0.05)
        self._write(f"{TITLE}_新的.pdf", b"%PDF-1.7\n% new\n")
        result, _ = self._run()
        self.assertEqual(result.read_bytes(), b"%PDF-1.7\n% new\n")

    def test_an_existing_target_is_not_overwritten(self):
        # 上一次运行留下的 <标题>.pdf 必须先存在（放进 before），否则它自己就是
        # 一个合法候选——那样测的就不是「目标被占用」这条分支了。
        occupied = self.output / f"{TITLE}.pdf"
        occupied.write_bytes(b"%PDF-1.7\n% the one already here\n")
        source = self._write(f"{TITLE}_张三.pdf")
        result, _ = self._run(before={occupied})
        self.assertNotEqual(result, occupied)
        self.assertEqual(occupied.read_bytes(), b"%PDF-1.7\n% the one already here\n")
        digest = hashlib.sha1(str(source).encode()).hexdigest()[:8]
        self.assertEqual(result.name, f"{TITLE}_{digest}.pdf")

    def test_a_file_that_cannot_be_moved_is_reported_rather_than_raised(self):
        # 并发站点可能还握着它刚下完的文件（WinError 32）。那是竞态，不是拿到。
        self._write(f"{TITLE}_张三.pdf")
        with mock.patch.object(Path, "replace", side_effect=OSError(32, "in use")):
            with self.assertLogs("academic_spider", level="WARNING") as logs:
                result, _ = self._run()
        self.assertIsNone(result)
        self.assertTrue(any("无法归位" in line for line in logs.output), logs.output)

    def test_partials_are_cleaned_up_after_a_success(self):
        self._write(f"{TITLE}_张三.pdf")
        leftover = self._write(f"{TITLE}.pdf.crdownload", PDF_HEADER)
        result, _ = self._run()
        self.assertIsNotNone(result)
        self.assertFalse(leftover.exists())

    def test_a_transfer_that_keeps_growing_is_never_given_up_on(self):
        # 这是「一个时钟」那条设计的核心：字节还在涨，deadline 就一直往后推。
        self._write(f"{TITLE}.pdf.crdownload", b"x" * 10)
        clock = _Clock()

        def grow(tick):
            if tick <= 40:
                partial = self.output / f"{TITLE}.pdf.crdownload"
                partial.write_bytes(b"x" * (1000 * tick))
            elif tick == 41:
                # 只落盘一次，后续轮询应观察到大小和修改时间稳定。
                self._write(f"{TITLE}_完成.pdf")

        clock.on_sleep = grow
        result, clock = self._run(timeout=1, clock=clock)
        self.assertIsNotNone(result)
        self.assertGreater(len(clock.slept), 5, "增长期间不该放弃")

    def test_a_stalled_transfer_is_given_up_with_its_byte_count(self):
        self._write(f"{TITLE}.pdf.crdownload", b"x" * 4096)
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            result, clock = self._run(timeout=1)
        self.assertIsNone(result)
        self.assertTrue(any("停滞在 4096 字节" in line for line in logs.output), logs.output)
        # 1 秒预算 / 0.2 秒一次 ≈ 5 次；不该无限等。
        self.assertLessEqual(len(clock.slept), 8)

    def test_a_download_that_never_writes_anything_is_given_up(self):
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            result, _ = self._run(timeout=1)
        self.assertIsNone(result)
        self.assertTrue(any("没有写出任何文件" in line for line in logs.output), logs.output)

    def test_the_first_byte_may_arrive_late_without_being_called_a_refusal(self):
        # 实测：被 bot 挑战保护的主机接受了下载之后要 6~11 秒才写第一个字节。
        # 沉默与停滞花同一份预算，所以「还没写」不能有更短的窗口。
        self._write(f"{TITLE}.pdf.crdownload", b"")
        clock = _Clock()

        def start_late(tick):
            if tick == 3:
                (self.output / f"{TITLE}.pdf.crdownload").write_bytes(b"x" * 2048)
            elif tick == 12:
                self._write(f"{TITLE}_完成.pdf")

        clock.on_sleep = start_late
        result, _ = self._run(timeout=2, clock=clock)
        self.assertIsNotNone(result)

    def test_a_partial_under_a_different_name_is_ignored_by_default(self):
        # match_name=True 时只认以本篇标题开头的残稿——别人的残稿与本篇无关。
        self._write("别的论文.pdf.crdownload", b"x" * 4096)
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            result, _ = self._run(timeout=1)
        self.assertIsNone(result)
        self.assertTrue(any("没有写出任何文件" in line for line in logs.output), logs.output)

    def test_a_partial_under_any_name_counts_when_the_name_check_is_off(self):
        (self.output / "publisher-name.pdf.crd").write_bytes(b"x" * 4096)
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            result, _ = self._run(timeout=1, match_name=False)
        self.assertIsNone(result)
        self.assertTrue(any("停滞在 4096 字节" in line for line in logs.output), logs.output)


if __name__ == "__main__":
    unittest.main()

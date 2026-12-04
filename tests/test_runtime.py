"""限速器 `pace` 与共享状态。

`pace` 是所有站点请求之间的礼貌间隔——它坏掉的两种表现都不抛异常：一种是
**完全不限速**（把站点惹毛、招来 WAF），另一种是**多睡**（一次抓取从几分钟变成
几十分钟）。所以它值得直接测，而不是靠端到端跑出来「大概是对的」。

用假时钟而不是真 sleep：真 sleep 的测试要么很慢，要么只能断言「睡过了」。
"""

import threading
import unittest
from unittest import mock

import pytest
from patch_helpers import patched

from spider import academic_spider as spider
from spider import runtime


@pytest.fixture(autouse=True)
def _clean_pace_state():
    # _LAST_REQUEST_AT 是模块级共享状态，不清就会互相污染。
    runtime._LAST_REQUEST_AT.clear()
    yield
    runtime._LAST_REQUEST_AT.clear()


class _Clock:
    """可控时钟：monotonic 只在我们让它走的时候走。"""

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class PaceTests(unittest.TestCase):
    def _pace(self, clock, site="cnki"):
        with mock.patch.object(runtime.time, "monotonic", clock.monotonic), \
                mock.patch.object(runtime.time, "sleep", clock.sleep):
            runtime.pace(site)

    def test_a_zero_interval_disables_pacing_entirely(self):
        # 这是 --min-interval 0 的语义：连时钟都不该看一眼。
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 0):
            for _ in range(5):
                self._pace(clock)
        self.assertEqual(clock.slept, [])

    def test_a_negative_interval_also_disables_it(self):
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", -1):
            self._pace(clock)
        self.assertEqual(clock.slept, [])

    def test_the_first_request_to_a_site_does_not_wait(self):
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock)
        self.assertEqual(clock.slept, [])
        self.assertEqual(runtime._LAST_REQUEST_AT["cnki"], clock.now)

    def test_the_second_request_waits_out_the_interval(self):
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock)
            self._pace(clock)
        self.assertEqual(sum(clock.slept), 3.0)

    def test_a_request_that_already_waited_enough_does_not_sleep_again(self):
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock)
            clock.now += 10.0          # 别的活干了 10 秒
            self._pace(clock)
        self.assertEqual(clock.slept, [])

    def test_sites_do_not_pace_each_other(self):
        # 每个站点各记各的：抓 CNKI 不该拖慢万方。
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock, "cnki")
            self._pace(clock, "wanfang")
        self.assertEqual(clock.slept, [])

    def test_a_partial_wait_only_sleeps_the_remainder(self):
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock)
            clock.now += 1.0           # 已经过了 1 秒
            self._pace(clock)
        self.assertEqual(sum(clock.slept), 2.0)

    def test_a_single_sleep_is_capped_at_the_interval(self):
        # min(wait, SITE_MIN_INTERVAL) 是上界：wait 不该因为时钟异常而变得很大。
        clock = _Clock()
        with patched("SITE_MIN_INTERVAL", 3.0):
            runtime._LAST_REQUEST_AT["cnki"] = clock.now
            clock.now -= 100.0          # 时钟倒退，wait 变成 103
            runtime._LAST_REQUEST_AT["cnki"] = clock.now + 100.0
            self._pace(clock)
        self.assertTrue(all(s <= 3.0 for s in clock.slept), clock.slept)

    def test_it_does_not_hold_the_lock_while_sleeping(self):
        # 持锁睡觉会把并发抓取的其它线程一起冻住——那比不限速更糟。
        clock = _Clock()
        observed = []

        def watcher():
            got = runtime._PACE_LOCK.acquire(timeout=0.5)
            observed.append(got)
            if got:
                runtime._PACE_LOCK.release()

        with patched("SITE_MIN_INTERVAL", 3.0):
            self._pace(clock)

            real_sleep = clock.sleep

            def sleep_and_probe(seconds):
                thread = threading.Thread(target=watcher)
                thread.start()
                thread.join(timeout=1.0)
                real_sleep(seconds)

            with mock.patch.object(runtime.time, "monotonic", clock.monotonic), \
                    mock.patch.object(runtime.time, "sleep", sleep_and_probe):
                runtime.pace("cnki")
        self.assertEqual(observed, [True], "睡觉时锁应该是放开的")


class SharedStateTests(unittest.TestCase):
    """共享状态必须是**同一个对象**——拆包之后它住在 runtime 里。"""

    def test_the_download_lock_is_one_object_shared_by_every_layer(self):
        from spider import cnki, download, fallback

        self.assertIs(runtime._OUTPUT_DOWNLOAD_LOCK, download._OUTPUT_DOWNLOAD_LOCK)
        self.assertIs(runtime._OUTPUT_DOWNLOAD_LOCK, fallback._OUTPUT_DOWNLOAD_LOCK)
        self.assertIs(runtime._OUTPUT_DOWNLOAD_LOCK, cnki._OUTPUT_DOWNLOAD_LOCK)

    def test_the_download_lock_is_reentrant(self):
        # CNKI 路径已经在锁内，还会再走到 download_pdf——不重入就自己死锁。
        with runtime._OUTPUT_DOWNLOAD_LOCK:
            with runtime._OUTPUT_DOWNLOAD_LOCK:
                pass

    def test_the_claim_table_is_one_object_so_two_sites_do_not_double_download(self):
        from spider import runtime as rt

        rt._CLAIMED_TITLES.clear()
        try:
            self.assertTrue(spider._claim_title("Deep Learning"))
            # 同一篇、大小写与标点不同，算同一篇（用 safe_name 当键就会各认一次）。
            self.assertFalse(spider._claim_title("deep learning!"))
            self.assertEqual(len(rt._CLAIMED_TITLES), 1)
        finally:
            rt._CLAIMED_TITLES.clear()

    def test_an_empty_title_is_never_claimed(self):
        # 空标题共用一个占位键的话，第一篇会把后面所有空标题全挡住。
        from spider import runtime as rt

        rt._CLAIMED_TITLES.clear()
        try:
            self.assertTrue(spider._claim_title(""))
            self.assertTrue(spider._claim_title("   "))
            self.assertEqual(rt._CLAIMED_TITLES, set())
        finally:
            rt._CLAIMED_TITLES.clear()

    def test_the_throttle_memory_is_one_object_shared_with_the_api_layer(self):
        from spider import fallback as fb

        self.assertIs(runtime._THROTTLED_HOSTS, fb._THROTTLED_HOSTS)


if __name__ == "__main__":
    unittest.main()

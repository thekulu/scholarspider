"""API 腿的限流熔断。

「网络层失败要熔断，不能按论文重付时间」这条原则一直只应用在浏览器腿上
（`args.unreachable_sites`）。API 腿没有，于是同一个 429 在每一篇论文上重付一遍——
实测（真站点矩阵 2026-10-12）OpenAlex 全程 `Retry-After: 60`，每篇白等
`60+60+120 = 240` 秒：pubmed 275 秒、semantic-scholar 270 秒、researchgate 270 秒、
web-of-science 258 秒。

这个文件锁住三件事：
  1. 限流到放弃之后，**同一个主机**不再被请求；
  2. 别的 API 主机不受牵连（Crossref 好好的，不该因为 OpenAlex 被限流而停掉）；
  3. 非限流错误（500、连接失败）不该误触发熔断。
"""

import unittest
from unittest import mock

import pytest
import requests

from spider import fallback, runtime


class _Response:
    def __init__(self, status, headers=None, payload=None):
        self.status_code = status
        self.headers = headers or {}
        self._payload = payload or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class _Session:
    """按脚本回答的 session；每次 get 都记下来，用来断言「没有再请求」。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if callable(item):
            return item()
        return item


THROTTLED = "https://api.openalex.org/works"
OTHER = "https://api.crossref.org/works"


@pytest.fixture(autouse=True)
def _clear_throttle_memory():
    # 熔断记忆是模块级、跨用例共享的，不清就会互相污染。
    runtime._THROTTLED_HOSTS.clear()
    yield
    runtime._THROTTLED_HOSTS.clear()


class ThrottleBreakerTests(unittest.TestCase):
    def _throttled(self, status=429, attempts=4):
        """跑一次直到放弃；返回 (session, 抛出的异常)。"""
        response = _Response(status, {"Retry-After": "60"})
        session = _Session(response)
        with mock.patch.object(fallback.time, "sleep") as sleep:
            with self.assertRaises(requests.RequestException):
                fallback._api_get(session, THROTTLED, {}, attempts=attempts)
        return session, sleep

    def test_a_host_is_remembered_once_it_gives_up(self):
        self.assertNotIn("api.openalex.org", runtime._THROTTLED_HOSTS)
        self._throttled()
        self.assertIn("api.openalex.org", runtime._THROTTLED_HOSTS)

    def test_the_second_call_to_that_host_does_not_hit_the_network(self):
        # 这是省下 240 秒的那一步：后面的论文连请求都不发。
        self._throttled()
        session = _Session(_Response(429, {"Retry-After": "60"}))
        with mock.patch.object(fallback.time, "sleep") as sleep:
            with self.assertRaises(requests.RequestException):
                fallback._api_get(session, THROTTLED, {})
        self.assertEqual(session.calls, [])
        sleep.assert_not_called()

    def test_a_different_host_is_unaffected(self):
        # 熔断按主机记。Crossref 没被限流，就该照常工作。
        self._throttled()
        session = _Session(_Response(200, payload={"ok": True}))
        response = fallback._api_get(session, OTHER, {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(session.calls), 1)

    def test_a_transient_throttle_is_still_retried_within_the_budget(self):
        # 只有「用完次数还是 429」才熔断；中途恢复的照常返回。
        session = _Session(_Response(429, {"Retry-After": "3"}),
                           _Response(200, payload={"ok": True}))
        with mock.patch.object(fallback.time, "sleep") as sleep:
            response = fallback._api_get(session, THROTTLED, {}, attempts=4)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(session.calls), 2)
        sleep.assert_called_once_with(3.0)
        self.assertNotIn("api.openalex.org", runtime._THROTTLED_HOSTS)

    def test_a_server_error_is_not_treated_as_a_throttle(self):
        # 500 是站点故障，不是「别再来问了」；误熔断会把一次正常运行废掉。
        session = _Session(_Response(500))
        with self.assertRaises(requests.HTTPError):
            fallback._api_get(session, THROTTLED, {}, attempts=1)
        self.assertNotIn("api.openalex.org", runtime._THROTTLED_HOSTS)

    def test_a_connection_error_is_not_treated_as_a_throttle(self):
        session = _Session(lambda: (_ for _ in ()).throw(
            requests.ConnectionError("no route")))
        with self.assertRaises(requests.RequestException):
            with mock.patch.object(fallback.time, "sleep"):
                fallback._api_get(session, THROTTLED, {}, attempts=2)
        self.assertNotIn("api.openalex.org", runtime._THROTTLED_HOSTS)

    def test_503_trips_it_too(self):
        # 503 Service Unavailable 和 429 在代码里是同一族。
        response = _Response(503, {"Retry-After": "60"})
        session = _Session(response)
        with mock.patch.object(fallback.time, "sleep"):
            with self.assertRaises(requests.RequestException):
                fallback._api_get(session, THROTTLED, {}, attempts=2)
        self.assertIn("api.openalex.org", runtime._THROTTLED_HOSTS)

    def test_the_exhausted_call_still_raises_rather_than_returning_a_body(self):
        # 返回 None 会让调用方在下一次 `response.json()` 上炸 AttributeError，
        # 那是「静默变成另一个错误」。
        self._throttled()


class CallersSurviveTheBreakerTests(unittest.TestCase):
    """熔断抛的是 requests.RequestException，调用方本来就捕获它。"""

    def test_resolve_open_access_reports_no_copy_instead_of_raising(self):
        runtime._THROTTLED_HOSTS.add("api.openalex.org")
        with self.assertLogs("academic_spider", level="WARNING"):
            self.assertEqual(
                fallback.resolve_open_access("Deep Learning", "10.1/x", object()), "")

    def test_openalex_recover_reports_nothing_instead_of_raising(self):
        runtime._THROTTLED_HOSTS.add("api.openalex.org")
        # 这里记 INFO 不是 WARNING：熔断那一下已经由 _api_get 打过一次 WARNING，
        # 后续每篇再各打一条就成了刷屏。
        with self.assertLogs("academic_spider", level="INFO") as logs:
            self.assertIsNone(
                fallback.openalex_recover("Deep Learning", __import__("pathlib").Path("."),
                                          object()))
        self.assertTrue(any("OpenAlex 查询失败" in line for line in logs.output), logs.output)

    def test_crossref_is_asked_even_when_openalex_is_throttled(self):

        runtime._THROTTLED_HOSTS.add("api.openalex.org")
        session = _Session(_Response(200, payload={"message": {"title": ["Deep Learning"]}}))
        self.assertEqual(fallback._crossref_doi("Deep Learning", session), "")
        self.assertEqual([url for url in session.calls if "crossref" in url],
                         [url for url in session.calls if "crossref" in url][:1])
        self.assertTrue(session.calls)


if __name__ == "__main__":
    unittest.main()

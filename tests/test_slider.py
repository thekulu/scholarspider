"""滑块求解：图像定位、data URL 解码、本地 CTF 适配器。

这一层长期只有 30% 覆盖率，理由是「要真图跑 OpenCV，假 driver 喂不出有意义的响应」。
**这个理由对一半。** 需要真图的只有「从页面上取到那张图」那一步；拿到之后
`estimate_slider_offset` 就是一道纯数学题——给一张背景图和一个带 alpha 的拼图块，
问它在哪儿。用合成图完全能测，而且能测到「算错了」和「算不出来」的区别。

所以这里用合成场景：把一块图案贴进背景的已知位置，再让求解器去找它。
"""

import base64
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import numpy as np

from spider import slider

cv2 = slider.cv2


def _scene(height=180, width=420, piece=60, x=137, y=48):
    """造一张背景图和一块贴在 (x, y) 的拼图（带 alpha 通道）。"""
    rng = np.random.default_rng(20261012)
    background = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    patch = background[y:y + piece, x:x + piece].copy()
    piece_image = np.zeros((piece, piece, 4), dtype=np.uint8)
    piece_image[:, :, :3] = patch
    piece_image[:, :, 3] = 255
    return background, piece_image, x


def _data_url(array) -> str:
    ok, buffer = cv2.imencode(".png", array)
    assert ok
    return "data:image/png;base64," + base64.b64encode(buffer.tobytes()).decode("ascii")


@unittest.skipIf(cv2 is None or slider.np is None, "没装 OpenCV/numpy")
class DecodeDataImageTests(unittest.TestCase):
    def test_a_real_png_data_url_decodes_to_an_array(self):
        image = np.zeros((12, 20, 3), dtype=np.uint8)
        image[:, :] = (10, 20, 30)
        decoded = slider._decode_data_image(_data_url(image))
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded.shape, (12, 20, 3))

    def test_a_plain_url_is_not_a_data_url(self):
        self.assertIsNone(slider._decode_data_image("https://example.test/a.png"))

    def test_a_data_url_without_the_comma_is_refused(self):
        # 「有前缀」不等于「有载荷」；切不开就应该返回 None 而不是抛。
        self.assertIsNone(slider._decode_data_image("data:image/png;base64"))

    def test_broken_base64_is_refused_rather_than_raised(self):
        # binascii.Error 是 ValueError 的子类，所以这条走的是 except 分支。
        self.assertIsNone(slider._decode_data_image("data:image/png;base64,!!!!not base64!!!!"))

    def test_base64_that_is_not_an_image_is_refused(self):
        payload = base64.b64encode(b"this is not a picture").decode("ascii")
        self.assertIsNone(slider._decode_data_image(f"data:image/png;base64,{payload}"))

    def test_an_empty_string_is_refused(self):
        self.assertIsNone(slider._decode_data_image(""))


@unittest.skipIf(cv2 is None or slider.np is None, "没装 OpenCV/numpy")
class EstimateOffsetTests(unittest.TestCase):
    def test_it_finds_a_patch_at_a_known_horizontal_offset(self):
        # 这就是滑块要回答的唯一问题：拼图块在背景的第几列。
        background, piece_image, expected = _scene(x=137)
        found = slider.estimate_slider_offset(background, piece_image)
        self.assertIsNotNone(found)
        offset, score = found
        self.assertEqual(offset, expected)
        self.assertGreater(score, 0.99)

    def test_a_different_offset_is_found_at_that_offset(self):
        # 换一个位置，答案要跟着换——否则「找到了」可能只是碰巧。
        background, piece_image, expected = _scene(x=11, piece=48)
        offset, _ = slider.estimate_slider_offset(background, piece_image)
        self.assertEqual(offset, expected)

    def test_an_empty_alpha_mask_is_refused(self):
        # 全透明的块没有信息，匹配出来的位置是噪声。
        background, piece_image, _ = _scene()
        piece_image[:, :, 3] = 0
        self.assertIsNone(slider.estimate_slider_offset(background, piece_image))

    def test_a_nearly_empty_alpha_mask_is_refused(self):
        # 阈值是「非零像素 < 80」；79 个非零就该拒绝，81 个不该。
        background, piece_image, _ = _scene()
        piece_image[:, :, 3] = 0
        piece_image[:1, :79, 3] = 255
        self.assertIsNone(slider.estimate_slider_offset(background, piece_image))

    def test_a_piece_without_an_alpha_channel_is_refused(self):
        background, piece_image, _ = _scene()
        self.assertIsNone(slider.estimate_slider_offset(background, piece_image[:, :, :3]))

    def test_a_piece_larger_than_the_background_is_refused(self):
        background, _, _ = _scene(height=100, width=100, piece=40, x=10, y=10)
        big = np.zeros((160, 160, 4), dtype=np.uint8)
        big[:, :, 3] = 255
        self.assertIsNone(slider.estimate_slider_offset(background, big))

    def test_a_flat_background_is_refused(self):
        background, _, _ = _scene()
        self.assertIsNone(slider.estimate_slider_offset(None, background))
        self.assertIsNone(slider.estimate_slider_offset(background, None))

    def test_a_two_dimensional_background_is_refused(self):
        background, piece_image, _ = _scene()
        self.assertIsNone(slider.estimate_slider_offset(background[:, :, 0], piece_image))


class IsLocalLabUrlTests(unittest.TestCase):
    def test_localhost_and_loopback_are_accepted(self):
        for url in ("http://127.0.0.1:8000/lab", "https://localhost/lab",
                    "http://127.0.0.1/", "http://localhost:5000"):
            self.assertTrue(slider.is_local_lab_url(url), url)

    def test_anything_else_is_refused(self):
        # 这个适配器会替用户去解验证码，所以只能对着本机训练服务开。
        for url in ("http://example.com/", "https://kns.cnki.net/verify/",
                    "file:///etc/passwd", "http://127.0.0.1.evil.com/", ""):
            self.assertFalse(slider.is_local_lab_url(url), url)


class _Handle:
    def __init__(self, width=300):
        self.size = {"width": width, "height": 150}


class _Image:
    def __init__(self, src):
        self._src = src

    def get_attribute(self, name):
        return self._src if name == "src" else None


class _FakeDriver:
    """按选择器回答的假 driver；未知选择器直接报错，免得静默返回错东西。"""

    def __init__(self, *, url, background="", piece="", panel_width=300,
                 popup=True, refresh=False, verifybox_after=0, url_after=None,
                 succeed_on=1):
        self.current_url = url
        self._url_after = url_after
        self._succeed_on = succeed_on
        self._drags = 0
        self._panel_width = panel_width
        self._popup = popup
        self._refresh = refresh
        self._verifybox_checks = 0
        self._verifybox_after = verifybox_after
        self._images = {".verify-img-panel img": background,
                        ".verify-sub-block img": piece}
        self.clicks = []

    def find_elements(self, _by, selector):
        if selector == ".verifybox,.verify-img-panel,.verify-move-block":
            return [object()] if self._popup else []
        if selector in (".verify-img-panel img", ".verify-sub-block img", ".verify-move-block"):
            return [object()]
        if selector == ".verifybox":
            self._verifybox_checks += 1
            return [object()] if self._verifybox_checks <= self._verifybox_after else []
        if selector == ".verify-refresh":
            return [_RefreshButton(self.clicks)] if self._refresh else []
        raise AssertionError(f"没准备这个选择器: {selector}")

    def find_element(self, _by, selector):
        if selector in self._images:
            return _Image(self._images[selector])
        if selector == ".verify-img-panel":
            return _Handle(self._panel_width)
        if selector == ".verify-move-block":
            return _Handle()
        raise AssertionError(f"没准备这个选择器: {selector}")


class _RefreshButton:
    def __init__(self, log):
        self._log = log

    def click(self):
        self._log.append("refresh")


class _Action:
    """把 ActionChains 的动作记下来，最后一步把 URL 换掉（模拟验证通过）。"""

    def __init__(self, driver, moves):
        self._driver = driver
        self._moves = moves

    def move_to_element(self, _element):
        return self

    def click_and_hold(self):
        return self

    def move_by_offset(self, x, y):
        self._moves.append((x, y))
        return self

    def pause(self, _seconds):
        return self

    def release(self):
        return self

    def perform(self):
        self._driver._drags += 1
        if (self._driver._url_after is not None
                and self._driver._drags >= self._driver._succeed_on):
            self._driver.current_url = self._driver._url_after
        self._moves.append("performed")


class _Wait:
    """一击即中的 WebDriverWait 桩：调一次谓词，不通过就抛。"""

    def __init__(self, driver, timeout, poll_frequency=None):
        self._driver = driver

    def until(self, predicate):
        value = predicate(self._driver)
        if not value:
            raise TimeoutError("谓词没通过")
        return value


class SolveCnkiSliderTests(unittest.TestCase):
    """真拖一次是浏览器的事；这里测的是「决定拖多远、什么时候放弃」。"""

    def setUp(self):
        if cv2 is None or slider.np is None:
            self.skipTest("没装 OpenCV/numpy")
        self.background, self.piece_image, self.x = _scene()
        self.background_url = _data_url(self.background)
        self.piece_url = _data_url(self.piece_image)

    def _run(self, driver, **kwargs):
        moves = []
        with mock.patch.object(slider, "WebDriverWait", _Wait), \
                mock.patch.object(slider, "ActionChains",
                                  lambda d: _Action(d, moves)), \
                mock.patch.object(slider.time, "sleep"):
            result = slider.solve_cnki_slider(driver, **kwargs)
        return result, moves

    def test_a_non_cnki_host_is_left_alone(self):
        driver = _FakeDriver(url="https://example.test/verify/slider")
        result, moves = self._run(driver)
        self.assertFalse(result)
        self.assertEqual(moves, [])

    def test_a_cnki_page_that_is_not_a_verification_page_is_left_alone(self):
        driver = _FakeDriver(url="https://kns.cnki.net/kns8/defaultresult/index",
                             popup=False)
        result, _ = self._run(driver)
        self.assertFalse(result)

    def test_a_verify_url_without_the_popup_still_counts_as_a_challenge(self):
        # `/verify/` 在 URL 里就够——面板选择器改版时不该整条路失效。
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             popup=False, url_after="https://kns.cnki.net/kns8/result")
        result, _ = self._run(driver)
        self.assertTrue(result)

    def test_a_successful_drag_moves_by_the_measured_distance(self):
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             url_after="https://kns.cnki.net/kns8/result")
        result, moves = self._run(driver)
        self.assertTrue(result)
        # 分成六段缓动，横向位移之和必须正好等于测出来的距离。
        offsets = [dx for dx, _ in (m for m in moves if isinstance(m, tuple))]
        self.assertEqual(sum(offsets), self.x)
        self.assertIn("performed", moves)

    def test_a_low_confidence_match_is_refused_without_dragging(self):
        # 分数闸是「决策」，不是「图像算法」——所以在这里把估计值固定住。
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             url_after="https://kns.cnki.net/kns8/result")
        with mock.patch.object(slider, "estimate_slider_offset",
                               return_value=(123, 0.42)):
            with self.assertLogs("academic_spider", level="WARNING") as logs:
                result, moves = self._run(driver)
        self.assertFalse(result)
        self.assertEqual(moves, [])
        self.assertTrue(any("置信度不足" in line for line in logs.output), logs.output)

    def test_a_negative_offset_is_refused(self):
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             url_after="https://kns.cnki.net/kns8/result")
        with mock.patch.object(slider, "estimate_slider_offset",
                               return_value=(-5, 0.99)):
            result, moves = self._run(driver)
        self.assertFalse(result)
        self.assertEqual(moves, [])

    def test_a_distance_beyond_the_panel_is_refused(self):
        # 面板只有 40 宽而块的答案是 137：拖出去显然不对。
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             panel_width=40, url_after="https://kns.cnki.net/kns8/result")
        result, moves = self._run(driver)
        self.assertFalse(result)
        self.assertEqual(moves, [])

    def test_a_drag_that_does_not_clear_the_challenge_is_retried_once(self):
        # 第一次拖完 URL 没变、验证框还在 → 点刷新、重来；第二次才过。
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             refresh=True, verifybox_after=1, succeed_on=2,
                             url_after="https://kns.cnki.net/kns8/result")
        result, moves = self._run(driver, attempts=2)
        self.assertTrue(result)
        self.assertIn("refresh", driver.clicks)
        # 两次拖动，每次六段。
        self.assertEqual(len([m for m in moves if isinstance(m, tuple)]), 12)

    def test_it_gives_up_after_the_attempt_budget(self):
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url,
                             refresh=True, verifybox_after=99, succeed_on=99,
                             url_after=None)
        result, _ = self._run(driver, attempts=2)
        self.assertFalse(result)

    def test_a_driver_that_raises_while_reading_the_url_is_not_fatal(self):
        class Exploding(_FakeDriver):
            def __init__(self):
                super().__init__(url="https://kns.cnki.net/verify/index")

            @property
            def current_url(self):
                raise slider.WebDriverException("window closed")

            @current_url.setter
            def current_url(self, _value):
                pass

        result, _ = self._run(Exploding())
        self.assertFalse(result)

    def test_missing_opencv_says_so_instead_of_failing_silently(self):
        driver = _FakeDriver(url="https://kns.cnki.net/verify/index",
                             background=self.background_url, piece=self.piece_url)
        with mock.patch.object(slider, "cv2", None), \
                self.assertLogs("academic_spider", level="WARNING") as logs:
            self.assertFalse(slider.solve_cnki_slider(driver))
        self.assertTrue(any("未安装 OpenCV" in line for line in logs.output), logs.output)


class _LabHandler(BaseHTTPRequestHandler):
    challenge = {"seed": 7, "token": "t"}
    verify_ok = True
    seen = []

    def do_GET(self):  # noqa: N802 - http.server 的约定
        if self.path != "/api/challenge":
            self.send_error(404)
            return
        body = json.dumps(type(self).challenge).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        type(self).seen.append(payload)
        body = json.dumps({"ok": type(self).verify_ok}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SolveLocalLabTests(unittest.TestCase):
    """本地 CTF 适配器：只能对本机开，只在本机开。"""

    @classmethod
    def setUpClass(cls):
        cls._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _LabHandler)
        cls._thread = threading.Thread(target=cls._httpd.serve_forever, daemon=True)
        cls._thread.start()
        cls.base = f"http://127.0.0.1:{cls._httpd.server_port}/verify/slider"

    @classmethod
    def tearDownClass(cls):
        cls._httpd.shutdown()
        cls._httpd.server_close()

    def setUp(self):
        _LabHandler.seen = []
        _LabHandler.verify_ok = True
        _LabHandler.challenge = {"seed": 7, "token": "t"}

    def _fake_exercise(self, *, score=0.9, disagreement=3, x=120, scale=1.0):
        module = mock.MagicMock()
        module.make_scene.return_value = ("bg", "tpl", {})
        module.estimate_gap_multiscale.return_value = (x, score, scale)
        module.match_diagnostics.return_value = {"disagreement_px": disagreement}
        return module

    def test_a_remote_url_is_refused_loudly(self):
        # 静默返回 False 会让调用方以为「试过了、没成功」，实际一次都没发。
        with self.assertRaises(ValueError):
            slider.solve_local_lab("https://example.com/verify/slider")

    def test_a_good_estimate_is_posted_and_reported_ok(self):
        module = self._fake_exercise(x=137)
        with mock.patch.dict("sys.modules", {"ctf_lab.opencv_exercise": module}):
            self.assertTrue(slider.solve_local_lab(self.base))
        self.assertEqual(_LabHandler.seen[0]["distance"], 137)
        self.assertEqual(_LabHandler.seen[0]["token"], "t")
        self.assertEqual(len(_LabHandler.seen[0]["path"][-1]), 2)

    def test_a_server_that_says_no_is_reported_as_failure(self):
        _LabHandler.verify_ok = False
        module = self._fake_exercise()
        with mock.patch.dict("sys.modules", {"ctf_lab.opencv_exercise": module}):
            self.assertFalse(slider.solve_local_lab(self.base))

    def test_a_low_score_is_refused_before_posting(self):
        module = self._fake_exercise(score=0.2)
        with mock.patch.dict("sys.modules", {"ctf_lab.opencv_exercise": module}), \
                self.assertLogs("academic_spider", level="WARNING") as logs:
            self.assertFalse(slider.solve_local_lab(self.base))
        self.assertEqual(_LabHandler.seen, [])
        self.assertTrue(any("结果不可靠" in line for line in logs.output), logs.output)

    def test_candidates_that_disagree_too_much_are_refused(self):
        module = self._fake_exercise(disagreement=200)
        with mock.patch.dict("sys.modules", {"ctf_lab.opencv_exercise": module}), \
                self.assertLogs("academic_spider", level="WARNING"):
            self.assertFalse(slider.solve_local_lab(self.base))
        self.assertEqual(_LabHandler.seen, [])

    def test_a_service_that_is_not_listening_is_reported_not_raised(self):
        # 端口上没人也要返回 False，不能把一次抓取打断。
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            dead_port = probe.getsockname()[1]
        with self.assertLogs("academic_spider", level="WARNING") as logs:
            self.assertFalse(slider.solve_local_lab(f"http://127.0.0.1:{dead_port}/verify"))
        self.assertTrue(any("失败" in line for line in logs.output), logs.output)

    def test_a_service_that_returns_garbage_is_reported_not_raised(self):
        class Garbage(_LabHandler):
            def do_GET(self):  # noqa: N802
                body = b"not json"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Garbage)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with self.assertLogs("academic_spider", level="WARNING"):
                self.assertFalse(slider.solve_local_lab(
                    f"http://127.0.0.1:{httpd.server_port}/x"))
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_a_missing_ctf_lab_module_is_reported_not_raised(self):
        # ctf_lab 是仓库里另一摊东西，没装也该只是这一条路不可用。
        with mock.patch.dict("sys.modules", {"ctf_lab.opencv_exercise": None}), \
                self.assertLogs("academic_spider", level="WARNING"):
            self.assertFalse(slider.solve_local_lab(self.base))


if __name__ == "__main__":
    unittest.main()

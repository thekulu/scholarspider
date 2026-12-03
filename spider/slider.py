"""
slider 层。由拆包时从 academic_spider.py 切出，主程序再把名字导出。
"""
from __future__ import annotations

import base64
import json
import time
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

try:
    from selenium import webdriver
    from selenium.common.exceptions import (
        NoSuchWindowException,
        StaleElementReferenceException,
        TimeoutException,
        WebDriverException,
    )
    from selenium.webdriver.common.action_chains import ActionChains
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support.ui import WebDriverWait
except ImportError:  # pragma: no cover - 只在没装 selenium 的环境里走到
    class WebDriverException(Exception):  # type: ignore[no-redef]
        """占位：让 `except WebDriverException` 仍然是一句合法代码。"""

    By = Keys = ActionChains = WebDriverWait = None  # type: ignore[assignment]
    NoSuchWindowException = TimeoutException = WebDriverException  # type: ignore[assignment]
    StaleElementReferenceException = WebDriverException  # type: ignore[assignment]
    webdriver = None

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

from .util import LOG


def _decode_data_image(value: str):
    if cv2 is None or np is None or not value.startswith("data:image/") or "," not in value:
        return None
    try:
        raw = base64.b64decode(value.split(",", 1)[1])
        return cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except (ValueError, cv2.error):
        return None


def estimate_slider_offset(background, piece) -> tuple[int, float] | None:
    """Locate a CNKI puzzle piece using its alpha mask and OpenCV."""
    if cv2 is None or np is None or background is None or piece is None:
        return None
    if len(background.shape) != 3 or len(piece.shape) != 3 or piece.shape[2] != 4:
        return None
    if piece.shape[0] > background.shape[0] or piece.shape[1] > background.shape[1]:
        return None
    alpha = piece[:, :, 3]
    if int(np.count_nonzero(alpha)) < 80:
        return None
    template = piece[:, :, :3]
    try:
        scores = cv2.matchTemplate(background, template, cv2.TM_CCORR_NORMED, mask=alpha)
        _, score, _, location = cv2.minMaxLoc(scores)
    except cv2.error:
        return None
    return int(location[0]), float(score)


def is_local_lab_url(value: str) -> bool:
    """Allow the OpenCV adapter only for the local training service."""
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and parsed.hostname in {"127.0.0.1", "localhost"}


def solve_cnki_slider(driver, timeout: int = 12, attempts: int = 2) -> bool:
    """Solve CNKI's rendered block puzzle before falling back to manual input."""
    try:
        if (urlparse(driver.current_url).hostname or "").lower() != "kns.cnki.net":
            return False
    except WebDriverException:
        return False
    try:
        current = (driver.current_url or "").lower()
        popup_elements = driver.find_elements(By.CSS_SELECTOR, ".verifybox,.verify-img-panel,.verify-move-block")
        # Selenium returns a concrete list here.  Requiring that shape also
        # keeps test doubles and driver wrappers from turning every result
        # page into a false-positive verification prompt.
        popup = isinstance(popup_elements, (list, tuple)) and bool(popup_elements)
    except WebDriverException:
        return False
    if "/verify/" not in current and not popup:
        return False
    if cv2 is None or np is None:
        LOG.warning("未安装 OpenCV/numpy，无法自动处理 CNKI 滑块")
        return False

    for attempt in range(max(1, attempts)):
        try:
            WebDriverWait(driver, min(8, max(1, timeout)), poll_frequency=0.1).until(
                lambda d: d.find_elements(By.CSS_SELECTOR, ".verify-img-panel img")
                and d.find_elements(By.CSS_SELECTOR, ".verify-sub-block img")
                and d.find_elements(By.CSS_SELECTOR, ".verify-move-block")
            )
            background = _decode_data_image(
                driver.find_element(By.CSS_SELECTOR, ".verify-img-panel img").get_attribute("src") or ""
            )
            piece = _decode_data_image(
                driver.find_element(By.CSS_SELECTOR, ".verify-sub-block img").get_attribute("src") or ""
            )
            match = estimate_slider_offset(background, piece)
            if not match:
                return False
            distance, score = match
            panel_width = int(driver.find_element(By.CSS_SELECTOR, ".verify-img-panel").size["width"])
            piece_width = int(piece.shape[1])
            max_distance = max(0, panel_width - piece_width)
            if score < 0.70 or distance < 0 or distance > max_distance:
                LOG.warning("CNKI 滑块匹配置信度不足: x=%s score=%.3f", distance, score)
                return False

            handle = driver.find_element(By.CSS_SELECTOR, ".verify-move-block")
            action = ActionChains(driver).move_to_element(handle).click_and_hold()
            current = 0
            # A short eased path is more reliable than one large jump on the
            # site's pointer-event handler.
            for ratio in (0.12, 0.28, 0.46, 0.65, 0.82, 1.0):
                target = round(distance * ratio)
                action = action.move_by_offset(target - current, 0).pause(0.04)
                current = target
            action.release().perform()
            try:
                WebDriverWait(driver, 4, poll_frequency=0.1).until(
                    lambda d: "/verify/" not in (d.current_url or "").lower()
                    or not d.find_elements(By.CSS_SELECTOR, ".verifybox")
                )
                LOG.info("CNKI OpenCV 滑块验证完成: x=%s score=%.3f", distance, score)
                return True
            except Exception:
                LOG.warning("CNKI 滑块第 %s 次拖动未通过，刷新后重试", attempt + 1)
                refresh = driver.find_elements(By.CSS_SELECTOR, ".verify-refresh")
                if refresh:
                    refresh[0].click()
                    time.sleep(0.4)
        except (WebDriverException, AttributeError, TypeError, ValueError) as exc:
            LOG.debug("CNKI OpenCV 滑块尝试失败: %s", exc)
            return False
    return False


def solve_local_lab(template: str, timeout: int = 5) -> bool:
    """Run the OpenCV exercise against the local CTF service only."""
    if not is_local_lab_url(template):
        raise ValueError("OpenCV lab adapter only accepts localhost URLs")
    parsed = urlparse(template)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    try:
        with urlopen(f"{origin}/api/challenge", timeout=timeout) as response:
            challenge = json.load(response)
        from ctf_lab.opencv_exercise import estimate_gap_multiscale, make_scene, match_diagnostics

        background, template_image, _ = make_scene(int(challenge["seed"]))
        estimated_x, score, matched_scale = estimate_gap_multiscale(background, template_image)
        diagnostics = match_diagnostics(background, template_image, matched_scale)
        disagreement = int(diagnostics["disagreement_px"])
        if score < 0.65 or disagreement > 64:
            LOG.warning("本地 CTF OpenCV 结果不可靠: score=%.4f disagreement=%s", score, disagreement)
            return False
        attempt = {
            **challenge,
            "distance": estimated_x,
            "duration_ms": 850,
            "path": [[0, 0], [estimated_x * 0.3, 300], [estimated_x * 0.8, 650], [estimated_x, 850]],
        }
        request = Request(
            f"{origin}/api/verify",
            data=json.dumps(attempt).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=timeout) as response:
            result = json.load(response)
    except (OSError, URLError, ValueError, KeyError, ImportError) as exc:
        LOG.warning("本地 CTF OpenCV 实验失败: %s", exc)
        return False
    LOG.info("本地 CTF OpenCV 估计 x=%s，尺度=%.2f，匹配分数=%.4f，候选分歧=%s，服务端结果=%s", estimated_x, matched_scale, score, disagreement, result)
    return bool(result.get("ok"))

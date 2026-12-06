"""Start or reopen the local web app for the Windows executable."""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .server import (
    DEFAULT_PORT,
    DEFAULT_RUNS_DIR,
    NO_WINDOW,
    PORT_SCAN,
    ROOT,
    WEB_PROTOCOL_VERSION,
    open_page,
)

LOG_PATH = ROOT / "out" / "web-server.log"
LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_service(url: str):
    try:
        try:
            with LOCAL_HTTP.open(url + "api/launcher", timeout=0.4) as response:
                state = json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            with LOCAL_HTTP.open(url + "api/state", timeout=0.4) as response:
                state = json.load(response)
    except (OSError, ValueError):
        return None
    if isinstance(state, dict) and state.get("runs_dir") == str(DEFAULT_RUNS_DIR):
        return url, state
    return None


def _running_services():
    urls = [f"http://127.0.0.1:{port}/"
            for port in range(DEFAULT_PORT, DEFAULT_PORT + PORT_SCAN)]
    # On Windows an unused loopback port can consume the full connection
    # timeout. Probe together so empty ports do not delay opening the window.
    with ThreadPoolExecutor(max_workers=len(urls)) as workers:
        return [service for service in workers.map(_read_service, urls) if service]


def _reserve_page(url: str, window_id: str = "") -> bool:
    try:
        request = urllib.request.Request(
            url + "api/launcher/open",
            data=json.dumps({"page": window_id, "pid": os.getppid() if window_id else None}).encode(),
            headers={"Content-Type": "application/json"})
        with LOCAL_HTTP.open(request, timeout=0.4) as response:
            return json.load(response).get("ready") is True
    except (OSError, ValueError):
        return False


def _start(window_id: str = "") -> str:
    services = _running_services()
    for url, state in services:
        if state.get("web_protocol") == WEB_PROTOCOL_VERSION and state.get("close_with_page"):
            if _reserve_page(url, window_id):
                return url
    for url, state in services:
        if state.get("web_protocol") == WEB_PROTOCOL_VERSION:
            continue
        if state.get("running"):
            raise RuntimeError("旧版 ScholarSpider 正在检索，请等待完成后再打开新版。")
        request = urllib.request.Request(url + "api/shutdown", data=b"{}",
                                         headers={"Content-Type": "application/json"})
        with LOCAL_HTTP.open(request, timeout=2):
            pass
        deadline = time.monotonic() + 3
        while _read_service(url):
            if time.monotonic() >= deadline:
                raise RuntimeError("旧版 ScholarSpider 未退出。请在旧窗口退出后重试。")
            time.sleep(0.15)

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as log:
        log.write("\n===== 启动界面 =====\n")
        log.flush()
        process = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-u", "-m", "web.server", "--close-with-page"],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW,
        )
        deadline = time.monotonic() + 15
        while process.poll() is None and time.monotonic() < deadline:
            for url, state in _running_services():
                if (state.get("web_protocol") == WEB_PROTOCOL_VERSION
                        and state.get("close_with_page") and _reserve_page(url, window_id)):
                    return url
            time.sleep(0.2)
        if process.poll() is None:
            process.terminate()
            process.wait()
        raise RuntimeError("本地网页服务启动失败。")


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--native-window":
        try:
            print(_start(sys.argv[2]))
        except (OSError, RuntimeError) as exc:
            print(f"{exc}\n\n启动日志：{LOG_PATH}", file=sys.stderr)
            return 1
        return 0
    try:
        url = _start()
        for name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = os.environ.get(name)
            if base:
                edge = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
                if edge.is_file():
                    subprocess.Popen([str(edge), f"--app={url}"])
                    break
        else:
            open_page(url)
    except (ImportError, OSError, RuntimeError) as exc:
        ctypes.windll.user32.MessageBoxW(
            None, f"{exc}\n\n启动日志：{LOG_PATH}", "ScholarSpider", 0x10,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

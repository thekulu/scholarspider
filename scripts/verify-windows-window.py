"""Exercise the real Windows launcher, its WebView2 dialogs and page lifetime."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import requests
import websocket

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "out" / "web-runs"
ACTIVE = ROOT / "out" / "window-test-active"
POLL = 0.05


def wait_for(check, label, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := check():
            return value
        time.sleep(POLL)
    raise AssertionError(f"Timed out waiting for {label}")


def choose_port(candidates=(0,)):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        for port in candidates:
            try:
                listener.bind(("127.0.0.1", port))
            except OSError:
                continue
            return listener.getsockname()[1]
    raise AssertionError("No free loopback port for the window test")


def get_json(url):
    try:
        response = requests.get(url, timeout=0.6)
        return response.json() if response.ok else None
    except (requests.RequestException, ValueError):
        return None


def native_close(process):
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    @callback_type
    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid and user.IsWindowVisible(hwnd):
            return not user.PostMessageW(hwnd, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND / SC_CLOSE
        return True

    return not user.EnumWindows(visit, 0)


def evaluate(target, expression):
    with_connection = websocket.create_connection(target["webSocketDebuggerUrl"], timeout=2,
                                                   suppress_origin=True)
    try:
        with_connection.send(json.dumps({
            "id": 1, "method": "Runtime.evaluate",
            "params": {"expression": expression, "returnByValue": True},
        }))
        while True:
            message = json.loads(with_connection.recv())
            if message.get("id") == 1:
                return message.get("result", {}).get("result", {}).get("value")
    finally:
        with_connection.close()


def targets(port):
    candidates = get_json(f"http://127.0.0.1:{port}/json/list") or []
    return {target["id"]: target for target in candidates
            if target.get("type") == "page" and target.get("url", "").startswith("http://127.0.0.1:")}


def expect(target, expression, label):
    def check():
        try:
            return evaluate(target, expression)
        except (OSError, websocket.WebSocketException):
            return None

    return wait_for(check, label)


def launch(env):
    return subprocess.Popen([str(ROOT / "ScholarSpider.exe")], cwd=ROOT, env=env)


def start_fixture(port, processes):
    fixture = subprocess.Popen([sys.executable, "-B", str(Path(__file__)), "--fixture", str(port)],
                               cwd=ROOT, creationflags=subprocess.CREATE_NO_WINDOW)
    processes.append(fixture)
    endpoint = f"http://127.0.0.1:{port}/"

    def ready():
        assert fixture.poll() is None, "The window test service exited during startup"
        state = get_json(endpoint + "api/state") or {}
        return state.get("runs_dir") == str(RUNS) and state.get("close_with_page")

    wait_for(ready, "controlled search service")
    return fixture, endpoint


def verify():
    sys.path.insert(0, str(ROOT))
    from web import server

    # Use the upper end of the launcher range. Pages left on the default
    # address by other runs can reconnect and count as additional windows.
    service_port = choose_port(reversed(range(server.DEFAULT_PORT, server.DEFAULT_PORT + server.PORT_SCAN)))
    port = choose_port()
    env = {**os.environ, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={port}"}
    processes = []
    try:
        fixture, endpoint = start_fixture(service_port, processes)
        first = launch(env)
        processes.append(first)
        wait_for(lambda: native_close(first), "native close on the first visible window")
        initial = wait_for(lambda: targets(port), "first WebView2 page")
        target = next(iter(initial.values()))
        assert target["url"] == endpoint
        prompt = "document.querySelector('#close-page-dialog')?.open"
        confirm = (
            "document.querySelector('#close-page-dialog [value=close]')?.click(), true"
        )
        expect(target, prompt, "close dialog after immediate native close")
        expect(target, """
            document.querySelector('#skip-close-reminder').checked = true;
            document.querySelector('#close-page-dialog [value=cancel]').click(); true
        """, "cancel close with the checkbox selected")
        expect(target, f"!({prompt})", "close dialog dismissed")
        assert first.poll() is None
        assert not (ROOT / "out" / "skip-close-reminder").exists()
        print("Immediate native close prompts. Cancelling keeps the window and future reminder.", flush=True)

        expect(target, "setTimeout(() => location.reload(), 20), true", "reload requested")
        time.sleep(4)
        assert get_json(endpoint + "api/state") is not None
        expect(target, "Boolean(document.getElementById('search-btn'))", "page after reload")
        print("Reload keeps the local service running.", flush=True)

        second = launch(env)
        processes.append(second)
        wait_for(lambda: len(targets(port)) == 2, "two WebView2 windows")
        wait_for(lambda: native_close(first), "native close of first window")
        expect(target, prompt, "reminder again after cancellation")
        expect(target, confirm, "confirm first window close")
        assert first.wait(timeout=6) == 0
        time.sleep(4)
        assert second.poll() is None
        assert get_json(endpoint + "api/state") is not None
        second_target = next(iter(targets(port).values()))
        assert second_target["url"] == endpoint
        wait_for(lambda: native_close(second), "native close of last window")
        expect(second_target, prompt, "last window reminder")
        expect(second_target, confirm, "confirm last window close")
        assert second.wait(timeout=6) == 0
        assert fixture.wait(timeout=8) == 0
        print("Closing one window keeps the service. Closing the final window stops it.", flush=True)

        ACTIVE.unlink(missing_ok=True)
        fixture, endpoint = start_fixture(service_port, processes)
        third = launch(env)
        processes.append(third)
        last_target = next(iter(wait_for(lambda: targets(port), "WebView2 search fixture").values()))
        assert last_target["url"] == endpoint
        expect(last_target, """
            if (document.querySelector('#result-year-from option')) {
              for (const box of document.querySelectorAll('#source-picker input[data-source]')) {
                box.checked = box.dataset.source === 'arxiv';
              }
              document.getElementById('topic').value = 'ScholarSpider window verification';
              document.getElementById('search-btn').click();
              true;
            }
        """, "start a search from the Windows window")
        wait_for(ACTIVE.exists, "active search in the server")
        wait_for(lambda: native_close(third), "native close during search")
        expect(last_target, prompt, "reminder during search")
        expect(last_target, "document.querySelector('#skip-close-reminder').checked = true;" + confirm,
               "confirm close and save preference")
        assert third.wait(timeout=6) == 0
        assert fixture.wait(timeout=8) == 0
        assert (ROOT / "out" / "skip-close-reminder").exists()
        print("Closing the last window during a search stops the service and saves the confirmed choice.", flush=True)

        fixture, endpoint = start_fixture(service_port, processes)
        fourth = launch(env)
        processes.append(fourth)
        target = next(iter(wait_for(lambda: targets(port), "WebView2 page after reopening").values()))
        assert target["url"] == endpoint
        expect(target, "document.getElementById('restore-close-reminder')?.hidden === false",
               "saved reminder preference")
        wait_for(lambda: native_close(fourth), "native close with the reminder disabled")
        assert fourth.wait(timeout=6) == 0
        assert fixture.wait(timeout=8) == 0
        print("The next window closes without a reminder after the choice was confirmed.", flush=True)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=6)


def serve_fixture(port):
    sys.path.insert(0, str(ROOT))
    from web import server

    original = server._source_rows

    def source_rows(source, query):
        if source == "arxiv" and query == "ScholarSpider window verification":
            ACTIVE.touch()
            server._topic_pause(35)
            return []
        return original(source, query)

    server._source_rows = source_rows
    return server.main(["--port", port, "--close-with-page"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--fixture":
        raise SystemExit(serve_fixture(sys.argv[2]))
    verify()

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
from tempfile import TemporaryDirectory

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


def visible_window(process):
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    hwnd_found = None

    @callback_type
    def visit(hwnd, _):
        nonlocal hwnd_found
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid and user.IsWindowVisible(hwnd):
            hwnd_found = hwnd
            return False
        return True

    user.EnumWindows(visit, 0)
    return hwnd_found


def native_close(process):
    user = ctypes.windll.user32
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    hwnd = visible_window(process)
    return hwnd and user.PostMessageW(hwnd, 0x0112, 0xF060, 0)  # WM_SYSCOMMAND / SC_CLOSE


def window_diagnostics(process):
    user = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.EnumChildWindows.argtypes = (wintypes.HWND, callback_type, wintypes.LPARAM)
    messages = []

    @callback_type
    def read_text(hwnd, _):
        caption = ctypes.create_unicode_buffer(1024)
        if user.GetWindowTextW(hwnd, caption, len(caption)):
            messages.append(caption.value)
        return True

    @callback_type
    def visit(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        name = ctypes.create_unicode_buffer(64)
        if pid.value == process.pid and user.GetClassNameW(hwnd, name, len(name)):
            if name.value == '#32770':
                user.EnumChildWindows(hwnd, read_text, 0)
        return True

    user.EnumWindows(visit, 0)
    return messages


def minimize(process):
    user = ctypes.windll.user32
    user.ShowWindowAsync.argtypes = (wintypes.HWND, ctypes.c_int)
    user.IsIconic.argtypes = (wintypes.HWND,)
    hwnd = wait_for(lambda: visible_window(process), "window to minimize")
    assert user.ShowWindowAsync(hwnd, 6)  # SW_MINIMIZE
    wait_for(lambda: user.IsIconic(hwnd), "minimized window")
    return hwnd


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


def start_fixture(port, processes, *, without_page_script=False):
    args = [sys.executable, "-B", str(Path(__file__)), "--fixture", str(port)]
    if without_page_script:
        args.append("--without-page-script")
    fixture = subprocess.Popen(args,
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
    # WebView2 shares one browser process per profile. The basic launcher check
    # uses the default profile without a debugging port.
    profile = TemporaryDirectory(prefix="ScholarSpider-window-", ignore_cleanup_errors=True)
    env = {**os.environ, "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={port} --disable-gpu",
           "WEBVIEW2_USER_DATA_FOLDER": profile.name}
    processes = []
    try:
        fixture, endpoint = start_fixture(service_port, processes)
        first = launch(env)
        processes.append(first)
        hwnd = wait_for(lambda: visible_window(first), "first visible window")
        ctypes.windll.user32.IsZoomed.argtypes = (wintypes.HWND,)
        assert ctypes.windll.user32.IsZoomed(hwnd), "The launcher window must start maximized"
        print("The native window starts maximized.", flush=True)
        wait_for(lambda: native_close(first), "native close on the first visible window")
        try:
            initial = wait_for(lambda: targets(port), "first WebView2 page")
        except AssertionError as error:
            debugging = get_json(f"http://127.0.0.1:{port}/json/version") is not None
            service = get_json(endpoint + "api/state") is not None
            raise AssertionError(
                f"{error} (launcher exit code: {first.poll()}, "
                f"debugging endpoint reachable: {debugging}, local service reachable: {service}, "
                f"launcher dialogs: {window_diagnostics(first)})"
            ) from error
        target = next(iter(initial.values()))
        assert target["url"] == endpoint
        prompt = "document.querySelector('#close-page-dialog')?.open"
        confirm = (
            "document.querySelector('#close-page-dialog [value=close]')?.click(), true"
        )
        expect(target, prompt, "close dialog after immediate native close")
        time.sleep(4.25)
        assert evaluate(target, prompt) and first.poll() is None, "The dialog must wait for a choice"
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
        hwnd = minimize(first)
        wait_for(lambda: native_close(first), "taskbar-style close of the minimized window")
        expect(target, prompt, "reminder after closing the minimized window")
        assert not ctypes.windll.user32.IsIconic(hwnd), "The reminder window must be restored"
        print("A taskbar-style close restores the minimized window and shows its reminder.", flush=True)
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
        minimize(fourth)
        wait_for(lambda: native_close(fourth), "taskbar-style close with the reminder disabled")
        assert fourth.wait(timeout=6) == 0
        assert fixture.wait(timeout=8) == 0
        print("With the reminder disabled, a minimized window closes directly.", flush=True)

        (ROOT / "out" / "skip-close-reminder").unlink()
        fixture, endpoint = start_fixture(service_port, processes, without_page_script=True)
        fifth = launch(env)
        processes.append(fifth)
        target = next(iter(wait_for(lambda: targets(port), "WebView2 page with missing script").values()))
        assert target["url"] == endpoint
        expect(target, "document.readyState === 'complete' && !!document.getElementById('close-page-dialog')",
               "window finished loading without the close dialog script")
        wait_for(lambda: native_close(fifth), "native close without a working page")
        assert fifth.wait(timeout=7) == 0
        assert fixture.wait(timeout=8) == 0
        print("A window whose page cannot show the reminder closes and releases the service.", flush=True)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=6)
        profile.cleanup()


def serve_fixture(port, without_page_script=False):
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
    if without_page_script:
        serve_static = server.Handler._static

        def omit_page_script(handler, path):
            if path == "/js/main.js":
                return handler._error(503, "Page script unavailable")
            return serve_static(handler, path)

        server.Handler._static = omit_page_script
    return server.main(["--port", port, "--close-with-page"])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--fixture":
        raise SystemExit(serve_fixture(sys.argv[2], "--without-page-script" in sys.argv[3:]))
    verify()

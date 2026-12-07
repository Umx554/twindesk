"""Live test of the real Windows platform (hook, SendInput, clipboard, tray) against a simulated
Linux peer in the same process. Moves the cursor briefly and uses the clipboard (restored after).
Run: py tests/test_windows_live.py"""
from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

os.environ["TWINDESK_ACCEPT_INJECTED"] = "1"  # let the hook see the test's synthetic mouse moves
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from twindesk import config as C  # noqa: E402
from twindesk.core import LOCAL, RECEIVING, SENDING, Core  # noqa: E402
from twindesk.net import Link  # noqa: E402
from twindesk.platform_null import NullPlatform  # noqa: E402
from twindesk.platform_win import (INPUT, MOUSEEVENTF_MOVE, MOUSEINPUT, GetCursorPos, SendInput,  # noqa: E402
                                 SetCursorPos, WindowsPlatform, virtual_bounds)
from ctypes import wintypes as wt  # noqa: E402


def ps(cmd: str) -> str:
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                          timeout=20).stdout.strip()


def wait(cond, what, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for: {what}")


def move(dx, dy):
    inp = INPUT(type=0)
    inp.u.mi = MOUSEINPUT(dx, dy, 0, MOUSEEVENTF_MOVE, 0, 0)
    SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def main():
    saved_clip = ps("Get-Clipboard -Raw")
    key = C.generate_key()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    tmp = tempfile.mkdtemp(prefix="twindesk-live-")
    lin_cfg = C.Config(key=key, name="fake-linux", listen=f"127.0.0.1:{port}", peer_side="left",
                       incoming_dir=os.path.join(tmp, "in-linux"), platform="null", enabled_on_start=True)
    win_cfg = C.Config(key=key, name="windows", connect=f"127.0.0.1:{port}", peer_side="right",
                       incoming_dir=os.path.join(tmp, "in-windows"), hide_cursor=False, path=os.path.join(tmp, "c.toml"), enabled_on_start=True)

    lp = NullPlatform(lin_cfg)
    lin = Core(lin_cfg, lp)
    lin.link = Link(lin_cfg, C.psk_from_key(key), lin.make_hello, lin.post, lin.inbox.handle)
    lp.start(lin)
    lin.link.start()
    threading.Thread(target=lin.run, daemon=True).start()

    wp = WindowsPlatform(win_cfg)
    win = Core(win_cfg, wp)
    win.link = Link(win_cfg, C.psk_from_key(key), win.make_hello, win.post, win.inbox.handle)
    wp.start(win)
    win.link.start()
    threading.Thread(target=win.run, daemon=True).start()
    try:
        wait(lambda: win.session and lin.session and win.session.bulk, "connection")
        print("ok  real Windows agent connected (tray icon, hook, hotkey, clipboard listener up)")

        # ---- mouse: right edge -> other machine -> back ----
        b = virtual_bounds()
        mid = (b[1] + b[3]) // 2
        SetCursorPos(b[2] - 40, mid)
        time.sleep(0.1)
        for _ in range(8):
            move(15, 0)
            time.sleep(0.02)
        wait(lambda: win.mode == SENDING and lin.mode == RECEIVING, "capture at right edge")
        enter = [e for e in lp.injector.events if e[0] == "enter"][0]
        assert abs(enter[1] - 0.5) < 0.05, enter
        lp.injector.events.clear()
        for _ in range(5):
            move(0, 10)
            time.sleep(0.02)
        wait(lambda: any(e[0] == "motion" and e[2] > 0 for e in lp.injector.events), "motion forwarded")
        pt = wt.POINT()
        GetCursorPos(ctypes.byref(pt))
        assert abs(pt.x - wp.shell.park[0]) <= 2, "Windows cursor should stay parked while captured"
        print(f"ok  hook captured the mouse at the right edge (y={enter[1]:.2f}) and forwards motion")

        lp.injector.leave_next = True  # fake Linux: cursor reached its left edge at 75% height
        move(-10, 0)
        wait(lambda: win.mode == LOCAL, "release")
        GetCursorPos(ctypes.byref(pt))
        exp_y = b[1] + 0.75 * (b[3] - b[1] - 1)
        assert pt.x == b[2] - 3 and abs(pt.y - exp_y) <= 1, (pt.x, pt.y, b)
        print("ok  mouse handed back; cursor placed at the right edge at 75% height")

        # ---- clipboard text ----
        ps("Set-Clipboard -Value 'copied on windows ✓'")
        wait(lambda: "copied on windows ✓" in lp.clipboard.texts, "windows text -> linux")
        lp.clipboard.trigger("text", "line1\nline2 from linux")
        wait(lambda: ps('(Get-Clipboard -Raw) -ceq "line1`r`nline2 from linux"') == "True",
             "linux text -> windows clipboard (with Windows line endings)")
        time.sleep(0.4)
        assert lp.clipboard.texts.count("line1\nline2 from linux") == 0, "echo loop!"
        print("ok  text copy works both ways with the real Windows clipboard (no echo loop)")

        # ---- files ----
        src = os.path.join(tmp, "linux-files")
        os.makedirs(os.path.join(src, "Photos"))
        with open(os.path.join(src, "Photos", "a.jpg"), "wb") as f:
            f.write(os.urandom(200_000))
        lp.clipboard.trigger("files", [os.path.join(src, "Photos")])
        wait(lambda: ps("(Get-Clipboard -Format FileDropList | ForEach-Object { [string]$_ }) -join ';'").endswith("Photos"),
             "files on windows clipboard", timeout=10)
        drop = ps("(Get-Clipboard -Format FileDropList | ForEach-Object { [string]$_ }) -join ';'")
        assert os.path.getsize(os.path.join(drop, "a.jpg")) == 200_000
        print(f"ok  files from Linux are on the Windows clipboard, ready for Ctrl+V in Explorer\n    ({drop})")

        win_file = os.path.join(tmp, "report.txt")
        with open(win_file, "w") as f:
            f.write("from windows")
        ps(f"Set-Clipboard -Path '{win_file}'")
        wait(lambda: lp.clipboard.files, "windows files -> linux", timeout=10)
        with open(lp.clipboard.files[0][0]) as f:
            assert f.read() == "from windows"
        print("ok  files copied in Explorer arrive on the other machine")
    finally:
        win.shutdown()
        wp.stop()
        lin.shutdown()
        if saved_clip:
            subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ($input -join \"`n\")"],
                           input=saved_clip, text=True, timeout=20)
    print("\nALL WINDOWS LIVE TESTS PASSED")


if __name__ == "__main__":
    main()

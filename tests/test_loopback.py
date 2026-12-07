"""End-to-end test of networking, crypto, mouse hand-off, clipboard, files and on/off,
with both machines simulated in one process (platform = null). Run: py tests/test_loopback.py"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from twindesk import config as C  # noqa: E402
from twindesk import protocol as P  # noqa: E402
from twindesk.core import LOCAL, RECEIVING, SENDING, Core  # noqa: E402
from twindesk.net import Link  # noqa: E402
from twindesk.platform_null import NullPlatform  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(cond, what, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for: {what}")


def make(cfg):
    plat = NullPlatform(cfg)
    core = Core(cfg, plat)
    link = Link(cfg, C.psk_from_key(cfg.key), core.make_hello, core.post, core.inbox.handle)
    core.link = link
    plat.start(core)
    link.start()
    threading.Thread(target=core.run, daemon=True).start()
    return core, plat


def main() -> None:
    key = C.generate_key()
    port = free_port()
    tmp = tempfile.mkdtemp(prefix="twindesk-test-")
    lin_cfg = C.Config(key=key, name="linux", listen=f"127.0.0.1:{port}", peer_side="left",
                       incoming_dir=os.path.join(tmp, "in-linux"), platform="null", enabled_on_start=True)
    win_cfg = C.Config(key=key, name="windows", connect=f"127.0.0.1:{port}", peer_side="right",
                       incoming_dir=os.path.join(tmp, "in-windows"), platform="null", enabled_on_start=True)
    lin, lp = make(lin_cfg)
    win, wp = make(win_cfg)
    wait(lambda: lin.session and win.session and win.session.bulk and lin.session.bulk, "connection")
    print("ok  connected + encrypted handshake (input and bulk channels)")
    wait(lambda: win.session.udp_ok() and lin.session.udp_ok(), "UDP fast path up")
    print("ok  encrypted UDP fast path is up in both directions")

    # Mouse: Windows hits its right edge -> Linux gets the cursor.
    wp.capture.edge(0.3)
    wait(lambda: win.mode == SENDING and lin.mode == RECEIVING, "enter")
    assert ("enter", 0.3) in lp.injector.events
    for _ in range(5):
        win.post(("motion", 4, -1))
    win.post(("button", P.BTN_LEFT, True))
    win.post(("button", P.BTN_LEFT, False))
    win.post(("wheel", 120, 0))
    wait(lambda: ("wheel", 120, 0) in lp.injector.events, "wheel")
    moves = [e for e in lp.injector.events if e[0] == "motion"]
    assert sum(e[1] for e in moves) == 20 and sum(e[2] for e in moves) == -5, moves
    assert ("button", P.BTN_LEFT, True) in lp.injector.events
    print("ok  mouse crosses to the other machine; motion, clicks and wheel arrive")

    # Motion travels over UDP; if UDP goes quiet it falls back to TCP and still arrives.
    sent = []
    real_send_udp = win.session.send_udp
    win.session.send_udp = lambda frame: sent.append(frame) or real_send_udp(frame)
    before = len([e for e in lp.injector.events if e[0] == "motion"])
    win.post(("motion", 2, 0))
    wait(lambda: len([e for e in lp.injector.events if e[0] == "motion"]) > before, "udp motion")
    assert any(f[0] == P.MOTION for f in sent), "motion should use the UDP fast path"
    win.session.send_udp = lambda frame: False  # UDP blocked from now on
    win.session.udp_rx_last = 0.0
    lin.session.udp_rx_last = 0.0
    before = len([e for e in lp.injector.events if e[0] == "motion"])
    win.post(("motion", 1, 0))
    wait(lambda: len([e for e in lp.injector.events if e[0] == "motion"]) > before, "tcp fallback motion")
    win.session.send_udp = real_send_udp
    print("ok  motion uses UDP, and falls back to TCP when UDP stops getting through")

    # Linux cursor reaches its left edge -> back to Windows at the same height.
    lp.injector.leave_next = True
    win.post(("motion", -3, 0))
    wait(lambda: win.mode == LOCAL and lin.mode == LOCAL, "leave")
    assert wp.capture.released == [0.75], wp.capture.released
    print("ok  cursor returns, Windows releases the mouse at the matching position")

    # Clipboard text both ways.
    wp.clipboard.trigger("text", "hello from windows ✓")
    wait(lambda: lp.clipboard.texts == ["hello from windows ✓"], "text to linux")
    lp.clipboard.trigger("text", "hello from linux")
    wait(lambda: wp.clipboard.texts == ["hello from linux"], "text to windows")
    print("ok  copied text syncs both ways")

    # Pictures both ways, kept in the history, and copy-from-history re-sends them.
    import struct
    import zlib

    def png(w, h):
        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
        raw = b"".join(b"\0" + b"\x80\x40\x20" * w for _ in range(h))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))

    pic_w, pic_l = png(64, 48), png(5, 7)
    wp.clipboard.trigger("image", ("image/png", pic_w))
    wait(lambda: lp.clipboard.images == [("image/png", pic_w)], "image to linux")
    lp.clipboard.trigger("image", ("image/png", pic_l))
    wait(lambda: wp.clipboard.images == [("image/png", pic_l)], "image to windows")
    import json as _json
    import queue as _queue
    rq = _queue.Queue()
    win.post(("control", "state", rq))
    top = _json.loads(rq.get(timeout=3))["history"][0]
    assert top["kind"] == "image" and (top["w"], top["h"]) == (5, 7) and top["from"] == "linux", top
    win.post(("control", "copy 1", rq))
    assert rq.get(timeout=3) == "ok"
    wait(lambda: len(lp.clipboard.images) == 2 and lp.clipboard.images[-1][1] == pic_w, "history image resent")
    n_lin, n_win = len(lp.clipboard.images), len(wp.clipboard.images)
    wp.clipboard.trigger("image", ("image/png", pic_w))  # the same copy announced again (or an echo)
    lp.clipboard.trigger("image", ("image/png", pic_w))
    time.sleep(0.5)
    assert (len(lp.clipboard.images), len(wp.clipboard.images)) == (n_lin, n_win), "repeats and echoes must not bounce"
    print("ok  copied pictures sync both ways, show in the history, and copy again from it")

    # Files + folders.
    src = os.path.join(tmp, "src")
    os.makedirs(os.path.join(src, "Folder", "sub", "empty"))
    big = os.urandom(3 * 1024 * 1024 + 123)
    with open(os.path.join(src, "Folder", "sub", "big.bin"), "wb") as f:
        f.write(big)
    with open(os.path.join(src, "Folder", "note.txt"), "w") as f:
        f.write("note")
    open(os.path.join(src, "Folder", "zero.txt"), "w").close()
    with open(os.path.join(src, "single.txt"), "w") as f:
        f.write("single")
    wp.clipboard.trigger("files", [os.path.join(src, "Folder"), os.path.join(src, "single.txt")])
    wait(lambda: lp.clipboard.files, "files to linux", timeout=15)
    got = lp.clipboard.files[0]
    assert [os.path.basename(p) for p in got] == ["Folder", "single.txt"], got
    folder = got[0]
    with open(os.path.join(folder, "sub", "big.bin"), "rb") as f:
        assert f.read() == big
    with open(os.path.join(folder, "note.txt")) as f:
        assert f.read() == "note"
    assert os.path.getsize(os.path.join(folder, "zero.txt")) == 0
    assert os.path.isdir(os.path.join(folder, "sub", "empty"))
    print("ok  copied files/folders (3 MB, nested, empty dir, empty file) arrive and land on the clipboard")

    # Malicious path from a (paired) peer must stay inside the incoming folder.
    lin.inbox.handle(None, P.FILES_BEGIN, {"id": 7, "roots": ["../../evil"], "total": 1,
                                           "entries": [{"p": "../../evil", "s": 1, "d": False}]})
    lin.inbox.handle(None, P.FILE_CHUNK, (7, 0, b"x"))
    lin.inbox.handle(None, P.FILES_END, (7,))
    assert not os.path.exists(os.path.join(tmp, "evil")) and not os.path.exists(os.path.join(tmp, "in-linux", "..", "evil"))
    print("ok  path traversal from the peer is neutralised")

    # Two-key switch: either side OFF stops sharing; both must be ON to share again.
    import json
    import queue as _q
    reply = _q.Queue()

    def ctl(core, cmd):
        core.post(("control", cmd, reply))
        return reply.get(timeout=3)

    assert ctl(win, "off").startswith("TwinDesk OFF")
    wait(lambda: not lin.peer_enabled and not lin.sharing, "peer sees off")
    assert lin.enabled, "switching off one side must not flip the other side's own switch"
    assert not win.crossing_allowed()
    lp.clipboard.trigger("text", "should not arrive")
    time.sleep(0.3)
    assert "should not arrive" not in wp.clipboard.texts
    ctl(lin, "off")
    ctl(win, "on")
    wait(lambda: lin.peer_enabled, "peer sees on")
    assert not win.sharing and not win.crossing_allowed(), "one side ON alone must not share"
    lp.clipboard.trigger("text", "still should not arrive")
    time.sleep(0.3)
    assert "still should not arrive" not in wp.clipboard.texts
    ctl(lin, "on")
    wait(lambda: win.sharing and lin.sharing and win.crossing_allowed(), "both on")
    print("ok  both machines must be switched ON to share; OFF on either side stops it")

    # Clipboard history + copy from history (also reaches the other machine).
    st = json.loads(ctl(lin, "state"))
    assert st["sharing"] and st["peer"] == "windows", st
    texts = [h.get("text") for h in st["history"] if h["kind"] == "text"]
    assert texts[:3] == ["still should not arrive", "should not arrive", "hello from linux"], texts
    assert any(h["kind"] == "files" and h["count"] == 2 and h["from"] == "windows" for h in st["history"]), st["history"]
    idx = next(i for i, h in enumerate(st["history"]) if h.get("text") == "hello from linux")
    assert ctl(lin, f"copy {idx}") == "ok"
    wait(lambda: wp.clipboard.texts[-1:] == ["hello from linux"] and len(wp.clipboard.texts) >= 2, "history copy synced")
    st2 = json.loads(ctl(lin, "state"))
    assert st2["history"][0].get("text") == "hello from linux" and st2["seq"] > st["seq"]
    assert ctl(lin, "copy 99").startswith("error")
    assert ctl(lin, "forget 0") == "ok" and ctl(lin, "clear") == "ok"
    assert json.loads(ctl(lin, "state"))["history"] == []
    print("ok  clipboard history: local + received text and files, copy-from-history syncs, forget/clear")

    # Wrong key is rejected.
    bad_cfg = C.Config(key=C.generate_key(), name="intruder", connect=f"127.0.0.1:{port}", peer_side="right",
                       incoming_dir=os.path.join(tmp, "x"), platform="null", enabled_on_start=True)
    bad, _ = make(bad_cfg)
    time.sleep(1.0)
    assert bad.session is None and lin.session is not None and lin.session.name == "windows"
    bad.link.stop()
    print("ok  a machine with a different pairing key cannot connect")

    # A Wi-Fi stall while the mouse is on the other machine: mouse comes back, connection stays.
    wp.capture.edge(0.4)
    wait(lambda: win.mode == SENDING, "enter for stall")
    sess = win.session
    win.post(("stalled", sess))
    wait(lambda: win.mode == LOCAL, "release on stall")
    assert wp.capture.released[-1] == 0.4 and win.session is sess
    lin.post(("stalled", lin.session))
    wait(lambda: lin.mode == LOCAL, "linux leaves receiving on stall")
    print("ok  a stalled link returns the mouse but keeps the connection")

    # Losing the connection while the mouse is on the other machine gives it back.
    wp.capture.edge(0.5)
    wait(lambda: win.mode == SENDING, "enter again")
    lin.link.stop()
    wait(lambda: win.mode == LOCAL and win.session is None, "release on disconnect")
    assert wp.capture.released[-1] == 0.5
    print("ok  if the connection drops, the mouse is released back to Windows")

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()

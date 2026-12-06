"""Linux / Hyprland (Wayland): virtual mouse via /dev/uinput, cursor position via Hyprland IPC,
clipboard via wl-clipboard (wl-paste --watch / wl-copy).

v1: this machine RECEIVES the mouse (the Bluetooth mouse is paired to Windows). Capturing a
mouse that is paired to Linux is planned for a later version.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import quote, unquote, urlparse

from . import protocol as P
from .geometry import at_edge, edge_fraction, entry_point, toward
from .log import log

VIRTUAL_MOUSE_NAME = "twindesk-virtual-mouse"


# ---- Hyprland IPC ---------------------------------------------------------------------------
class HyprIPC:
    def __init__(self):
        self.path = self._find()
        self.lua = None  # Hyprland >= 0.55 takes Lua dispatchers; None = not detected yet

    @staticmethod
    def _find():
        rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        sig = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
        cands = []
        if sig:
            cands += [os.path.join(rt, "hypr", sig, ".socket.sock"), os.path.join("/tmp/hypr", sig, ".socket.sock")]
        found = glob.glob(os.path.join(rt, "hypr", "*", ".socket.sock")) + glob.glob("/tmp/hypr/*/.socket.sock")
        found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        for p in cands + found:
            if os.path.exists(p):
                return p
        return None

    def request(self, cmd: str) -> bytes:
        for attempt in (0, 1):
            if not self.path:
                self.path = self._find()
                if not self.path:
                    raise RuntimeError("Hyprland IPC socket not found (is Hyprland running?)")
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(1.0)
                    s.connect(self.path)
                    s.sendall(cmd.encode())
                    chunks = []
                    while True:
                        b = s.recv(65536)
                        if not b:
                            break
                        chunks.append(b)
                return b"".join(chunks)
            except OSError:
                if attempt:
                    raise
                self.path = None  # Hyprland may have restarted; look again
        raise RuntimeError("unreachable")

    def cursor(self):
        d = json.loads(self.request("j/cursorpos"))
        return float(d["x"]), float(d["y"])

    def monitors(self) -> list:
        return json.loads(self.request("j/monitors"))

    def move_cursor(self, x: float, y: float) -> None:
        x, y = int(round(x)), int(round(y))
        if self.lua is not False:
            reply = self.request(f"/dispatch hl.dsp.cursor.move({{x={x},y={y}}})").strip()
            if reply == b"ok":
                if self.lua is None:
                    log.info("Hyprland IPC: using Lua dispatchers")
                self.lua = True
                return
            if self.lua:
                log.warning("Hyprland cursor move failed: %s", reply[:200].decode(errors="replace"))
                return
            self.lua = False  # older Hyprland: classic dispatcher syntax
            log.info("Hyprland IPC: using classic dispatchers")
        self.request(f"/dispatch movecursor {x} {y}")


def desktop_bounds(monitors: list):
    x0s, y0s, x1s, y1s = [], [], [], []
    for m in monitors:
        if m.get("disabled"):
            continue
        scale = float(m.get("scale") or 1.0)
        w, h = m["width"] / scale, m["height"] / scale
        if int(m.get("transform", 0)) % 2 == 1:  # rotated 90/270
            w, h = h, w
        x0s.append(m["x"])
        y0s.append(m["y"])
        x1s.append(m["x"] + w)
        y1s.append(m["y"] + h)
    if not x0s:
        raise RuntimeError("no active monitors reported by Hyprland")
    return (min(x0s), min(y0s), max(x1s), max(y1s))


# ---- virtual mouse --------------------------------------------------------------------------
class UInputInjector:
    def __init__(self, cfg, ipc: HyprIPC):
        self.side = cfg.peer_side
        self.ipc = ipc
        self.ui = None
        self.can_receive = False
        self.held: set[int] = set()
        self.acc_v = self.acc_h = 0
        self.bounds = None
        self.bounds_at = 0.0
        self.last_check = 0.0
        try:
            from evdev import UInput, ecodes as e
        except ImportError:
            log.error("python-evdev is missing: sudo pacman -S python-evdev")
            return
        self.e = e
        self.REL_WHEEL_HI_RES = getattr(e, "REL_WHEEL_HI_RES", 0x0B)
        self.REL_HWHEEL_HI_RES = getattr(e, "REL_HWHEEL_HI_RES", 0x0C)
        self.btn = {P.BTN_LEFT: e.BTN_LEFT, P.BTN_RIGHT: e.BTN_RIGHT, P.BTN_MIDDLE: e.BTN_MIDDLE,
                    P.BTN_BACK: e.BTN_SIDE, P.BTN_FORWARD: e.BTN_EXTRA}
        caps = {
            e.EV_KEY: list(self.btn.values()),
            e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_HWHEEL, self.REL_WHEEL_HI_RES, self.REL_HWHEEL_HI_RES],
        }
        try:
            self.ui = UInput(caps, name=VIRTUAL_MOUSE_NAME)
        except Exception as ex:  # noqa: BLE001
            log.error("Cannot create the virtual mouse (%s). Run linux/setup.sh, which gives you access "
                      "to /dev/uinput, then restart TwinDesk.", ex)
            return
        try:
            self._bounds(force=True)
        except Exception as ex:  # noqa: BLE001
            log.error("Cannot talk to Hyprland (%s). Start TwinDesk from Hyprland (exec-once) so it can "
                      "see HYPRLAND_INSTANCE_SIGNATURE.", ex)
            return
        self.can_receive = True
        log.info("Virtual mouse '%s' ready; desktop bounds %s", VIRTUAL_MOUSE_NAME, self.bounds)

    def _bounds(self, force: bool = False):
        now = time.monotonic()
        if force or self.bounds is None or now - self.bounds_at > 5:
            self.bounds = desktop_bounds(self.ipc.monitors())
            self.bounds_at = now
        return self.bounds

    def enter(self, pos: float) -> None:
        x, y = entry_point(self.side, pos, self._bounds(force=True))
        self.ipc.move_cursor(x, y)

    def motion(self, dx: int, dy: int):
        e = self.e
        if dx:
            self.ui.write(e.EV_REL, e.REL_X, dx)
        if dy:
            self.ui.write(e.EV_REL, e.REL_Y, dy)
        self.ui.syn()
        if self.held or not toward(self.side, dx, dy):
            return None
        now = time.monotonic()
        if now - self.last_check < 0.004:
            return None
        self.last_check = now
        try:
            x, y = self.ipc.cursor()
            b = self._bounds()
        except Exception as ex:  # noqa: BLE001
            log.debug("cursor query failed: %s", ex)
            return None
        if at_edge(self.side, x, y, b):
            return edge_fraction(self.side, x, y, b)
        return None

    def button(self, button: int, pressed: bool) -> None:
        code = self.btn.get(button)
        if code is None:
            return
        self.ui.write(self.e.EV_KEY, code, 1 if pressed else 0)
        self.ui.syn()
        (self.held.add if pressed else self.held.discard)(button)

    def wheel(self, v: int, h: int) -> None:
        e = self.e
        if v:
            self.ui.write(e.EV_REL, self.REL_WHEEL_HI_RES, v)
            self.acc_v += v
            n = int(self.acc_v / 120)
            if n:
                self.ui.write(e.EV_REL, e.REL_WHEEL, n)
                self.acc_v -= n * 120
        if h:
            self.ui.write(e.EV_REL, self.REL_HWHEEL_HI_RES, h)
            self.acc_h += h
            n = int(self.acc_h / 120)
            if n:
                self.ui.write(e.EV_REL, e.REL_HWHEEL, n)
                self.acc_h -= n * 120
        self.ui.syn()

    def release_all(self) -> None:
        if not self.ui:
            return
        for b in list(self.held):
            self.button(b, False)
        self.acc_v = self.acc_h = 0

    def close(self) -> None:
        if self.ui:
            try:
                self.ui.close()
            except Exception:  # noqa: BLE001
                pass


# ---- clipboard ------------------------------------------------------------------------------
FILE_TYPES = ("x-special/gnome-copied-files", "text/uri-list")
TEXT_TYPES = ("text/plain;charset=utf-8", "UTF8_STRING", "text/plain", "STRING", "TEXT")
SECRET_TYPES = ("x-kde-passwordManagerHint",)
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp")


def file_uri(path: str) -> str:
    """`path` must be absolute."""
    return "file://" + quote(path)


def parse_uri_list(data: bytes) -> list[str]:
    paths = []
    for line in data.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line in ("copy", "cut"):
            continue
        if line.startswith("file://"):
            paths.append(unquote(urlparse(line).path))
    return paths


class WlClipboard:
    MAX_TEXT = 8 * 1024 * 1024
    MAX_IMAGE = 15 * 1024 * 1024

    def __init__(self, cfg):
        self.cfg = cfg
        self.cb = None
        self.own = None  # key of the content we set ourselves, to ignore its echo
        self.started = 0.0
        self.ok = bool(shutil.which("wl-paste") and shutil.which("wl-copy"))
        self._proc = None
        if not self.ok:
            log.error("wl-clipboard is missing: sudo pacman -S wl-clipboard (clipboard sync disabled)")

    def start(self, callback) -> None:
        self.cb = callback
        if self.ok:
            self.started = time.monotonic()
            threading.Thread(target=self._watch, name="wl-watch", daemon=True).start()

    def stop(self) -> None:
        if self._proc:
            self._proc.terminate()

    @staticmethod
    def _run(args, data: bytes | None = None, timeout: float = 5.0) -> bytes:
        r = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        return r.stdout

    @staticmethod
    def _copy(args, data: bytes, timeout: float = 5.0) -> None:
        # wl-copy forks a child that keeps serving the clipboard. It must not inherit a pipe we
        # wait on, or subprocess.run would block until that child exits (i.e. the next copy).
        subprocess.run(args, input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)

    def _watch(self) -> None:
        while True:
            try:
                self._proc = subprocess.Popen(["wl-paste", "--watch", "echo", "changed"],
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                for _ in self._proc.stdout:
                    try:
                        self._changed()
                    except Exception:  # noqa: BLE001
                        log.exception("reading the clipboard failed")
                self._proc.wait()
            except OSError as ex:
                log.error("wl-paste --watch failed: %s", ex)
            time.sleep(2)

    def _changed(self) -> None:
        if time.monotonic() - self.started < 1.0:
            return  # wl-paste reports the existing clipboard once at start
        types = self._run(["wl-paste", "--list-types"]).decode(errors="replace").splitlines()
        if not types or any(t in types for t in SECRET_TYPES):
            return
        for ft in FILE_TYPES:
            if ft in types:
                paths = parse_uri_list(self._run(["wl-paste", "--no-newline", "--type", ft]))
                if paths:
                    self._emit(("files", tuple(paths)), "files", paths)
                    return
        tt = next((t for t in TEXT_TYPES if t in types), None)
        if tt:
            raw = self._run(["wl-paste", "--no-newline", "--type", tt])
            if len(raw) > self.MAX_TEXT:
                log.info("Copied text too large to sync")
                return
            text = raw.decode("utf-8", "replace")
            self._emit(("text", hashlib.sha256(text.encode()).hexdigest()), "text", text)
            return
        it = next((t for t in IMAGE_TYPES if t in types), None)
        if it:  # a copied picture (screenshot, "Copy image" in a browser, ...) with no text
            raw = self._run(["wl-paste", "--type", it], timeout=10)
            if not raw:
                return
            if len(raw) > self.MAX_IMAGE:
                log.info("Copied image too large to sync (%d MB)", len(raw) >> 20)
                return
            self._emit(("image", hashlib.sha256(raw).hexdigest()), "image", (it, raw))

    def _emit(self, key, kind, data) -> None:
        if key == self.own:
            return  # echo of our own set_text/set_files/set_image (wl-paste may report it more than once)
        self.own = None
        if self.cb:
            self.cb(kind, data)

    def set_text(self, text: str) -> None:
        if not self.ok:
            return
        text = text.replace("\r\n", "\n")
        self.own = ("text", hashlib.sha256(text.encode()).hexdigest())
        self._copy(["wl-copy", "--type", "text/plain;charset=utf-8"], text.encode())

    def set_image(self, mime: str, data: bytes) -> None:
        if not self.ok:
            return
        self.own = ("image", hashlib.sha256(data).hexdigest())
        self._copy(["wl-copy", "--type", mime], data, timeout=10)

    def set_files(self, paths) -> None:
        if not self.ok:
            return
        paths = [os.path.abspath(p) for p in paths]
        self.own = ("files", tuple(paths))
        kind = self.cfg.linux_file_clip_type
        uris = [file_uri(p) for p in paths]
        if kind == "x-special/gnome-copied-files":
            payload = "copy\n" + "\n".join(uris)
        else:
            payload = "\r\n".join(uris) + "\r\n"
        self._copy(["wl-copy", "--type", kind], payload.encode())


# ---- notifications / state ------------------------------------------------------------------
class LinuxUI:
    def __init__(self):
        self.notify_bin = shutil.which("notify-send")
        rt = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        self.state_file = os.path.join(rt, "twindesk.state")

    def set_state(self, state: str, detail: str) -> None:
        try:  # handy for a Waybar custom module: cat $XDG_RUNTIME_DIR/twindesk.state
            with open(self.state_file, "w") as f:
                f.write(f"{state}\n{detail}\n")
        except OSError:
            pass

    def notify(self, title: str, msg: str) -> None:
        if self.notify_bin:
            subprocess.Popen([self.notify_bin, "-a", "TwinDesk", "-t", "3000", title, msg],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class LinuxPlatform:
    def __init__(self, cfg):
        if not os.environ.get("WAYLAND_DISPLAY"):
            log.warning("WAYLAND_DISPLAY is not set; start TwinDesk from Hyprland (exec-once)")
        self.ipc = HyprIPC()
        self.capture = None  # v1: the mouse is paired to the Windows machine
        self.injector = UInputInjector(cfg, self.ipc)
        self.clipboard = WlClipboard(cfg) if (cfg.clipboard or cfg.files) else None
        self.ui = LinuxUI()

    def start(self, core) -> None:
        if self.clipboard:
            self.clipboard.start(lambda kind, data: core.post(("clip", kind, list(data) if kind == "files" else data)))

    def stop(self) -> None:
        if self.clipboard:
            self.clipboard.stop()
        self.injector.close()

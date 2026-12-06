"""The state machine that ties capture, injection, clipboard and network together.

All state changes happen on the core thread, which consumes events from a queue:
  ("edge", pos)                     local cursor hit the edge facing the peer (capture already grabbed the mouse)
  ("motion", dx, dy) / ("button", b, pressed) / ("wheel", v, h)   captured mouse input
  ("connected", sess) / ("disconnected", sess, reason) / ("net", sess, type, value)
  ("clip", "text"|"files"|"image", data)   local clipboard changed (image data = (mime, bytes))
  ("received_files", paths, size)   files from the peer were placed on the local clipboard
  ("control", cmd, reply_queue)     on / off / toggle / status / state / copy N / forget N / clear / quit

On/off is a two-key switch: each machine has its own switch (`enabled`), and sharing only runs
while BOTH are on and connected (`sharing`). Either side switching off stops it immediately.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import sys
import time
from collections import deque

from . import PROTOCOL_VERSION, __version__
from . import protocol as P
from .config import OPPOSITE
from .files import Inbox, Outbox
from .log import log

LOCAL, SENDING, RECEIVING = "local", "sending", "receiving"
HISTORY_MAX = 25
HISTORY_TEXT_MAX = 200_000  # characters kept per history entry
HISTORY_IMAGES_MAX = 5      # images are kept in memory, so only the newest few


def image_size(mime: str, data: bytes):
    """(width, height) for PNG, JPEG and GIF without decoding the picture, else None."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:6] in (b"GIF87a", b"GIF89a"):
            return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    return None
                marker, seg = data[i + 1], int.from_bytes(data[i + 2:i + 4], "big")
                if marker in (0xC0, 0xC1, 0xC2):
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                i += 2 + seg
    except (IndexError, ValueError):
        pass
    return None


class Core:
    def __init__(self, cfg, platform):
        self.cfg = cfg
        self.platform = platform
        self.q: queue.Queue = queue.Queue()
        self.enabled = cfg.enabled_on_start   # this machine's switch
        self.peer_enabled = False             # the other machine's switch (False while not connected)
        self.mode = LOCAL
        self.session = None
        self.link = None
        self.running = True
        self.last_pos = 0.5
        self.history: deque = deque(maxlen=HISTORY_MAX)  # newest first
        self.clip_seq = 0
        self.synced_key = None  # what both clipboards hold after the last sync, to skip repeats and echoes
        self.last_peer_name = None
        self.outbox = Outbox(self)
        self.inbox = Inbox(self)

    # ---- called from any thread ------------------------------------------------------------
    def post(self, ev) -> None:
        self.q.put(ev)

    @property
    def sharing(self) -> bool:
        """True while both switches are on and the machines are connected."""
        return self.enabled and self.peer_enabled and self.session is not None

    def crossing_allowed(self) -> bool:
        s = self.session
        return (self.sharing and self.mode == LOCAL
                and bool(s.hello.get("can_receive", True)))

    def make_hello(self) -> dict:
        return {
            "v": PROTOCOL_VERSION, "app": __version__, "name": self.cfg.name, "os": sys.platform,
            "peer_side": self.cfg.peer_side, "enabled": self.enabled,
            "can_receive": bool(getattr(self.platform.injector, "can_receive", False)),
            "images": hasattr(self.platform.clipboard, "set_image"),
        }

    def notify(self, title: str, msg: str) -> None:
        try:
            self.platform.ui.notify(title, msg)
        except Exception:  # noqa: BLE001
            log.debug("notify failed", exc_info=True)

    def peer_name(self) -> str:
        return (self.session.name if self.session else self.last_peer_name) or "the other machine"

    def status_text(self) -> str:
        state = "ON" if self.enabled else "OFF"
        s = self.session
        if not s:
            peer = "waiting for the other machine"
        else:
            peer = f"connected to {s.name} ({s.addr[0]})"
            if not self.peer_enabled:
                peer += f" | {s.name} is OFF (both must be ON to share)"
        where = {LOCAL: "cursor here", SENDING: "cursor on the other machine",
                 RECEIVING: "other machine's cursor is here"}[self.mode]
        return f"TwinDesk {state} | {peer} | {where}"

    def state_dict(self) -> dict:
        s = self.session
        hist = []
        for h in self.history:
            item = {"kind": h["kind"], "from": h["from"], "t": h["t"]}
            if h["kind"] == "text":
                item["text"] = h["text"][:4000]
                item["chars"] = len(h["text"])
            elif h["kind"] == "image":
                item["mime"] = h["mime"]
                item["bytes"] = len(h["data"])
                if h.get("size"):
                    item["w"], item["h"] = h["size"]
            else:
                item["names"] = [os.path.basename(p.rstrip("/\\")) or p for p in h["paths"]][:50]
                item["count"] = len(h["paths"])
            hist.append(item)
        return {
            "name": self.cfg.name, "enabled": self.enabled, "peer_enabled": self.peer_enabled,
            "sharing": self.sharing, "connected": s is not None, "peer": self.peer_name(),
            "peer_addr": s.addr[0] if s else None, "mode": self.mode, "seq": self.clip_seq,
            "history": hist, "version": __version__,
        }

    # ---- main loop -------------------------------------------------------------------------
    def run(self) -> None:
        self.inbox.cleanup_old()
        self._update_ui()
        while self.running:
            try:
                ev = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            batch = [ev]
            try:
                while len(batch) < 512:
                    batch.append(self.q.get_nowait())
            except queue.Empty:
                pass
            pending = None  # merge consecutive motion events into one packet
            for ev in batch:
                if ev[0] == "motion":
                    pending = ev if pending is None else ("motion", pending[1] + ev[1], pending[2] + ev[2])
                    continue
                if pending is not None:
                    self._dispatch(pending)
                    pending = None
                self._dispatch(ev)
            if pending is not None:
                self._dispatch(pending)

    def shutdown(self) -> None:
        self.running = False
        try:
            self._reset_mode()
        except Exception:  # noqa: BLE001
            log.exception("reset on shutdown failed")
        if self.link:
            self.link.stop()

    def _dispatch(self, ev) -> None:
        try:
            getattr(self, "_on_" + ev[0])(*ev[1:])
        except Exception:  # noqa: BLE001
            log.exception("Error while handling %s", ev[0])

    # ---- helpers ---------------------------------------------------------------------------
    def _send_fast(self, frame: bytes) -> bool:
        sess = self.session
        if not sess:
            return False
        try:
            sess.send_fast(frame)
            return True
        except Exception as e:  # noqa: BLE001
            if self.link:
                self.link.drop(sess, f"send failed: {e}")
            return False

    def _send(self, frame: bytes) -> bool:
        sess = self.session
        if not sess:
            return False
        try:
            sess.send_input(frame)
            return True
        except Exception as e:  # noqa: BLE001
            if self.link:
                self.link.drop(sess, f"send failed: {e}")
            return False

    def _update_ui(self) -> None:
        if not self.enabled:
            state = "off"
        elif not self.sharing:
            state = "waiting"
        elif self.mode == SENDING:
            state = "remote"
        else:
            state = "connected"
        try:
            self.platform.ui.set_state(state, self.status_text())
        except Exception:  # noqa: BLE001
            log.debug("ui update failed", exc_info=True)

    def _reset_mode(self) -> None:
        if self.mode == SENDING and self.platform.capture:
            self.platform.capture.release(self.last_pos)
        elif self.mode == RECEIVING:
            self.platform.injector.release_all()
        self.mode = LOCAL

    def _stop_if_not_sharing(self) -> None:
        if not self.sharing:
            self._reset_mode()
            self.outbox.cancel()
            self.synced_key = None  # the clipboards may drift apart while not sharing

    def _set_enabled(self, value: bool) -> None:
        if value == self.enabled:
            return
        self.enabled = value
        self._stop_if_not_sharing()
        self._send(P.pack(P.ENABLED, {"enabled": value}))
        log.info("This machine switched %s", "ON" if value else "OFF")
        if not value:
            self.notify("TwinDesk", "Switched OFF: sharing stopped")
        elif self.sharing:
            self.notify("TwinDesk", f"Switched ON: sharing with {self.peer_name()}")
        else:
            self.notify("TwinDesk", f"Switched ON: waiting for {self.peer_name()} to switch on too")
        self._update_ui()

    def _set_peer_enabled(self, value: bool) -> None:
        if value == self.peer_enabled:
            return
        self.peer_enabled = value
        self._stop_if_not_sharing()
        name = self.peer_name()
        log.info("%s switched %s", name, "ON" if value else "OFF")
        if value and not self.enabled:
            self.notify("TwinDesk", f"{name} wants to share: switch this side on to connect")
        elif value:
            self.notify("TwinDesk", f"{name} switched on: sharing is active")
        elif self.enabled:
            self.notify("TwinDesk", f"{name} switched off: sharing paused")
        self._update_ui()

    def _leave_to_peer(self, pos: float) -> None:
        self.platform.injector.release_all()
        self._send(P.pack(P.LEAVE, pos))
        self.mode = LOCAL
        self._update_ui()

    def _remember(self, entry: dict) -> None:
        """Add a clipboard entry to the history (newest first, no duplicates)."""
        if entry["kind"] == "image":
            entry["hash"] = hashlib.sha256(entry["data"]).hexdigest()
            entry.setdefault("size", image_size(entry["mime"], entry["data"]))
        key = self._history_key(entry)
        for old in list(self.history):
            if old["kind"] == entry["kind"] and self._history_key(old) == key:
                self.history.remove(old)
        entry.setdefault("t", time.time())
        self.history.appendleft(entry)
        images = [h for h in self.history if h["kind"] == "image"]
        for old in images[HISTORY_IMAGES_MAX:]:
            self.history.remove(old)
        self.clip_seq += 1

    @staticmethod
    def _history_key(entry: dict):
        if entry["kind"] == "text":
            return entry.get("text")
        if entry["kind"] == "image":
            return entry["hash"]
        return tuple(entry["paths"])

    def peer_takes_images(self) -> bool:
        s = self.session
        return bool(s and s.hello.get("images"))

    # ---- local input (from capture) --------------------------------------------------------
    def _on_edge(self, pos: float) -> None:
        if self.crossing_allowed() and self._send(P.pack(P.ENTER, pos)):
            self.mode = SENDING
            self.last_pos = pos
            self._update_ui()
            return
        if self.platform.capture:
            self.platform.capture.release(pos)

    def _on_motion(self, dx: int, dy: int) -> None:
        if self.mode == SENDING:
            self._send_fast(P.pack(P.MOTION, int(dx), int(dy)))

    def _on_button(self, button: int, pressed: bool) -> None:
        if self.mode == SENDING:
            self._send(P.pack(P.BUTTON, button, 1 if pressed else 0))

    def _on_wheel(self, v: int, h: int) -> None:
        if self.mode == SENDING:
            self._send(P.pack(P.WHEEL, int(v), int(h)))

    # ---- connection ------------------------------------------------------------------------
    def _on_connected(self, sess) -> None:
        self.session = sess
        self.last_peer_name = sess.name
        self.peer_enabled = bool(sess.hello.get("enabled", False))
        peer_side = sess.hello.get("peer_side")
        if peer_side and OPPOSITE.get(self.cfg.peer_side) != peer_side:
            log.warning("Layout mismatch: this machine says the peer is %s, the peer says we are %s",
                        self.cfg.peer_side, peer_side)
            self.notify("TwinDesk: check layout",
                        f"peer_side here is '{self.cfg.peer_side}', on {sess.name} it is '{peer_side}'. "
                        "They should be opposites.")
        if not sess.hello.get("can_receive", True):
            log.warning("%s cannot move its cursor (see its log); mouse sharing is paused", sess.name)
        self._send(P.pack(P.ENABLED, {"enabled": self.enabled}))
        if self.sharing:
            self.notify("TwinDesk", f"Connected to {sess.name}: sharing is active")
        elif self.enabled:
            self.notify("TwinDesk", f"Connected to {sess.name}: waiting for it to switch on")
        else:
            self.notify("TwinDesk", f"Connected to {sess.name} (this side is switched off)")
        self._update_ui()

    def _on_stalled(self, sess) -> None:
        """The link went quiet for a few seconds (slow Wi-Fi). Give the mouse back right away but keep
        the connection; it is only dropped if the silence lasts much longer."""
        if sess is not self.session or self.mode == LOCAL:
            return
        log.info("No data from %s for a few seconds: taking the mouse back (connection kept)", sess.name)
        was_sending = self.mode == SENDING
        self._reset_mode()
        if was_sending:
            self.notify("TwinDesk", f"Slow connection to {sess.name}: mouse returned to this screen")
        self._update_ui()

    def _on_disconnected(self, sess, reason: str) -> None:
        if sess is not self.session:
            return
        self.session = None
        self.peer_enabled = False
        self.synced_key = None
        self._reset_mode()
        self.outbox.cancel()
        self.inbox.abort_all()
        self.notify("TwinDesk", f"Disconnected from {sess.name}")
        self._update_ui()

    def _on_net(self, sess, t: int, val) -> None:
        if sess is not self.session:
            return
        if t == P.MOTION:
            if self.mode == RECEIVING:
                leave = self.platform.injector.motion(*val)
                if leave is not None:
                    self._leave_to_peer(leave)
        elif t == P.BUTTON:
            if self.mode == RECEIVING:
                self.platform.injector.button(val[0], bool(val[1]))
        elif t == P.WHEEL:
            if self.mode == RECEIVING:
                self.platform.injector.wheel(*val)
        elif t == P.ENTER:
            (pos,) = val
            if not self.sharing or not getattr(self.platform.injector, "can_receive", False):
                self._send(P.pack(P.LEAVE, pos))
                return
            if self.mode == SENDING and self.platform.capture:
                self.platform.capture.release(self.last_pos)
            self.mode = RECEIVING
            self.platform.injector.enter(pos)
            self._update_ui()
        elif t == P.LEAVE:
            (pos,) = val
            if self.mode == SENDING:
                if self.platform.capture:
                    self.platform.capture.release(pos)
                self.mode = LOCAL
                self._update_ui()
        elif t == P.ENABLED:
            self._set_peer_enabled(bool(val.get("enabled")))
        elif t == P.CLIP_TEXT:
            if self.sharing and self.cfg.clipboard and self.platform.clipboard:
                text = str(val.get("text", ""))
                self.synced_key = self._clip_key("text", text)
                self.platform.clipboard.set_text(text)
                self._remember({"kind": "text", "text": text[:HISTORY_TEXT_MAX], "from": sess.name})
                log.debug("Clipboard text received (%d chars)", len(text))
        elif t == P.CLIP_IMAGE:
            clip = self.platform.clipboard
            if self.sharing and self.cfg.clipboard and clip and hasattr(clip, "set_image"):
                mime, data = val
                if not mime.startswith("image/") or not data:
                    return
                self.synced_key = self._clip_key("image", (mime, data))
                clip.set_image(mime, data)
                self._remember({"kind": "image", "mime": mime, "data": data, "from": sess.name})
                log.info("Clipboard image received (%s, %d KB)", mime, len(data) // 1024)

    # ---- clipboard / control ---------------------------------------------------------------
    @staticmethod
    def _clip_key(kind: str, data):
        if kind == "text":
            return ("text", hashlib.sha256(str(data).replace("\r\n", "\n").encode()).hexdigest())
        if kind == "image":
            return ("image", hashlib.sha256(data[1]).hexdigest())
        return ("files", tuple(data))

    def _on_clip(self, kind: str, data) -> None:
        if kind == "text":
            if data:
                self._remember({"kind": "text", "text": str(data)[:HISTORY_TEXT_MAX], "from": "here"})
        elif kind == "files" and data:
            self._remember({"kind": "files", "paths": list(data), "from": "here"})
        elif kind == "image" and data and data[1]:
            self._remember({"kind": "image", "mime": data[0], "data": data[1], "from": "here"})
        if not self.sharing:
            return
        key = self._clip_key(kind, data)
        if key == self.synced_key:
            return  # the other machine already has exactly this (an app announced one copy twice, or an echo)
        self.synced_key = key
        if kind == "text" and self.cfg.clipboard:
            self.outbox.submit("text", data)
        elif kind == "image" and self.cfg.clipboard and self.peer_takes_images():
            self.outbox.submit("image", data)
        elif kind == "files" and self.cfg.files:
            self.outbox.submit("files", list(data))

    def _on_received_files(self, paths, sender) -> None:
        self._remember({"kind": "files", "paths": list(paths), "from": sender or self.peer_name()})

    def _copy_history(self, index: int) -> str:
        if not 0 <= index < len(self.history):
            return "error: no such clipboard entry"
        entry = self.history[index]
        clip = self.platform.clipboard
        if not clip:
            return "error: no clipboard on this machine"
        if entry["kind"] == "text":
            clip.set_text(entry["text"])
            payload = ("text", entry["text"])
        elif entry["kind"] == "image":
            if not hasattr(clip, "set_image"):
                return "error: this machine cannot paste images"
            clip.set_image(entry["mime"], entry["data"])
            payload = ("image", (entry["mime"], entry["data"]))
        else:
            missing = [p for p in entry["paths"] if not os.path.exists(p)]
            if missing:
                return f"error: {len(missing)} file(s) no longer exist"
            clip.set_files(entry["paths"])
            payload = ("files", list(entry["paths"]))
        self.history.remove(entry)
        self.history.appendleft(entry)
        self.clip_seq += 1
        wanted = self.cfg.files if payload[0] == "files" else self.cfg.clipboard
        if payload[0] == "image" and not self.peer_takes_images():
            wanted = False
        if self.sharing and wanted:
            self.synced_key = self._clip_key(*payload)
            self.outbox.submit(*payload)  # copying from the history also reaches the other machine
        return "ok"

    def _on_control(self, cmd: str, reply) -> None:
        raw = (cmd or "").strip()
        cmd, _, arg = raw.partition(" ")
        cmd = cmd.lower()
        resp = None
        if cmd in ("on", "enable"):
            self._set_enabled(True)
        elif cmd in ("off", "disable"):
            self._set_enabled(False)
        elif cmd == "toggle":
            self._set_enabled(not self.enabled)
        elif cmd == "quit":
            self.running = False
            resp = "TwinDesk is quitting"
        elif cmd == "state":
            resp = json.dumps(self.state_dict(), ensure_ascii=False)
        elif cmd in ("copy", "forget"):
            try:
                index = int(arg)
            except ValueError:
                resp = f"error: usage: {cmd} <number>"
            else:
                if cmd == "copy":
                    resp = self._copy_history(index)
                elif 0 <= index < len(self.history):
                    del self.history[index]
                    self.clip_seq += 1
                    resp = "ok"
                else:
                    resp = "error: no such clipboard entry"
        elif cmd == "clear":
            self.history.clear()
            self.clip_seq += 1
            resp = "ok"
        elif cmd != "status":
            resp = f"unknown command '{cmd}' (use on, off, toggle, status, state, copy N, forget N, clear, quit)"
        if reply:
            reply.put(resp if resp is not None else self.status_text())

    def _on_quit(self) -> None:
        self.running = False

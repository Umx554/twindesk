"""Shared, UI-independent part of Parrot: talks to the TwinDesk agent over its local control port,
starts the agent when it isn't running, and remembers where the parrot sits on the screen."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

from .. import config as C
from ..control import send_command

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def ago(ts: float) -> str:
    d = max(0, time.time() - ts)
    if d < 45:
        return "just now"
    if d < 3600:
        return f"{int(d // 60) or 1} min ago"
    if d < 86400:
        return f"{int(d // 3600)} h ago"
    return f"{int(d // 86400)} d ago"


def image_label(item: dict) -> str:
    """"Picture 1280×720 · PNG · 340 KB" for an image history entry."""
    parts = ["Picture"]
    if item.get("w") and item.get("h"):
        parts[0] += f" {item['w']}×{item['h']}"
    fmt = str(item.get("mime", "")).split("/")[-1].upper()
    if fmt:
        parts.append(fmt)
    n = int(item.get("bytes", 0))
    parts.append(f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1048576:.1f} MB")
    return " · ".join(parts)


def preview(item: dict, limit: int = 60) -> str:
    if item["kind"] == "image":
        return "🖼 " + image_label(item)
    if item["kind"] == "files":
        names = item.get("names") or []
        n = item.get("count", len(names))
        first = ", ".join(names[:2])
        more = f" +{n - 2} more" if n > 2 else ""
        return f"{n} file{'s' if n != 1 else ''}: {first}{more}"
    text = " ".join(item.get("text", "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def summary(st: dict | None) -> tuple[str, str]:
    """(parrot state, one-line explanation)"""
    if st is None:
        return "noagent", "TwinDesk isn't running: starting it…"
    peer = st.get("peer") or "the other laptop"
    if not st["enabled"]:
        return "off", "Switched off on this laptop"
    if not st["connected"]:
        return "waiting", f"Looking for {peer}…"
    if not st["peer_enabled"]:
        return "waiting", f"Waiting for {peer} to switch its parrot on"
    if st["mode"] == "sending":
        return "remote", f"Your mouse is on {peer}"
    return "sharing", f"Sharing mouse, text and files with {peer}"


class Agent:
    def __init__(self, config_path: str | None = None):
        self.config_path = config_path
        try:
            self.cfg = C.load(config_path)
            self.port = self.cfg.control_port
            self.cfg_dir = os.path.dirname(self.cfg.path)
        except C.ConfigError:
            self.cfg = None
            self.port = C.DEFAULT_CONTROL_PORT
            self.cfg_dir = C.config_dir()
        self._last_spawn = 0.0
        self._lock = threading.Lock()

    # -- agent commands ----------------------------------------------------------------------
    def command(self, cmd: str) -> str | None:
        try:
            return send_command(self.port, cmd, timeout=3.0)
        except OSError:
            return None

    def state(self) -> dict | None:
        r = self.command("state")
        if not r or not r.startswith("{"):
            return None
        try:
            return json.loads(r)
        except ValueError:
            return None

    def start_agent(self) -> None:
        """Start `twindesk run` in the background (at most every 20 s)."""
        with self._lock:
            if time.monotonic() - self._last_spawn < 20 or self.cfg is None:
                return
            self._last_spawn = time.monotonic()
        env = dict(os.environ)
        if "gtk4-layer-shell" in env.get("LD_PRELOAD", ""):
            env.pop("LD_PRELOAD")  # only the parrot needs it
        env["PYTHONPATH"] = PKG_PARENT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        args = [sys.executable, "-m", "twindesk"]
        if self.config_path:
            args += ["--config", self.config_path]
        args.append("run")
        kw = {"cwd": PKG_PARENT, "env": env, "stdin": subprocess.DEVNULL,
              "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            exe = sys.executable
            if exe.lower().endswith("python.exe"):  # no console window for the agent
                cand = exe[:-len("python.exe")] + "pythonw.exe"
                if os.path.exists(cand):
                    args[0] = cand
            kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
        else:
            kw["start_new_session"] = True
        try:
            subprocess.Popen(args, **kw)
        except OSError:
            pass

    # -- background polling ------------------------------------------------------------------
    def poll_forever(self, on_state, interval: float = 0.6, stop: threading.Event | None = None) -> None:
        """Calls on_state(state_or_None) from a background thread."""
        def loop():
            misses = 0
            while not (stop and stop.is_set()):
                st = self.state()
                misses = 0 if st else misses + 1
                if misses >= 3:
                    self.start_agent()
                on_state(st)
                time.sleep(interval)
        threading.Thread(target=loop, name="parrot-poll", daemon=True).start()

    def run_async(self, cmd: str, done=None) -> None:
        def go():
            r = self.command(cmd)
            if done:
                done(r)
        threading.Thread(target=go, daemon=True).start()

    # -- settings ----------------------------------------------------------------------------
    def _settings_path(self) -> str:
        return os.path.join(self.cfg_dir, "parrot.json")

    def load_settings(self) -> dict:
        try:
            with open(self._settings_path(), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_settings(self, data: dict) -> None:
        try:
            os.makedirs(self.cfg_dir, exist_ok=True)
            cur = self.load_settings()
            cur.update(data)
            with open(self._settings_path(), "w", encoding="utf-8") as f:
                json.dump(cur, f)
        except OSError:
            pass

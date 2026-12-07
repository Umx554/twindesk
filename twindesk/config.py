"""Configuration file, pairing key handling."""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import socket
import sys
import tomllib
from dataclasses import dataclass, fields

SIDES = ("left", "right", "top", "bottom")
OPPOSITE = {"left": "right", "right": "left", "top": "bottom", "bottom": "top"}
DEFAULT_PORT = 24800
DEFAULT_CONTROL_PORT = 24801
# No 0/O/1/I so the key is easy to read and type on the other machine.
KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class ConfigError(Exception):
    pass


def config_dir() -> str:
    override = os.environ.get("TWINDESK_CONFIG_DIR")
    if override:
        return override
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    path = os.path.join(base, "twindesk")
    for old in LEGACY_NAMES:
        _migrate_legacy(os.path.join(base, old), path)
    return path


# Earlier names of TwinDesk, newest first. Their config (and pairing key) is carried over once.
LEGACY_NAMES = ("malaang", "bridge")


def _migrate_legacy(old: str, new: str) -> None:
    """Copy config.toml and parrot.json from an earlier install, unless TwinDesk already has a config."""
    if os.path.exists(new) or not os.path.isfile(os.path.join(old, "config.toml")):
        return
    try:
        os.makedirs(new, exist_ok=True)
        for name in ("config.toml", "parrot.json"):
            src = os.path.join(old, name)
            if os.path.isfile(src):
                with open(src, "rb") as f, open(os.path.join(new, name), "wb") as g:
                    g.write(f.read())
    except OSError:
        pass


def default_config_path() -> str:
    return os.path.join(config_dir(), "config.toml")


def default_incoming_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "TwinDesk", "Incoming")


def generate_key() -> str:
    raw = "".join(secrets.choice(KEY_ALPHABET) for _ in range(20))  # 100 bits
    return "-".join(raw[i:i + 5] for i in range(0, 20, 5))


def normalize_key(key: str) -> str:
    k = "".join(c for c in str(key).upper() if c.isalnum())
    if len(k) != 20 or any(c not in KEY_ALPHABET for c in k):
        raise ConfigError("the pairing key must look like ABCDE-FGHJK-LMNPQ-RSTUV (20 letters/digits)")
    return k


def psk_from_key(key: str) -> bytes:
    return hashlib.sha256(b"twindesk-psk-v1:" + normalize_key(key).encode()).digest()


def parse_hostport(value: str, default_port: int) -> tuple[str, int]:
    v = value.strip()
    if v.startswith("["):
        host, _, rest = v[1:].partition("]")
        port = rest.lstrip(":")
    elif v.count(":") == 1:
        host, port = v.split(":")
    else:
        host, port = v, ""
    return host, (int(port) if port else default_port)


@dataclass
class Config:
    key: str = ""
    name: str = ""
    listen: str = ""
    connect: str = ""
    peer_side: str = "right"
    enabled_on_start: bool = False
    clipboard: bool = True
    files: bool = True
    max_file_mb: int = 2048
    control_port: int = DEFAULT_CONTROL_PORT
    hotkey: str = "ctrl+alt+m"
    hide_cursor: bool = True
    corner_deadzone: int = 60
    incoming_dir: str = ""
    linux_file_clip_type: str = "x-special/gnome-copied-files"
    platform: str = "auto"
    path: str = ""

    def validate(self) -> None:
        normalize_key(self.key)
        if bool(self.listen) == bool(self.connect):
            raise ConfigError("set exactly one of 'listen' or 'connect'")
        if self.peer_side not in SIDES:
            raise ConfigError(f"peer_side must be one of {', '.join(SIDES)}")
        if self.max_file_mb < 0:
            raise ConfigError("max_file_mb must be >= 0")

    def listen_addr(self) -> tuple[str, int]:
        return parse_hostport(self.listen, DEFAULT_PORT)

    def connect_addr(self) -> tuple[str, int]:
        return parse_hostport(self.connect, DEFAULT_PORT)


def load(path: str | None = None) -> Config:
    path = path or default_config_path()
    if not os.path.exists(path):
        raise ConfigError(f"no config file at {path}; run 'twindesk init' first")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    known = {f.name for f in fields(Config)} - {"path"}
    unknown = set(data) - known
    if unknown:
        raise ConfigError(f"unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
    cfg = Config(**data)
    cfg.path = path
    if not cfg.name:
        cfg.name = socket.gethostname()
    cfg.incoming_dir = os.path.expanduser(cfg.incoming_dir or default_incoming_dir())
    cfg.validate()
    return cfg


def _q(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)  # JSON strings are valid TOML basic strings


def _b(v: bool) -> str:
    return "true" if v else "false"


def render(cfg: Config) -> str:
    net = f"listen = {_q(cfg.listen)}" if cfg.listen else f"connect = {_q(cfg.connect)}"
    return "\n".join([
        "# TwinDesk configuration",
        "",
        "# Pairing key: must be identical on both machines. Keep it secret.",
        f"key = {_q(cfg.key)}",
        "# Name shown on the other machine.",
        f"name = {_q(cfg.name)}",
        "",
        "# Networking: set exactly ONE of these.",
        '#   listen  = "0.0.0.0:24800"   wait for the other machine (used on Linux)',
        '#   connect = "auto"            find the other machine on the LAN automatically',
        '#   connect = "192.168.1.50"    connect to a fixed address',
        net,
        "",
        "# Where the OTHER machine's screen is, seen from this one: left, right, top, bottom.",
        f"peer_side = {_q(cfg.peer_side)}",
        "",
        "# Start switched on? false = Malaang starts OFF after each login; switch it on by hand.",
        f"enabled_on_start = {_b(cfg.enabled_on_start)}",
        "# Sync copied text / copied files.",
        f"clipboard = {_b(cfg.clipboard)}",
        f"files = {_b(cfg.files)}",
        "# Copied files bigger than this (in MB, total) are not transferred.",
        f"max_file_mb = {cfg.max_file_mb}",
        "",
        "# Local port for 'twindesk on/off/toggle/status'.",
        f"control_port = {cfg.control_port}",
        "# Windows only: global on/off hotkey, hide the Windows cursor while it is on the other machine,",
        "# and how many pixels near the screen corners never switch machines.",
        f"hotkey = {_q(cfg.hotkey)}",
        f"hide_cursor = {_b(cfg.hide_cursor)}",
        f"corner_deadzone = {cfg.corner_deadzone}",
        "",
        "# Linux only: clipboard type used when offering received files",
        '# ("x-special/gnome-copied-files" for Nautilus, "text/uri-list" for Thunar/Dolphin).',
        f"linux_file_clip_type = {_q(cfg.linux_file_clip_type)}",
        "",
        "# Where received files are stored (default: ~/TwinDesk/Incoming).",
        f"# incoming_dir = {_q(default_incoming_dir())}",
        "",
    ])


def save(cfg: Config, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(cfg))

"""Picks the OS-specific implementation.

A platform object provides:
  capture    grabs the local mouse at the screen edge (None if this OS can't be the mouse host yet)
             .release(pos)
  injector   moves a cursor here for the other machine's mouse
             .can_receive .enter(pos) .motion(dx, dy) -> leave_pos|None .button(b, pressed) .wheel(v, h) .release_all()
  clipboard  .set_text(text) .set_files(paths); reports local changes as ("clip", kind, data)
  ui         .set_state(state, detail) .notify(title, msg)
  start(core), stop()
"""
from __future__ import annotations

import sys


def make_platform(cfg):
    kind = cfg.platform
    if kind == "auto":
        kind = "windows" if sys.platform == "win32" else "linux"
    if kind == "windows":
        from .platform_win import WindowsPlatform
        return WindowsPlatform(cfg)
    if kind == "linux":
        from .platform_linux import LinuxPlatform
        return LinuxPlatform(cfg)
    if kind == "null":
        from .platform_null import NullPlatform
        return NullPlatform(cfg)
    raise ValueError(f"unknown platform {kind!r}")

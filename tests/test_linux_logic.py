"""Exercises the Linux platform code on any OS using a fake evdev module and a fake Hyprland.
Run: py tests/test_linux_logic.py"""
from __future__ import annotations

import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# ---- fake evdev ----
writes = []
ecodes = types.SimpleNamespace(EV_KEY=1, EV_REL=2, REL_X=0, REL_Y=1, REL_HWHEEL=6, REL_WHEEL=8,
                               REL_WHEEL_HI_RES=11, REL_HWHEEL_HI_RES=12, BTN_LEFT=272, BTN_RIGHT=273,
                               BTN_MIDDLE=274, BTN_SIDE=275, BTN_EXTRA=276)


class FakeUInput:
    def __init__(self, caps, name):
        self.caps, self.name = caps, name

    def write(self, t, c, v):
        writes.append((t, c, v))

    def syn(self):
        writes.append("syn")

    def close(self):
        pass


sys.modules["evdev"] = types.SimpleNamespace(UInput=FakeUInput, ecodes=ecodes)

from twindesk import config as C  # noqa: E402
from twindesk import protocol as P  # noqa: E402
from twindesk.platform_linux import UInputInjector, desktop_bounds, file_uri, parse_uri_list  # noqa: E402


class FakeHypr:
    """Two monitors: a 2880x1800 laptop panel at scale 1.5 (=1920x1200 logical) and nothing else."""

    def __init__(self):
        self.x, self.y = 500.0, 500.0
        self.moves = []

    def monitors(self):
        return [{"x": 0, "y": 0, "width": 2880, "height": 1800, "scale": 1.5, "transform": 0, "disabled": False}]

    def cursor(self):
        return self.x, self.y

    def move_cursor(self, x, y):
        self.moves.append((x, y))
        self.x, self.y = x, y


def main():
    assert desktop_bounds(FakeHypr().monitors()) == (0, 0, 1920.0, 1200.0)
    rot = [{"x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1, "transform": 1},
           {"x": 1080, "y": 0, "width": 2560, "height": 1440, "scale": 2, "transform": 0}]
    assert desktop_bounds(rot) == (0, 0, 2360.0, 1920.0), desktop_bounds(rot)
    print("ok  desktop bounds (scaling, rotation, multi-monitor)")

    p = "/home/u/My Files/ünï #1.txt"
    assert parse_uri_list(("copy\n" + file_uri(p)).encode()) == [p]
    assert parse_uri_list((file_uri(p) + "\r\n" + file_uri("/tmp/a") + "\r\n").encode()) == [p, "/tmp/a"]
    print("ok  file clipboard formats round-trip (gnome-copied-files and uri-list)")

    cfg = C.Config(key=C.generate_key(), listen="0.0.0.0", peer_side="left")
    hypr = FakeHypr()
    inj = UInputInjector(cfg, hypr)
    assert inj.can_receive
    inj.enter(0.5)
    assert hypr.moves[-1] == (2, 599.5), hypr.moves
    writes.clear()
    assert inj.motion(10, -3) is None
    assert (2, 0, 10) in writes and (2, 1, -3) in writes and writes[-1] == "syn"
    # moving toward Windows (left) while not at the edge: stays
    hypr.x = 300
    inj.last_check = 0
    assert inj.motion(-5, 0) is None
    # at the left edge: leave with the right height fraction
    hypr.x, hypr.y = 0, 1199
    inj.last_check = 0
    assert inj.motion(-5, 0) == 1.0
    # but not while a button is held (dragging)
    inj.button(P.BTN_LEFT, True)
    inj.last_check = 0
    assert inj.motion(-5, 0) is None
    inj.release_all()
    assert (1, 272, 0) in writes and not inj.held
    print("ok  virtual mouse: enter position, motion, edge detection, no leave while dragging")

    writes.clear()
    inj.wheel(60, 0)
    inj.wheel(60, 0)
    inj.wheel(-120, 0)
    assert (2, 11, 60) in writes and (2, 8, 1) in writes and (2, 8, -1) in writes, writes
    print("ok  smooth + notched scrolling")
    print("\nALL LINUX LOGIC TESTS PASSED")


if __name__ == "__main__":
    main()

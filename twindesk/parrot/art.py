"""The parrot, as plain vector shapes in a 100 x 100 box, so Tk/Pillow (Windows) and cairo (Linux)
draw exactly the same bird. An original design: a small green lovebird-style parrot with an orange
face, sitting on a perch inside a round badge whose ring shows the connection state.

shapes(state, t) -> list of dicts:
  {"kind": "poly", "pts": [(x, y), ...], "fill": "#rrggbb" | None, "line": "#rrggbb" | None, "w": float}
  {"kind": "oval", "box": (x0, y0, x1, y1), "fill": ..., "line": ..., "w": ...}
  {"kind": "line", "pts": [...], "line": ..., "w": ...}
state: "off" | "waiting" | "sharing" | "remote" | "noagent"
t: seconds (drives the idle bob and the blink)
"""
from __future__ import annotations

import math

RING = {
    "off": "#7b8190",
    "noagent": "#d9534f",
    "waiting": "#f0ad4e",
    "sharing": "#3ccf7a",
    "remote": "#4aa3ff",
}
BADGE = "#1d2230"

COLORS = {
    "body": "#3fbf5f", "body_dark": "#2a8f45", "belly": "#a6e36b", "head": "#ff8a3d",
    "face": "#ffd34d", "beak": "#f4e4c1", "beak_dark": "#c9b48a", "eye": "#15171c",
    "tail": "#2f7fd8", "tail_dark": "#225fa6", "feet": "#9aa0aa", "perch": "#8a5a35",
}
GREYS = {
    "body": "#8d939e", "body_dark": "#6c727c", "belly": "#b3b8c0", "head": "#a3a8b1",
    "face": "#c4c8ce", "beak": "#d6d8dc", "beak_dark": "#a9adb4", "eye": "#3a3e46",
    "tail": "#7c828c", "tail_dark": "#62676f", "feet": "#8a8f97", "perch": "#6f6a66",
}


def _spline(ctrl, closed=True, steps=8):
    """Catmull-Rom spline through the control points -> dense polygon points."""
    n = len(ctrl)
    out = []
    rng = range(n) if closed else range(n - 1)
    for i in rng:
        p0 = ctrl[(i - 1) % n] if closed or i > 0 else ctrl[i]
        p1 = ctrl[i]
        p2 = ctrl[(i + 1) % n]
        p3 = ctrl[(i + 2) % n] if closed or i + 2 < n else ctrl[(i + 1) % n]
        for s in range(steps):
            u = s / steps
            u2, u3 = u * u, u * u * u
            x = 0.5 * ((2 * p1[0]) + (-p0[0] + p2[0]) * u + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * u2
                       + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * u3)
            y = 0.5 * ((2 * p1[1]) + (-p0[1] + p2[1]) * u + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * u2
                       + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * u3)
            out.append((x, y))
    if not closed:
        out.append(ctrl[-1])
    return out


def _move(pts, dx, dy):
    return [(x + dx, y + dy) for x, y in pts]


def shapes(state: str, t: float = 0.0, hop: float = 0.0) -> list:
    """hop: 0..1 progress of a little 'got it!' hop (0 = none)."""
    asleep = state in ("off", "noagent")
    c = GREYS if asleep else COLORS
    bob = 0.0 if asleep else math.sin(t * 2.2) * 0.8
    if hop:
        bob -= math.sin(hop * math.pi) * 6
    blink = asleep or (t % 4.2) < 0.13
    out = []

    def poly(pts, fill, line=None, w=0.0):
        out.append({"kind": "poly", "pts": pts, "fill": fill, "line": line, "w": w})

    def oval(box, fill, line=None, w=0.0):
        out.append({"kind": "oval", "box": box, "fill": fill, "line": line, "w": w})

    def line(pts, col, w):
        out.append({"kind": "line", "pts": pts, "line": col, "w": w})

    # badge + status ring
    oval((2, 2, 98, 98), BADGE, RING.get(state, RING["off"]), 4.5)

    # perch
    line([(22, 80), (80, 80)], c["perch"], 4.0)

    dy = bob
    # tail (behind the body), pointing down-right
    poly(_move(_spline([(56, 66), (69, 73), (77, 87), (71, 90), (60, 78)]), 0, dy), c["tail"])
    poly(_move(_spline([(58, 66), (65, 76), (68, 90), (63, 88), (55, 74)]), 0, dy), c["tail_dark"])
    # body
    body = _spline([(42, 40), (58, 38), (68, 50), (66, 66), (56, 76), (44, 74), (36, 62), (36, 48)])
    poly(_move(body, 0, dy), c["body"])
    # belly
    poly(_move(_spline([(40, 56), (50, 54), (54, 64), (48, 74), (40, 70), (37, 62)]), 0, dy), c["belly"])
    # wing
    poly(_move(_spline([(52, 46), (64, 48), (70, 60), (66, 72), (58, 70), (52, 58)]), 0, dy), c["body_dark"])
    line(_move(_spline([(57, 56), (63, 62), (64, 68)], closed=False), 0, dy), c["body"], 1.2)
    # feet
    oval((42, 74 + dy * 0.3, 48, 80), c["feet"])
    oval((51, 74 + dy * 0.3, 57, 80), c["feet"])
    # head
    head = _spline([(30, 30), (36, 18), (50, 14), (60, 22), (60, 36), (52, 44), (38, 44), (31, 38)])
    poly(_move(head, 0, dy), c["head"])
    # little crest
    poly(_move(_spline([(44, 16), (46, 8), (50, 12), (52, 6), (55, 14), (52, 18)]), 0, dy), c["head"])
    # face patch
    poly(_move(_spline([(33, 28), (40, 22), (48, 24), (50, 32), (44, 38), (35, 36)]), 0, dy), c["face"])
    # beak: hooked, pointing left
    poly(_move(_spline([(34, 27), (26, 27), (21, 33), (23, 39), (27, 35), (33, 34)]), 0, dy), c["beak"])
    poly(_move(_spline([(33, 34), (27, 35), (25, 39), (30, 40), (34, 37)]), 0, dy), c["beak_dark"])
    # eye
    if blink:
        line(_move([(39.5, 29), (45.5, 29)], 0, dy), c["eye"], 1.6)
    else:
        look = 1.0 if state == "remote" else 0.0
        oval((39 + look, 25.5 + dy, 45 + look, 31.5 + dy), c["eye"])
        oval((40.6 + look, 26.6 + dy, 42.4 + look, 28.4 + dy), "#ffffff")
    # sleeping "z"s
    if asleep:
        zc = "#c9ced8"
        for (x, y, s) in ((66, 26, 6), (75, 16, 8)):
            line([(x, y), (x + s, y), (x, y + s), (x + s, y + s)], zc, 1.6)
    return out


def hex_to_rgb(h: str):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

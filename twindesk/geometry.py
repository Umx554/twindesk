"""Screen-edge math shared by Windows and Linux.

Bounds are (x0, y0, x1, y1) with x1/y1 exclusive. `side` is always where the OTHER machine is.
A "position" is a 0..1 fraction along the shared edge, so screens of different sizes line up.
"""
from __future__ import annotations


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


def toward(side: str, dx: float, dy: float) -> bool:
    return {"left": dx < 0, "right": dx > 0, "top": dy < 0, "bottom": dy > 0}[side]


def at_edge(side: str, x: float, y: float, b) -> bool:
    x0, y0, x1, y1 = b
    if side == "left":
        return x <= x0 + 0.5
    if side == "right":
        return x >= x1 - 1.5
    if side == "top":
        return y <= y0 + 0.5
    return y >= y1 - 1.5


def beyond(side: str, x: float, y: float, b) -> bool:
    x0, y0, x1, y1 = b
    if side == "left":
        return x < x0
    if side == "right":
        return x > x1 - 1
    if side == "top":
        return y < y0
    return y > y1 - 1


def edge_fraction(side: str, x: float, y: float, b) -> float:
    x0, y0, x1, y1 = b
    if side in ("left", "right"):
        return _clamp((y - y0) / max(1.0, y1 - y0 - 1))
    return _clamp((x - x0) / max(1.0, x1 - x0 - 1))


def entry_point(side: str, pos: float, b, inset: int = 2) -> tuple[float, float]:
    """Point just inside our `side` edge at fraction `pos` along it."""
    x0, y0, x1, y1 = b
    pos = _clamp(pos)
    if side in ("left", "right"):
        y = y0 + pos * max(0, y1 - y0 - 1)
        x = x0 + inset if side == "left" else x1 - 1 - inset
    else:
        x = x0 + pos * max(0, x1 - x0 - 1)
        y = y0 + inset if side == "top" else y1 - 1 - inset
    return x, y


def in_corner(side: str, x: float, y: float, b, zone: int) -> bool:
    if zone <= 0:
        return False
    x0, y0, x1, y1 = b
    if side in ("left", "right"):
        return y < y0 + zone or y > y1 - 1 - zone
    return x < x0 + zone or x > x1 - 1 - zone


def clamp_point(x: float, y: float, b) -> tuple[float, float]:
    x0, y0, x1, y1 = b
    return _clamp(x, x0, x1 - 1), _clamp(y, y0, y1 - 1)

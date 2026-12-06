"""Render the parrot shapes with Pillow (used by the Windows app), antialiased by supersampling."""
from __future__ import annotations

from PIL import Image, ImageDraw

from .art import shapes

SUPER = 4


def render(state: str, t: float, size: int, hop: float = 0.0, bg=(0, 0, 0, 0)) -> Image.Image:
    s = size * SUPER / 100.0
    img = Image.new("RGBA", (size * SUPER, size * SUPER), bg)
    d = ImageDraw.Draw(img)
    for sh in shapes(state, t, hop):
        k = sh["kind"]
        if k == "oval":
            x0, y0, x1, y1 = sh["box"]
            box = (x0 * s, y0 * s, x1 * s, y1 * s)
            if sh.get("fill"):
                d.ellipse(box, fill=sh["fill"])
            if sh.get("line") and sh.get("w"):
                d.ellipse(box, outline=sh["line"], width=max(1, round(sh["w"] * s)))
        elif k == "poly":
            pts = [(x * s, y * s) for x, y in sh["pts"]]
            d.polygon(pts, fill=sh["fill"])
        elif k == "line":
            pts = [(x * s, y * s) for x, y in sh["pts"]]
            w = max(1, round(sh["w"] * s))
            d.line(pts, fill=sh["line"], width=w, joint="curve")
            r = w / 2
            for x, y in (pts[0], pts[-1]):
                d.ellipse((x - r, y - r, x + r, y + r), fill=sh["line"])
    return img.resize((size, size), Image.LANCZOS)

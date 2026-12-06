"""Parrot for Linux/Wayland (GTK4 + gtk4-layer-shell, cairo drawing): the same parrot as on
Windows, as an always-on-top overlay that shows and switches TwinDesk and shows the clipboard."""
from __future__ import annotations

import fcntl
import glob
import math
import os
import sys
import time

from .client import Agent, ago, image_label, preview, summary

LAYER_LIB_GLOB = ("/usr/lib/libgtk4-layer-shell.so*", "/usr/lib64/libgtk4-layer-shell.so*",
                  "/usr/lib/*/libgtk4-layer-shell.so*")


def _ensure_preload() -> None:
    """gtk4-layer-shell must be loaded before libwayland-client; with Python that means LD_PRELOAD."""
    if "gtk4-layer-shell" in os.environ.get("LD_PRELOAD", ""):
        return
    for pat in LAYER_LIB_GLOB:
        libs = sorted(glob.glob(pat))
        if libs:
            env = dict(os.environ)
            env["LD_PRELOAD"] = libs[0] + (":" + env["LD_PRELOAD"] if env.get("LD_PRELOAD") else "")
            os.execve(sys.executable, [sys.executable, "-m", "twindesk"] + sys.argv[1:], env)
    # not found: continue without it (the parrot becomes a normal window)


CSS = b"""
window.parrot, window.parrot > * { background: transparent; }
.bubble { background: #1d2230; color: #e9ecf3; border-radius: 12px; padding: 7px 12px;
          border: 1px solid #3a4258; margin: 0 6px 0 0; }
popover.parrot-panel > contents { background: #1d2230; color: #e9ecf3; border-radius: 14px; padding: 14px;
          border: 1px solid #3a4258; }
popover.parrot-panel label { color: #e9ecf3; }
popover.parrot-panel .title { font-weight: bold; font-size: 13pt; }
popover.parrot-panel .h { font-weight: bold; font-size: 11pt; margin-top: 10px; }
popover.parrot-panel .muted { color: #9aa3b5; font-size: 9pt; }
popover.parrot-panel .card { background: #272e40; border-radius: 10px; padding: 8px 10px; }
popover.parrot-panel .mono { font-family: monospace; }
popover.parrot-panel .good { color: #3ccf7a; font-weight: bold; }
popover.parrot-panel .warn { color: #f0ad4e; font-weight: bold; }
popover.parrot-panel .info { color: #4aa3ff; font-weight: bold; }
popover.parrot-panel .off { color: #9aa3b5; font-weight: bold; }
popover.parrot-panel .bad { color: #e0605c; font-weight: bold; }
popover.parrot-panel button { background: #272e40; background-image: none; color: #e9ecf3; border: none;
          box-shadow: none; border-radius: 8px; padding: 2px 10px; min-height: 0; }
popover.parrot-panel button:hover { background: #353d54; }
popover.parrot-panel button.power-on { background: #3ccf7a; color: #0f1a12; font-weight: bold; font-size: 12pt;
          padding: 6px 18px; }
popover.parrot-panel button.power-off { background: #3a4050; color: #e9ecf3; font-weight: bold; font-size: 12pt;
          padding: 6px 18px; }
popover.parrot-panel button.x { background: transparent; color: #9aa3b5; padding: 0 4px; }
"""

SIZE = 76  # logical pixels
DEBUG = bool(os.environ.get("TWINDESK_PARROT_DEBUG"))


def main(config_path: str | None = None) -> int:
    _ensure_preload()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk, Pango
    import cairo
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell as LS
    except (ValueError, ImportError):
        LS = None
    from .art import hex_to_rgb, shapes

    rt = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    lock = open(os.path.join(rt, "twindesk-parrot.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # already running

    agent = Agent(config_path)
    if agent.state() is None:
        agent.start_agent()
    try:
        from ..platform_linux import HyprIPC
        hypr = HyprIPC()
    except Exception:  # noqa: BLE001
        hypr = None

    class Parrot(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="dev.twindesk.Parrot")
            self.st = None
            self.state = "noagent"
            self.last_seq = None
            self.last_flags = None
            self.hop_start = 0.0
            self.toast_id = 0
            self.panel_sig = None
            self.drag0 = None
            self.moved = 0.0

        def do_activate(self):
            prov = Gtk.CssProvider()
            prov.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                      Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            win = Gtk.Window(application=self, title="Malaang", decorated=False, resizable=False)
            win.add_css_class("parrot")
            self.win = win
            s = agent.load_settings()
            self.mr, self.mb = int(s.get("gtk_right", 24)), int(s.get("gtk_bottom", 24))
            if LS and LS.is_supported():
                LS.init_for_window(win)
                LS.set_namespace(win, "twindesk-parrot")
                LS.set_layer(win, LS.Layer.OVERLAY)
                LS.set_anchor(win, LS.Edge.RIGHT, True)
                LS.set_anchor(win, LS.Edge.BOTTOM, True)
                LS.set_keyboard_mode(win, LS.KeyboardMode.ON_DEMAND)
                self._apply_margins()

            self.area = Gtk.DrawingArea(content_width=SIZE, content_height=SIZE)
            self.area.set_draw_func(self._draw)
            self.area.set_cursor(Gdk.Cursor.new_from_name("pointer"))
            win.set_child(self.area)

            # The speech bubble is its own overlay window, so the parrot's window never resizes.
            bw = Gtk.Window(application=self, title="Malaang bubble", decorated=False, resizable=False)
            bw.add_css_class("parrot")
            self.bubble_win = bw
            if LS and LS.is_supported():
                LS.init_for_window(bw)
                LS.set_namespace(bw, "twindesk-parrot-bubble")
                LS.set_layer(bw, LS.Layer.OVERLAY)
                LS.set_anchor(bw, LS.Edge.RIGHT, True)
                LS.set_anchor(bw, LS.Edge.BOTTOM, True)
                LS.set_keyboard_mode(bw, LS.KeyboardMode.NONE)
            self.bubble = Gtk.Label(wrap=True, max_width_chars=40, width_chars=8, xalign=0)
            self.bubble.add_css_class("bubble")
            bw.set_child(self.bubble)
            bclick = Gtk.GestureClick()
            bclick.connect("released", lambda *a: (self._hide_toast(), self._open_panel()))
            self.bubble.add_controller(bclick)

            drag = Gtk.GestureDrag()
            drag.connect("drag-begin", self._drag_begin)
            drag.connect("drag-update", self._drag_update)
            drag.connect("drag-end", self._drag_end)
            self.area.add_controller(drag)
            right = Gtk.GestureClick(button=3)
            right.connect("released", lambda *a: self._toggle_panel())
            self.area.add_controller(right)

            self.pop = Gtk.Popover(position=Gtk.PositionType.TOP, has_arrow=False, autohide=True)
            self.pop.add_css_class("parrot-panel")
            self.pop.set_parent(self.area)
            self.pop.connect("closed", lambda *a: setattr(self, "panel_sig", None))

            win.present()
            agent.poll_forever(lambda st: GLib.idle_add(self._on_state, st, priority=GLib.PRIORITY_DEFAULT))
            GLib.timeout_add(90, self._tick)

        # -- placement / drag --------------------------------------------------------------
        def _apply_margins(self):
            if LS and LS.is_layer_window(self.win):
                LS.set_margin(self.win, LS.Edge.RIGHT, int(self.mr))
                LS.set_margin(self.win, LS.Edge.BOTTOM, int(self.mb))
            bw = getattr(self, "bubble_win", None)
            if bw is not None and LS and LS.is_layer_window(bw):
                LS.set_margin(bw, LS.Edge.RIGHT, int(self.mr) + SIZE + 6)
                LS.set_margin(bw, LS.Edge.BOTTOM, int(self.mb) + SIZE // 2 - 18)

        def _cursor(self):
            try:
                return hypr.cursor() if hypr else None
            except Exception:  # noqa: BLE001
                return None

        def _drag_begin(self, g, x, y):
            self.drag0 = (self._cursor(), self.mr, self.mb)
            self.moved = 0.0

        def _drag_update(self, g, ox, oy):
            if not self.drag0:
                return
            c0, r0, b0 = self.drag0
            c = self._cursor()
            if c0 and c:
                dx, dy = c[0] - c0[0], c[1] - c0[1]
            else:
                dx, dy = ox, oy
            self.moved = max(self.moved, abs(dx) + abs(dy))
            if self.moved < 5:
                return
            if self.pop.get_visible():
                self.pop.popdown()
            self._hide_toast()
            self.mr, self.mb = max(0, r0 - dx), max(0, b0 - dy)
            self._apply_margins()

        def _drag_end(self, g, ox, oy):
            moved, self.drag0 = self.moved, None
            if moved >= 5:
                agent.save_settings({"gtk_right": int(self.mr), "gtk_bottom": int(self.mb)})
            else:
                self._toggle_panel()

        # -- drawing ---------------------------------------------------------------------------
        def _draw(self, area, cr, w, h):
            t = time.monotonic()
            if DEBUG:
                self.draws = getattr(self, "draws", 0) + 1
                if self.draws in (1, 2, 10) or self.draws % 200 == 0:
                    print(f"parrot draw #{self.draws} size={w}x{h} state={self.state}", flush=True)
            hop = 0.0
            if self.hop_start:
                hp = (t - self.hop_start) / 0.45
                if hp >= 1:
                    self.hop_start = 0.0
                else:
                    hop = hp
            s = min(w, h) / 100.0
            cr.scale(s, s)
            for sh in shapes(self.state, t, hop):
                k = sh["kind"]
                if k == "oval":
                    x0, y0, x1, y1 = sh["box"]
                    cr.save()
                    cr.translate((x0 + x1) / 2, (y0 + y1) / 2)
                    cr.scale((x1 - x0) / 2, (y1 - y0) / 2)
                    cr.arc(0, 0, 1, 0, 2 * math.pi)
                    cr.restore()
                    if sh.get("fill"):
                        cr.set_source_rgb(*hex_to_rgb(sh["fill"]))
                        cr.fill_preserve() if sh.get("line") and sh.get("w") else cr.fill()
                    if sh.get("line") and sh.get("w"):
                        cr.set_source_rgb(*hex_to_rgb(sh["line"]))
                        cr.set_line_width(sh["w"])
                        cr.stroke()
                elif k == "poly":
                    pts = sh["pts"]
                    cr.move_to(*pts[0])
                    for p in pts[1:]:
                        cr.line_to(*p)
                    cr.close_path()
                    cr.set_source_rgb(*hex_to_rgb(sh["fill"]))
                    cr.fill()
                elif k == "line":
                    pts = sh["pts"]
                    cr.move_to(*pts[0])
                    for p in pts[1:]:
                        cr.line_to(*p)
                    cr.set_source_rgb(*hex_to_rgb(sh["line"]))
                    cr.set_line_width(sh["w"])
                    cr.set_line_cap(cairo.LINE_CAP_ROUND)
                    cr.set_line_join(cairo.LINE_JOIN_ROUND)
                    cr.stroke()

        def _tick(self):
            if self.state not in ("off", "noagent") or self.hop_start:
                self.area.queue_draw()
            return True

        # -- state -----------------------------------------------------------------------------
        def _on_state(self, st):
            prev = self.st
            self.st = st
            state, _ = summary(st)
            if state != self.state:
                self.state = state
                self.area.queue_draw()
            if st:
                flags = (st["enabled"], st["peer_enabled"], st["connected"])
                if prev and self.last_flags and flags != self.last_flags:
                    self._announce(prev, st)
                self.last_flags = flags
                if self.last_seq is not None and st["seq"] != self.last_seq and st["history"]:
                    top = st["history"][0]
                    who = "Copied" if top["from"] == "here" else f"From {top['from']}"
                    self._toast(f"{who}: {preview(top, 70)}")
                    self.hop_start = time.monotonic()
                self.last_seq = st["seq"]
            if self.pop.get_visible():
                self._fill_panel()
            return False

        def _announce(self, prev, st):
            peer = st.get("peer") or "the other laptop"
            if st["connected"] and not prev["connected"]:
                msg = f"Found {peer}"
            elif prev["connected"] and not st["connected"]:
                msg = f"Lost {peer}"
            elif st["peer_enabled"] != prev["peer_enabled"]:
                if st["peer_enabled"] and not st["enabled"]:
                    msg = f"{peer} switched on. Click me to join!"
                else:
                    msg = f"{peer} switched {'on' if st['peer_enabled'] else 'off'}"
            elif st["enabled"] != prev["enabled"]:
                msg = "Sharing with " + peer if st["sharing"] else ("Switched on" if st["enabled"] else "Switched off")
                if st["enabled"] and not st["sharing"] and st["connected"]:
                    msg = f"On. Waiting for {peer} to switch on"
            else:
                return
            self._toast(msg)

        # -- toast -----------------------------------------------------------------------------
        def _toast(self, text):
            if self.pop.get_visible():
                return
            self.bubble.set_text(text)
            self._apply_margins()
            self.bubble_win.present()
            self.toast_id += 1
            tid = self.toast_id
            GLib.timeout_add(4200, lambda: (self._hide_toast() if tid == self.toast_id else None, False)[1])

        def _hide_toast(self):
            self.bubble_win.set_visible(False)

        # -- panel -----------------------------------------------------------------------------
        def _toggle_panel(self):
            if self.pop.get_visible():
                self.pop.popdown()
            else:
                self._open_panel()

        def _open_panel(self):
            self._hide_toast()
            self.panel_sig = None
            self._fill_panel()
            self.pop.popup()

        def _cmd(self, cmd):
            agent.run_async(cmd, lambda r: GLib.idle_add(self._on_state, agent.state()))

        def _fill_panel(self):
            st = self.st
            sig = None if st is None else (st["enabled"], st["peer_enabled"], st["connected"], st["mode"],
                                           st["seq"], st.get("peer"), int(time.time() // 30))
            if sig == self.panel_sig and self.pop.get_child():
                return
            self.panel_sig = sig
            V, H = Gtk.Orientation.VERTICAL, Gtk.Orientation.HORIZONTAL

            def label(text, *classes, **kw):
                lab = Gtk.Label(label=text, xalign=0, **kw)
                for c in classes:
                    lab.add_css_class(c)
                return lab

            def button(text, cb, *classes):
                b = Gtk.Button(label=text)
                for c in classes:
                    b.add_css_class(c)
                b.connect("clicked", lambda *_: cb())
                return b

            root = Gtk.Box(orientation=V, spacing=6)
            root.set_size_request(320, -1)
            head = Gtk.Box(orientation=H, spacing=6)
            head.append(label("Malaang", "title"))
            name = (st or {}).get("name") or "this laptop"
            head.append(label(f"on {name}", "muted", hexpand=True))
            head.append(button("✕", self.pop.popdown, "x"))
            root.append(head)

            state, line = summary(st)
            on = bool(st and st["enabled"])
            pw = Gtk.Box(orientation=H, spacing=10, margin_top=6)
            pw.append(button("⏻  ON" if on else "⏻  OFF", lambda: self._cmd("toggle"),
                             "power-on" if on else "power-off"))
            pw.append(label("Your switch. Both laptops\nmust be ON to share.", "muted"))
            root.append(pw)

            card = Gtk.Box(orientation=V, spacing=2)
            card.add_css_class("card")
            peer = (st or {}).get("peer") or "other laptop"

            def row(text, value, ok):
                r = Gtk.Box(orientation=H, spacing=6)
                r.append(label("●", "good" if ok is True else ("warn" if ok is None else "off")))
                r.append(label(text, hexpand=True))
                r.append(label(value, "muted"))
                card.append(r)

            if st is None:
                row(name, "starting TwinDesk…", None)
            else:
                row(f"{name} (this laptop)", "ON" if st["enabled"] else "OFF", st["enabled"])
                if st["connected"]:
                    row(peer, "ON" if st["peer_enabled"] else "OFF", st["peer_enabled"])
                else:
                    row(peer, "not found yet", None)
            cls = {"sharing": "good", "remote": "info", "waiting": "warn", "off": "off", "noagent": "bad"}[state]
            card.append(label(line, cls, wrap=True, margin_top=4))
            root.append(card)

            hist = (st or {}).get("history") or []
            root.append(label("Copied now", "h"))
            if not hist:
                root.append(label("Nothing copied yet. Press Ctrl+C anywhere.", "muted"))
            else:
                top = hist[0]
                c2 = Gtk.Box(orientation=V, spacing=3)
                c2.add_css_class("card")
                src = "copied here" if top["from"] == "here" else f"from {top['from']}"
                c2.append(label(f"{src} · {ago(top['t'])}", "muted"))
                if top["kind"] == "text":
                    text = top["text"]
                    lines = text.splitlines()
                    shown = "\n".join(lines[:6])
                    if len(shown) > 400:
                        shown = shown[:399] + "…"
                    elif len(lines) > 6:
                        shown += "\n…"
                    c2.append(label(shown, "mono", wrap=True, selectable=False, max_width_chars=40))
                    c2.append(label(f"{top.get('chars', len(text))} characters", "muted"))
                elif top["kind"] == "image":
                    c2.append(label("🖼 " + image_label(top)))
                else:
                    for n in (top.get("names") or [])[:5]:
                        c2.append(label("📄 " + n))
                    if top.get("count", 0) > 5:
                        c2.append(label(f"+{top['count'] - 5} more", "muted"))
                root.append(c2)
                if len(hist) > 1:
                    root.append(label("Recent", "h"))
                    for i, item in enumerate(hist[1:9], start=1):
                        r = Gtk.Box(orientation=H, spacing=4)
                        src = "" if item["from"] == "here" else f"  ({item['from']})"
                        r.append(label(preview(item, 34) + src, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
                        r.append(button("Copy", lambda i=i: self._cmd(f"copy {i}")))
                        r.append(button("✕", lambda i=i: self._cmd(f"forget {i}"), "x"))
                        root.append(r)
            foot = Gtk.Box(orientation=H, spacing=6, margin_top=10)
            if hist:
                foot.append(button("Clear history", lambda: self._cmd("clear")))
            foot.append(Gtk.Box(hexpand=True))
            foot.append(button("Hide Malaang", self.quit))
            root.append(foot)
            self.pop.set_child(root)

    app = Parrot()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())

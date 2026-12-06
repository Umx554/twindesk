"""Parrot for Windows (Tk + Pillow): a little always-on-top parrot that shows and switches TwinDesk,
and shows what is on the clipboard (with a history you can copy from again)."""
from __future__ import annotations

import ctypes
import queue
import sys
import time
import tkinter as tk

from PIL import Image, ImageTk

from .client import Agent, ago, image_label, preview, summary
from .render_pil import render

KEY = "#010203"  # transparent colour key around the round badge
BG, CARD, FG, MUTED = "#1d2230", "#272e40", "#e9ecf3", "#9aa3b5"
GREEN, AMBER, GREY, RED, BLUE = "#3ccf7a", "#f0ad4e", "#7b8190", "#e0605c", "#4aa3ff"
FONT = "Segoe UI"


def _dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def _work_area():
    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
    r = RECT()
    if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):  # SPI_GETWORKAREA
        return r.l, r.t, r.r, r.b
    return None


def _single_instance() -> bool:
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    _single_instance.handle = k32.CreateMutexW(None, False, "Local\\TwinDeskParrot")
    return k32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


class ParrotApp:
    def __init__(self, agent: Agent):
        self.agent = agent
        self.q: queue.Queue = queue.Queue()
        self.st = None
        self.state = "noagent"
        self.last_seq = None
        self.last_flags = None
        self.hop_start = 0.0
        self.panel = None
        self.panel_sig = None
        self.toast = None
        self.toast_after = None
        self.drag = None

        self.root = tk.Tk()
        self.root.withdraw()
        self.scale = self.root.winfo_fpixels("1i") / 96.0
        self.size = int(84 * self.scale)
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=KEY)
        self.root.attributes("-transparentcolor", KEY)
        self.label = tk.Label(self.root, bg=KEY, bd=0, highlightthickness=0, cursor="hand2")
        self.label.pack()
        self._place_initial()
        self.label.bind("<ButtonPress-1>", self._press)
        self.label.bind("<B1-Motion>", self._motion)
        self.label.bind("<ButtonRelease-1>", self._release)
        self.label.bind("<Button-3>", self._menu)
        self.root.deiconify()
        self._draw(force=True)
        self.agent.poll_forever(lambda st: self.q.put(st))
        self.root.after(100, self._pump)
        self.root.after(90, self._animate)

    # ---- placement -------------------------------------------------------------------------
    def _place_initial(self) -> None:
        s = self.agent.load_settings()
        wa = _work_area() or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        x = s.get("win_x", wa[2] - self.size - int(24 * self.scale))
        y = s.get("win_y", wa[3] - self.size - int(24 * self.scale))
        vx, vy = self.root.winfo_vrootx(), self.root.winfo_vrooty()
        vw, vh = self.root.winfo_vrootwidth(), self.root.winfo_vrootheight()
        x = min(max(x, vx), vx + vw - self.size)
        y = min(max(y, vy), vy + vh - self.size)
        self.root.geometry(f"{self.size}x{self.size}+{int(x)}+{int(y)}")

    def _press(self, e) -> None:
        self.drag = (e.x_root, e.y_root, self.root.winfo_x(), self.root.winfo_y(), False)

    def _motion(self, e) -> None:
        if not self.drag:
            return
        sx, sy, wx, wy, moved = self.drag
        dx, dy = e.x_root - sx, e.y_root - sy
        if not moved and abs(dx) + abs(dy) < 5:
            return
        self.drag = (sx, sy, wx, wy, True)
        self.root.geometry(f"+{wx + dx}+{wy + dy}")
        if self.panel:
            self._close_panel()
        self._hide_toast()

    def _release(self, e) -> None:
        d, self.drag = self.drag, None
        if d and d[4]:
            self.agent.save_settings({"win_x": self.root.winfo_x(), "win_y": self.root.winfo_y()})
        else:
            self._toggle_panel()

    def _menu(self, e) -> None:
        m = tk.Menu(self.root, tearoff=0)
        on = bool(self.st and self.st.get("enabled"))
        m.add_command(label="Switch OFF" if on else "Switch ON", command=self._toggle_power)
        m.add_command(label="Open panel", command=self._open_panel)
        m.add_separator()
        m.add_command(label="Hide Malaang (sharing keeps running)", command=self.root.destroy)
        m.add_command(label="Quit everything", command=self._quit_all)
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    # ---- state -----------------------------------------------------------------------------
    def _pump(self) -> None:
        latest = "none"
        try:
            while True:
                latest = self.q.get_nowait()
        except queue.Empty:
            pass
        if latest != "none":
            self._on_state(latest)
        self.root.after(150, self._pump)

    def _on_state(self, st) -> None:
        prev = self.st
        self.st = st
        state, _ = summary(st)
        changed = state != self.state
        self.state = state
        if st:
            flags = (st["enabled"], st["peer_enabled"], st["connected"])
            if prev and self.last_flags and flags != self.last_flags:
                self._announce(prev, st)
            self.last_flags = flags
            if self.last_seq is not None and st["seq"] != self.last_seq and st["history"]:
                top = st["history"][0]
                who = "Copied" if top["from"] == "here" else f"From {top['from']}"
                self._show_toast(f"{who}: {preview(top, 70)}")
                self.hop_start = time.monotonic()
            self.last_seq = st["seq"]
        if changed:
            self._draw(force=True)
        if self.panel:
            self._refresh_panel()

    def _announce(self, prev, st) -> None:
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
        self._show_toast(msg)

    # ---- drawing ---------------------------------------------------------------------------
    def _draw(self, force=False) -> None:
        t = time.monotonic()
        hop = 0.0
        if self.hop_start:
            hp = (t - self.hop_start) / 0.45
            if hp >= 1:
                self.hop_start = 0.0
            else:
                hop = hp
        img = render(self.state, t, self.size, hop)
        bg = Image.new("RGBA", img.size, (1, 2, 3, 255))
        bg.alpha_composite(img)
        self._photo = ImageTk.PhotoImage(bg.convert("RGB"))
        self.label.configure(image=self._photo)

    def _animate(self) -> None:
        if self.state not in ("off", "noagent") or self.hop_start:
            self._draw()
        self.root.after(90, self._animate)

    # ---- toast -----------------------------------------------------------------------------
    def _show_toast(self, text: str) -> None:
        if self.panel:
            return
        self._hide_toast()
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=BG, highlightthickness=1, highlightbackground="#3a4258")
        tk.Label(w, text=text, bg=BG, fg=FG, font=(FONT, 10), wraplength=int(260 * self.scale),
                 justify="left", padx=int(10 * self.scale), pady=int(7 * self.scale)).pack()
        w.update_idletasks()
        rx, ry = self.root.winfo_x(), self.root.winfo_y()
        x = rx - w.winfo_width() - int(6 * self.scale)
        if x < self.root.winfo_vrootx():
            x = rx + self.size + int(6 * self.scale)
        y = ry + (self.size - w.winfo_height()) // 2
        w.geometry(f"+{x}+{y}")
        w.bind("<Button-1>", lambda e: (self._hide_toast(), self._open_panel()))
        for c in w.winfo_children():
            c.bind("<Button-1>", lambda e: (self._hide_toast(), self._open_panel()))
        self.toast = w
        self.toast_after = self.root.after(4200, self._hide_toast)

    def _hide_toast(self) -> None:
        if self.toast_after:
            self.root.after_cancel(self.toast_after)
            self.toast_after = None
        if self.toast:
            self.toast.destroy()
            self.toast = None

    # ---- panel -----------------------------------------------------------------------------
    def _toggle_panel(self) -> None:
        if self.panel:
            self._close_panel()
        else:
            self._open_panel()

    def _open_panel(self) -> None:
        self._hide_toast()
        if self.panel:
            return
        p = tk.Toplevel(self.root)
        p.overrideredirect(True)
        p.attributes("-topmost", True)
        p.configure(bg=BG, highlightthickness=1, highlightbackground="#3a4258")
        p.bind("<Escape>", lambda e: self._close_panel())
        self.panel = p
        self.panel_sig = None
        self._refresh_panel()

    def _close_panel(self) -> None:
        if self.panel:
            self.panel.destroy()
            self.panel = None

    def _place_panel(self) -> None:
        p = self.panel
        p.update_idletasks()
        pw, ph = p.winfo_reqwidth(), p.winfo_reqheight()
        rx, ry = self.root.winfo_x(), self.root.winfo_y()
        wa = _work_area() or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        gap = int(8 * self.scale)
        x = rx + self.size - pw
        y = ry - ph - gap
        if y < wa[1]:
            y = ry + self.size + gap
        x = min(max(x, wa[0] + gap), wa[2] - pw - gap)
        y = min(max(y, wa[1] + gap), wa[3] - ph - gap)
        p.geometry(f"+{x}+{y}")

    def _btn(self, parent, text, cmd, bg=CARD, fg=FG, bold=False, size=10, padx=10, pady=4):
        b = tk.Label(parent, text=text, bg=bg, fg=fg, font=(FONT, size, "bold" if bold else "normal"),
                     padx=int(padx * self.scale), pady=int(pady * self.scale), cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        hover = "#353d54" if bg == CARD else bg
        b.bind("<Enter>", lambda e: b.configure(bg=hover))
        b.bind("<Leave>", lambda e: b.configure(bg=bg))
        return b

    def _refresh_panel(self) -> None:
        st = self.st
        sig = None if st is None else (st["enabled"], st["peer_enabled"], st["connected"], st["mode"], st["seq"],
                                       st.get("peer"), int(time.time() // 30))
        if sig == self.panel_sig and self.panel.winfo_children():
            return
        self.panel_sig = sig
        p = self.panel
        for c in p.winfo_children():
            c.destroy()
        pad = int(14 * self.scale)
        width = int(330 * self.scale)
        frame = tk.Frame(p, bg=BG, padx=pad, pady=pad, width=width)
        frame.pack(fill="both")

        head = tk.Frame(frame, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="Malaang", bg=BG, fg=FG, font=(FONT, 13, "bold")).pack(side="left")
        name = (st or {}).get("name") or "this laptop"
        tk.Label(head, text=f"  on {name}", bg=BG, fg=MUTED, font=(FONT, 10)).pack(side="left", pady=(3, 0))
        self._btn(head, "✕", self._close_panel, bg=BG, fg=MUTED, padx=4, pady=0).pack(side="right")

        state, line = summary(st)
        on = bool(st and st["enabled"])
        pw = tk.Frame(frame, bg=BG)
        pw.pack(fill="x", pady=(int(10 * self.scale), int(6 * self.scale)))
        self._btn(pw, "⏻  ON" if on else "⏻  OFF", self._toggle_power, bg=GREEN if on else "#3a4050",
                  fg="#0f1a12" if on else FG, bold=True, size=12, padx=18, pady=6).pack(side="left")
        tk.Label(pw, text="Your switch. Both laptops\nmust be ON to share.", bg=BG, fg=MUTED,
                 font=(FONT, 9), justify="left").pack(side="left", padx=int(10 * self.scale))

        rows = tk.Frame(frame, bg=CARD, padx=int(10 * self.scale), pady=int(8 * self.scale))
        rows.pack(fill="x", pady=(int(4 * self.scale), 0))
        peer = (st or {}).get("peer") or "other laptop"

        def row(label, value, col):
            r = tk.Frame(rows, bg=CARD)
            r.pack(fill="x")
            tk.Label(r, text="●", bg=CARD, fg=col, font=(FONT, 10)).pack(side="left")
            tk.Label(r, text=label, bg=CARD, fg=FG, font=(FONT, 10)).pack(side="left", padx=(4, 0))
            tk.Label(r, text=value, bg=CARD, fg=MUTED, font=(FONT, 10)).pack(side="right")

        if st is None:
            row(name, "starting TwinDesk…", RED)
        else:
            row(f"{name} (this laptop)", "ON" if st["enabled"] else "OFF", GREEN if st["enabled"] else GREY)
            if st["connected"]:
                row(peer, "ON" if st["peer_enabled"] else "OFF", GREEN if st["peer_enabled"] else GREY)
            else:
                row(peer, "not found yet", AMBER)
        col = {"sharing": GREEN, "remote": BLUE, "waiting": AMBER, "off": GREY, "noagent": RED}[state]
        tk.Label(rows, text=line, bg=CARD, fg=col, font=(FONT, 10, "bold"), wraplength=width - 4 * pad,
                 justify="left").pack(fill="x", anchor="w", pady=(int(6 * self.scale), 0))

        hist = (st or {}).get("history") or []
        tk.Label(frame, text="Copied now", bg=BG, fg=FG, font=(FONT, 11, "bold")).pack(
            anchor="w", pady=(int(12 * self.scale), int(4 * self.scale)))
        if not hist:
            tk.Label(frame, text="Nothing copied yet. Press Ctrl+C anywhere.", bg=BG, fg=MUTED,
                     font=(FONT, 10)).pack(anchor="w")
        else:
            top = hist[0]
            card = tk.Frame(frame, bg=CARD, padx=int(10 * self.scale), pady=int(8 * self.scale))
            card.pack(fill="x")
            src = "copied here" if top["from"] == "here" else f"from {top['from']}"
            meta = tk.Frame(card, bg=CARD)
            meta.pack(fill="x")
            tk.Label(meta, text=f"{src} · {ago(top['t'])}", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left")
            if top["kind"] == "text":
                text = top["text"]
                lines = text.splitlines()
                shown = "\n".join(lines[:6])
                if len(shown) > 400:
                    shown = shown[:399] + "…"
                elif len(lines) > 6:
                    shown += "\n…"
                tk.Label(card, text=shown, bg=CARD, fg=FG, font=("Consolas", 10), justify="left", anchor="w",
                         wraplength=width - 4 * pad).pack(fill="x", pady=(int(4 * self.scale), 0))
                tk.Label(card, text=f"{top.get('chars', len(text))} characters", bg=CARD, fg=MUTED,
                         font=(FONT, 9)).pack(anchor="w")
            elif top["kind"] == "image":
                tk.Label(card, text="🖼 " + image_label(top), bg=CARD, fg=FG, font=(FONT, 10), anchor="w").pack(
                    fill="x", pady=(int(4 * self.scale), 0))
            else:
                for n in (top.get("names") or [])[:5]:
                    tk.Label(card, text="📄 " + n, bg=CARD, fg=FG, font=(FONT, 10), anchor="w").pack(fill="x")
                if top.get("count", 0) > 5:
                    tk.Label(card, text=f"+{top['count'] - 5} more", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")

            if len(hist) > 1:
                tk.Label(frame, text="Recent", bg=BG, fg=FG, font=(FONT, 11, "bold")).pack(
                    anchor="w", pady=(int(12 * self.scale), int(4 * self.scale)))
                for i, item in enumerate(hist[1:9], start=1):
                    r = tk.Frame(frame, bg=BG)
                    r.pack(fill="x", pady=1)
                    self._btn(r, "✕", lambda i=i: self._cmd(f"forget {i}"), bg=BG, fg=MUTED, padx=3, pady=1,
                              size=9).pack(side="right")
                    self._btn(r, "Copy", lambda i=i: self._copy(i), padx=8, pady=1, size=9).pack(side="right")
                    src = "" if item["from"] == "here" else f"  ({item['from']})"
                    tk.Label(r, text=preview(item, 34) + src, bg=BG, fg=FG, font=(FONT, 10), anchor="w").pack(
                        side="left", fill="x")

        foot = tk.Frame(frame, bg=BG)
        foot.pack(fill="x", pady=(int(12 * self.scale), 0))
        if hist:
            self._btn(foot, "Clear history", lambda: self._cmd("clear"), size=9, padx=8, pady=2).pack(side="left")
        self._btn(foot, "Hide Malaang", self.root.destroy, size=9, padx=8, pady=2).pack(side="right")
        self._place_panel()

    # ---- actions ---------------------------------------------------------------------------
    def _cmd(self, cmd: str) -> None:
        self.agent.run_async(cmd, lambda r: self.q.put(self.agent.state()))

    def _toggle_power(self) -> None:
        self._cmd("toggle")

    def _copy(self, i: int) -> None:
        def done(r):
            self.q.put(self.agent.state())
        self.agent.run_async(f"copy {i}", done)

    def _quit_all(self) -> None:
        self.agent.command("quit")
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main(config_path: str | None = None) -> int:
    _dpi_aware()
    if not _single_instance():
        return 0
    agent = Agent(config_path)
    if agent.state() is None:
        agent.start_agent()
    ParrotApp(agent).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Clipboard sending (Outbox) and received-file staging (Inbox)."""
from __future__ import annotations

import os
import queue
import secrets
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field

from . import protocol as P
from .crypto import MAX_FRAME
from .log import log

CHUNK = 256 * 1024
MAX_ENTRIES = 200_000
IS_WIN = sys.platform == "win32"
_WIN_BAD = set('<>:"/\\|?*')
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def safe_parts(rel: str) -> list[str]:
    """Split a peer-supplied relative path into safe local components (no .., no drive, no device names)."""
    out = []
    for part in str(rel).replace("\\", "/").split("/"):
        if part in ("", ".", ".."):
            continue
        part = "".join("_" if (ord(c) < 32 or (IS_WIN and c in _WIN_BAD)) else c for c in part)
        if IS_WIN:
            part = part.rstrip(" .") or "_"
            if part.split(".")[0].upper() in _WIN_RESERVED:
                part = "_" + part
        out.append(part[:255])
    if not out:
        raise ValueError(f"unusable path {rel!r}")
    return out


class Outbox:
    """Sends local clipboard changes to the peer, newest first: a new copy cancels a running transfer."""

    def __init__(self, core):
        self.core = core
        self.q: queue.Queue = queue.Queue()
        self.gen = 0
        threading.Thread(target=self._run, name="outbox", daemon=True).start()

    def submit(self, kind: str, data) -> None:
        self.gen += 1
        self.q.put((self.gen, kind, data))

    def cancel(self) -> None:
        self.gen += 1

    def _run(self) -> None:
        while True:
            gen, kind, data = self.q.get()
            if gen != self.gen:
                continue
            sess = self.core.session
            if sess is None:
                continue
            try:
                if kind == "text":
                    frame = P.pack(P.CLIP_TEXT, {"text": data})
                    if len(frame) > MAX_FRAME - 1024:
                        log.info("Copied text is too large to sync (%s)", human(len(frame)))
                        continue
                    sess.send_bulk(frame)
                    log.debug("Sent clipboard text (%d chars)", len(data))
                elif kind == "image":
                    mime, raw = data
                    frame = P.pack(P.CLIP_IMAGE, mime, raw)
                    if len(frame) > MAX_FRAME - 1024:
                        self.core.notify("TwinDesk: image not sent", f"{human(len(raw))} is too large to share")
                        continue
                    sess.send_bulk(frame)
                    log.info("Sent clipboard image (%s, %s)", mime, human(len(raw)))
                else:
                    self._send_files(sess, gen, data)
            except Exception as e:  # noqa: BLE001 - a failed send means the connection is gone
                log.warning("Clipboard send failed: %s", e)
                if self.core.link:
                    self.core.link.drop(sess, f"send failed: {e}")

    def _collect(self, paths: list[str]):
        roots, entries, total, used = [], [], 0, set()
        for p in paths:
            p = os.path.abspath(p)
            if not os.path.exists(p):
                continue
            name = os.path.basename(p.rstrip("\\/")) or "item"
            base, n = name, 2
            while name in used:
                name = f"{base} ({n})"
                n += 1
            used.add(name)
            roots.append(name)
            if os.path.isdir(p):
                entries.append({"p": name, "s": 0, "d": True, "src": None})
                for dirpath, dirnames, filenames in os.walk(p):
                    rel = os.path.relpath(dirpath, p)
                    prefix = name if rel == "." else name + "/" + rel.replace(os.sep, "/")
                    for d in sorted(dirnames):
                        entries.append({"p": f"{prefix}/{d}", "s": 0, "d": True, "src": None})
                    for f in sorted(filenames):
                        full = os.path.join(dirpath, f)
                        try:
                            size = os.path.getsize(full)
                        except OSError:
                            continue
                        entries.append({"p": f"{prefix}/{f}", "s": size, "d": False, "src": full})
                        total += size
                    if len(entries) > MAX_ENTRIES:
                        raise ValueError(f"too many files (more than {MAX_ENTRIES})")
            else:
                size = os.path.getsize(p)
                entries.append({"p": name, "s": size, "d": False, "src": p})
                total += size
        return roots, entries, total

    def _alive(self, sess, gen) -> bool:
        return gen == self.gen and self.core.session is sess and self.core.sharing

    def _send_files(self, sess, gen: int, paths: list[str]) -> None:
        try:
            roots, entries, total = self._collect(paths)
        except (OSError, ValueError) as e:
            self.core.notify("TwinDesk: files not sent", str(e))
            return
        if not roots:
            return
        limit = self.core.cfg.max_file_mb * 1024 * 1024
        if total > limit:
            self.core.notify("TwinDesk: files not sent",
                             f"{human(total)} is over the {self.core.cfg.max_file_mb} MB limit (max_file_mb)")
            return
        tid = secrets.randbits(63)
        sess.send_bulk(P.pack(P.FILES_BEGIN, {
            "id": tid, "roots": roots, "total": total,
            "entries": [{"p": e["p"], "s": e["s"], "d": e["d"]} for e in entries],
        }))
        log.info("Sending %d item(s), %s", len(roots), human(total))
        if total > 50 * 1024 * 1024:
            self.core.notify("TwinDesk", f"Sending {len(roots)} item(s), {human(total)}…")
        t0 = time.monotonic()
        for idx, ent in enumerate(entries):
            if ent["d"]:
                continue
            try:
                with open(ent["src"], "rb") as f:
                    while True:
                        if not self._alive(sess, gen):
                            sess.send_bulk(P.pack(P.FILES_CANCEL, tid))
                            log.info("File transfer cancelled")
                            return
                        chunk = f.read(CHUNK)
                        if not chunk:
                            break
                        sess.send_bulk(P.pack(P.FILE_CHUNK, tid, idx, chunk))
            except OSError as e:
                log.warning("Skipping %s: %s", ent["src"], e)
        sess.send_bulk(P.pack(P.FILES_END, tid))
        dt = max(0.001, time.monotonic() - t0)
        log.info("Sent %s in %.1fs (%s/s)", human(total), dt, human(total / dt))


@dataclass
class _Transfer:
    dir: str
    entries: list
    paths: list
    roots: list
    total: int
    fh: object = None
    idx: int = -1
    received: int = 0
    started: float = field(default_factory=time.monotonic)


class Inbox:
    """Receives files into ~/TwinDesk/Incoming/<transfer>/ and then puts them on the local clipboard."""

    def __init__(self, core):
        self.core = core
        self.active: dict[int, _Transfer] = {}
        self.lock = threading.Lock()

    @property
    def base(self) -> str:
        return self.core.cfg.incoming_dir

    def cleanup_old(self, max_age: float = 24 * 3600) -> None:
        if not os.path.isdir(self.base):
            return
        now = time.time()
        for name in os.listdir(self.base):
            p = os.path.join(self.base, name)
            try:
                if os.path.isdir(p) and now - os.path.getmtime(p) > max_age:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass

    def handle(self, sess, t: int, val) -> None:
        with self.lock:
            try:
                self._handle(t, val)
            except Exception as e:  # noqa: BLE001 - never let a bad transfer kill the connection
                log.exception("Receiving files failed: %s", e)
                self.core.notify("TwinDesk: receiving files failed", str(e))
                tid = val[0] if isinstance(val, tuple) else (val.get("id") if isinstance(val, dict) else None)
                self._abort(tid)

    def _inside(self, root: str, parts: list[str]) -> str:
        full = os.path.abspath(os.path.join(root, *parts))
        if os.path.commonpath([root, full]) != root:
            raise ValueError("path escapes the incoming folder")
        return full

    def _handle(self, t: int, val) -> None:
        if t == P.FILES_BEGIN:
            if not (self.core.sharing and self.core.cfg.files):
                return
            tid = int(val["id"])
            d = os.path.abspath(os.path.join(self.base, f"{time.strftime('%Y%m%d-%H%M%S')}-{tid & 0xFFFFFF:06x}"))
            os.makedirs(d, exist_ok=True)
            paths = []
            for ent in val["entries"]:
                full = self._inside(d, safe_parts(ent["p"]))
                paths.append(full)
                if ent.get("d"):
                    os.makedirs(full, exist_ok=True)
            roots = [self._inside(d, safe_parts(r)[:1]) for r in val["roots"]]
            total = int(val.get("total", 0))
            self.active[tid] = _Transfer(d, val["entries"], paths, roots, total)
            if total > 50 * 1024 * 1024:
                self.core.notify("TwinDesk", f"Receiving {len(roots)} item(s), {human(total)}…")
        elif t == P.FILE_CHUNK:
            tid, idx, data = val
            tr = self.active.get(tid)
            if tr is None:
                return
            if not (0 <= idx < len(tr.paths)) or tr.entries[idx].get("d"):
                raise ValueError(f"bad file index {idx}")
            if tr.idx != idx:
                if tr.fh:
                    tr.fh.close()
                path = tr.paths[idx]
                os.makedirs(os.path.dirname(path), exist_ok=True)
                tr.fh = open(path, "wb")
                tr.idx = idx
            tr.fh.write(data)
            tr.received += len(data)
        elif t == P.FILES_END:
            (tid,) = val
            tr = self.active.pop(tid, None)
            if tr is None:
                return
            if tr.fh:
                tr.fh.close()
            for ent, path in zip(tr.entries, tr.paths):
                if not ent.get("d") and not os.path.exists(path) and int(ent.get("s", 0)) == 0:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    open(path, "wb").close()
            ready = [r for r in tr.roots if os.path.exists(r)]
            dt = max(0.001, time.monotonic() - tr.started)
            log.info("Received %d item(s), %s in %.1fs -> %s", len(ready), human(tr.received), dt, tr.dir)
            if ready and self.core.sharing and self.core.platform.clipboard:
                self.core.platform.clipboard.set_files(ready)
                self.core.post(("received_files", ready, None))
                self.core.notify("TwinDesk", f"{len(ready)} item(s) ready to paste ({human(tr.received)})")
        elif t == P.FILES_CANCEL:
            (tid,) = val
            self._abort(tid)

    def _abort(self, tid) -> None:
        tr = self.active.pop(tid, None) if tid is not None else None
        if tr is None:
            return
        try:
            if tr.fh:
                tr.fh.close()
        except OSError:
            pass
        shutil.rmtree(tr.dir, ignore_errors=True)

    def abort_all(self) -> None:
        with self.lock:
            for tid in list(self.active):
                self._abort(tid)

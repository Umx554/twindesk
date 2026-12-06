"""In-memory platform used by the tests: records everything, injects nothing."""
from __future__ import annotations

import threading


class NullCapture:
    def __init__(self):
        self.core = None
        self.captured = False
        self.released: list[float] = []

    def edge(self, pos: float) -> None:  # test helper: pretend the cursor hit the edge
        self.captured = True
        self.core.post(("edge", pos))

    def release(self, pos: float) -> None:
        self.captured = False
        self.released.append(pos)


class NullInjector:
    can_receive = True

    def __init__(self):
        self.events: list = []
        self.leave_next = False

    def enter(self, pos):
        self.events.append(("enter", pos))

    def motion(self, dx, dy):
        self.events.append(("motion", dx, dy))
        if self.leave_next:
            self.leave_next = False
            return 0.75
        return None

    def button(self, b, pressed):
        self.events.append(("button", b, pressed))

    def wheel(self, v, h):
        self.events.append(("wheel", v, h))

    def release_all(self):
        self.events.append(("release_all",))


class NullClipboard:
    def __init__(self):
        self.cb = None
        self.texts: list[str] = []
        self.files: list[list[str]] = []
        self.images: list[tuple[str, bytes]] = []
        self.changed = threading.Event()

    def start(self, cb):
        self.cb = cb

    def trigger(self, kind, data):  # test helper: pretend the user copied something
        self.cb(kind, data)

    def set_text(self, text):
        self.texts.append(text)
        self.changed.set()

    def set_files(self, paths):
        self.files.append(list(paths))
        self.changed.set()

    def set_image(self, mime, data):
        self.images.append((mime, data))
        self.changed.set()


class NullUI:
    def __init__(self):
        self.states: list = []
        self.notes: list = []

    def set_state(self, state, detail):
        self.states.append(state)

    def notify(self, title, msg):
        self.notes.append((title, msg))


class NullPlatform:
    def __init__(self, cfg):
        self.capture = NullCapture()
        self.injector = NullInjector()
        self.clipboard = NullClipboard()
        self.ui = NullUI()

    def start(self, core):
        self.capture.core = core
        self.clipboard.start(lambda kind, data: core.post(("clip", kind, data)))

    def stop(self):
        pass

"""HyprIPC.move_cursor picks the Lua (Hyprland >= 0.55) or classic dispatcher syntax."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import types
sys.modules.setdefault("evdev", types.SimpleNamespace(UInput=None, ecodes=types.SimpleNamespace()))
from twindesk.platform_linux import HyprIPC


def make(lua_ok: bool):
    ipc = HyprIPC.__new__(HyprIPC)
    ipc.path, ipc.lua, ipc.sent = "x", None, []

    def request(cmd):
        ipc.sent.append(cmd)
        if cmd.startswith("/dispatch hl."):
            return b"ok" if lua_ok else b"Invalid dispatcher"
        return b"ok"
    ipc.request = request
    return ipc


new = make(True)
new.move_cursor(10.4, 20.6); new.move_cursor(1, 2)
assert new.sent == ["/dispatch hl.dsp.cursor.move({x=10,y=21})", "/dispatch hl.dsp.cursor.move({x=1,y=2})"], new.sent
assert new.lua is True

old = make(False)
old.move_cursor(10, 20); old.move_cursor(3, 4)
assert old.sent == ["/dispatch hl.dsp.cursor.move({x=10,y=20})", "/dispatch movecursor 10 20", "/dispatch movecursor 3 4"], old.sent
assert old.lua is False
print("ALL HYPR IPC TESTS PASSED")

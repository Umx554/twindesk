"""Windows: low-level mouse hook (capture), SendInput (injection), clipboard, tray icon, hotkey.

Only the MOUSE is captured. Keyboards are never touched, so each laptop's keyboard keeps typing
on its own machine.
"""
from __future__ import annotations

import ctypes
import os
import struct
import threading
import time
from collections import deque
from ctypes import wintypes as wt

from . import protocol as P
from .geometry import (at_edge, beyond, clamp_point, edge_fraction, entry_point, in_corner, toward)
from .log import log

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
HANDLE = ctypes.c_void_p
INJECT_MAGIC = 0x42524447  # "BRDG" in dwExtraInfo marks our own injected events


# ---- structures ---------------------------------------------------------------------------
class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wt.POINT), ("mouseData", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", HANDLE), ("hIcon", HANDLE), ("hCursor", HANDLE),
                ("hbrBackground", HANDLE), ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", HANDLE), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
                ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", HANDLE)]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                ("hbmMask", HANDLE), ("hbmColor", HANDLE)]


def _fn(dll, name, restype, *argtypes):
    f = getattr(dll, name)
    f.restype = restype
    f.argtypes = list(argtypes)
    return f


_int = ctypes.c_int
SetWindowsHookExW = _fn(user32, "SetWindowsHookExW", HANDLE, _int, HOOKPROC, HANDLE, wt.DWORD)
CallNextHookEx = _fn(user32, "CallNextHookEx", LRESULT, HANDLE, _int, wt.WPARAM, wt.LPARAM)
UnhookWindowsHookEx = _fn(user32, "UnhookWindowsHookEx", wt.BOOL, HANDLE)
GetMessageW = _fn(user32, "GetMessageW", wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
TranslateMessage = _fn(user32, "TranslateMessage", wt.BOOL, ctypes.POINTER(wt.MSG))
DispatchMessageW = _fn(user32, "DispatchMessageW", LRESULT, ctypes.POINTER(wt.MSG))
PostMessageW = _fn(user32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
PostQuitMessage = _fn(user32, "PostQuitMessage", None, _int)
DefWindowProcW = _fn(user32, "DefWindowProcW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
RegisterClassW = _fn(user32, "RegisterClassW", wt.ATOM, ctypes.POINTER(WNDCLASSW))
CreateWindowExW = _fn(user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                      _int, _int, _int, _int, wt.HWND, HANDLE, HANDLE, ctypes.c_void_p)
DestroyWindow = _fn(user32, "DestroyWindow", wt.BOOL, wt.HWND)
GetModuleHandleW = _fn(kernel32, "GetModuleHandleW", HANDLE, wt.LPCWSTR)
RegisterHotKey = _fn(user32, "RegisterHotKey", wt.BOOL, wt.HWND, _int, wt.UINT, wt.UINT)
UnregisterHotKey = _fn(user32, "UnregisterHotKey", wt.BOOL, wt.HWND, _int)
SetCursorPos = _fn(user32, "SetCursorPos", wt.BOOL, _int, _int)
GetCursorPos = _fn(user32, "GetCursorPos", wt.BOOL, ctypes.POINTER(wt.POINT))
GetSystemMetrics = _fn(user32, "GetSystemMetrics", _int, _int)
GetAsyncKeyState = _fn(user32, "GetAsyncKeyState", ctypes.c_short, _int)
CreateCursor = _fn(user32, "CreateCursor", HANDLE, HANDLE, _int, _int, _int, _int, ctypes.c_void_p, ctypes.c_void_p)
SetSystemCursor = _fn(user32, "SetSystemCursor", wt.BOOL, HANDLE, wt.DWORD)
SystemParametersInfoW = _fn(user32, "SystemParametersInfoW", wt.BOOL, wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT)
SendInput = _fn(user32, "SendInput", wt.UINT, wt.UINT, ctypes.POINTER(INPUT), _int)
SetTimer = _fn(user32, "SetTimer", ULONG_PTR, wt.HWND, ULONG_PTR, wt.UINT, ctypes.c_void_p)
RegisterWindowMessageW = _fn(user32, "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)
CreatePopupMenu = _fn(user32, "CreatePopupMenu", HANDLE)
AppendMenuW = _fn(user32, "AppendMenuW", wt.BOOL, HANDLE, wt.UINT, ULONG_PTR, wt.LPCWSTR)
TrackPopupMenu = _fn(user32, "TrackPopupMenu", _int, HANDLE, wt.UINT, _int, _int, _int, wt.HWND, ctypes.c_void_p)
DestroyMenu = _fn(user32, "DestroyMenu", wt.BOOL, HANDLE)
SetForegroundWindow = _fn(user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
Shell_NotifyIconW = _fn(shell32, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
CreateBitmap = _fn(gdi32, "CreateBitmap", HANDLE, _int, _int, wt.UINT, wt.UINT, ctypes.c_void_p)
DeleteObject = _fn(gdi32, "DeleteObject", wt.BOOL, HANDLE)
CreateIconIndirect = _fn(user32, "CreateIconIndirect", HANDLE, ctypes.POINTER(ICONINFO))
OpenClipboard = _fn(user32, "OpenClipboard", wt.BOOL, wt.HWND)
CloseClipboard = _fn(user32, "CloseClipboard", wt.BOOL)
EmptyClipboard = _fn(user32, "EmptyClipboard", wt.BOOL)
GetClipboardData = _fn(user32, "GetClipboardData", HANDLE, wt.UINT)
SetClipboardData = _fn(user32, "SetClipboardData", HANDLE, wt.UINT, HANDLE)
IsClipboardFormatAvailable = _fn(user32, "IsClipboardFormatAvailable", wt.BOOL, wt.UINT)
RegisterClipboardFormatW = _fn(user32, "RegisterClipboardFormatW", wt.UINT, wt.LPCWSTR)
GetClipboardSequenceNumber = _fn(user32, "GetClipboardSequenceNumber", wt.DWORD)
AddClipboardFormatListener = _fn(user32, "AddClipboardFormatListener", wt.BOOL, wt.HWND)
GlobalAlloc = _fn(kernel32, "GlobalAlloc", HANDLE, wt.UINT, ctypes.c_size_t)
GlobalLock = _fn(kernel32, "GlobalLock", ctypes.c_void_p, HANDLE)
GlobalUnlock = _fn(kernel32, "GlobalUnlock", wt.BOOL, HANDLE)
GlobalFree = _fn(kernel32, "GlobalFree", HANDLE, HANDLE)
GlobalSize = _fn(kernel32, "GlobalSize", ctypes.c_size_t, HANDLE)
DragQueryFileW = _fn(shell32, "DragQueryFileW", wt.UINT, HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)

# ---- constants ----------------------------------------------------------------------------
WH_MOUSE_LL = 14
WM_DESTROY, WM_CLOSE, WM_TIMER, WM_HOTKEY = 0x0002, 0x0010, 0x0113, 0x0312
WM_CONTEXTMENU, WM_CLIPBOARDUPDATE = 0x007B, 0x031D
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0200, 0x0201, 0x0202, 0x0203
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0204, 0x0205, 0x0207, 0x0208
WM_MOUSEWHEEL, WM_XBUTTONDOWN, WM_XBUTTONUP, WM_MOUSEHWHEEL = 0x020A, 0x020B, 0x020C, 0x020E
WM_APP = 0x8000
WM_APP_TRAY, WM_APP_STATE, WM_APP_NOTIFY, WM_APP_CLIPSET = WM_APP + 1, WM_APP + 2, WM_APP + 3, WM_APP + 4
LLMHF_INJECTED = 0x01
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO, NIIF_NOSOUND = 0x1, 0x10
MF_STRING, MF_GRAYED, MF_SEPARATOR = 0x0, 0x1, 0x800
TPM_RIGHTBUTTON, TPM_BOTTOMALIGN, TPM_NONOTIFY, TPM_RETURNCMD = 0x2, 0x20, 0x80, 0x100
SPI_SETCURSORS = 0x57
CF_UNICODETEXT, CF_HDROP, CF_DIB = 13, 15, 8
GMEM_MOVEABLE = 0x2
HWND_MESSAGE = wt.HWND(-3)
SM_CXSCREEN, SM_CYSCREEN, SM_CXSMICON = 0, 1, 49
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x1, 0x2, 0x4
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x8, 0x10, 0x20, 0x40
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x80, 0x100, 0x800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
VK_BUTTONS = (0x01, 0x02, 0x04, 0x05, 0x06)
OCR_IDS = (32512, 32513, 32514, 32515, 32516, 32640, 32641, 32642, 32643, 32644, 32645, 32646,
           32648, 32649, 32650, 32651)

_BUTTON_MSGS = {
    WM_LBUTTONDOWN: (P.BTN_LEFT, True), WM_LBUTTONUP: (P.BTN_LEFT, False),
    WM_RBUTTONDOWN: (P.BTN_RIGHT, True), WM_RBUTTONUP: (P.BTN_RIGHT, False),
    WM_MBUTTONDOWN: (P.BTN_MIDDLE, True), WM_MBUTTONUP: (P.BTN_MIDDLE, False),
}
_BUTTON_FLAGS = {
    P.BTN_LEFT: (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    P.BTN_RIGHT: (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    P.BTN_MIDDLE: (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    P.BTN_BACK: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 1),
    P.BTN_FORWARD: (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, 2),
}
STATE_COLORS = {"connected": (34, 197, 94), "remote": (59, 130, 246), "waiting": (245, 158, 11),
                "off": (148, 163, 184)}


def virtual_bounds():
    x0, y0 = GetSystemMetrics(SM_XVIRTUALSCREEN), GetSystemMetrics(SM_YVIRTUALSCREEN)
    return (x0, y0, x0 + GetSystemMetrics(SM_CXVIRTUALSCREEN), y0 + GetSystemMetrics(SM_CYVIRTUALSCREEN))


def any_button_down() -> bool:
    return any(GetAsyncKeyState(vk) & 0x8000 for vk in VK_BUTTONS)


def parse_hotkey(spec: str):
    mods, vk = 0, None
    names = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT, "shift": MOD_SHIFT, "win": MOD_WIN}
    special = {"space": 0x20, "pause": 0x13, "scrolllock": 0x91, "insert": 0x2D, "home": 0x24, "end": 0x23}
    for part in spec.lower().replace(" ", "").split("+"):
        if part in names:
            mods |= names[part]
        elif len(part) == 1 and part.isalnum():
            vk = ord(part.upper())
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 24:
            vk = 0x70 + int(part[1:]) - 1
        elif part in special:
            vk = special[part]
        else:
            raise ValueError(f"unknown key '{part}' in hotkey '{spec}'")
    if vk is None:
        raise ValueError(f"hotkey '{spec}' has no key")
    return mods, vk


def make_icon(rgb, size: int):
    r, g, b = rgb
    buf = bytearray(size * size * 4)
    c = (size - 1) / 2
    rad = size * 0.40
    for yy in range(size):
        for xx in range(size):
            d = ((xx - c) ** 2 + (yy - c) ** 2) ** 0.5
            a = max(0.0, min(1.0, rad + 0.5 - d))
            ring = max(0.0, min(1.0, 1.2 - abs(d - rad + 0.8)))  # darker rim for contrast
            k = 1.0 - 0.35 * ring
            i = (yy * size + xx) * 4
            buf[i:i + 4] = bytes((int(b * k), int(g * k), int(r * k), int(a * 255)))
    color_bits = (ctypes.c_ubyte * len(buf)).from_buffer_copy(buf)
    mask_bits = (ctypes.c_ubyte * (((size + 15) // 16) * 2 * size))()
    color = CreateBitmap(size, size, 1, 32, color_bits)
    mask = CreateBitmap(size, size, 1, 1, mask_bits)
    ii = ICONINFO(True, 0, 0, mask, color)
    icon = CreateIconIndirect(ctypes.byref(ii))
    DeleteObject(color)
    DeleteObject(mask)
    return icon


def _message_loop() -> None:
    msg = wt.MSG()
    while GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        TranslateMessage(ctypes.byref(msg))
        DispatchMessageW(ctypes.byref(msg))


def _make_window(class_name: str, wndproc, parent=None) -> int:
    hinst = GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = hinst
    wc.lpszClassName = class_name
    RegisterClassW(ctypes.byref(wc))  # fails harmlessly if already registered
    hwnd = CreateWindowExW(0, class_name, class_name, 0, 0, 0, 0, 0, parent, None, hinst, None)
    if not hwnd:
        raise OSError(ctypes.get_last_error(), f"CreateWindowExW({class_name}) failed")
    return hwnd


# ---- hook + tray + hotkey -----------------------------------------------------------------
class WinShell:
    """One thread owns the mouse hook, the tray icon and the hotkey (all need its message loop)."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.core = None
        self.hwnd = None
        self.ready = threading.Event()
        self.captured = False
        self.park = (0, 0)
        self.hidden = False
        self.state = "waiting"
        self.tooltip = "TwinDesk"
        self.notes: deque = deque()
        self.icons: dict = {}
        self._hook = None
        self._hook_proc = HOOKPROC(self._on_hook)
        self._wndproc = WNDPROC(self._on_wnd)
        self._taskbar_msg = RegisterWindowMessageW("TaskbarCreated")
        self.accept_injected = os.environ.get("TWINDESK_ACCEPT_INJECTED") == "1"  # tests only
        self._thread = None

    def start(self, core) -> None:
        self.core = core
        self._show_cursor(force=True)  # undo a hidden cursor left by a crash
        self._thread = threading.Thread(target=self._run, name="win-shell", daemon=True)
        self._thread.start()
        if not self.ready.wait(5):
            raise RuntimeError("Windows UI thread did not start")

    def stop(self) -> None:
        self._show_cursor()
        if self.hwnd:
            PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        if self._thread:
            self._thread.join(2)

    def _run(self) -> None:
        self.hwnd = _make_window("TwinDeskTrayWindow", self._wndproc)
        size = GetSystemMetrics(SM_CXSMICON) or 16
        self.icons = {k: make_icon(v, size) for k, v in STATE_COLORS.items()}
        self._tray(NIM_ADD)
        try:
            mods, vk = parse_hotkey(self.cfg.hotkey)
            if not RegisterHotKey(self.hwnd, 1, mods | MOD_NOREPEAT, vk):
                log.warning("Hotkey %s is used by another program; use the tray icon instead", self.cfg.hotkey)
        except ValueError as e:
            log.warning("Bad hotkey: %s", e)
        self._install_hook()
        SetTimer(self.hwnd, 1, 30_000, None)
        self.ready.set()
        _message_loop()
        if self._hook:
            UnhookWindowsHookEx(self._hook)
        self._show_cursor()

    def _install_hook(self) -> None:
        # Re-installed every 30s while idle: Windows silently drops hooks that ever respond too slowly.
        new = SetWindowsHookExW(WH_MOUSE_LL, self._hook_proc, GetModuleHandleW(None), 0)
        if not new:
            log.error("Could not install the mouse hook (error %d)", ctypes.get_last_error())
            return
        old, self._hook = self._hook, new
        if old:
            UnhookWindowsHookEx(old)

    # -- mouse hook (runs on this thread for every physical mouse event, must be fast) --
    def _on_hook(self, n_code, w_param, l_param):
        if n_code >= 0:
            try:
                info = MSLLHOOKSTRUCT.from_address(l_param)
                if info.dwExtraInfo != INJECT_MAGIC and (self.accept_injected or not info.flags & LLMHF_INJECTED):
                    if self._mouse(w_param, info):
                        return 1  # swallow: the event goes to the other machine instead
            except Exception:  # noqa: BLE001
                log.exception("mouse hook error")
        return CallNextHookEx(None, n_code, w_param, l_param)

    def _mouse(self, msg: int, info) -> bool:
        core = self.core
        if not self.captured:
            if msg == WM_MOUSEMOVE and core is not None and core.crossing_allowed():
                x, y = info.pt.x, info.pt.y
                b = virtual_bounds()
                side = self.cfg.peer_side
                if (at_edge(side, x, y, b) and not in_corner(side, x, y, b, self.cfg.corner_deadzone)
                        and not any_button_down()):
                    self._begin_capture(edge_fraction(side, x, y, b))
                    return True
            return False
        if msg == WM_MOUSEMOVE:
            dx, dy = info.pt.x - self.park[0], info.pt.y - self.park[1]
            if dx or dy:
                core.post(("motion", dx, dy))
        elif msg in _BUTTON_MSGS:
            core.post(("button", *_BUTTON_MSGS[msg]))
        elif msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            which = (info.mouseData >> 16) & 0xFFFF
            core.post(("button", P.BTN_BACK if which == 1 else P.BTN_FORWARD, msg == WM_XBUTTONDOWN))
        elif msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            delta = ctypes.c_short((info.mouseData >> 16) & 0xFFFF).value
            core.post(("wheel", delta, 0) if msg == WM_MOUSEWHEEL else ("wheel", 0, delta))
        return True

    def _begin_capture(self, pos: float) -> None:
        self.captured = True
        self.park = (GetSystemMetrics(SM_CXSCREEN) // 2, GetSystemMetrics(SM_CYSCREEN) // 2)
        SetCursorPos(*self.park)
        if self.cfg.hide_cursor:
            self._hide_cursor()
        self.core.post(("edge", pos))

    def release(self, pos: float) -> None:
        """Give the mouse back to Windows, placing the cursor at `pos` along the shared edge."""
        if not self.captured:
            return
        x, y = entry_point(self.cfg.peer_side, pos, virtual_bounds())
        self.captured = False
        SetCursorPos(int(x), int(y))
        self._show_cursor()

    def _hide_cursor(self) -> None:
        if self.hidden:
            return
        hinst = GetModuleHandleW(None)
        and_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128))
        xor_mask = (ctypes.c_ubyte * 128)()
        for ocr in OCR_IDS:
            cur = CreateCursor(hinst, 0, 0, 32, 32, and_mask, xor_mask)
            if cur:
                SetSystemCursor(cur, ocr)  # takes ownership of `cur`
        self.hidden = True

    def _show_cursor(self, force: bool = False) -> None:
        if self.hidden or force:
            SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)  # reload the user's cursor scheme
            self.hidden = False

    # -- tray / window messages --
    def _tray(self, action: int, title: str = "", text: str = "") -> None:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_APP_TRAY
        nid.hIcon = self.icons.get(self.state) or self.icons.get("waiting")
        nid.szTip = self.tooltip[:127]
        if text:
            nid.uFlags |= NIF_INFO
            nid.szInfo = text[:255]
            nid.szInfoTitle = title[:63]
            nid.dwInfoFlags = NIIF_INFO | NIIF_NOSOUND
        Shell_NotifyIconW(action, ctypes.byref(nid))

    def _on_wnd(self, hwnd, msg, w_param, l_param):
        try:
            if msg == WM_APP_TRAY:
                ev = l_param & 0xFFFF
                if ev in (WM_RBUTTONUP, WM_CONTEXTMENU, WM_LBUTTONUP):
                    self._menu()
                return 0
            if msg == WM_APP_STATE:
                self._tray(NIM_MODIFY)
                return 0
            if msg == WM_APP_NOTIFY:
                while self.notes:
                    self._tray(NIM_MODIFY, *self.notes.popleft())
                return 0
            if msg == WM_HOTKEY:
                self.core.post(("control", "toggle", None))
                return 0
            if msg == WM_TIMER:
                if not self.captured:
                    self._install_hook()
                return 0
            if msg == self._taskbar_msg:  # Explorer restarted
                self._tray(NIM_ADD)
                return 0
            if msg == WM_CLOSE:
                self._tray(NIM_DELETE)
                UnregisterHotKey(hwnd, 1)
                DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001
            log.exception("window message error")
        return DefWindowProcW(hwnd, msg, w_param, l_param)

    def _menu(self) -> None:
        core = self.core
        m = CreatePopupMenu()
        AppendMenuW(m, MF_STRING | MF_GRAYED, 0, core.status_text() if core else "TwinDesk")
        AppendMenuW(m, MF_SEPARATOR, 0, None)
        AppendMenuW(m, MF_STRING, 1, f"Turn {'OFF' if core and core.enabled else 'ON'}\t{self.cfg.hotkey.title()}")
        AppendMenuW(m, MF_STRING, 2, "Open received files")
        AppendMenuW(m, MF_STRING, 3, "Open log")
        AppendMenuW(m, MF_SEPARATOR, 0, None)
        AppendMenuW(m, MF_STRING, 9, "Quit TwinDesk")
        pt = wt.POINT()
        GetCursorPos(ctypes.byref(pt))
        SetForegroundWindow(self.hwnd)
        cmd = TrackPopupMenu(m, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD | TPM_NONOTIFY,
                             pt.x, pt.y, 0, self.hwnd, None)
        PostMessageW(self.hwnd, 0, 0, 0)
        DestroyMenu(m)
        if cmd == 1:
            core.post(("control", "toggle", None))
        elif cmd == 2:
            os.makedirs(self.cfg.incoming_dir, exist_ok=True)
            os.startfile(self.cfg.incoming_dir)
        elif cmd == 3:
            os.startfile(os.path.join(os.path.dirname(self.cfg.path), "twindesk.log"))
        elif cmd == 9:
            core.post(("quit",))

    # -- ui interface for the core (called from other threads) --
    def set_state(self, state: str, detail: str) -> None:
        self.state = state
        self.tooltip = detail.replace(" | ", "\n")
        if self.hwnd:
            PostMessageW(self.hwnd, WM_APP_STATE, 0, 0)

    def notify(self, title: str, msg: str) -> None:
        self.notes.append((title, msg))
        if self.hwnd:
            PostMessageW(self.hwnd, WM_APP_NOTIFY, 0, 0)


# ---- injection (when the other machine's mouse is on this screen) -------------------------
class WinInjector:
    can_receive = True

    def __init__(self, cfg):
        self.side = cfg.peer_side
        self.held: set[int] = set()

    def _send(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
        inp = INPUT(type=0)
        inp.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, INJECT_MAGIC)
        SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def enter(self, pos: float) -> None:
        x, y = entry_point(self.side, pos, virtual_bounds())
        SetCursorPos(int(x), int(y))

    def motion(self, dx: int, dy: int):
        pt = wt.POINT()
        GetCursorPos(ctypes.byref(pt))
        b = virtual_bounds()
        nx, ny = pt.x + dx, pt.y + dy
        if not self.held and toward(self.side, dx, dy) and beyond(self.side, nx, ny, b):
            cx, cy = clamp_point(nx, ny, b)
            return edge_fraction(self.side, cx, cy, b)
        nx, ny = clamp_point(nx, ny, b)
        ax = round((nx - b[0]) * 65535 / max(1, b[2] - b[0] - 1))
        ay = round((ny - b[1]) * 65535 / max(1, b[3] - b[1] - 1))
        self._send(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        return None

    def button(self, button: int, pressed: bool) -> None:
        flags = _BUTTON_FLAGS.get(button)
        if not flags:
            return
        down, up, xdata = flags
        self._send(down if pressed else up, data=xdata)
        (self.held.add if pressed else self.held.discard)(button)

    def wheel(self, v: int, h: int) -> None:
        if v:
            self._send(MOUSEEVENTF_WHEEL, data=v)
        if h:
            self._send(MOUSEEVENTF_HWHEEL, data=h)

    def release_all(self) -> None:
        for b in list(self.held):
            self.button(b, False)


# ---- clipboard ------------------------------------------------------------------------------
def dib_to_png(dib: bytes) -> bytes:
    """A CF_DIB clipboard bitmap (BITMAPINFO + pixels) as PNG bytes."""
    import io

    from PIL import Image
    hdr_size = int.from_bytes(dib[0:4], "little")
    bits = int.from_bytes(dib[14:16], "little")
    compression = int.from_bytes(dib[16:20], "little")
    colors = int.from_bytes(dib[32:36], "little") or (1 << bits if bits <= 8 else 0)
    masks = 12 if compression == 3 and hdr_size == 40 else 0  # BI_BITFIELDS after a plain header
    offset = 14 + hdr_size + masks + colors * 4
    bmp = b"BM" + (14 + len(dib)).to_bytes(4, "little") + b"\0\0\0\0" + offset.to_bytes(4, "little") + dib
    im = Image.open(io.BytesIO(bmp))
    im.load()
    if im.mode == "RGBA" and im.getextrema()[3] == (0, 0):
        im = im.convert("RGB")  # 32-bit bitmaps usually carry an empty alpha channel
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def image_to_png_and_dib(data: bytes) -> tuple[bytes, bytes]:
    """Any picture Pillow can read, as (PNG bytes, CF_DIB bytes). Transparency becomes white in the DIB."""
    import io

    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    if im.format == "PNG":
        png = data
    else:
        buf = io.BytesIO()
        im.save(buf, "PNG")
        png = buf.getvalue()
    if im.mode in ("RGBA", "LA", "P", "PA"):
        rgba = im.convert("RGBA")
        flat = Image.new("RGB", rgba.size, (255, 255, 255))
        flat.paste(rgba, mask=rgba.getchannel("A"))
    else:
        flat = im.convert("RGB")
    buf = io.BytesIO()
    flat.save(buf, "BMP")
    return png, buf.getvalue()[14:]  # drop BITMAPFILEHEADER


class WinClipboard:
    MAX_TEXT = 8 * 1024 * 1024
    MAX_IMAGE = 15 * 1024 * 1024

    def __init__(self, cfg):
        self.cfg = cfg
        self.cb = None
        self.hwnd = None
        self.jobs: deque = deque()
        self.own_seq = None
        self.ready = threading.Event()
        self._wndproc = WNDPROC(self._on_wnd)
        self.fmt_exclude = RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
        self.fmt_effect = RegisterClipboardFormatW("Preferred DropEffect")
        self.fmt_png = RegisterClipboardFormatW("PNG")

    def start(self, callback) -> None:
        self.cb = callback
        threading.Thread(target=self._run, name="win-clipboard", daemon=True).start()
        self.ready.wait(5)

    def stop(self) -> None:
        if self.hwnd:
            PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def _run(self) -> None:
        self.hwnd = _make_window("TwinDeskClipboardWindow", self._wndproc, HWND_MESSAGE)
        if not AddClipboardFormatListener(self.hwnd):
            log.error("Could not watch the clipboard (error %d)", ctypes.get_last_error())
        self.ready.set()
        _message_loop()

    def _on_wnd(self, hwnd, msg, w_param, l_param):
        try:
            if msg == WM_CLIPBOARDUPDATE:
                self._changed()
                return 0
            if msg == WM_APP_CLIPSET:
                while self.jobs:
                    self._do_set(*self.jobs.popleft())
                return 0
            if msg == WM_CLOSE:
                DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                PostQuitMessage(0)
                return 0
        except Exception:  # noqa: BLE001
            log.exception("clipboard error")
        return DefWindowProcW(hwnd, msg, w_param, l_param)

    def _open(self) -> bool:
        for _ in range(25):  # another app may hold the clipboard for a moment
            if OpenClipboard(self.hwnd):
                return True
            time.sleep(0.02)
        return False

    def _changed(self) -> None:
        if GetClipboardSequenceNumber() == self.own_seq:
            return  # this change is the one we just made
        content = self.read()
        if content and self.cb:
            self.cb(*content)

    def read(self):
        if not self._open():
            log.warning("Clipboard is busy; skipped one change")
            return None
        try:
            if IsClipboardFormatAvailable(self.fmt_exclude):  # password managers set this
                return None
            if IsClipboardFormatAvailable(CF_HDROP):
                h = GetClipboardData(CF_HDROP)
                if h:
                    n = DragQueryFileW(h, 0xFFFFFFFF, None, 0)
                    paths = []
                    for i in range(n):
                        ln = DragQueryFileW(h, i, None, 0)
                        buf = ctypes.create_unicode_buffer(ln + 1)
                        DragQueryFileW(h, i, buf, ln + 1)
                        paths.append(buf.value)
                    if paths:
                        return ("files", paths)
            if IsClipboardFormatAvailable(CF_UNICODETEXT):
                h = GetClipboardData(CF_UNICODETEXT)
                p = GlobalLock(h) if h else None
                if p:
                    try:
                        size = GlobalSize(h)
                        if size > self.MAX_TEXT * 2:
                            log.info("Copied text too large to sync")
                            return None
                        text = ctypes.wstring_at(p, size // 2).split("\0", 1)[0]
                    finally:
                        GlobalUnlock(h)
                    return ("text", text)
            return self._read_image()
        finally:
            CloseClipboard()

    def _raw(self, fmt: int) -> bytes | None:
        h = GetClipboardData(fmt)
        p = GlobalLock(h) if h else None
        if not p:
            return None
        try:
            size = GlobalSize(h)
            if size > self.MAX_IMAGE * 4:
                log.info("Copied image too large to sync")
                return None
            return ctypes.string_at(p, size)
        finally:
            GlobalUnlock(h)

    def _read_image(self):
        """A copied picture as ("image", ("image/png", bytes)), or None. The clipboard is open."""
        try:
            if IsClipboardFormatAvailable(self.fmt_png):  # browsers, Snipping Tool, Office
                data = self._raw(self.fmt_png)
                if data and data[:8] == b"\x89PNG\r\n\x1a\n":
                    return self._image_result(data)
            if IsClipboardFormatAvailable(CF_DIB):  # Print Screen, Paint and most other apps
                dib = self._raw(CF_DIB)
                if dib and len(dib) > 40:
                    return self._image_result(dib_to_png(dib))
        except ImportError:
            log.warning("Pillow is missing, so copied pictures are not shared (py -m pip install pillow)")
        except Exception:  # noqa: BLE001 - an odd bitmap must not break the clipboard watcher
            log.exception("Could not read the copied picture")
        return None

    def _image_result(self, png: bytes):
        if len(png) > self.MAX_IMAGE:
            log.info("Copied image too large to sync (%d MB)", len(png) >> 20)
            return None
        return ("image", ("image/png", png))

    def set_text(self, text: str) -> None:
        self._queue("text", text)

    def set_files(self, paths) -> None:
        self._queue("files", list(paths))

    def set_image(self, mime: str, data: bytes) -> None:
        try:
            png, dib = image_to_png_and_dib(data)
        except Exception as e:  # noqa: BLE001
            log.warning("Could not paste the received picture (%s): %s", mime, e)
            return
        self._queue("image", (png, dib))

    def _queue(self, kind, data) -> None:
        self.jobs.append((kind, data))
        PostMessageW(self.hwnd, WM_APP_CLIPSET, 0, 0)

    def _put(self, fmt: int, data: bytes) -> None:
        h = GlobalAlloc(GMEM_MOVEABLE, len(data))
        p = GlobalLock(h)
        ctypes.memmove(p, data, len(data))
        GlobalUnlock(h)
        if not SetClipboardData(fmt, h):
            GlobalFree(h)
            raise OSError(ctypes.get_last_error(), "SetClipboardData failed")

    def _do_set(self, kind: str, data) -> None:
        if not self._open():
            log.warning("Clipboard is busy; could not paste the received %s", kind)
            return
        try:
            EmptyClipboard()
            if kind == "text":
                text = data.replace("\r\n", "\n").replace("\n", "\r\n")
                self._put(CF_UNICODETEXT, (text + "\0").encode("utf-16-le"))
            elif kind == "image":
                png, dib = data
                self._put(CF_DIB, dib)
                self._put(self.fmt_png, png)
            else:
                names = ("\0".join(os.path.normpath(p) for p in data) + "\0\0").encode("utf-16-le")
                self._put(CF_HDROP, struct.pack("<IiiII", 20, 0, 0, 0, 1) + names)  # DROPFILES, wide
                self._put(self.fmt_effect, struct.pack("<I", 1))  # DROPEFFECT_COPY
        finally:
            CloseClipboard()
            self.own_seq = GetClipboardSequenceNumber()


class WindowsPlatform:
    def __init__(self, cfg):
        try:  # real pixel coordinates on scaled (HiDPI) displays
            f = _fn(user32, "SetProcessDpiAwarenessContext", wt.BOOL, HANDLE)
            f(HANDLE(-4))  # PER_MONITOR_AWARE_V2
        except (AttributeError, OSError):
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        self.shell = WinShell(cfg)
        self.capture = self.shell
        self.ui = self.shell
        self.injector = WinInjector(cfg)
        self.clipboard = WinClipboard(cfg) if (cfg.clipboard or cfg.files) else None

    def start(self, core) -> None:
        self.shell.start(core)
        if self.clipboard:
            self.clipboard.start(lambda kind, data: core.post(("clip", kind, data)))

    def stop(self) -> None:
        if self.clipboard:
            self.clipboard.stop()
        self.shell.stop()

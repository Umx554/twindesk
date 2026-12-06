"""Wire messages. A frame is one type byte followed by the body."""
from __future__ import annotations

import json
import struct

HELLO = 0x01         # json {v, app, name, peer_side, enabled, can_receive, token, os, udp, images}
HEARTBEAT = 0x02     # empty
ENABLED = 0x03       # json {enabled: bool, user: bool}

ENTER = 0x10         # <d  position along the shared edge, 0..1
LEAVE = 0x11         # <d
MOTION = 0x12        # <ii dx dy
BUTTON = 0x13        # <BB button pressed
WHEEL = 0x14         # <ii vertical horizontal (120 = one notch, positive = up / right)

CLIP_TEXT = 0x20     # json {text}
FILES_BEGIN = 0x21   # json {id, roots: [name], entries: [{p, s, d}], total}
FILE_CHUNK = 0x22    # <QI id entry_index + raw bytes
FILES_END = 0x23     # <Q id
FILES_CANCEL = 0x24  # <Q id
CLIP_IMAGE = 0x25    # <H mime length + mime (ascii) + raw image bytes (PNG, JPEG, ...)

UDP_SETUP = 0x30     # json {k: hex}  keys for the UDP fast path, sent by the client over the input channel

BULK_TYPES = frozenset({FILES_BEGIN, FILE_CHUNK, FILES_END, FILES_CANCEL})

BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_BACK, BTN_FORWARD = 1, 2, 3, 4, 5

_JSON = frozenset({HELLO, ENABLED, CLIP_TEXT, FILES_BEGIN, UDP_SETUP})
_STRUCT = {
    ENTER: struct.Struct("<d"),
    LEAVE: struct.Struct("<d"),
    MOTION: struct.Struct("<ii"),
    BUTTON: struct.Struct("<BB"),
    WHEEL: struct.Struct("<ii"),
    FILES_END: struct.Struct("<Q"),
    FILES_CANCEL: struct.Struct("<Q"),
}
_CHUNK = struct.Struct("<QI")
_MIME_LEN = struct.Struct("<H")


def pack(t: int, *args) -> bytes:
    if t in _JSON:
        return bytes([t]) + json.dumps(args[0], separators=(",", ":"), ensure_ascii=False).encode()
    if t == HEARTBEAT:
        return bytes([t])
    if t == FILE_CHUNK:
        tid, idx, data = args
        return bytes([t]) + _CHUNK.pack(tid, idx) + data
    if t == CLIP_IMAGE:
        mime, data = args
        m = mime.encode("ascii")
        return bytes([t]) + _MIME_LEN.pack(len(m)) + m + data
    return bytes([t]) + _STRUCT[t].pack(*args)


def unpack(frame: bytes):
    if not frame:
        raise ValueError("empty frame")
    t = frame[0]
    if t in _JSON:
        return t, json.loads(frame[1:])
    if t == HEARTBEAT:
        return t, None
    if t == FILE_CHUNK:
        tid, idx = _CHUNK.unpack_from(frame, 1)
        return t, (tid, idx, frame[1 + _CHUNK.size:])
    if t == CLIP_IMAGE:
        (n,) = _MIME_LEN.unpack_from(frame, 1)
        start = 1 + _MIME_LEN.size
        return t, (frame[start:start + n].decode("ascii"), frame[start + n:])
    if t in _STRUCT:
        return t, _STRUCT[t].unpack(frame[1:])
    raise ValueError(f"unknown message type {t:#x}")

"""The UDP fast path's packet protection: only fresh packets from this session's peer get through.
Run: py tests/test_udp.py"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from twindesk import protocol as P  # noqa: E402
from twindesk.crypto import UdpCipher  # noqa: E402


def main() -> None:
    keys = os.urandom(64)
    sid = os.urandom(8)
    client = UdpCipher(sid, send_key=keys[:32], recv_key=keys[32:])
    server = UdpCipher(sid, send_key=keys[32:], recv_key=keys[:32])

    frame = P.pack(P.MOTION, 5, -3)
    pkt = client.seal(frame)
    assert server.open(pkt) == frame
    assert P.unpack(server.open(client.seal(P.pack(P.MOTION, 1, 1))))[1] == (1, 1)
    assert client.open(server.seal(b"\x02")) == b"\x02"
    print("ok  packets decrypt in both directions")

    assert server.open(pkt) is None, "a replayed packet must be dropped"
    late = client.seal(frame)
    newer = client.seal(frame)
    assert server.open(newer) == frame and server.open(late) is None, "an older packet arriving late is dropped"
    print("ok  replayed and out-of-order packets are dropped")

    good = client.seal(frame)
    tampered = good[:-1] + bytes([good[-1] ^ 1])
    assert server.open(tampered) is None
    assert server.open(good) == frame, "a forged packet must not advance the replay window"
    other = UdpCipher(os.urandom(8), send_key=keys[:32], recv_key=keys[32:])
    assert server.open(other.seal(frame)) is None, "another session's packets are ignored"
    wrong_key = UdpCipher(sid, send_key=os.urandom(32), recv_key=os.urandom(32))
    assert server.open(wrong_key.seal(frame)) is None
    assert server.open(b"TDU1short") is None and server.open(b"") is None
    print("ok  tampered, foreign, wrong-key and truncated packets are rejected")

    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()

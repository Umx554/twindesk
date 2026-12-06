"""Encrypted, authenticated framing over TCP using a pre-shared pairing key.

Handshake: client sends MAGIC | channel | client_nonce, server answers MAGIC | server_nonce.
Both derive two ChaCha20-Poly1305 keys (one per direction) with HKDF from the pairing key and
both nonces. Every frame is  len(4, big endian) | AEAD(ciphertext+tag), the length is
authenticated as associated data and each direction uses a counter nonce. The first frame each
side sends is a HELLO, so a wrong key fails immediately with AuthError.
"""
from __future__ import annotations

import os
import socket
import struct
import threading

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAGIC = b"BRG1"
MAX_FRAME = 16 * 1024 * 1024 + 64
_LEN = struct.Struct(">I")
_NONCE_PREFIX = b"\x00\x00\x00\x00"


class AuthError(Exception):
    """Wrong pairing key, or not a TwinDesk peer."""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        r = sock.recv_into(view[got:], n - got)
        if r == 0:
            raise ConnectionError("connection closed by peer")
        got += r
    return bytes(buf)


def _derive(psk: bytes, client_nonce: bytes, server_nonce: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=64, salt=client_nonce + server_nonce,
                info=b"twindesk-v1-session").derive(psk)


class SecureChannel:
    def __init__(self, sock: socket.socket, send_key: bytes, recv_key: bytes):
        self.sock = sock
        self._tx = ChaCha20Poly1305(send_key)
        self._rx = ChaCha20Poly1305(recv_key)
        self._tx_n = 0
        self._rx_n = 0
        self._lock = threading.Lock()
        self._closed = False

    def send(self, data: bytes) -> None:
        with self._lock:
            nonce = _NONCE_PREFIX + self._tx_n.to_bytes(8, "big")
            self._tx_n += 1
            hdr = _LEN.pack(len(data) + 16)
            self.sock.sendall(hdr + self._tx.encrypt(nonce, data, hdr))

    def recv(self) -> bytes:
        hdr = _recv_exact(self.sock, 4)
        (n,) = _LEN.unpack(hdr)
        if n < 16 or n > MAX_FRAME:
            raise AuthError(f"invalid frame length {n}")
        ct = _recv_exact(self.sock, n)
        nonce = _NONCE_PREFIX + self._rx_n.to_bytes(8, "big")
        self._rx_n += 1
        try:
            return self._rx.decrypt(nonce, ct, hdr)
        except InvalidTag:
            raise AuthError("decryption failed (pairing keys differ?)") from None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # wakes threads blocked in recv/send
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def client_handshake(sock: socket.socket, psk: bytes, channel: int) -> SecureChannel:
    cn = os.urandom(16)
    sock.sendall(MAGIC + bytes([channel]) + cn)
    hdr = _recv_exact(sock, 4 + 16)
    if hdr[:4] != MAGIC:
        raise AuthError("peer is not a TwinDesk server")
    k = _derive(psk, cn, hdr[4:])
    return SecureChannel(sock, send_key=k[:32], recv_key=k[32:])


def server_handshake(sock: socket.socket, psk: bytes) -> tuple[SecureChannel, int]:
    hdr = _recv_exact(sock, 4 + 1 + 16)
    if hdr[:4] != MAGIC:
        raise AuthError("client is not a TwinDesk client")
    channel, cn = hdr[4], hdr[5:]
    sn = os.urandom(16)
    sock.sendall(MAGIC + sn)
    k = _derive(psk, cn, sn)
    return SecureChannel(sock, send_key=k[32:], recv_key=k[:32]), channel


# ---- UDP fast path ---------------------------------------------------------------------------
# Mouse motion also travels as single UDP datagrams, so one lost packet on a weak Wi-Fi link
# costs a few pixels instead of stalling every later event behind a TCP retransmission.
# Packet: MAGIC | session id (8) | sequence (8, big endian) | AEAD(frame), header as associated data.
# The keys are random per session and are sent over the already encrypted input channel.
# Packets that are not newer than the newest accepted one are dropped (replays, reordering).
UDP_MAGIC = b"TDU1"
_UDP_HDR = struct.Struct(">4s8sQ")
UDP_OVERHEAD = _UDP_HDR.size + 16


class UdpCipher:
    def __init__(self, sid: bytes, send_key: bytes, recv_key: bytes):
        if len(sid) != 8:
            raise ValueError("session id must be 8 bytes")
        self.sid = sid
        self._tx = ChaCha20Poly1305(send_key)
        self._rx = ChaCha20Poly1305(recv_key)
        self._tx_n = 0
        self._rx_max = 0
        self._lock = threading.Lock()

    def seal(self, data: bytes) -> bytes:
        with self._lock:
            self._tx_n += 1
            n = self._tx_n
        hdr = _UDP_HDR.pack(UDP_MAGIC, self.sid, n)
        return hdr + self._tx.encrypt(_NONCE_PREFIX + n.to_bytes(8, "big"), data, hdr)

    def open(self, pkt: bytes) -> bytes | None:
        """The decrypted frame, or None for anything forged, foreign, replayed or out of order."""
        if len(pkt) < UDP_OVERHEAD:
            return None
        magic, sid, n = _UDP_HDR.unpack_from(pkt)
        if magic != UDP_MAGIC or sid != self.sid or n <= self._rx_max:
            return None
        hdr = pkt[:_UDP_HDR.size]
        try:
            data = self._rx.decrypt(_NONCE_PREFIX + n.to_bytes(8, "big"), pkt[_UDP_HDR.size:], hdr)
        except InvalidTag:
            return None
        self._rx_max = n
        return data

"""Connection management: one encrypted 'input' channel (mouse, control, small messages) and one
'bulk' channel (clipboard and files), so big transfers never delay the mouse.

The Linux side listens; the Windows side connects, finding the listener by UDP broadcast when
connect = "auto". Discovery packets carry an HMAC of the pairing key, so only a paired peer answers.

Mouse motion and heartbeats also use an encrypted UDP fast path on the same port when both sides
support it and UDP gets through; otherwise everything stays on TCP.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import socket
import threading
import time

from . import PROTOCOL_VERSION
from . import protocol as P
from .crypto import UDP_MAGIC, AuthError, SecureChannel, UdpCipher, client_handshake, server_handshake
from .log import log

CH_INPUT, CH_BULK = 0, 1
HEARTBEAT_EVERY = 0.25
STALL_AFTER = 3.0      # no traffic for this long: hand the mouse back, keep the connection
PEER_TIMEOUT = 10.0    # no traffic for this long: drop the connection (Wi-Fi can stall for seconds)
INPUT_SOCK_TIMEOUT = 15.0
RETRY_DELAY = 2.0
DISC_REQ, DISC_RESP = b"BRDG?", b"BRDG!"
UDP_FRESH = 1.0        # use the UDP fast path only while a UDP packet arrived this recently
UDP_FAST_TYPES = frozenset({P.MOTION, P.HEARTBEAT})  # all a peer may send over UDP


def _mac(psk: bytes, label: bytes, nonce: bytes) -> bytes:
    return hmac.new(psk, label + nonce, hashlib.sha256).digest()[:16]


def local_ipv4s() -> set[str]:
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            ips.add(s.getsockname()[0])
    except OSError:
        pass
    return {ip for ip in ips if not ip.startswith(("127.", "169.254."))}


class Session:
    def __init__(self, input_ch: SecureChannel, hello: dict, addr, token: str):
        self.input = input_ch
        self.bulk: SecureChannel | None = None
        self.hello = hello
        self.addr = addr
        self.token = token
        self.name = str(hello.get("name") or addr[0])
        self.last_rx = time.monotonic()
        self.stalled = False
        self.closed = threading.Event()
        self.udp: UdpCipher | None = None
        self.udp_sock: socket.socket | None = None
        self.udp_addr = None
        self.udp_rx_last = 0.0

    def send_input(self, frame: bytes) -> None:
        self.input.send(frame)

    def udp_ok(self) -> bool:
        return (self.udp is not None and self.udp_addr is not None and self.udp_sock is not None
                and time.monotonic() - self.udp_rx_last < UDP_FRESH)

    def send_udp(self, frame: bytes) -> bool:
        if self.udp is None or self.udp_addr is None or self.udp_sock is None:
            return False
        try:
            self.udp_sock.sendto(self.udp.seal(frame), self.udp_addr)
            return True
        except OSError:
            return False

    def send_fast(self, frame: bytes) -> None:
        """Mouse motion: UDP while it works (a lost packet is just skipped), TCP otherwise."""
        if self.udp_ok() and self.send_udp(frame):
            return
        self.input.send(frame)

    def send_bulk(self, frame: bytes) -> None:
        (self.bulk or self.input).send(frame)

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        for ch in (self.input, self.bulk):
            if ch:
                ch.close()


class Link:
    def __init__(self, cfg, psk: bytes, make_hello, on_event, on_bulk):
        self.cfg = cfg
        self.psk = psk
        self.make_hello = make_hello
        self.on_event = on_event      # ("connected", sess) / ("disconnected", sess, reason) / ("net", sess, t, val)
        self.on_bulk = on_bulk        # (sess, t, val) for file messages, called on the bulk reader thread
        self.session: Session | None = None
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self._servers: list[socket.socket] = []
        self._udp: socket.socket | None = None

    # ---- lifecycle -------------------------------------------------------------------------
    def start(self) -> None:
        if self.cfg.listen:
            threading.Thread(target=self._serve, name="net-listen", daemon=True).start()
            threading.Thread(target=self._discovery_responder, name="net-discovery", daemon=True).start()
        else:
            try:
                self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self._udp.bind(("", 0))
                self._servers.append(self._udp)
                threading.Thread(target=self._udp_reader, name="net-udp", daemon=True).start()
            except OSError as e:
                log.warning("UDP fast path disabled (%s)", e)
                self._udp = None
            threading.Thread(target=self._client, name="net-connect", daemon=True).start()
        threading.Thread(target=self._heartbeat, name="net-heartbeat", daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()
        sess = self.session
        if sess:
            self.drop(sess, "shutting down")
        for s in self._servers:
            try:
                s.close()
            except OSError:
                pass

    def drop(self, sess: Session, reason: str) -> None:
        with self.lock:
            current = self.session is sess
            if current:
                self.session = None
        sess.close()
        if current:
            log.info("Disconnected from %s: %s", sess.name, reason)
            self.on_event(("disconnected", sess, reason))

    def _install(self, sess: Session) -> None:
        with self.lock:
            old, self.session = self.session, sess
        if old:
            old.close()
            self.on_event(("disconnected", old, "replaced by a new connection"))
        log.info("Connected to %s (%s)", sess.name, sess.addr[0])
        self.on_event(("connected", sess))

    def _hello(self, token: str) -> dict:
        h = dict(self.make_hello())
        h["token"] = token
        h["udp"] = True
        return h

    @staticmethod
    def _check_hello(t: int, hello) -> dict:
        if t != P.HELLO or not isinstance(hello, dict):
            raise AuthError("expected HELLO")
        if hello.get("v") != PROTOCOL_VERSION:
            raise AuthError(f"protocol version mismatch (peer {hello.get('v')}, us {PROTOCOL_VERSION}); "
                            "update TwinDesk on both machines")
        return hello

    # ---- readers / heartbeat ---------------------------------------------------------------
    def _reader(self, sess: Session, ch: SecureChannel, is_bulk: bool) -> None:
        try:
            while not sess.closed.is_set():
                frame = ch.recv()
                sess.last_rx = time.monotonic()
                t, val = P.unpack(frame)
                if t == P.HEARTBEAT:
                    continue
                if t == P.UDP_SETUP:
                    self._udp_setup_server(sess, val)
                    continue
                if t in P.BULK_TYPES:
                    self.on_bulk(sess, t, val)
                else:
                    self.on_event(("net", sess, t, val))
        except Exception as e:  # noqa: BLE001 - any failure ends the session
            if not sess.closed.is_set():
                self.drop(sess, f"{'bulk' if is_bulk else 'input'} channel: {e}")

    def _start_readers(self, sess: Session) -> None:
        threading.Thread(target=self._reader, args=(sess, sess.input, False), name="net-rx-input", daemon=True).start()
        if sess.bulk:
            threading.Thread(target=self._reader, args=(sess, sess.bulk, True), name="net-rx-bulk", daemon=True).start()

    def _heartbeat(self) -> None:
        hb = P.pack(P.HEARTBEAT)
        while not self.stopped.wait(HEARTBEAT_EVERY):
            sess = self.session
            if not sess:
                continue
            quiet = time.monotonic() - sess.last_rx
            if quiet > PEER_TIMEOUT:
                self.drop(sess, "peer stopped responding")
                continue
            if quiet > STALL_AFTER and not sess.stalled:
                sess.stalled = True
                self.on_event(("stalled", sess))
            elif quiet <= STALL_AFTER and sess.stalled:
                sess.stalled = False
            try:
                sess.send_input(hb)
            except Exception as e:  # noqa: BLE001
                self.drop(sess, f"send failed: {e}")
                continue
            sess.send_udp(hb)  # keeps the UDP path (and any NAT/firewall state) alive, and proves it works

    # ---- UDP fast path ---------------------------------------------------------------------
    def _udp_setup_server(self, sess: Session, val) -> None:
        try:
            keys = bytes.fromhex(str(val["k"]))
            sid = bytes.fromhex(sess.token)
            if len(keys) != 64:
                raise ValueError("bad key length")
            sess.udp = UdpCipher(sid, send_key=keys[32:], recv_key=keys[:32])
            sess.udp_sock = self._udp
        except (KeyError, ValueError, TypeError) as e:
            log.warning("Ignoring a bad UDP setup from %s: %s", sess.name, e)

    def _udp_setup_client(self, sess: Session, host: str, port: int) -> None:
        if self._udp is None or not sess.hello.get("udp"):
            return
        try:
            addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)[0][4]
        except (OSError, IndexError):
            return  # IPv6-only peer: stay on TCP
        keys = os.urandom(64)
        sess.udp = UdpCipher(bytes.fromhex(sess.token), send_key=keys[:32], recv_key=keys[32:])
        sess.udp_sock = self._udp
        sess.udp_addr = addr
        sess.send_input(P.pack(P.UDP_SETUP, {"k": keys.hex()}))

    def _udp_packet(self, data: bytes, addr) -> None:
        sess = self.session
        if sess is None or sess.udp is None or sess.closed.is_set():
            return
        frame = sess.udp.open(data)
        if frame is None:
            return
        try:
            t, val = P.unpack(frame)
        except Exception:  # noqa: BLE001
            return
        if t not in UDP_FAST_TYPES:
            return
        now = time.monotonic()
        if self.cfg.listen:
            sess.udp_addr = addr  # reply to the client's address as this side sees it
        if sess.udp_rx_last == 0.0:
            log.info("UDP fast path to %s is working", sess.name)
        sess.udp_rx_last = now
        sess.last_rx = now
        if t != P.HEARTBEAT:
            self.on_event(("net", sess, t, val))

    def _udp_reader(self) -> None:
        while not self.stopped.is_set():
            try:
                data, addr = self._udp.recvfrom(2048)
            except OSError:
                if self.stopped.is_set():
                    return
                time.sleep(0.05)
                continue
            if data[:4] == UDP_MAGIC:
                self._udp_packet(data, addr)

    # ---- server (Linux) --------------------------------------------------------------------
    def _serve(self) -> None:
        host, port = self.cfg.listen_addr()
        while not self.stopped.is_set():
            try:
                family = socket.AF_INET6 if ":" in host else socket.AF_INET
                srv = socket.create_server((host, port), family=family)
                break
            except OSError as e:
                log.error("Cannot listen on %s:%d (%s); retrying in 5s", host, port, e)
                self.stopped.wait(5)
        else:
            return
        self._servers.append(srv)
        log.info("Listening on %s:%d", host, port)
        while not self.stopped.is_set():
            try:
                conn, addr = srv.accept()
            except OSError:
                if self.stopped.is_set():
                    return
                time.sleep(0.5)
                continue
            threading.Thread(target=self._incoming, args=(conn, addr), name="net-accept", daemon=True).start()

    def _incoming(self, conn: socket.socket, addr) -> None:
        try:
            conn.settimeout(10)
            ch, channel = server_handshake(conn, self.psk)
            hello = self._check_hello(*P.unpack(ch.recv()))
            token = str(hello.get("token", ""))
            ch.send(P.pack(P.HELLO, self._hello(token)))
            if channel == CH_INPUT:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn.settimeout(INPUT_SOCK_TIMEOUT)
                sess = Session(ch, hello, addr, token)
                self._install(sess)
                threading.Thread(target=self._reader, args=(sess, ch, False), name="net-rx-input", daemon=True).start()
                return
            conn.settimeout(None)
            for _ in range(60):  # the input channel of the same client may still be finishing
                sess = self.session
                if sess and sess.token == token and not sess.closed.is_set():
                    sess.bulk = ch
                    threading.Thread(target=self._reader, args=(sess, ch, True), name="net-rx-bulk", daemon=True).start()
                    return
                time.sleep(0.05)
            log.warning("Bulk connection from %s has no matching session; closing", addr[0])
            ch.close()
        except AuthError as e:
            log.warning("Rejected connection from %s: %s", addr[0], e)
            conn.close()
        except Exception as e:  # noqa: BLE001
            log.debug("Connection from %s failed: %s", addr[0], e)
            conn.close()

    def _discovery_responder(self) -> None:
        _, port = self.cfg.listen_addr()
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", port))
        except OSError as e:
            log.warning("LAN discovery disabled (UDP %d: %s); use a fixed address in 'connect' on the other machine", port, e)
            return
        self._servers.append(s)
        self._udp = s  # the same socket carries the UDP fast path
        sess = self.session
        if sess and sess.udp and sess.udp_sock is None:
            sess.udp_sock = s
        while not self.stopped.is_set():
            try:
                data, addr = s.recvfrom(2048)
            except OSError:
                if self.stopped.is_set():
                    return
                continue
            if data[:4] == UDP_MAGIC:
                self._udp_packet(data, addr)
                continue
            if len(data) == 37 and data[:5] == DISC_REQ:
                nonce = data[5:21]
                if hmac.compare_digest(data[21:], _mac(self.psk, b"req", nonce)):
                    try:
                        s.sendto(DISC_RESP + nonce + _mac(self.psk, b"resp", nonce), addr)
                    except OSError:
                        pass

    # ---- client (Windows) ------------------------------------------------------------------
    def _discover(self, port: int, timeout: float = 2.0) -> str | None:
        nonce = os.urandom(16)
        pkt = DISC_REQ + nonce + _mac(self.psk, b"req", nonce)
        want = DISC_RESP + nonce + _mac(self.psk, b"resp", nonce)
        targets = {"255.255.255.255"} | {ip.rsplit(".", 1)[0] + ".255" for ip in local_ipv4s()}
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            s.settimeout(0.3)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and not self.stopped.is_set():
                for t in targets:
                    try:
                        s.sendto(pkt, (t, port))
                    except OSError:
                        pass
                end = time.monotonic() + 0.4
                while time.monotonic() < end:
                    try:
                        data, addr = s.recvfrom(256)
                    except (socket.timeout, OSError):
                        break
                    if hmac.compare_digest(data, want):
                        return addr[0]
        return None

    def _open(self, host: str, port: int, channel: int, token: str):
        sock = socket.create_connection((host, port), timeout=5)
        try:
            if channel == CH_INPUT:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            ch = client_handshake(sock, self.psk, channel)
            ch.send(P.pack(P.HELLO, self._hello(token)))
            hello = self._check_hello(*P.unpack(ch.recv()))
            sock.settimeout(INPUT_SOCK_TIMEOUT if channel == CH_INPUT else None)
            return ch, hello
        except BaseException:
            sock.close()
            raise

    def _client(self) -> None:
        host_cfg, port = self.cfg.connect_addr()
        quiet = False
        while not self.stopped.is_set():
            try:
                host = host_cfg
                if host_cfg.lower() == "auto":
                    host = self._discover(port)
                    if not host:
                        raise ConnectionError("no TwinDesk peer found on the local network")
                token = secrets.token_hex(8)
                ch, hello = self._open(host, port, CH_INPUT, token)
                sess = Session(ch, hello, (host, port), token)
                try:
                    sess.bulk, _ = self._open(host, port, CH_BULK, token)
                except BaseException:
                    sess.close()
                    raise
                self._udp_setup_client(sess, host, port)
                self._install(sess)
                self._start_readers(sess)
                quiet = False
                sess.closed.wait()
            except AuthError as e:
                log.error("Peer rejected the connection: %s", e)
                quiet = False
            except Exception as e:  # noqa: BLE001
                if not quiet:
                    log.info("Waiting for the other machine (%s); retrying every %.0fs", e, RETRY_DELAY)
                    quiet = True
            self.stopped.wait(RETRY_DELAY)

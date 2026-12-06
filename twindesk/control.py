"""Local control port: `twindesk on|off|toggle|status|quit` talk to the running agent over 127.0.0.1."""
from __future__ import annotations

import queue
import socket
import threading

from .log import log


class ControlServer:
    def __init__(self, port: int):
        # Binding here doubles as a single-instance check.
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # POSIX: allow an immediate restart despite TIME_WAIT; a second *listener* is still refused
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(8)
        self.core = None

    def start(self, core) -> None:
        self.core = core
        threading.Thread(target=self._accept, name="control", daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(5)
            data = b""
            while b"\n" not in data and len(data) < 256:
                chunk = conn.recv(256)
                if not chunk:
                    break
                data += chunk
            reply: queue.Queue = queue.Queue()
            self.core.post(("control", data.decode(errors="replace").strip(), reply))
            try:
                resp = reply.get(timeout=5)
            except queue.Empty:
                resp = "error: the agent did not answer"
            conn.sendall((resp + "\n").encode())
        except OSError as e:
            log.debug("control client error: %s", e)
        finally:
            conn.close()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def send_command(port: int, cmd: str, timeout: float = 6.0) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall((cmd + "\n").encode())
        chunks = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
    return b"".join(chunks).decode(errors="replace").strip()

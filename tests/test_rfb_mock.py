"""Loopback mock RFB 3.8 server test covering shared=1, Raw, CopyRect, DesktopSize, pointer, and keys."""

from __future__ import annotations

import socket
import struct
import threading
import time

import numpy as np

from deskpilot.core.rfb_client import RfbClient


def _recvall(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("closed")
        buf.extend(chunk)
    return bytes(buf)


class MockRfbServer:
    def __init__(self, width: int = 80, height: int = 60):
        self.width = width
        self.height = height
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.shared_flag = None
        self.pointer_events: list[tuple[int, int, int]] = []
        self.key_events: list[tuple[int, int]] = []
        self._trigger_resize = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def trigger_resize(self, w: int, h: int) -> None:
        self.width, self.height = w, h
        self._trigger_resize.set()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _send_full(self, conn: socket.socket, color_bgrx: bytes) -> None:
        raw = color_bgrx * (self.width * self.height)
        pkt = struct.pack("!BBH", 0, 0, 1) + struct.pack("!HHHHi", 0, 0, self.width, self.height, 0) + raw
        conn.sendall(pkt)

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(0.5)
            conn.sendall(b"RFB 003.008\n")
            _ = _recvall(conn, 12)
            conn.sendall(struct.pack("!BB", 1, 1))
            _ = _recvall(conn, 1)
            conn.sendall(struct.pack("!I", 0))
            self.shared_flag = _recvall(conn, 1)[0]
            name = b"MockRFB"
            init = struct.pack("!HH", self.width, self.height)
            init += struct.pack("!BBBBHHHBBBxxx", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
            init += struct.pack("!I", len(name)) + name
            conn.sendall(init)

            sent_first = False
            sent_resize_done = False
            while not self._stop.is_set():
                try:
                    t = conn.recv(1)
                except socket.timeout:
                    continue
                if not t:
                    break
                mt = t[0]
                if mt == 0:
                    _recvall(conn, 19)
                elif mt == 2:
                    _, n_enc = struct.unpack("!BH", _recvall(conn, 3))
                    _recvall(conn, n_enc * 4)
                elif mt == 3:
                    inc, _x, _y, _w, _h = struct.unpack("!BHHHH", _recvall(conn, 9))
                    if not sent_first or inc == 0:
                        color = bytes([40, 200, 10, 0]) if sent_resize_done else bytes([10, 20, 200, 0])
                        self._send_full(conn, color)
                        sent_first = True
                    elif self._trigger_resize.is_set() and not sent_resize_done:
                        # Emit DesktopSize (-223) followed by new full frame next update
                        pkt = struct.pack("!BBH", 0, 0, 1) + struct.pack("!HHHHi", 0, 0, self.width, self.height, -223)
                        conn.sendall(pkt)
                        sent_resize_done = True
                    else:
                        # CopyRect update
                        pkt = struct.pack("!BBH", 0, 0, 1) + struct.pack("!HHHHiHH", 5, 5, 10, 10, 1, 0, 0)
                        conn.sendall(pkt)
                elif mt == 4:
                    down, keysym = struct.unpack("!BxxI", _recvall(conn, 7))
                    self.key_events.append((down, keysym))
                elif mt == 5:
                    mask, x, y = struct.unpack("!BHH", _recvall(conn, 5))
                    self.pointer_events.append((mask, x, y))


def test_rfb_client_roundtrip():
    srv = MockRfbServer(80, 60)
    srv.start()
    client = RfbClient("127.0.0.1", srv.port, poll_interval=0.01)
    client.start()
    try:
        assert client.wait_ready(timeout=3.0)
        assert srv.shared_flag == 1
        fb, w, h, _, rseq0 = client.get_frame()
        assert (w, h) == (80, 60)
        assert fb is not None and np.array_equal(fb[0, 0], np.array([10, 20, 200], dtype=np.uint8))

        client.pointer_click(12, 25, button=1)
        client.send_key(text="a", sequence="enter", hold_ms=5)
        time.sleep(0.05)
        assert (1, 12, 25) in srv.pointer_events
        assert (1, ord("a")) in srv.key_events
        assert (1, 0xFF0D) in srv.key_events

        srv.trigger_resize(100, 70)
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            fb2, w2, h2, _, rseq1 = client.get_frame()
            if rseq1 > rseq0 and (w2, h2) == (100, 70) and fb2 is not None and int(fb2[0, 0, 1]) == 200:
                break
            time.sleep(0.03)
        assert (w2, h2) == (100, 70)
        assert rseq1 > rseq0
    finally:
        client.stop()
        srv.stop()

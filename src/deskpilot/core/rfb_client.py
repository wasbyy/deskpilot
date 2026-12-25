"""Persistent RFB 3.8 client (shared=1) supporting Raw, CopyRect, dynamic resize, pointer, and keyboard."""

from __future__ import annotations

import socket
import struct
import threading
import time

import numpy as np

# Standard X11 keysyms used by RFB KeyEvent (message type 4)
KEYSYMS = {
    "ctrl": 0xFFE3,
    "control": 0xFFE3,
    "shift": 0xFFE1,
    "alt": 0xFFE9,
    "win": 0xFFEB,
    "super": 0xFFEB,
    "enter": 0xFF0D,
    "return": 0xFF0D,
    "esc": 0xFF1B,
    "escape": 0xFF1B,
    "tab": 0xFF09,
    "backspace": 0xFF08,
    "bs": 0xFF08,
    "del": 0xFFFF,
    "delete": 0xFFFF,
    "space": 0x0020,
    "left": 0xFF51,
    "up": 0xFF52,
    "right": 0xFF53,
    "down": 0xFF54,
    "home": 0xFF50,
    "end": 0xFF57,
    "pgup": 0xFF55,
    "pageup": 0xFF55,
    "pgdn": 0xFF56,
    "pagedown": 0xFF56,
    "f1": 0xFFBE,
    "f2": 0xFFBF,
    "f3": 0xFFC0,
    "f4": 0xFFC1,
    "f5": 0xFFC2,
    "f6": 0xFFC3,
    "f7": 0xFFC4,
    "f8": 0xFFC5,
    "f9": 0xFFC6,
    "f10": 0xFFC7,
    "f11": 0xFFC8,
    "f12": 0xFFC9,
}


def resolve_keysym(token: str) -> int:
    s = token.strip()
    low = s.lower()
    if low in KEYSYMS:
        return KEYSYMS[low]
    if len(s) == 1:
        code = ord(s)
        if 0x20 <= code <= 0x7E:
            return code
        return 0x01000000 + code
    raise ValueError(f"Unknown RFB key token: {token!r}")


def _recvall(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("RFB connection closed")
        buf.extend(chunk)
    return bytes(buf)


class RfbClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 5999, poll_interval: float = 0.03):
        self.host = host
        self.port = int(port)
        self.poll_interval = float(poll_interval)

        self._send_lock = threading.Lock()
        self._fb_lock = threading.Lock()
        self._frame_ready = threading.Event()
        self._stop = threading.Event()

        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._connected = False
        self._width = 0
        self._height = 0
        self._fb: np.ndarray | None = None
        self._frame_seq = 0
        self._resize_seq = 0
        self._last_change_ts = 0.0
        self._last_rects: list[tuple[int, int, int, int]] = []
        self._last_error = ""
        self._need_full = True

    @property
    def connected(self) -> bool:
        return self._connected and self._fb is not None

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def last_change_ts(self) -> float:
        return self._last_change_ts

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="rfb-reader", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._close_sock()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _close_sock(self) -> None:
        sock = self._sock
        self._sock = None
        self._connected = False
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def _send_all(self, data: bytes) -> None:
        with self._send_lock:
            if self._sock is None:
                raise ConnectionError("RFB not connected")
            self._sock.sendall(data)

    def _request_update(
        self, incremental: bool, x: int = 0, y: int = 0, w: int | None = None, h: int | None = None
    ) -> None:
        with self._fb_lock:
            cw, ch = self._width, self._height
        if w is None:
            w = cw
        if h is None:
            h = ch
        if w <= 0 or h <= 0:
            return
        self._send_all(struct.pack("!BBHHHH", 3, 1 if incremental else 0, x, y, w, h))

    def _connect(self) -> None:
        s = socket.create_connection((self.host, self.port), timeout=3.0)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(3.0)
        ver = _recvall(s, 12)
        if not ver.startswith(b"RFB "):
            s.close()
            raise RuntimeError(f"Bad RFB banner: {ver!r}")
        s.sendall(b"RFB 003.008\n")

        n_sec = struct.unpack("!B", _recvall(s, 1))[0]
        if n_sec == 0:
            reason_len = struct.unpack("!I", _recvall(s, 4))[0]
            reason = _recvall(s, reason_len).decode("utf-8", errors="replace")
            s.close()
            raise RuntimeError(f"RFB refused: {reason}")
        sec_types = list(_recvall(s, n_sec))
        if 1 not in sec_types:
            s.close()
            raise RuntimeError(f"RFB SecurityType None not offered: {sec_types}")
        s.sendall(struct.pack("!B", 1))
        sec_res = struct.unpack("!I", _recvall(s, 4))[0]
        if sec_res != 0:
            s.close()
            raise RuntimeError(f"RFB SecurityResult failed: {sec_res}")

        # shared=1 keeps any existing interactive viewer connected
        s.sendall(struct.pack("!B", 1))
        init = _recvall(s, 24)
        w, h = struct.unpack("!HH", init[:4])
        name_len = struct.unpack("!I", init[20:24])[0]
        _ = _recvall(s, name_len)

        # 32 bpp, depth 24, little-endian, true-colour, BGRX memory layout
        spf = struct.pack("!BBBBBBBBHHHBBBxxx", 0, 0, 0, 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        s.sendall(spf)
        # Encodings: Raw (0), CopyRect (1), DesktopSize (-223), ExtendedDesktopSize (-308)
        s.sendall(struct.pack("!BBHiiii", 2, 0, 4, 0, 1, -223, -308))
        s.settimeout(0.5)

        with self._fb_lock:
            changed_size = self._width != w or self._height != h
            self._width = w
            self._height = h
            self._fb = np.zeros((h, w, 3), dtype=np.uint8)
            if changed_size and self._frame_seq > 0:
                self._resize_seq += 1
            self._need_full = True
        self._sock = s
        self._connected = True
        self._last_error = ""

    def _handle_fb_update(self, s: socket.socket) -> None:
        _, n_rects = struct.unpack("!BH", _recvall(s, 3))
        dirty: list[tuple[int, int, int, int]] = []
        resized = False
        for _ in range(n_rects):
            rx, ry, rw, rh, enc = struct.unpack("!HHHHi", _recvall(s, 12))
            if enc == 0:  # Raw
                raw = _recvall(s, rw * rh * 4)
                arr = np.frombuffer(raw, dtype=np.uint8).reshape((rh, rw, 4))
                with self._fb_lock:
                    if self._fb is not None and ry + rh <= self._height and rx + rw <= self._width:
                        self._fb[ry : ry + rh, rx : rx + rw] = arr[:, :, :3]
                dirty.append((rx, ry, rw, rh))
            elif enc == 1:  # CopyRect
                src_x, src_y = struct.unpack("!HH", _recvall(s, 4))
                with self._fb_lock:
                    if self._fb is not None:
                        block = self._fb[src_y : src_y + rh, src_x : src_x + rw].copy()
                        if ry + rh <= self._height and rx + rw <= self._width:
                            self._fb[ry : ry + rh, rx : rx + rw] = block
                dirty.append((rx, ry, rw, rh))
            elif enc == -223:  # DesktopSize
                with self._fb_lock:
                    if rw != self._width or rh != self._height:
                        self._width = rw
                        self._height = rh
                        self._fb = np.zeros((rh, rw, 3), dtype=np.uint8)
                        self._resize_seq += 1
                        self._need_full = True
                        resized = True
            elif enc == -308:  # ExtendedDesktopSize
                hdr = _recvall(s, 4)
                num_screens = hdr[0]
                if num_screens > 0:
                    _recvall(s, num_screens * 16)
                with self._fb_lock:
                    # Some servers emit -308 even without size changes; only reset on actual resize
                    if rw != self._width or rh != self._height:
                        self._width = rw
                        self._height = rh
                        self._fb = np.zeros((rh, rw, 3), dtype=np.uint8)
                        self._resize_seq += 1
                        self._need_full = True
                        resized = True
            else:
                raise RuntimeError(f"Unsupported RFB encoding: {enc}")

        if dirty or resized:
            now = time.perf_counter()
            with self._fb_lock:
                self._frame_seq += 1
                self._last_change_ts = now
                self._last_rects = dirty
            if not resized:
                self._frame_ready.set()

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._connect()
                self._request_update(incremental=False)
                self._need_full = False
                pending_req = True

                while not self._stop.is_set():
                    if not pending_req:
                        if self._need_full:
                            self._request_update(incremental=False)
                            self._need_full = False
                        else:
                            self._request_update(incremental=True)
                        pending_req = True

                    s = self._sock
                    if s is None:
                        break
                    try:
                        first = s.recv(1)
                    except socket.timeout:
                        continue
                    if not first:
                        raise EOFError("RFB server closed socket")

                    msg_type = first[0]
                    if msg_type == 0:
                        self._handle_fb_update(s)
                        pending_req = False
                        if self.poll_interval > 0 and not self._need_full:
                            time.sleep(self.poll_interval)
                    elif msg_type == 1:
                        _, _, n_col = struct.unpack("!BHH", _recvall(s, 5))
                        _recvall(s, n_col * 6)
                    elif msg_type == 2:
                        pass
                    elif msg_type == 3:
                        _recvall(s, 3)
                        length = struct.unpack("!I", _recvall(s, 4))[0]
                        _recvall(s, length)
                    else:
                        raise RuntimeError(f"Unknown RFB message type: {msg_type}")
            except Exception as exc:
                self._last_error = str(exc)
                self._close_sock()
                if not self._stop.is_set():
                    time.sleep(1.0)

    def wait_ready(self, timeout: float = 4.0) -> bool:
        return self._frame_ready.wait(timeout=timeout)

    def get_frame(self) -> tuple[np.ndarray | None, int, int, int, int]:
        if not self._frame_ready.is_set():
            self._frame_ready.wait(timeout=3.0)
        with self._fb_lock:
            if self._fb is None:
                return None, 0, 0, 0, 0
            return self._fb.copy(), self._width, self._height, self._frame_seq, self._resize_seq

    def get_meta(self) -> dict:
        with self._fb_lock:
            return {
                "connected": self._connected and self._fb is not None,
                "width": self._width,
                "height": self._height,
                "frame_seq": self._frame_seq,
                "resize_seq": self._resize_seq,
                "last_rects": list(self._last_rects),
                "last_error": self._last_error,
            }

    def _check_bounds(self, x: int, y: int) -> tuple[int, int]:
        with self._fb_lock:
            w, h = self._width, self._height
        if not self.connected or w <= 0 or h <= 0:
            raise ConnectionError("RFB not ready")
        ix, iy = int(x), int(y)
        if ix < 0 or iy < 0 or ix >= w or iy >= h:
            raise ValueError(f"Coordinates ({ix},{iy}) out of bounds {w}x{h}")
        return ix, iy

    def _send_pointer(self, mask: int, x: int, y: int) -> None:
        self._send_all(struct.pack("!BBHH", 5, mask, x, y))

    def pointer_move(self, x: int, y: int) -> None:
        ix, iy = self._check_bounds(x, y)
        self._send_pointer(0, ix, iy)

    def pointer_click(self, x: int, y: int, button: int = 1, double: bool = False) -> None:
        ix, iy = self._check_bounds(x, y)
        btn_mask = {1: 1, 2: 2, 3: 4}.get(int(button), 1)
        self._send_pointer(0, ix, iy)
        time.sleep(0.01)
        reps = 2 if double else 1
        for i in range(reps):
            self._send_pointer(btn_mask, ix, iy)
            time.sleep(0.03)
            self._send_pointer(0, ix, iy)
            if i + 1 < reps:
                time.sleep(0.06)

    def pointer_scroll(self, x: int | None, y: int | None, delta: int) -> None:
        steps = max(1, min(30, abs(int(delta))))
        mask = 8 if delta > 0 else 16
        if x is not None and y is not None and int(x) >= 0 and int(y) >= 0:
            ix, iy = self._check_bounds(x, y)
            self._send_pointer(0, ix, iy)
        else:
            with self._fb_lock:
                ix, iy = self._width // 2, self._height // 2
        for _ in range(steps):
            self._send_pointer(mask, ix, iy)
            self._send_pointer(0, ix, iy)
            time.sleep(0.03)

    def key_event(self, keysym: int, down: bool) -> None:
        # RFB KeyEvent: msg_type=4, down_flag (1B), pad (2B), keysym (4B)
        self._send_all(struct.pack("!BBxxI", 4, 1 if down else 0, int(keysym)))

    def send_key(self, text: str = "", sequence: str = "", hold_ms: int = 30) -> dict:
        t0 = time.perf_counter()
        hold = max(1, min(500, int(hold_ms))) / 1000.0
        for ch in text:
            if ch == "\r":
                continue
            sym = 0xFF0D if ch == "\n" else resolve_keysym(ch)
            self.key_event(sym, True)
            time.sleep(hold)
            self.key_event(sym, False)
            time.sleep(max(0.005, hold / 2))
        for step in (sequence or "").split(","):
            tok = step.strip()
            if not tok:
                continue
            if tok.lower().startswith("wait:"):
                time.sleep(max(0, int(tok.split(":", 1)[1])) / 1000.0)
                continue
            parts = [p.strip() for p in tok.split("+") if p.strip()]
            syms = [resolve_keysym(p) for p in parts]
            for sym in syms[:-1]:
                self.key_event(sym, True)
                time.sleep(hold)
            self.key_event(syms[-1], True)
            time.sleep(hold)
            self.key_event(syms[-1], False)
            for sym in reversed(syms[:-1]):
                time.sleep(hold)
                self.key_event(sym, False)
            time.sleep(hold)
        return {"ok": True, "via": "rfb", "ms": int((time.perf_counter() - t0) * 1000)}

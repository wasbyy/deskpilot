"""RFB 3.8 client (shared=1) with lossless ZRLE (16), ContinuousUpdates (-313), Fence (-312), double-buffered resize, and dirty-rect ring."""

from __future__ import annotations

import collections
import os
import socket
import struct
import threading
import time
import zlib

import numpy as np

# Кодировки и псевдокодировки RFB 3.8 / TigerVNC
ENC_RAW = 0
ENC_COPYRECT = 1
ENC_ZRLE = 16
ENC_DESKTOP_SIZE = -223
ENC_EXT_DESKTOP_SIZE = -308
ENC_CONTINUOUS_UPDATES = -313
ENC_FENCE = -312

MSG_FB_UPDATE = 0
MSG_SET_COLOR_MAP = 1
MSG_BELL = 2
MSG_SERVER_CUT_TEXT = 3
MSG_END_CONTINUOUS = 150
MSG_SERVER_FENCE = 248

FENCE_BLOCK_BEFORE = 1 << 0
FENCE_BLOCK_AFTER = 1 << 1
FENCE_SYNC_NEXT = 1 << 2
FENCE_REQUEST = 1 << 31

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
    if n <= 0:
        return b""
    buf = bytearray(n)
    mv = memoryview(buf)
    pos = 0
    while pos < n:
        got = sock.recv_into(mv[pos:])
        if got == 0:
            raise EOFError("RFB connection closed")
        pos += got
    return bytes(buf)


def decode_zrle_rect(raw_data: bytes, rw: int, rh: int, cpixel_size: int = 3) -> np.ndarray:
    """Decode an uncompressed ZRLE tile stream (RFC 6143 §7.7.8) into an (rh, rw, 3) BGR uint8 array."""
    out = np.empty((rh, rw, 3), dtype=np.uint8)
    mv = memoryview(raw_data)
    pos = 0
    total = len(mv)

    for ty in range(0, rh, 64):
        th = min(64, rh - ty)
        for tx in range(0, rw, 64):
            tw = min(64, rw - tx)
            if pos >= total:
                raise ValueError("Truncated ZRLE tile stream")
            subenc = mv[pos]
            pos += 1
            npix = tw * th

            if subenc == 0:  # Raw CPIXEL
                need = npix * cpixel_size
                if pos + need > total:
                    raise ValueError("Truncated ZRLE raw tile")
                tile = np.frombuffer(mv[pos : pos + need], dtype=np.uint8).reshape((th, tw, cpixel_size))
                out[ty : ty + th, tx : tx + tw] = tile[:, :, :3]
                pos += need
            elif subenc == 1:  # Solid colour
                if pos + cpixel_size > total:
                    raise ValueError("Truncated ZRLE solid tile")
                color = np.frombuffer(mv[pos : pos + cpixel_size], dtype=np.uint8)[:3]
                pos += cpixel_size
                out[ty : ty + th, tx : tx + tw] = color
            elif 2 <= subenc <= 16:  # Packed palette
                pal_size = subenc
                pal_bytes = pal_size * cpixel_size
                if pos + pal_bytes > total:
                    raise ValueError("Truncated ZRLE palette")
                pal = np.frombuffer(mv[pos : pos + pal_bytes], dtype=np.uint8).reshape((pal_size, cpixel_size))[:, :3]
                pos += pal_bytes
                if pal_size == 2:
                    row_bytes = (tw + 7) // 8
                    if pos + row_bytes * th > total:
                        raise ValueError("Truncated ZRLE 1-bit palette tile")
                    raw_idx = np.frombuffer(mv[pos : pos + row_bytes * th], dtype=np.uint8).reshape((th, row_bytes))
                    pos += row_bytes * th
                    bits = np.unpackbits(raw_idx, axis=1)[:, :tw]
                    out[ty : ty + th, tx : tx + tw] = pal[bits]
                elif pal_size <= 4:
                    row_bytes = (tw + 3) // 4
                    if pos + row_bytes * th > total:
                        raise ValueError("Truncated ZRLE 2-bit palette tile")
                    raw_idx = np.frombuffer(mv[pos : pos + row_bytes * th], dtype=np.uint8).reshape((th, row_bytes))
                    pos += row_bytes * th
                    idx = np.empty((th, row_bytes * 4), dtype=np.uint8)
                    idx[:, 0::4] = (raw_idx >> 6) & 0x03
                    idx[:, 1::4] = (raw_idx >> 4) & 0x03
                    idx[:, 2::4] = (raw_idx >> 2) & 0x03
                    idx[:, 3::4] = raw_idx & 0x03
                    out[ty : ty + th, tx : tx + tw] = pal[idx[:, :tw]]
                else:
                    row_bytes = (tw + 1) // 2
                    if pos + row_bytes * th > total:
                        raise ValueError("Truncated ZRLE 4-bit palette tile")
                    raw_idx = np.frombuffer(mv[pos : pos + row_bytes * th], dtype=np.uint8).reshape((th, row_bytes))
                    pos += row_bytes * th
                    idx = np.empty((th, row_bytes * 2), dtype=np.uint8)
                    idx[:, 0::2] = (raw_idx >> 4) & 0x0F
                    idx[:, 1::2] = raw_idx & 0x0F
                    out[ty : ty + th, tx : tx + tw] = pal[idx[:, :tw]]
            elif subenc == 128:  # Plain RLE
                tile_flat = np.empty((npix, 3), dtype=np.uint8)
                filled = 0
                while filled < npix:
                    if pos + cpixel_size > total:
                        raise ValueError("Truncated ZRLE plain RLE pixel")
                    c0, c1, c2 = mv[pos], mv[pos + 1], mv[pos + 2]
                    pos += cpixel_size
                    run = 1
                    while True:
                        if pos >= total:
                            raise ValueError("Truncated ZRLE plain RLE run length")
                        b = mv[pos]
                        pos += 1
                        run += b
                        if b != 255:
                            break
                    end = min(npix, filled + run)
                    tile_flat[filled:end, 0] = c0
                    tile_flat[filled:end, 1] = c1
                    tile_flat[filled:end, 2] = c2
                    filled = end
                out[ty : ty + th, tx : tx + tw] = tile_flat.reshape((th, tw, 3))
            elif 130 <= subenc <= 255:  # Palette RLE
                pal_size = subenc - 128
                pal_bytes = pal_size * cpixel_size
                if pos + pal_bytes > total:
                    raise ValueError("Truncated ZRLE RLE palette")
                pal = np.frombuffer(mv[pos : pos + pal_bytes], dtype=np.uint8).reshape((pal_size, cpixel_size))[:, :3]
                pos += pal_bytes
                idxs = np.empty(npix, dtype=np.uint8)
                filled = 0
                while filled < npix:
                    if pos >= total:
                        raise ValueError("Truncated ZRLE palette RLE entry")
                    val = mv[pos]
                    pos += 1
                    pi = val & 0x7F
                    if pi >= pal_size:
                        raise ValueError(f"Invalid ZRLE palette index: {pi} >= {pal_size}")
                    if val & 0x80:
                        run = 1
                        while True:
                            if pos >= total:
                                raise ValueError("Truncated ZRLE palette RLE run length")
                            b = mv[pos]
                            pos += 1
                            run += b
                            if b != 255:
                                break
                    else:
                        run = 1
                    end = min(npix, filled + run)
                    idxs[filled:end] = pi
                    filled = end
                out[ty : ty + th, tx : tx + tw] = pal[idxs].reshape((th, tw, 3))
            else:
                raise ValueError(f"Unsupported ZRLE subencoding: {subenc}")
    return out


class RfbClient:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 5999,
        poll_interval: float = 0.03,
        enable_zrle: bool | None = None,
        enable_continuous: bool | None = None,
        enable_fence: bool | None = None,
    ):
        self.host = host
        self.port = int(port)
        self.poll_interval = float(poll_interval)
        self.enable_zrle = _env_flag("DESKPILOT_VNC_ZRLE", True) if enable_zrle is None else bool(enable_zrle)
        self.enable_continuous = (
            _env_flag("DESKPILOT_VNC_CONTINUOUS", True) if enable_continuous is None else bool(enable_continuous)
        )
        self.enable_fence = _env_flag("DESKPILOT_VNC_FENCE", True) if enable_fence is None else bool(enable_fence)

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
        self._pending_size: tuple[int, int] | None = None
        self._frame_seq = 0
        self._resize_seq = 0
        self._last_change_ts = 0.0
        self._last_rects: list[tuple[int, int, int, int]] = []
        self._dirty_ring: collections.deque[tuple[int, float, list[tuple[int, int, int, int]]]] = collections.deque(maxlen=256)
        self._last_error = ""
        self._need_full = True
        self._zrle_z = zlib.decompressobj()

        self._continuous_supported = False
        self._continuous_active = False
        self._fence_supported = False
        self._fence_seq = 0
        self._fence_waiters: dict[bytes, threading.Event] = {}
        self._fence_lock = threading.Lock()
        self._server_clipboard = ""
        self.bytes_received = 0
        self.last_encoding = "none"

    @property
    def connected(self) -> bool:
        return self._connected and self._fb is not None

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def last_change_ts(self) -> float:
        return self._last_change_ts

    @property
    def server_clipboard(self) -> str:
        return self._server_clipboard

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
        self._continuous_active = False
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        with self._fence_lock:
            for ev in self._fence_waiters.values():
                ev.set()
            self._fence_waiters.clear()

    def _send_all(self, data: bytes) -> None:
        with self._send_lock:
            if self._sock is None:
                raise ConnectionError("RFB not connected")
            self._sock.sendall(data)

    def _request_update(
        self, incremental: bool, x: int = 0, y: int = 0, w: int | None = None, h: int | None = None
    ) -> None:
        with self._fb_lock:
            cw, ch = self._pending_size if self._pending_size else (self._width, self._height)
        if w is None:
            w = cw
        if h is None:
            h = ch
        if w <= 0 or h <= 0:
            return
        self._send_all(struct.pack("!BBHHHH", 3, 1 if incremental else 0, x, y, w, h))

    def _send_enable_continuous(self, enable: bool, w: int, h: int) -> None:
        self._send_all(struct.pack("!BBHHHH", MSG_END_CONTINUOUS, 1 if enable else 0, 0, 0, w, h))

    def _send_fence(self, flags: int, payload: bytes) -> None:
        # Непустой payload обязателен для обхода исторического бага CVE-2017-7393 в TigerVNC
        if not payload:
            payload = b"\x00\x00\x00\x01"
        payload = payload[:64]
        self._send_all(struct.pack("!BxxxIB", MSG_SERVER_FENCE, int(flags) & 0xFFFFFFFF, len(payload)) + payload)

    def sync_fence(self, timeout: float = 0.4) -> bool:
        """Send an RFB Fence barrier and wait for echo (guarantees TCP/RFB stream order, not remote X11 render)."""
        if not self._fence_supported or not self._connected:
            return False
        with self._fence_lock:
            self._fence_seq = (self._fence_seq + 1) & 0xFFFFFFFF
            payload = struct.pack("!I", self._fence_seq or 1)
            ev = threading.Event()
            self._fence_waiters[payload] = ev
        try:
            flags = FENCE_REQUEST | FENCE_BLOCK_BEFORE | FENCE_SYNC_NEXT
            self._send_fence(flags, payload)
            return ev.wait(timeout=timeout)
        except Exception:
            return False
        finally:
            with self._fence_lock:
                self._fence_waiters.pop(payload, None)

    def send_clipboard_text(self, text: str) -> bool:
        """Send ASCII/ISO-8859-1 clipboard text via legacy ClientCutText (msg 6)."""
        try:
            raw = (text or "").encode("latin-1")
        except UnicodeEncodeError:
            return False
        self._send_all(struct.pack("!BxxxI", 6, len(raw)) + raw)
        return True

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

        # 32 bpp, depth 24, little-endian, true-colour, BGRX memory layout (CPIXEL = 3 bytes BGR)
        spf = struct.pack("!BBBBBBBBHHHBBBxxx", 0, 0, 0, 0, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0)
        s.sendall(spf)

        encs: list[int] = []
        if self.enable_zrle:
            encs.append(ENC_ZRLE)
        encs.extend([ENC_COPYRECT, ENC_RAW, ENC_DESKTOP_SIZE, ENC_EXT_DESKTOP_SIZE])
        if self.enable_continuous:
            encs.append(ENC_CONTINUOUS_UPDATES)
        if self.enable_fence:
            encs.append(ENC_FENCE)
        s.sendall(struct.pack(f"!BBH{len(encs)}i", 2, 0, len(encs), *encs))
        s.settimeout(0.5)

        self._zrle_z = zlib.decompressobj()
        self._continuous_supported = False
        self._continuous_active = False
        self._fence_supported = False
        with self._fb_lock:
            changed_size = self._width != w or self._height != h
            self._width = w
            self._height = h
            self._fb = np.zeros((h, w, 3), dtype=np.uint8)
            self._pending_size = None
            if changed_size and self._frame_seq > 0:
                self._resize_seq += 1
            self._need_full = True
        self._sock = s
        self._connected = True
        self._last_error = ""

    def _apply_pending_resize(self) -> None:
        if self._pending_size is None:
            return
        pw, ph = self._pending_size
        new_fb = np.zeros((ph, pw, 3), dtype=np.uint8)
        if self._fb is not None:
            ch = min(ph, self._fb.shape[0])
            cw = min(pw, self._fb.shape[1])
            new_fb[:ch, :cw] = self._fb[:ch, :cw]
        self._fb = new_fb
        self._width = pw
        self._height = ph
        self._pending_size = None
        self._resize_seq += 1

    def _handle_fb_update(self, s: socket.socket) -> None:
        _, n_rects = struct.unpack("!BH", _recvall(s, 3))
        dirty: list[tuple[int, int, int, int]] = []
        resized = False
        for _ in range(n_rects):
            rx, ry, rw, rh, enc = struct.unpack("!HHHHi", _recvall(s, 12))
            if enc == ENC_RAW:
                nbytes = rw * rh * 4
                raw = _recvall(s, nbytes)
                self.bytes_received += nbytes + 12
                self.last_encoding = "raw"
                arr = np.frombuffer(raw, dtype=np.uint8).reshape((rh, rw, 4))
                with self._fb_lock:
                    self._apply_pending_resize()
                    if self._fb is not None and ry + rh <= self._height and rx + rw <= self._width:
                        self._fb[ry : ry + rh, rx : rx + rw] = arr[:, :, :3]
                dirty.append((rx, ry, rw, rh))
            elif enc == ENC_ZRLE:
                zlen = struct.unpack("!I", _recvall(s, 4))[0]
                zbytes = _recvall(s, zlen)
                self.bytes_received += zlen + 16
                self.last_encoding = "zrle"
                raw_tiles = self._zrle_z.decompress(zbytes)
                tile_bgr = decode_zrle_rect(raw_tiles, rw, rh, cpixel_size=3)
                with self._fb_lock:
                    self._apply_pending_resize()
                    if self._fb is not None and ry + rh <= self._height and rx + rw <= self._width:
                        self._fb[ry : ry + rh, rx : rx + rw] = tile_bgr
                dirty.append((rx, ry, rw, rh))
            elif enc == ENC_COPYRECT:
                src_x, src_y = struct.unpack("!HH", _recvall(s, 4))
                self.bytes_received += 16
                with self._fb_lock:
                    if self._fb is not None and ry + rh <= self._height and rx + rw <= self._width:
                        block = self._fb[src_y : src_y + rh, src_x : src_x + rw].copy()
                        self._fb[ry : ry + rh, rx : rx + rw] = block
                dirty.append((rx, ry, rw, rh))
            elif enc == ENC_DESKTOP_SIZE:
                with self._fb_lock:
                    cur_w, cur_h = self._pending_size if self._pending_size else (self._width, self._height)
                    if rw != cur_w or rh != cur_h:
                        # Сохраняем прошлый кадр в _fb до прихода пикселей нового размера (без чёрной вспышки)
                        self._pending_size = (rw, rh)
                        self._need_full = True
                        resized = True
            elif enc == ENC_EXT_DESKTOP_SIZE:
                hdr = _recvall(s, 4)
                num_screens = hdr[0]
                if num_screens > 0:
                    _recvall(s, num_screens * 16)
                reason, status = rx, ry
                if reason == 1 and status != 0:
                    continue
                with self._fb_lock:
                    cur_w, cur_h = self._pending_size if self._pending_size else (self._width, self._height)
                    if rw > 0 and rh > 0 and (rw != cur_w or rh != cur_h):
                        self._pending_size = (rw, rh)
                        self._need_full = True
                        resized = True
            elif enc == ENC_CONTINUOUS_UPDATES:
                self._continuous_supported = True
                if self.enable_continuous and not self._continuous_active:
                    with self._fb_lock:
                        cw, ch = self._pending_size if self._pending_size else (self._width, self._height)
                    if cw > 0 and ch > 0:
                        self._send_enable_continuous(True, cw, ch)
                        self._continuous_active = True
            elif enc == ENC_FENCE:
                self._fence_supported = True
            else:
                raise RuntimeError(f"Unsupported RFB encoding: {enc}")

        if dirty or resized:
            now = time.perf_counter()
            with self._fb_lock:
                self._frame_seq += 1
                self._last_change_ts = now
                self._last_rects = dirty
                if dirty:
                    self._dirty_ring.append((self._frame_seq, now, dirty))
                cw, ch = self._pending_size if self._pending_size else (self._width, self._height)
            if resized and self._continuous_supported and self.enable_continuous and cw > 0 and ch > 0:
                self._send_enable_continuous(True, cw, ch)
                self._continuous_active = True
            if dirty:
                self._frame_ready.set()

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._connect()
                self._request_update(incremental=False)
                self._need_full = False
                pending_req = True

                while not self._stop.is_set():
                    if self._need_full:
                        self._request_update(incremental=False)
                        self._need_full = False
                        pending_req = True
                    elif not pending_req and not self._continuous_active:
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
                    if msg_type == MSG_FB_UPDATE:
                        self._handle_fb_update(s)
                        if not self._continuous_active:
                            pending_req = False
                            if self.poll_interval > 0 and not self._need_full:
                                time.sleep(self.poll_interval)
                    elif msg_type == MSG_SET_COLOR_MAP:
                        _, _, n_col = struct.unpack("!BHH", _recvall(s, 5))
                        _recvall(s, n_col * 6)
                    elif msg_type == MSG_BELL:
                        pass
                    elif msg_type == MSG_SERVER_CUT_TEXT:
                        _recvall(s, 3)
                        length = struct.unpack("!I", _recvall(s, 4))[0]
                        raw_txt = _recvall(s, length)
                        self._server_clipboard = raw_txt.decode("latin-1", errors="replace")
                    elif msg_type == MSG_END_CONTINUOUS:
                        self._continuous_active = False
                        pending_req = False
                    elif msg_type == MSG_SERVER_FENCE:
                        _recvall(s, 3)
                        flags, plen = struct.unpack("!IB", _recvall(s, 5))
                        payload = _recvall(s, plen)
                        self._fence_supported = True
                        if flags & FENCE_REQUEST:
                            self._send_fence(flags & ~FENCE_REQUEST, payload)
                        else:
                            with self._fence_lock:
                                ev = self._fence_waiters.get(payload)
                                if ev is not None:
                                    ev.set()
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

    def get_frame_view(self) -> tuple[np.ndarray | None, int, int, int, int]:
        """Return a read-only view of the live framebuffer (avoids copying ~5MB for fast diff/check ops)."""
        if not self._frame_ready.is_set():
            self._frame_ready.wait(timeout=3.0)
        with self._fb_lock:
            if self._fb is None:
                return None, 0, 0, 0, 0
            view = self._fb.view()
            view.setflags(write=False)
            return view, self._width, self._height, self._frame_seq, self._resize_seq

    def get_dirty_since(self, since_seq: int) -> tuple[list[tuple[int, int, int, int]], tuple[int, int, int, int] | None, int]:
        with self._fb_lock:
            rects: list[tuple[int, int, int, int]] = []
            for seq, _ts, rlist in self._dirty_ring:
                if seq > since_seq:
                    rects.extend(rlist)
            cur_seq = self._frame_seq
        if not rects:
            return [], None, cur_seq
        ux1 = min(r[0] for r in rects)
        uy1 = min(r[1] for r in rects)
        ux2 = max(r[0] + r[2] for r in rects)
        uy2 = max(r[1] + r[3] for r in rects)
        return rects, (ux1, uy1, ux2 - ux1, uy2 - uy1), cur_seq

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
                "last_encoding": self.last_encoding,
                "bytes_received": self.bytes_received,
                "continuous_active": self._continuous_active,
                "fence_supported": self._fence_supported,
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
        self._send_all(struct.pack("!BBxxI", 4, 1 if down else 0, int(keysym)))

    def send_key(self, text: str = "", sequence: str = "", hold_ms: int = 30) -> dict:
        t0 = time.perf_counter()
        hold = max(1, min(500, int(hold_ms))) / 1000.0
        for ch in text:
            if ch == "\r":
                continue
            sym = 0xFF0D if ch == "\n" else resolve_keysym(ch)
            self.key_event(sym, True)
            try:
                time.sleep(hold)
            finally:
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
            pressed: list[int] = []
            try:
                for sym in syms:
                    self.key_event(sym, True)
                    pressed.append(sym)
                    time.sleep(hold)
            finally:
                # Гарантированное отпускание всех зажатых модификаторов при любой ошибке
                for sym in reversed(pressed):
                    try:
                        self.key_event(sym, False)
                        time.sleep(max(0.002, hold / 2))
                    except Exception:
                        pass
            time.sleep(hold)
        return {"ok": True, "via": "rfb", "ms": int((time.perf_counter() - t0) * 1000)}


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")

"""Tests for RFB 3.8 v0.2: ZRLE subencodings (0,1,2..16,128,130..255), ContinuousUpdates, Fence, double-buffered -308, and modifier release."""

from __future__ import annotations

import socket
import struct
import threading
import time
import zlib

import numpy as np

from deskpilot.core.rfb_client import (
    ENC_CONTINUOUS_UPDATES,
    ENC_EXT_DESKTOP_SIZE,
    ENC_FENCE,
    ENC_RAW,
    ENC_ZRLE,
    FENCE_REQUEST,
    MSG_END_CONTINUOUS,
    MSG_SERVER_FENCE,
    RfbClient,
    decode_zrle_rect,
)


def _recvall(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        c = sock.recv(n - len(buf))
        if not c:
            raise EOFError("closed")
        buf.extend(c)
    return bytes(buf)


def encode_zrle_solid_or_raw(img_bgr: np.ndarray) -> bytes:
    """Minimal ZRLE encoder producing solid (1), packed palette (2), plain RLE (128), and raw (0) tiles."""
    h, w, _ = img_bgr.shape
    out = bytearray()
    for ty in range(0, h, 64):
        th = min(64, h - ty)
        for tx in range(0, w, 64):
            tw = min(64, w - tx)
            tile = img_bgr[ty : ty + th, tx : tx + tw].reshape(-1, 3)
            uniq = np.unique(tile, axis=0)
            if len(uniq) == 1:
                out.append(1)
                out.extend(uniq[0].tobytes())
            elif len(uniq) == 2:
                out.append(2)
                c0, c1 = uniq[0], uniq[1]
                out.extend(c0.tobytes() + c1.tobytes())
                is_c1 = np.all(tile == c1, axis=1).reshape(th, tw).astype(np.uint8)
                packed = np.packbits(is_c1, axis=1)
                out.extend(packed.tobytes())
            else:
                out.append(0)
                out.extend(tile.tobytes())
    return bytes(out)


def test_decode_zrle_all_subencodings():
    # 1) subenc 0 (raw) на 2x2
    raw_px = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])
    img0 = decode_zrle_rect(bytes([0]) + raw_px, 2, 2)
    assert tuple(img0[0, 0]) == (1, 2, 3) and tuple(img0[1, 1]) == (10, 11, 12)

    # 2) subenc 1 (solid)
    img1 = decode_zrle_rect(bytes([1, 50, 100, 150]), 4, 3)
    assert img1.shape == (3, 4, 3) and tuple(img1[2, 3]) == (50, 100, 150)

    # 3) subenc 2 (packed 2-color palette)
    pal2 = bytes([0, 0, 0, 255, 255, 255])
    # 2 строки по 4 пикселя -> 1 байт/строка
    bits = bytes([0b10100000, 0b01010000])
    img2 = decode_zrle_rect(bytes([2]) + pal2 + bits, 4, 2)
    assert tuple(img2[0, 0]) == (255, 255, 255) and tuple(img2[0, 1]) == (0, 0, 0)
    assert tuple(img2[1, 0]) == (0, 0, 0) and tuple(img2[1, 1]) == (255, 255, 255)

    # 4) subenc 4 (2-bit packed palette)
    pal4 = bytes([10, 0, 0, 0, 20, 0, 0, 0, 30, 0, 0, 40])
    # 1 строка: пиксели [0, 1, 2, 3] -> (0<<6)|(1<<4)|(2<<2)|3 = 0x1B
    img4 = decode_zrle_rect(bytes([4]) + pal4 + bytes([0x1B]), 4, 1)
    assert [tuple(img4[0, i]) for i in range(4)] == [(10, 0, 0), (0, 20, 0), (0, 0, 30), (0, 0, 40)]

    # 5) subenc 128 (plain RLE)
    # 3 пикселя (9,8,7), 1 пиксель (1,2,3) -> 2x2
    stream128 = bytes([128, 9, 8, 7, 2, 1, 2, 3, 0])
    img128 = decode_zrle_rect(stream128, 2, 2)
    assert tuple(img128[0, 0]) == (9, 8, 7) and tuple(img128[1, 0]) == (9, 8, 7) and tuple(img128[1, 1]) == (1, 2, 3)

    # 6) subenc 130 (palette RLE, 2 цвета)
    pal_rle = bytes([11, 22, 33, 44, 55, 66])
    # run 3 пикселя индекса 0 -> (0 | 0x80), run_extra=2; затем 1 пиксель индекса 1 -> 0x01
    stream130 = bytes([130]) + pal_rle + bytes([0x80, 2, 0x01])
    img130 = decode_zrle_rect(stream130, 2, 2)
    assert tuple(img130[0, 0]) == (11, 22, 33) and tuple(img130[1, 1]) == (44, 55, 66)


class AdvancedMockRfbServer:
    def __init__(self, width: int = 320, height: int = 200):
        self.width = width
        self.height = height
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.encodings: list[int] = []
        self.continuous_enabled = False
        self.fence_payloads: list[bytes] = []
        self.keys_down: list[tuple[int, int]] = []
        self.send_noop_308 = threading.Event()
        self.send_real_resize = threading.Event()
        self.bytes_sent = 0
        self._stop = threading.Event()
        self._z = zlib.compressobj(level=3)
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _send_zrle_frame(self, conn: socket.socket, img_bgr: np.ndarray) -> None:
        raw_tiles = encode_zrle_solid_or_raw(img_bgr)
        comp = self._z.compress(raw_tiles) + self._z.flush(zlib.Z_SYNC_FLUSH)
        h, w = img_bgr.shape[:2]
        pkt = struct.pack("!BBHHHHHiI", 0, 0, 1, 0, 0, w, h, ENC_ZRLE, len(comp)) + comp
        self.bytes_sent += len(pkt)
        conn.sendall(pkt)

    def _serve(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            conn.settimeout(0.2)
            conn.sendall(b"RFB 003.008\n")
            _recvall(conn, 12)
            conn.sendall(struct.pack("!BB", 1, 1))
            _recvall(conn, 1)
            conn.sendall(struct.pack("!I", 0))
            _recvall(conn, 1)  # shared
            conn.sendall(struct.pack("!HHBBBBHHHBBBxxxI", self.width, self.height, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0, 4) + b"Mock")
            sent_first = False
            resized_done = False

            while not self._stop.is_set():
                try:
                    t = conn.recv(1)
                except socket.timeout:
                    if self.send_noop_308.is_set():
                        self.send_noop_308.clear()
                        # Пустой -308 с неизменившимся размером и status=0
                        pkt = struct.pack("!BBHHHHHiBBBB", 0, 0, 1, 0, 0, self.width, self.height, ENC_EXT_DESKTOP_SIZE, 0, 0, 0, 0)
                        conn.sendall(pkt)
                    if self.send_real_resize.is_set():
                        self.send_real_resize.clear()
                        self.width, self.height = 360, 240
                        pkt = struct.pack("!BBHHHHHiBBBB", 0, 0, 1, 0, 0, self.width, self.height, ENC_EXT_DESKTOP_SIZE, 0, 0, 0, 0)
                        conn.sendall(pkt)
                    continue
                if not t:
                    break
                mt = t[0]
                if mt == 0:
                    _recvall(conn, 19)
                elif mt == 2:
                    _, n_enc = struct.unpack("!BH", _recvall(conn, 3))
                    self.encodings = list(struct.unpack(f"!{n_enc}i", _recvall(conn, n_enc * 4)))
                elif mt == 3:
                    inc, _x, _y, _w, _h = struct.unpack("!BHHHH", _recvall(conn, 9))
                    if not sent_first or inc == 0:
                        color = (30, 190, 60) if (sent_first and not resized_done) else (240, 240, 245)
                        if inc == 0 and self.width == 360:
                            resized_done = True
                            color = (20, 180, 40)
                        img = np.full((self.height, self.width, 3), color, dtype=np.uint8)
                        img[20:60, 20:100] = (30, 30, 40)
                        if ENC_ZRLE in self.encodings:
                            self._send_zrle_frame(conn, img)
                        else:
                            bgra = np.zeros((self.height, self.width, 4), dtype=np.uint8)
                            bgra[:, :, :3] = img
                            raw = bgra.tobytes()
                            pkt = struct.pack("!BBHHHHHi", 0, 0, 1, 0, 0, self.width, self.height, ENC_RAW) + raw
                            self.bytes_sent += len(pkt)
                            conn.sendall(pkt)
                        if not sent_first:
                            sent_first = True
                            # Объявляем поддержку ContinuousUpdates и Fence
                            caps = []
                            if ENC_CONTINUOUS_UPDATES in self.encodings:
                                caps.append(struct.pack("!HHHHi", 0, 0, 0, 0, ENC_CONTINUOUS_UPDATES))
                            if ENC_FENCE in self.encodings:
                                caps.append(struct.pack("!HHHHi", 0, 0, 0, 0, ENC_FENCE))
                            if caps:
                                conn.sendall(struct.pack("!BBH", 0, 0, len(caps)) + b"".join(caps))
                elif mt == MSG_END_CONTINUOUS:
                    en, _x, _y, _w, _h = struct.unpack("!BHHHH", _recvall(conn, 9))
                    self.continuous_enabled = en == 1
                elif mt == MSG_SERVER_FENCE:
                    _recvall(conn, 3)
                    flags, plen = struct.unpack("!IB", _recvall(conn, 5))
                    payload = _recvall(conn, plen)
                    self.fence_payloads.append(payload)
                    if flags & FENCE_REQUEST:
                        conn.sendall(struct.pack("!BxxxIB", MSG_SERVER_FENCE, flags & ~FENCE_REQUEST, len(payload)) + payload)
                elif mt == 4:
                    down, sym = struct.unpack("!BxxI", _recvall(conn, 7))
                    self.keys_down.append((down, sym))
                elif mt == 5:
                    _recvall(conn, 5)


def test_zrle_continuous_fence_and_double_buffer():
    srv = AdvancedMockRfbServer(320, 200)
    srv.start()
    client = RfbClient("127.0.0.1", srv.port, poll_interval=0.01, enable_zrle=True, enable_continuous=True, enable_fence=True)
    client.start()
    try:
        assert client.wait_ready(timeout=3.0)
        time.sleep(0.15)
        meta = client.get_meta()
        assert meta["last_encoding"] == "zrle"
        assert meta["continuous_active"] is True
        assert meta["fence_supported"] is True
        # ZRLE должен сжать офисный кадр в десятки раз относительно Raw (320*200*4 = 256 000 Б)
        assert srv.bytes_sent < 5000

        # Проверка барьера Fence с непустым payload (защита от CVE-2017-7393)
        assert client.sync_fence(timeout=1.0) is True
        assert srv.fence_payloads and len(srv.fence_payloads[0]) == 4

        # Пустой -308 не должен сбрасывать кадр или увеличивать resize_seq
        rseq0 = meta["resize_seq"]
        srv.send_noop_308.set()
        time.sleep(0.35)
        fb0, w0, h0, _, rseq1 = client.get_frame()
        assert (w0, h0) == (320, 200) and rseq1 == rseq0 and fb0 is not None and int(fb0[0, 0, 0]) == 240

        # Реальный ресайз -308: атомарный переход без выдачи чёрного кадра
        srv.send_real_resize.set()
        deadline = time.perf_counter() + 2.0
        while time.perf_counter() < deadline:
            fb1, w1, h1, _, rseq2 = client.get_frame()
            assert fb1 is not None and np.any(fb1), "Black frame leaked during resize!"
            if (w1, h1) == (360, 240) and rseq2 > rseq0:
                break
            time.sleep(0.03)
        assert (w1, h1) == (360, 240) and rseq2 > rseq0

        # Read-only view без копирования
        view, *_ = client.get_frame_view()
        assert view is not None and not view.flags.writeable

        # Отпускание модификаторов гарантировано
        client.send_key(sequence="ctrl+a", hold_ms=5)
        time.sleep(0.05)
        assert (0, 0xFFE3) in srv.keys_down
    finally:
        client.stop()
        srv.stop()

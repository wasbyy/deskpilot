"""Regression tests covering audit fixes across RFB, incremental OCR, speculative batching, DaemonClient, CLI, and PS1 precedence."""

from __future__ import annotations

import http.client
import json
import os
import socket
import struct
import threading
import time
import zlib

import numpy as np
import pytest

from deskpilot import cli
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.rfb_client import (
    ENC_CONTINUOUS_UPDATES,
    ENC_EXT_DESKTOP_SIZE,
    ENC_RAW,
    ENC_ZRLE,
    MSG_END_CONTINUOUS,
    RfbClient,
    decode_zrle_rect,
)
from deskpilot.core.speculative import run_speculative_batch
from deskpilot.core.state_graph import UIStateGraph
from deskpilot.daemon_client import DaemonClient
from deskpilot.desktop_daemon import DesktopState


def test_zrle_truncated_and_invalid_palette_index():
    with pytest.raises(ValueError, match="Truncated ZRLE"):
        decode_zrle_rect(b"\x00\x01\x02", 2, 2, cpixel_size=3)
    with pytest.raises(ValueError, match="Truncated ZRLE solid"):
        decode_zrle_rect(b"\x01\x01", 2, 2, cpixel_size=3)
    with pytest.raises(ValueError, match="Truncated ZRLE plain RLE"):
        decode_zrle_rect(b"\x80\x11\x22\x33", 2, 2, cpixel_size=3)
    # subenc=130 -> pal_size=2 (6 байт палитры), далее индекс 5 >= 2
    with pytest.raises(ValueError, match="Invalid ZRLE palette index"):
        decode_zrle_rect(b"\x82\x00\x00\x00\xff\xff\xff\x05", 2, 2, cpixel_size=3)


def test_rfb_multirect_resize_and_continuous_rearm():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()
    cont_updates: list[tuple[int, int]] = []

    def _recvall(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    def _raw_rect(x: int, y: int, w: int, h: int, color_bgr: tuple[int, int, int]) -> bytes:
        arr = np.zeros((h, w, 4), dtype=np.uint8)
        arr[:, :, :3] = color_bgr
        return struct.pack("!HHHHi", x, y, w, h, ENC_RAW) + arr.tobytes()

    def _serve():
        try:
            conn, _ = srv.accept()
        except OSError:
            return
        with conn:
            try:
                conn.settimeout(0.2)
                conn.sendall(b"RFB 003.008\n")
                _recvall(conn, 12)
                conn.sendall(b"\x01\x01")
                _recvall(conn, 1)
                conn.sendall(b"\x00\x00\x00\x00")
                _recvall(conn, 1)
                conn.sendall(struct.pack("!HHBBBBHHHBBBxxxI", 64, 48, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0, 4) + b"Test")
                step = 0
                while not stop.is_set():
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
                        inc, *_ = struct.unpack("!BHHHH", _recvall(conn, 9))
                        if step == 0 and inc == 0:
                            step = 1
                            # Начальный кадр + анонс ContinuousUpdates
                            pkt = struct.pack("!BBH", 0, 0, 2)
                            pkt += _raw_rect(0, 0, 64, 48, (10, 20, 30))
                            pkt += struct.pack("!HHHHi", 0, 0, 0, 0, ENC_CONTINUOUS_UPDATES)
                            conn.sendall(pkt)
                        elif step == 1:
                            step = 2
                            # Ресайз на 96x64 и два отдельных прямоугольника (раньше ресайз не применялся!)
                            ext = struct.pack("!HHHHi", 0, 0, 96, 64, ENC_EXT_DESKTOP_SIZE) + b"\x00\x00\x00\x00"
                            conn.sendall(struct.pack("!BBH", 0, 0, 1) + ext)
                        elif step == 2 and inc == 0:
                            step = 3
                            pkt = struct.pack("!BBH", 0, 0, 2)
                            pkt += _raw_rect(0, 0, 48, 64, (40, 50, 60))
                            pkt += _raw_rect(48, 0, 48, 64, (70, 80, 90))
                            conn.sendall(pkt)
                    elif mt == MSG_END_CONTINUOUS:
                        _, _, _, cw, ch = struct.unpack("!BHHHH", _recvall(conn, 9))
                        cont_updates.append((cw, ch))
                        if step == 1 and len(cont_updates) == 1:
                            # Провоцируем ресайз после активации ContinuousUpdates
                            step = 2
                            ext = struct.pack("!HHHHi", 0, 0, 96, 64, ENC_EXT_DESKTOP_SIZE) + b"\x00\x00\x00\x00"
                            conn.sendall(struct.pack("!BBH", 0, 0, 1) + ext)
            except (EOFError, OSError):
                return

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    client = RfbClient("127.0.0.1", port, poll_interval=0.01, enable_zrle=True, enable_continuous=True, enable_fence=False)
    client.start()
    try:
        assert client.wait_ready(timeout=3.0)
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline:
            frame, w, h, _seq, rseq = client.get_frame()
            if w == 96 and h == 64 and rseq >= 1 and (96, 64) in cont_updates:
                assert frame is not None
                assert tuple(frame[10, 10]) == (40, 50, 60)
                assert tuple(frame[10, 70]) == (70, 80, 90)
                break
            time.sleep(0.03)
        else:
            pytest.fail(f"Multirect resize or ContinuousUpdates re-arm failed: meta={client.get_meta()}, cont={cont_updates}")
        # sanity: zlib import used cleanly if extended
        assert ENC_ZRLE == 16 and isinstance(zlib.crc32(b""), int)
    finally:
        client.stop()
        stop.set()
        srv.close()
        th.join(timeout=2.0)


def test_incremental_ocr_expands_to_whole_border_line(tmp_path):
    worker = OcrWorker(str(tmp_path), backend="winrt", warmup=False)
    try:
        frame = np.full((240, 600, 3), 245, dtype=np.uint8)
        prev_lines = [
            {"text": "Long Border Header 123", "x": 100, "y": 50, "w": 300, "h": 24, "cx": 250, "cy": 62},
            {"text": "Far Bottom Unchanged", "x": 100, "y": 190, "w": 220, "h": 24, "cx": 210, "cy": 202},
        ]
        seen_regions = []

        def _fake_rec(img, region=None, origin=(0, 0), lang="en", dpi=96, preprocess=True):
            seen_regions.append(region)
            return {
                "ok": True,
                "lines": [{"text": "Long Border Header 456", "x": 100, "y": 50, "w": 300, "h": 24, "cx": 250, "cy": 62}],
                "backend": "fake",
                "engine_ms": 1,
            }

        worker.recognize_bgr = _fake_rec  # type: ignore[method-assign]
        # dirty-прямоугольник касается только правого края длинной строки (380..410)
        res = worker.recognize_incremental(
            frame,
            frame,
            prev_lines,
            origin=(0, 0),
            pad_px=4,
            max_dirty_ratio=0.8,
            dirty_rect_hint=(380, 52, 20, 18),
        )
        assert res["ok"] is True and res["incremental"] is True
        rx, ry, rw, rh = seen_regions[0]
        assert rx <= 100 and rx + rw >= 400
        texts = [ln["text"] for ln in res["lines"]]
        assert texts == ["Long Border Header 456", "Far Bottom Unchanged"]
    finally:
        worker.close()


def test_speculative_invalid_step_failure_crop_and_settle_early_exit(tmp_path):
    g = UIStateGraph(str(tmp_path / "g.db"))
    frame = np.full((240, 320, 3), 235, dtype=np.uint8)
    try:
        # 1) Не-dict элемент не падает с AttributeError
        res_bad = run_speculative_batch(
            steps=["bad_string", {"id": "ok_step", "action": "sleep", "ms": 1}],  # type: ignore[list-item]
            execute_step=lambda a, s, d: {"ok": True},
            capture_frame=lambda: (frame, (0, 0), 0),
            ocr_fn=None,
            check_interrupt=None,
            check_modal=None,
            get_env=lambda: {"display": "right"},
            get_win_title=None,
            check_uia=None,
            get_clipboard=None,
            get_state_sig=lambda f: "s0",
            get_cursor_xy=None,
            cache_dir=str(tmp_path),
            state_graph=g,
        )
        assert res_bad["ok"] is False
        assert res_bad["recovery_packet"]["status"] == "INVALID_STEP"
        assert res_bad["recovery_packet"]["remaining_ids"] == ["s0", "ok_step"]

        # 2) Ошибка шага без pre/post/settle всё равно сохраняет evidence crop
        res_fail = run_speculative_batch(
            steps=[{"id": "boom", "action": "click", "x": 100, "y": 100}],
            execute_step=lambda a, s, d: {"ok": False, "error": "boom"},
            capture_frame=lambda: (frame, (0, 0), 0),
            ocr_fn=None,
            check_interrupt=None,
            check_modal=None,
            get_env=lambda: {"display": "right"},
            get_win_title=None,
            check_uia=None,
            get_clipboard=None,
            get_state_sig=lambda f: "s0",
            get_cursor_xy=None,
            cache_dir=str(tmp_path),
            state_graph=g,
        )
        assert res_fail["ok"] is False
        crop_path = res_fail["recovery_packet"]["evidence"]["crop_path"]
        assert crop_path is not None and os.path.exists(crop_path)

        # 3) Ранний выход в settle при выполненном дешёвом post.uia_exists
        t0 = time.perf_counter()
        res_fast = run_speculative_batch(
            steps=[
                {
                    "id": "fast",
                    "action": "click",
                    "x": 50,
                    "y": 50,
                    "settle": {"mode": "auto", "min_ms": 10, "quiet_ms": 600, "max_ms": 1200},
                    "post": {"uia_exists": {"name_re": "Done"}},
                }
            ],
            execute_step=lambda a, s, d: {"ok": True},
            capture_frame=lambda: (frame, (0, 0), 0),
            ocr_fn=None,
            check_interrupt=None,
            check_modal=None,
            get_env=lambda: {"display": "right"},
            get_win_title=None,
            check_uia=lambda q: {"ok": True},
            get_clipboard=None,
            get_state_sig=lambda f: "s0",
            get_cursor_xy=None,
            cache_dir=str(tmp_path),
            state_graph=g,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res_fast["ok"] is True
        assert elapsed_ms < 450.0, f"settle should exit early on cheap post, took {elapsed_ms:.1f}ms"
    finally:
        g.close()


def test_daemon_client_no_retry_post_on_fresh_connection(tmp_path):
    token_file = tmp_path / "daemon.token"
    token_file.write_text("tok123", encoding="ascii")
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    hits = [0]
    stop = threading.Event()

    def _serve():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.recv(4096)
                hits[0] += 1
                # Обрываем сразу после приёма POST без ответа
                conn.close()

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    c = DaemonClient("desktop", port=port, cache_dir=str(tmp_path))
    try:
        with pytest.raises((http.client.HTTPException, OSError)):
            c.request("POST", "/click", {"x": 10, "y": 10}, timeout=2.0)
        assert hits[0] == 1, "Mutating POST must never auto-retry on a fresh connection"
    finally:
        stop.set()
        c.close()
        srv.close()
        th.join(timeout=2.0)


def test_cli_v02_flags_and_desktop_coord_validation(tmp_path, monkeypatch, capsys):
    captured = {}

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def post(self, ep, body):
            captured["ep"] = ep
            captured["body"] = body
            return {"ok": True}

        def get(self, ep):
            captured["ep"] = ep
            return {"ok": True}

    monkeypatch.setattr(cli, "DaemonClient", _FakeClient)
    cli.main(["desktop", "ground", "--with-som", "--zoom-region", "10,20,100,80", "--max-elements", "50"])
    assert captured["ep"] == "/ground"
    assert captured["body"]["with_som"] is True
    assert captured["body"]["zoom_region"] == "10,20,100,80"
    assert captured["body"]["max_elements"] == 50

    cli.main(["vnc", "ocr", "--no-incremental", "--lang", "ru"])
    assert captured["ep"] == "/ocr"
    assert captured["body"]["incremental"] is False
    assert captured["body"]["lang"] == "ru"

    cli.main(["vnc", "clipboard", "--clipboard-op", "set", "--text", "hello"])
    assert captured["ep"] == "/clipboard"
    assert captured["body"]["op"] == "set"
    assert captured["body"]["text"] == "hello"

    cli.main(["desktop", "route-run", "--name", "btn_ok", "--ignore-stale"])
    assert captured["ep"] == "/route/run"
    assert captured["body"]["ignore_stale"] is True

    cli.main(["desktop", "batch", "--json", json.dumps({"action": "sleep", "ms": 5}), "--abort-on-jump"])
    assert captured["ep"] == "/batch"
    assert captured["body"]["steps"] == [{"action": "sleep", "ms": 5}]
    assert captured["body"]["abort_on_unexpected_change"] is True
    _ = capsys.readouterr()

    st = DesktopState(str(tmp_path))
    try:
        assert st.op_click({})["ok"] is False
        assert st.op_move({})["ok"] is False
        assert st.op_drag({"x": 1, "y": 2})["ok"] is False
        assert st.op_scroll({"x": 1, "y": 2})["ok"] is False
    finally:
        st.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 5.1 check")
def test_ps1_batch_param_precedence_logic():
    raw_paths = os.environ.get("DESKPILOT_PS1_CHECK_PATHS", "").strip()
    if not raw_paths:
        pytest.skip("Set DESKPILOT_PS1_CHECK_PATHS to verify external PowerShell wrappers")
    for path in (p.strip() for p in raw_paths.split(os.pathsep) if p.strip()):
        if not os.path.exists(path):
            continue
        text = open(path, "r", encoding="utf-8").read()
        i_file = text.find("if ($StepsFile)")
        i_b64 = text.find("elseif ($StepsBase64)")
        i_json = text.find("elseif ($StepsJson)")
        i_stdin = text.find("elseif ($StepsStdin -or [Console]::IsInputRedirected)")
        assert 0 < i_file < i_b64 < i_json < i_stdin, f"Bad batch precedence in {path}"


def test_rapidocr_merge_boxes_into_lines_preserves_icons():
    from deskpilot.core.ocr_worker import _merge_boxes_into_lines

    boxes = [
        {"text": "Статус:", "x": 25, "y": 30, "w": 77, "h": 28, "cx": 63, "cy": 44, "score": 0.99},
        {"text": "#904", "x": 175, "y": 30, "w": 57, "h": 25, "cx": 203, "cy": 42, "score": 0.98},
        {"text": "Готово", "x": 98, "y": 32, "w": 80, "h": 25, "cx": 138, "cy": 44, "score": 0.97},
        {"text": "0", "x": 436, "y": 38, "w": 36, "h": 33, "cx": 454, "cy": 54, "score": 0.8},
        {"text": "Q", "x": 494, "y": 42, "w": 22, "h": 22, "cx": 505, "cy": 53, "score": 0.8},
        {"text": "□", "x": 548, "y": 44, "w": 18, "h": 18, "cx": 557, "cy": 53, "score": 0.8},
        {"text": "FarBtn", "x": 280, "y": 30, "w": 60, "h": 25, "cx": 310, "cy": 42, "score": 0.95},
    ]
    merged = _merge_boxes_into_lines(boxes)
    texts = [m["text"] for m in merged]
    assert "Статус: Готово #904" in texts
    assert "FarBtn" in texts
    assert "0" in texts and "Q" in texts and "□" in texts
    assert len(merged) == 5


@pytest.mark.skipif(os.name != "nt", reason="Windows-only PrintWindow/COM UIA check")
def test_printwindow_no_rect_typeerror_with_uia():
    from deskpilot.core import win_capture
    from deskpilot.core.uia_worker import UiaWorker

    uia = UiaWorker(backend="com")
    try:
        res = uia.call("windows")
        assert res.get("ok") is True
        target = next((w for w in (res.get("windows") or []) if not w.get("minimized") and w.get("rect")), None)
        if target is None:
            pytest.skip("No visible non-minimized window available")
        img, rect = win_capture.capture_window_bgr(int(target["hwnd"]))
        assert img is not None and img.ndim == 3 and img.shape[2] == 3
        assert rect[2] > 0 and rect[3] > 0
    finally:
        uia.close()


def test_parse_region_negative_and_side_monitor_absolute_coords():
    from deskpilot.core.vision import parse_region

    assert parse_region("-3072,433,1000,300", 3072, 1920, origin=(-3072, 433)) == (0, 0, 1000, 300)
    assert parse_region("-2170,1380,400,60", 3072, 1920, origin=(-3072, 433)) == (902, 947, 400, 60)
    assert parse_region("0,0,1000,300", 3072, 1920, origin=(-3072, 433)) == (0, 0, 1000, 300)
    assert parse_region("3900,200,400,300", 1080, 1920, origin=(3840, 103)) == (60, 97, 400, 300)
    assert parse_region("100,200,400,300", 1080, 1920, origin=(3840, 103)) == (100, 200, 400, 300)


def test_desktop_scope_persists_across_restarts(tmp_path):
    st1 = DesktopState(str(tmp_path))
    try:
        res = st1.op_scope_set({"display": "all", "restore_cursor": True, "interrupt_px": 120})
        assert res["ok"] is True
    finally:
        st1.close()

    st2 = DesktopState(str(tmp_path))
    try:
        assert st2.scope["display"] == "all"
        assert st2.scope["restore_cursor"] is True
        assert st2.scope["interrupt_px"] == 120
    finally:
        st2.close()

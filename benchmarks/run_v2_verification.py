"""Reproducible DeskPilot v0.2 verification suite (vision CER/BBox, MockRFB 1665x986 ZRLE vs Raw, speculative stress, live right-monitor form + focus/cursor monitor)."""

from __future__ import annotations

import ctypes
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from deskpilot.core import win_capture, win_input
from deskpilot.core.icon_detector import detect_icons_bgr
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.rfb_client import (
    ENC_CONTINUOUS_UPDATES,
    ENC_FENCE,
    ENC_RAW,
    ENC_ZRLE,
    FENCE_REQUEST,
    MSG_END_CONTINUOUS,
    MSG_SERVER_FENCE,
    RfbClient,
)
from deskpilot.core.speculative import run_speculative_batch
from deskpilot.core.state_graph import UIStateGraph
from deskpilot.core.uia_worker import UiaWorker
from deskpilot.daemon_client import DaemonClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH_APP_PS1 = os.path.join(REPO_ROOT, "benchmarks", "bench_app.ps1")
OUT_JSON = os.path.join(REPO_ROOT, "benchmarks", "v2_verification_results.json")


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return prev[-1]


def _pctl(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(float(s[idx]), 2)


def _render_ui_card(dark: bool, font_px: int, texts: list[str]) -> tuple[np.ndarray, list[dict], tuple[int, int, int, int]]:
    bg = (28, 30, 36) if dark else (245, 246, 248)
    fg = (238, 240, 244) if dark else (22, 24, 28)
    w, h = 640, 220
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    fp = r"C:\Windows\Fonts\segoeui.ttf"
    font = ImageFont.truetype(fp, font_px) if os.path.exists(fp) else ImageFont.load_default()
    gt = []
    y = 24
    for txt in texts:
        bbox = draw.textbbox((24, y), txt, font=font)
        draw.text((24, y), txt, fill=fg, font=font)
        gt.append({"text": txt, "box": [bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1]]})
        y += font_px + 24
    # Бессловесная кнопка-иконка (24x24 или 36x36 в зависимости от масштаба)
    isz = 24 if font_px <= 15 else 36
    ix, iy = 540, 70
    draw.rectangle([ix, iy, ix + isz, iy + isz], fill=(34, 177, 76), outline=(18, 120, 48), width=2)
    draw.line([(ix + isz * 0.2, iy + isz * 0.5), (ix + isz * 0.42, iy + isz * 0.78), (ix + isz * 0.82, iy + isz * 0.25)], fill=(255, 255, 255), width=max(2, isz // 8))
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR), gt, (ix, iy, isz, isz)


def bench_vision_suite() -> dict:
    samples = [
        ("96dpi_light", False, 14, 96, ["Ready: #42", "WISE MALL", "Статус: Готово #42"]),
        ("96dpi_dark", True, 14, 96, ["Ready: #42", "WISE MALL", "Заказ #109 — Оплачен"]),
        ("175dpi_light", False, 24, 168, ["Ready: #42", "WISE MALL", "Проверка UI: OK"]),
        ("175dpi_dark", True, 24, 168, ["Ready: #42", "WISE MALL", "Поиск товара: 2026"]),
    ]
    results = {}
    with tempfile.TemporaryDirectory() as td:
        for backend in ("rapidocr", "winrt"):
            worker = OcrWorker(td, backend=backend)
            try:
                # Прогрев
                warm_img, _, _ = _render_ui_card(False, 14, ["Warmup 123"])
                worker.recognize_bgr(warm_img, dpi=96)
                cer_errs = 0
                cer_chars = 0
                text_hits = 0
                text_total = 0
                icon_hits = 0
                lat_ms = []
                for name, dark, fpx, dpi, texts in samples:
                    img, gt, ibox = _render_ui_card(dark, fpx, texts)
                    t0 = time.perf_counter()
                    res = worker.recognize_bgr(img, dpi=dpi)
                    lat_ms.append((time.perf_counter() - t0) * 1000.0)
                    pred_lines = res.get("lines") or []
                    for g in gt:
                        text_total += 1
                        gx, gy, gw, gh = g["box"]
                        gcx, gcy = gx + gw / 2.0, gy + gh / 2.0
                        # Сопоставляем ближайшую по Y предсказанную строку
                        best = min(pred_lines, key=lambda ln: abs(ln["cy"] - gcy)) if pred_lines else None
                        if best is not None:
                            dist = _levenshtein(g["text"], best["text"])
                            cer_errs += dist
                            cer_chars += len(g["text"])
                            bx, by, bw, bh = best["x"], best["y"], best["w"], best["h"]
                            if bx <= gcx <= bx + bw and by <= gcy <= by + bh:
                                text_hits += 1
                        else:
                            cer_errs += len(g["text"])
                            cer_chars += len(g["text"])
                    tboxes = [(ln["x"], ln["y"], ln["w"], ln["h"]) for ln in pred_lines if "x" in ln and len(ln.get("text", "").strip()) >= 2]
                    icons, _ = detect_icons_bgr(img, ocr_boxes=tboxes)
                    ix, iy, iw, ih = ibox
                    if any(ix <= ic["cx"] <= ix + iw and iy <= ic["cy"] <= iy + ih for ic in icons):
                        icon_hits += 1
                results[backend] = {
                    "active_backend": worker.active_backend,
                    "strict_cer_pct": round(100.0 * cer_errs / max(1, cer_chars), 2),
                    "click_in_bbox_text_pct": round(100.0 * text_hits / max(1, text_total), 1),
                    "icon_hit_pct": round(100.0 * icon_hits / len(samples), 1),
                    "p50_ms": _pctl(lat_ms, 50),
                    "p95_ms": _pctl(lat_ms, 95),
                }
            finally:
                worker.close()
    return results


def _make_office_frame(w: int = 1665, h: int = 986) -> np.ndarray:
    img = np.full((h, w, 3), (242, 244, 247), dtype=np.uint8)
    img[:44, :] = (32, 36, 44)
    img[44:h - 48, :240] = (232, 235, 240)
    img[h - 48:, :] = (25, 28, 34)
    # Карточки формы с текстом (ближе к реальному офисному окну)
    for row in range(6):
        ry = 80 + row * 120
        cv2.rectangle(img, (280, ry), (w - 60, ry + 92), (255, 255, 255), -1)
        cv2.rectangle(img, (280, ry), (w - 60, ry + 92), (210, 214, 220), 1)
        cv2.putText(img, f"Item #{row + 1}: Ready for review (Status: OK)", (305, ry + 54), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (35, 38, 45), 2, cv2.LINE_AA)
    return img


def bench_mock_rfb_1665x986() -> dict:
    import socket
    import struct
    import zlib

    sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))
    from test_zrle_and_rfb_v2 import encode_zrle_solid_or_raw

    frame_bgr = _make_office_frame(1665, 986)
    bgra = np.zeros((986, 1665, 4), dtype=np.uint8)
    bgra[:, :, :3] = frame_bgr
    raw_bytes = bgra.tobytes()
    zrle_tiles = encode_zrle_solid_or_raw(frame_bgr)

    def _run_mode(use_zrle: bool) -> dict:
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        port = srv_sock.getsockname()[1]
        stop = threading.Event()
        bytes_sent = [0]

        def _recvall(conn, n):
            b = bytearray()
            while len(b) < n:
                c = conn.recv(n - len(b))
                if not c:
                    raise EOFError()
                b.extend(c)
            return bytes(b)

        def _serve():
            z = zlib.compressobj(level=3)
            try:
                conn, _ = srv_sock.accept()
            except (OSError, EOFError):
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
                    conn.sendall(struct.pack("!HHBBBBHHHBBBxxxI", 1665, 986, 32, 24, 0, 1, 255, 255, 255, 16, 8, 0, 4) + b"Offc")
                    encs = []
                    sent_caps = False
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
                            encs = list(struct.unpack(f"!{n_enc}i", _recvall(conn, n_enc * 4)))
                        elif mt == 3:
                            inc, *_ = struct.unpack("!BHHHH", _recvall(conn, 9))
                            if inc == 0:
                                if use_zrle and ENC_ZRLE in encs:
                                    comp = z.compress(zrle_tiles) + z.flush(zlib.Z_SYNC_FLUSH)
                                    pkt = struct.pack("!BBHHHHHiI", 0, 0, 1, 0, 0, 1665, 986, ENC_ZRLE, len(comp)) + comp
                                else:
                                    pkt = struct.pack("!BBHHHHHi", 0, 0, 1, 0, 0, 1665, 986, ENC_RAW) + raw_bytes
                                bytes_sent[0] += len(pkt)
                                conn.sendall(pkt)
                                if not sent_caps and use_zrle:
                                    sent_caps = True
                                    caps = struct.pack("!BBHHHHHiHHHHi", 0, 0, 2, 0, 0, 0, 0, ENC_CONTINUOUS_UPDATES, 0, 0, 0, 0, ENC_FENCE)
                                    conn.sendall(caps)
                            else:
                                # Патч 160x64
                                patch = np.full((64, 160, 3), (255, 255, 255), dtype=np.uint8)
                                if use_zrle and ENC_ZRLE in encs:
                                    pt = encode_zrle_solid_or_raw(patch)
                                    comp = z.compress(pt) + z.flush(zlib.Z_SYNC_FLUSH)
                                    pkt = struct.pack("!BBHHHHHiI", 0, 0, 1, 300, 100, 160, 64, ENC_ZRLE, len(comp)) + comp
                                else:
                                    pb = np.zeros((64, 160, 4), dtype=np.uint8)
                                    pb[:, :, :3] = patch
                                    raw_p = pb.tobytes()
                                    pkt = struct.pack("!BBHHHHHi", 0, 0, 1, 300, 100, 160, 64, ENC_RAW) + raw_p
                                bytes_sent[0] += len(pkt)
                                conn.sendall(pkt)
                        elif mt == MSG_END_CONTINUOUS:
                            _recvall(conn, 9)
                        elif mt == MSG_SERVER_FENCE:
                            _recvall(conn, 3)
                            fl, pl = struct.unpack("!IB", _recvall(conn, 5))
                            pay = _recvall(conn, pl)
                            if fl & FENCE_REQUEST:
                                conn.sendall(struct.pack("!BxxxIB", MSG_SERVER_FENCE, fl & ~FENCE_REQUEST, len(pay)) + pay)
                except (ConnectionResetError, BrokenPipeError, EOFError, OSError):
                    return

        th = threading.Thread(target=_serve, daemon=True)
        th.start()
        client = RfbClient("127.0.0.1", port, poll_interval=0.0, enable_zrle=use_zrle, enable_continuous=use_zrle, enable_fence=use_zrle)
        t_start = time.perf_counter()
        client.start()
        try:
            assert client.wait_ready(timeout=5.0)
            first_frame_ms = (time.perf_counter() - t_start) * 1000.0
            if use_zrle:
                time.sleep(0.08)
            view_times = []
            for _ in range(20):
                t0 = time.perf_counter()
                v, *_ = client.get_frame_view()
                assert v is not None
                view_times.append((time.perf_counter() - t0) * 1000.0)
            fence_ok = client.sync_fence(timeout=0.5) if use_zrle else False
            return {
                "first_frame_ms": round(first_frame_ms, 2),
                "bytes_full_frame": bytes_sent[0],
                "view_read_p50_ms": _pctl(view_times, 50),
                "view_read_p95_ms": _pctl(view_times, 95),
                "fence_ok": fence_ok,
            }
        finally:
            client.stop()
            stop.set()
            srv_sock.close()
            th.join(timeout=2.0)

    raw_res = _run_mode(False)
    zrle_res = _run_mode(True)
    ratio = round(raw_res["bytes_full_frame"] / max(1, zrle_res["bytes_full_frame"]), 1)
    return {"raw": raw_res, "zrle": zrle_res, "compression_ratio_x": ratio}


def bench_speculative_stress() -> dict:
    with tempfile.TemporaryDirectory() as td:
        g = UIStateGraph(os.path.join(td, "g.db"))
        frame = np.full((300, 400, 3), 240, dtype=np.uint8)
        modal_blocked = 0
        irrev_false_retries = 0
        for _ in range(10):
            calls = []
            rm = run_speculative_batch(
                steps=[
                    {"id": "a", "action": "click", "x": 50, "y": 50},
                    {"id": "b", "action": "click", "x": 80, "y": 80, "effect": "irreversible", "pre": {"no_modal": True}},
                ],
                execute_step=lambda a, s, d: (calls.append(s["id"]) or {"ok": True}),
                capture_frame=lambda: (frame, (0, 0), 0),
                ocr_fn=None,
                check_interrupt=None,
                check_modal=lambda: {"modal_detected": len(calls) >= 1, "modals": [{"title": "Alert"}]},
                get_env=lambda: {"display": "right"},
                get_win_title=None,
                check_uia=None,
                get_clipboard=None,
                get_state_sig=lambda f: "s0",
                get_cursor_xy=None,
                cache_dir=td,
                state_graph=g,
            )
            if not rm["ok"] and rm["recovery_packet"]["status"] == "MODAL_BLOCKED" and not rm["recovery_packet"]["failed_step"]["dispatched"]:
                modal_blocked += 1

            cnt = [0]

            def _exec(a, s, d):
                cnt[0] += 1
                return {"ok": True}

            ru = run_speculative_batch(
                steps=[{"id": "send", "action": "click", "x": 50, "y": 50, "effect": "irreversible", "retry": {"max": 2}, "post": {"roi_diff": {"r": 24, "min_samples": 10}}}],
                execute_step=_exec,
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
                cache_dir=td,
                state_graph=g,
            )
            if cnt[0] != 1 or ru["recovery_packet"]["status"] != "UNKNOWN_COMMIT":
                irrev_false_retries += 1
        g.close()
        return {"modal_blocked_10": modal_blocked, "irrev_false_retries": irrev_false_retries}


def bench_live_right_monitor() -> dict:
    screens = win_capture.list_screens()
    target_alias = "right" if any(m["alias"] == "right" for m in screens) else "primary"
    mon = win_capture.resolve_display(target_alias, screens=screens)
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p

    # Фоновый датчик невмешательства во время бесфокусных шагов: считаем переходы фокуса и выход курсора
    stop_mon = threading.Event()
    focus_transitions = [0]
    cursor_violations = [0]
    watching = [False]
    fg_base = [0]
    start_xy = win_input.get_cursor_pos()

    def _watch():
        last_fg = 0
        while not stop_mon.is_set():
            if watching[0]:
                fg = int(user32.GetForegroundWindow() or 0)
                if fg and fg != fg_base[0] and fg != last_fg:
                    rc = ctypes.wintypes.RECT()
                    if user32.GetWindowRect(ctypes.c_void_p(fg), ctypes.byref(rc)):
                        fcx = (rc.left + rc.right) // 2
                        fcy = (rc.top + rc.bottom) // 2
                        if win_capture.point_in_monitor(fcx, fcy, mon):
                            focus_transitions[0] += 1
                last_fg = fg
                cx, cy = win_input.get_cursor_pos()
                if not win_capture.point_in_monitor(start_xy[0], start_xy[1], mon) and win_capture.point_in_monitor(cx, cy, mon):
                    cursor_violations[0] += 1
            time.sleep(0.005)

    w_th = threading.Thread(target=_watch, daemon=True)
    w_th.start()

    client = DaemonClient("desktop")
    uia_com = UiaWorker(backend="com")
    enum_ms = []
    tree_ms = []
    batch_ms = []
    try:
        for _ in range(10):
            enum_ms.append(float(uia_com.call("windows")["ms"]))
        client.ensure_started()
        client.post("/scope", {"display": mon["alias"], "respect_user": False})
        with tempfile.TemporaryDirectory() as td:
            for run_idx in range(3):
                res_file = os.path.join(td, f"v2_res_{run_idx}.json")
                app_proc = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", BENCH_APP_PS1, "-X", str(mon["x"] + 80), "-Y", str(mon["y"] + 80), "-ResultFile", res_file],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    we = client.post("/wait-element", {"window": "DeskPilot Bench Form", "find": "Process", "timeout_sec": 8})
                    assert we.get("ok"), f"bench_app failed: {we}"
                    tr = client.post("/tree", {"window": "DeskPilot Bench Form", "max_nodes": 30})
                    tree_ms.append(float(tr["ms"]))
                    fg_base[0] = int(user32.GetForegroundWindow() or 0)
                    watching[0] = True
                    steps_cf = [
                        {"id": "name", "action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldName", "value": "Alex", "effect": "reversible", "idempotent": True},
                        {"id": "city", "action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldCity", "value": "Berlin", "effect": "reversible", "idempotent": True},
                        {"id": "note", "action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldNote", "value": "Bench 2026", "effect": "reversible", "idempotent": True},
                        {"id": "chk", "action": "click_element", "window": "DeskPilot Bench Form", "automation_id": "ConfirmCheck", "effect": "reversible"},
                        {"id": "proc", "action": "click_element", "window": "DeskPilot Bench Form", "automation_id": "ProcessButton", "effect": "reversible"},
                        {"id": "wait_ready", "action": "wait_element", "window": "DeskPilot Bench Form", "find": "Ready: #42", "timeout_sec": 8},
                    ]
                    bres_cf = client.post("/batch", {"steps": steps_cf, "stop_on_error": True})
                    watching[0] = False
                    if not bres_cf.get("ok"):
                        return {"ok": False, "error": "batch_cf_failed", "batch": bres_cf}
                    # Шаг 6-7: клик по иконке без текста + проверка COMPLETED: OK
                    bres_tail = client.post("/batch", {"steps": [
                        {"id": "badge", "action": "click_element", "window": "DeskPilot Bench Form", "automation_id": "ConfirmBadgeIcon", "effect": "irreversible", "restore_cursor": True},
                        {"id": "wait_done", "action": "wait_element", "window": "DeskPilot Bench Form", "find": "COMPLETED: OK", "timeout_sec": 4},
                    ], "stop_on_error": True})
                    if not bres_tail.get("ok"):
                        return {"ok": False, "error": "batch_tail_failed", "batch": bres_tail}
                    batch_ms.append(float(bres_cf["ms"]) + float(bres_tail["ms"]))
                    time.sleep(0.1)
                    with open(res_file, "r", encoding="utf-8-sig") as rf:
                        app_log = json.load(rf)
                    assert app_log["ok"] is True and app_log["status"] == "COMPLETED: OK", app_log
                finally:
                    app_proc.terminate()
                    try:
                        app_proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        app_proc.kill()
                    time.sleep(0.2)
        client.post("/scope", {"display": "primary", "respect_user": True})
        client.stop()
    finally:
        stop_mon.set()
        w_th.join(timeout=1.0)
        uia_com.close()
        client.close()

    return {
        "display": mon["alias"],
        "uia_enum_windows_p50_ms": _pctl(enum_ms, 50),
        "uia_tree_com_p50_ms": round(statistics.median(tree_ms), 1),
        "form_batch_8steps_ms_runs": batch_ms,
        "form_batch_8steps_ms_median": round(statistics.median(batch_ms), 1),
        "focus_steals_during_cursor_free_batch": focus_transitions[0],
        "cursor_fence_violations_during_cursor_free_batch": cursor_violations[0],
    }


def main() -> None:
    report = {
        "vision_suite": bench_vision_suite(),
        "mock_rfb_1665x986": bench_mock_rfb_1665x986(),
        "speculative_stress": bench_speculative_stress(),
        "live_right_monitor": bench_live_right_monitor(),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

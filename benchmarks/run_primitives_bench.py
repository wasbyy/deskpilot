"""Reproducible primitives benchmark: Naive step-by-step baseline vs DeskPilot daemon/batch + mock VNC."""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np

from deskpilot.core import win_capture
from deskpilot.core.rfb_client import RfbClient
from deskpilot.core.vision import compare_frames_bgr, make_diff_crop
from deskpilot.daemon_client import DaemonClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH_APP_PS1 = os.path.join(REPO_ROOT, "benchmarks", "bench_app.ps1")
OUT_JSON = os.path.join(REPO_ROOT, "benchmarks", "primitives_results.json")


def _naive_cold_screenshot_ocr(display: dict, tmp_png: str) -> int:
    """Simulates a naive per-turn tool: cold PowerShell + full PNG write + WinRT OCR load + recognize."""
    t0 = time.perf_counter()
    frame = win_capture.capture_rect_bgr(display["x"], display["y"], display["w"], display["h"])
    ok, buf = cv2.imencode(".png", frame)
    assert ok
    with open(tmp_png, "wb") as f:
        f.write(buf.tobytes())
    ps = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
        "$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]; "
        "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]; "
        "$null = [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime]; "
        "$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]; "
        "$at = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1; "
        "function A($op,$t){ $tk=$at.MakeGenericMethod($t).Invoke($null,@($op)); $tk.Wait(); $tk.Result }; "
        f"$f = A ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{tmp_png}')) ([Windows.Storage.StorageFile]); "
        "$s = A ($f.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]); "
        "$d = A ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
        "$b = A ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
        "$e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('en')); "
        "if (-not $e) { $e = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }; "
        "$r = A ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult]); "
        "$s.Dispose(); Write-Output $r.Lines.Count"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], check=True, capture_output=True)
    return int((time.perf_counter() - t0) * 1000)


def _naive_cold_diff(prev_png: str, cur_png: str, display: dict) -> int:
    t0 = time.perf_counter()
    frame = win_capture.capture_rect_bgr(display["x"], display["y"], display["w"], display["h"])
    ok, buf = cv2.imencode(".png", frame)
    assert ok
    with open(cur_png, "wb") as f:
        f.write(buf.tobytes())
    prev = cv2.imdecode(np.fromfile(prev_png, dtype=np.uint8), cv2.IMREAD_COLOR)
    cur = cv2.imdecode(np.fromfile(cur_png, dtype=np.uint8), cv2.IMREAD_COLOR)
    _ = compare_frames_bgr(prev, cur, ignore_bottom_px=display["taskbar_h"])
    return int((time.perf_counter() - t0) * 1000)


def _bench_vnc_mock() -> dict:
    # Reuse the mock server from tests via local minimal import
    sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))
    from test_rfb_mock import MockRfbServer

    srv = MockRfbServer(1280, 720)
    srv.start()
    client = RfbClient("127.0.0.1", srv.port, poll_interval=0.01)
    client.start()
    try:
        assert client.wait_ready(timeout=3.0)
        read_times = []
        click_times = []
        diff_times = []
        with tempfile.TemporaryDirectory() as td:
            prev, *_ = client.get_frame()
            for _ in range(5):
                t0 = time.perf_counter()
                cur, *_ = client.get_frame()
                read_times.append((time.perf_counter() - t0) * 1000)
                t1 = time.perf_counter()
                _ = make_diff_crop(prev, cur, os.path.join(td, "d.png"))
                diff_times.append((time.perf_counter() - t1) * 1000)
                prev = cur
                t2 = time.perf_counter()
                client.pointer_click(100, 100)
                click_times.append((time.perf_counter() - t2) * 1000)
        return {
            "vnc_ram_read_ms_median": round(statistics.median(read_times), 2),
            "vnc_diff_crop_ms_median": round(statistics.median(diff_times), 2),
            "vnc_pointer_click_ms_median": round(statistics.median(click_times), 2),
        }
    finally:
        client.stop()
        srv.stop()


def main() -> None:
    screens = win_capture.list_screens()
    target_alias = "right" if any(m["alias"] == "right" for m in screens) else "primary"
    mon = win_capture.resolve_display(target_alias, screens=screens)
    print(f"Running primitives benchmark on display={mon['alias']} ({mon['w']}x{mon['h']})")

    client = DaemonClient("desktop")
    results: dict = {
        "display": mon["alias"],
        "display_size": f"{mon['w']}x{mon['h']}",
        "dpi": mon["dpi"],
        "runs": 3,
    }

    with tempfile.TemporaryDirectory() as td:
        # 1. Primitive: OCR and Diff-crop (Naive cold vs DeskPilot warm)
        png_a = os.path.join(td, "a.png")
        png_b = os.path.join(td, "b.png")
        naive_ocr = [_naive_cold_screenshot_ocr(mon, png_a) for _ in range(3)]
        naive_diff = [_naive_cold_diff(png_a, png_b, mon) for _ in range(3)]

        client.ensure_started()
        client.post("/scope", {"display": mon["alias"], "respect_user": False})
        # Warm up OCR worker once
        client.post("/ocr", {"display": mon["alias"], "region": "0,0,400,200", "lang": "en"})

        dp_ocr = [client.post("/ocr", {"display": mon["alias"], "lang": "en"})["ms"] for _ in range(3)]
        # Seed baseline frame then measure diff-crop
        client.post("/diff-crop", {"display": mon["alias"], "cache_key": "bench_d"})
        dp_diff = [client.post("/diff-crop", {"display": mon["alias"], "cache_key": "bench_d"})["ms"] for _ in range(3)]

        # 2. End-to-end deterministic form workflow on bench_app.ps1 (3 runs of DeskPilot batch)
        batch_totals = []
        tree_times = []
        icon_times = []
        for run_idx in range(3):
            res_file = os.path.join(td, f"form_res_{run_idx}.json")
            app_proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    BENCH_APP_PS1,
                    "-X",
                    str(mon["x"] + 80),
                    "-Y",
                    str(mon["y"] + 80),
                    "-ResultFile",
                    res_file,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                we = client.post("/wait-element", {"window": "DeskPilot Bench Form", "find": "Process", "timeout_sec": 8})
                assert we.get("ok"), f"bench_app failed to appear: {we}"

                t_tree = client.post("/tree", {"window": "DeskPilot Bench Form", "max_depth": 5, "max_nodes": 30})
                tree_times.append(t_tree["ms"])

                # Phase 1: cursor-free form fill + async trigger + UIA wait (0 screenshots)
                steps = [
                    {"action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldName", "value": "Alex"},
                    {"action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldCity", "value": "Berlin"},
                    {"action": "set_value", "window": "DeskPilot Bench Form", "automation_id": "FieldNote", "value": "Bench 2026"},
                    {"action": "click_element", "window": "DeskPilot Bench Form", "automation_id": "ConfirmCheck"},
                    {"action": "click_element", "window": "DeskPilot Bench Form", "automation_id": "ProcessButton"},
                    {"action": "wait_element", "window": "DeskPilot Bench Form", "find": "Ready: #42", "timeout_sec": 8},
                ]
                bres = client.post("/batch", {"steps": steps, "stop_on_error": True})
                assert bres.get("ok"), f"batch failed: {bres}"

                # Phase 2: save template once on run 0 and measure visual icon match + click
                icon_el = bres["results"][-1]
                assert icon_el.get("ok")
                icon_find = client.post(
                    "/tree", {"window": "DeskPilot Bench Form", "interactive_only": False, "automation_id": "ConfirmBadgeIcon"}
                )
                assert icon_find.get("ok") and icon_find["elements"], icon_find
                ie = icon_find["elements"][0]
                if run_idx == 0:
                    rx, ry, rw, rh = ie["x"] - mon["x"], ie["y"] - mon["y"], ie["w"], ie["h"]
                    client.post("/icon/save", {"display": mon["alias"], "name": "_bench_green_check", "region": f"{rx},{ry},{rw},{rh}"})
                ic = client.post("/icon/find", {"display": mon["alias"], "name": "_bench_green_check", "threshold": 0.9})
                assert ic.get("ok") and ic["matches"], ic
                icon_times.append(ic["ms"])
                # Click visual badge via icon coordinates and verify final state
                clk = client.post("/click-element", {"window": "DeskPilot Bench Form", "automation_id": "ConfirmBadgeIcon"})
                assert clk.get("ok"), clk
                done_el = client.post("/wait-element", {"window": "DeskPilot Bench Form", "find": "COMPLETED: OK", "timeout_sec": 4})
                assert done_el.get("ok"), done_el
                batch_totals.append(bres["ms"] + ic["ms"] + done_el["ms"])
                # Verify ground-truth JSON emitted by the app itself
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

        try:
            os.remove(os.path.join(client.cache_dir, "icons", "_bench_green_check.png"))
        except OSError:
            pass
        client.post("/scope", {"display": "primary", "respect_user": True})
        client.stop()

    results["ocr_ms"] = {
        "naive_cold_runs": naive_ocr,
        "naive_cold_median": round(statistics.median(naive_ocr), 1),
        "deskpilot_warm_runs": dp_ocr,
        "deskpilot_warm_median": round(statistics.median(dp_ocr), 1),
        "speedup_x": round(statistics.median(naive_ocr) / max(1, statistics.median(dp_ocr)), 2),
    }
    results["diff_crop_ms"] = {
        "naive_cold_runs": naive_diff,
        "naive_cold_median": round(statistics.median(naive_diff), 1),
        "deskpilot_warm_runs": dp_diff,
        "deskpilot_warm_median": round(statistics.median(dp_diff), 1),
        "speedup_x": round(statistics.median(naive_diff) / max(1, statistics.median(dp_diff)), 2),
    }
    results["uia_tree_ms_median"] = round(statistics.median(tree_times), 1)
    results["icon_match_ms_median"] = round(statistics.median(icon_times), 1)
    results["form_batch_7steps_ms"] = {
        "runs": batch_totals,
        "median": round(statistics.median(batch_totals), 1),
        "note": "Includes intentional 1200ms async delay inside bench_app.ps1",
    }
    results["vnc_mock"] = _bench_vnc_mock()

    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

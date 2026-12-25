"""Persistent wrapper around Windows WinRT OCR worker (avoids cold process startup)."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time

import cv2

CREATE_NO_WINDOW = 0x08000000


class OcrWorker:
    def __init__(self, temp_dir: str, worker_ps1: str | None = None):
        self.temp_dir = temp_dir
        os.makedirs(self.temp_dir, exist_ok=True)
        if worker_ps1 is None:
            worker_ps1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocr_worker.ps1")
        self.worker_ps1 = worker_ps1
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._seq = 0

    def _ensure_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._proc = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                self.worker_ps1,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )

    def _send_locked(self, payload: dict) -> dict:
        self._ensure_started()
        assert self._proc is not None and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        resp_line = self._proc.stdout.readline()
        if not resp_line:
            raise RuntimeError("OCR worker closed unexpectedly")
        return json.loads(resp_line)

    def recognize_bgr(
        self,
        img_bgr,
        region: tuple[int, int, int, int] | None = None,
        origin: tuple[int, int] = (0, 0),
        lang: str = "en",
    ) -> dict:
        t0 = time.perf_counter()
        if img_bgr is None or img_bgr.size == 0:
            return {"ok": False, "error": "empty frame", "lines": [], "ms": 0}
        ox, oy = int(origin[0]), int(origin[1])
        crop = img_bgr
        if region is not None:
            rx, ry, rw, rh = region
            crop = img_bgr[ry : ry + rh, rx : rx + rw]
            ox += rx
            oy += ry

        with self._lock:
            # Compression level 1 keeps CPU overhead low; unique filenames prevent WinRT file locks
            ok_enc, buf = cv2.imencode(".png", crop, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if not ok_enc:
                return {"ok": False, "error": "png encode failed", "lines": [], "ms": 0}
            self._seq += 1
            tmp_png = os.path.join(self.temp_dir, f"_ocr_live_{self._seq}.png")
            with open(tmp_png, "wb") as f:
                f.write(buf.tobytes())

            req = {
                "id": self._seq,
                "path": os.path.abspath(tmp_png),
                "lang": lang or "en",
                "origin_x": ox,
                "origin_y": oy,
            }
            try:
                try:
                    resp = self._send_locked(req)
                except Exception:
                    self._stop_locked()
                    resp = self._send_locked(req)
            finally:
                try:
                    os.remove(tmp_png)
                except OSError:
                    pass

        lines = resp.get("lines") or []
        if isinstance(lines, dict):
            lines = [lines]
        return {
            "ok": bool(resp.get("ok")),
            "lines": lines,
            "error": resp.get("error"),
            "ms": int((time.perf_counter() - t0) * 1000),
            "engine_ms": resp.get("ms", 0),
        }

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin:
                proc.stdin.write('{"id":0,"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=1.5)
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass

    def close(self) -> None:
        with self._lock:
            self._stop_locked()

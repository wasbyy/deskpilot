"""Fast RAM-only bilingual RU+EN OCR worker (RapidOCR PP-OCRv5 eslav/OpenVINO) with WinRT fallback."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import threading
import time

import cv2
import numpy as np

from deskpilot.core.win_capture import extract_dirty_tiles

CREATE_NO_WINDOW = 0x08000000


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _preprocess_for_ocr(
    crop_bgr: np.ndarray,
    dpi: int = 96,
    allow_upscale: bool = True,
) -> tuple[np.ndarray, float, int]:
    """Invert dark-mode UI and upscale small 96-DPI crops 2x cubic with border pad for accurate glyphs."""
    img = crop_bgr
    pad = 0
    scale = 1.0

    # Инвертируем тёмные интерфейсы: детектор и распознаватель PP-OCR стабильнее на тёмном тексте по светлому фону
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    med = float(np.median(gray))
    if med < 85.0:
        p95 = float(np.percentile(gray, 95))
        if p95 - med > 35.0:
            img = cv2.bitwise_not(img)

    h, w = img.shape[:2]
    if allow_upscale and dpi <= 110 and (w * h) <= 900_000 and min(w, h) >= 8:
        scale = 2.0
        img = cv2.resize(img, (w * 2, h * 2), interpolation=cv2.INTER_CUBIC)
        pad = 8
        img = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    return img, scale, pad


def _merge_boxes_into_lines(lines: list[dict]) -> list[dict]:
    """Merge horizontally adjacent PP-OCR word boxes on the same baseline into full UI lines."""
    if len(lines) <= 1:
        return list(lines)
    ordered = sorted(lines, key=lambda item: (item["y"], item["x"]))
    rows: list[list[dict]] = []
    for box in ordered:
        by1, by2 = int(box["y"]), int(box["y"]) + int(box["h"])
        bh = max(1, int(box["h"]))
        placed = False
        for row in rows:
            ref = row[-1]
            ry1, ry2 = int(ref["y"]), int(ref["y"]) + int(ref["h"])
            rh = max(1, int(ref["h"]))
            overlap = min(ry2, by2) - max(ry1, by1)
            min_h = min(rh, bh)
            max_h = max(rh, bh)
            if overlap >= 0.50 * min_h and (max_h / float(min_h)) <= 1.7:
                row.append(box)
                placed = True
                break
        if not placed:
            rows.append([box])

    merged_out: list[dict] = []
    for row in rows:
        row.sort(key=lambda item: item["x"])
        cur = dict(row[0])
        for nxt in row[1:]:
            ax1, ay1, aw, ah = int(cur["x"]), int(cur["y"]), int(cur["w"]), int(cur["h"])
            ax2, ay2 = ax1 + aw, ay1 + ah
            bx1, by1, bw, bh = int(nxt["x"]), int(nxt["y"]), int(nxt["w"]), int(nxt["h"])
            bx2, by2 = bx1 + bw, by1 + bh
            min_h = max(1, min(ah, bh))
            max_h = max(ah, bh)
            overlap = min(ay2, by2) - max(ay1, by1)
            gap = bx1 - ax2
            a_txt = str(cur.get("text", "")).strip()
            b_txt = str(nxt.get("text", "")).strip()
            can_merge = (
                overlap >= 0.50 * min_h
                and (max_h / float(min_h)) <= 1.7
                and (-0.4 * min(aw, bw)) <= gap <= max(8.0, 0.55 * min_h)
            )
            # Не склеиваем соседние одиночные иконки на панели инструментов
            if can_merge and len(a_txt) == 1 and len(b_txt) == 1 and gap > 0.25 * min_h:
                can_merge = False
            if can_merge:
                nx1, ny1 = min(ax1, bx1), min(ay1, by1)
                nx2, ny2 = max(ax2, bx2), max(ay2, by2)
                nw, nh = max(1, nx2 - nx1), max(1, ny2 - ny1)
                cur = {
                    "text": f"{a_txt} {b_txt}".strip(),
                    "x": nx1,
                    "y": ny1,
                    "w": nw,
                    "h": nh,
                    "cx": nx1 + nw // 2,
                    "cy": ny1 + nh // 2,
                    "score": round(min(float(cur.get("score", 1.0)), float(nxt.get("score", 1.0))), 4),
                }
            else:
                merged_out.append(cur)
                cur = dict(nxt)
        merged_out.append(cur)
    merged_out.sort(key=lambda item: (item["y"], item["x"]))
    return merged_out


def _boxes_iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix1, iy1 = max(ax, bx), max(ay, by)
    ix2, iy2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    return inter / float(max(1, aw * ah + bw * bh - inter))


class _WinRtOcrWorker:
    """Legacy Windows WinRT OCR worker kept as zero-dependency fallback."""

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
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self.worker_ps1],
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

    def recognize(self, crop_bgr: np.ndarray, ox: int, oy: int, lang: str = "en") -> dict:
        with self._lock:
            ok_enc, buf = cv2.imencode(".png", crop_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if not ok_enc:
                return {"ok": False, "error": "png encode failed", "lines": []}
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
        return {"ok": bool(resp.get("ok")), "lines": lines, "error": resp.get("error"), "engine_ms": resp.get("ms", 0)}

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


class _RapidOcrEngine:
    """In-memory RapidOCR v3.x engine running bilingual eslav PP-OCRv5 mobile on OpenVINO/ONNX CPU."""

    def __init__(self, rec_lang: str = "eslav", engine_pref: str = "openvino"):
        self._lock = threading.Lock()
        self.rec_lang = rec_lang
        self.engine_name = engine_pref
        self._ocr = None
        self._init_error: str | None = None
        self._load()

    def _load(self) -> None:
        from rapidocr import EngineType, LangRec, ModelType, OCRVersion, RapidOCR

        lang_map = {
            "eslav": LangRec.ESLAV,
            "cyrillic": LangRec.CYRILLIC,
            "ru": LangRec.ESLAV,
            "en": LangRec.ESLAV,
        }
        rec_enum = lang_map.get(self.rec_lang.lower(), LangRec.ESLAV)
        pref = self.engine_name.lower()
        candidates = [EngineType.OPENVINO, EngineType.ONNXRUNTIME] if pref == "openvino" else [EngineType.ONNXRUNTIME, EngineType.OPENVINO]
        last_exc: Exception | None = None
        for eng in candidates:
            try:
                self._ocr = RapidOCR(
                    params={
                        "Global.use_det": True,
                        "Global.use_cls": False,
                        "Global.use_rec": True,
                        "Det.engine_type": eng,
                        "Det.ocr_version": OCRVersion.PPOCRV5,
                        "Det.model_type": ModelType.MOBILE,
                        "Rec.engine_type": eng,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Rec.model_type": ModelType.MOBILE,
                        "Rec.lang_type": rec_enum,
                    }
                )
                self.engine_name = eng.value
                self._init_error = None
                return
            except Exception as exc:
                last_exc = exc
        self._init_error = str(last_exc) if last_exc else "RapidOCR init failed"
        raise RuntimeError(self._init_error)

    def recognize(
        self,
        crop_bgr: np.ndarray,
        ox: int,
        oy: int,
        dpi: int = 96,
        preprocess: bool = True,
    ) -> dict:
        t0 = time.perf_counter()
        if preprocess:
            img, scale, pad = _preprocess_for_ocr(crop_bgr, dpi=dpi)
        else:
            img, scale, pad = crop_bgr, 1.0, 0

        with self._lock:
            assert self._ocr is not None
            out = self._ocr(img)

        eng_ms = int((time.perf_counter() - t0) * 1000)
        txts = getattr(out, "txts", None) or ()
        scores = getattr(out, "scores", None) or ()
        boxes = getattr(out, "boxes", None)
        lines: list[dict] = []
        if boxes is not None and len(txts) > 0:
            for idx, txt in enumerate(txts):
                pts = np.asarray(boxes[idx], dtype=np.float32)
                xs = (pts[:, 0] - pad) / scale
                ys = (pts[:, 1] - pad) / scale
                x1 = max(0, int(round(float(xs.min()))))
                y1 = max(0, int(round(float(ys.min()))))
                x2 = max(x1 + 1, int(round(float(xs.max()))))
                y2 = max(y1 + 1, int(round(float(ys.max()))))
                bw = x2 - x1
                bh = y2 - y1
                sc = float(scores[idx]) if idx < len(scores) else 1.0
                lines.append(
                    {
                        "text": str(txt),
                        "x": ox + x1,
                        "y": oy + y1,
                        "w": bw,
                        "h": bh,
                        "cx": ox + x1 + bw // 2,
                        "cy": oy + y1 + bh // 2,
                        "score": round(sc, 4),
                    }
                )
        lines = _merge_boxes_into_lines(lines)
        return {"ok": True, "lines": lines, "error": None, "engine_ms": eng_ms, "scale": scale}


class OcrWorker:
    """Unified OCR worker: RAM-only RapidOCR PP-OCRv5 eslav (RU+EN) with automatic WinRT fallback."""

    def __init__(
        self,
        temp_dir: str,
        worker_ps1: str | None = None,
        backend: str | None = None,
        engine: str | None = None,
        rec_lang: str | None = None,
        warmup: bool | None = None,
    ):
        self.temp_dir = temp_dir
        os.makedirs(self.temp_dir, exist_ok=True)
        self._winrt = _WinRtOcrWorker(temp_dir=temp_dir, worker_ps1=worker_ps1)
        self._rapid: _RapidOcrEngine | None = None
        self._backend_mode = (backend or os.environ.get("DESKPILOT_OCR_BACKEND", "auto")).strip().lower()
        self._engine_pref = (engine or os.environ.get("DESKPILOT_OCR_ENGINE", "openvino")).strip().lower()
        self._rec_lang = (rec_lang or os.environ.get("DESKPILOT_OCR_REC_LANG", "eslav")).strip().lower()
        self._rapid_init_attempted = False
        self._init_lock = threading.Lock()
        has_rapid = self._backend_mode != "winrt" and importlib.util.find_spec("rapidocr") is not None
        do_warmup = _env_flag("DESKPILOT_OCR_WARMUP", True) if warmup is None else bool(warmup)
        self.active_backend = f"rapidocr:{self._engine_pref}" if has_rapid else "winrt"
        if has_rapid and do_warmup:
            # Фоновый прогрев: /health сразу отражает rapidocr, а первый /ocr проходит без задержки загрузки
            threading.Thread(target=self._ensure_rapid, name="deskpilot-ocr-warmup", daemon=True).start()

    def _ensure_rapid(self) -> _RapidOcrEngine | None:
        if self._backend_mode == "winrt":
            return None
        if self._rapid is not None:
            return self._rapid
        with self._init_lock:
            if self._rapid is not None:
                return self._rapid
            if self._rapid_init_attempted:
                return None
            self._rapid_init_attempted = True
            try:
                self._rapid = _RapidOcrEngine(rec_lang=self._rec_lang, engine_pref=self._engine_pref)
                self.active_backend = f"rapidocr:{self._rapid.engine_name}"
                return self._rapid
            except Exception:
                self._rapid = None
                self.active_backend = "winrt"
                return None

    def recognize_bgr(
        self,
        img_bgr: np.ndarray,
        region: tuple[int, int, int, int] | None = None,
        origin: tuple[int, int] = (0, 0),
        lang: str = "en",
        dpi: int = 96,
        preprocess: bool = True,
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

        rapid = self._ensure_rapid()
        if rapid is not None:
            try:
                res = rapid.recognize(crop, ox=ox, oy=oy, dpi=dpi, preprocess=preprocess)
                return {
                    **res,
                    "backend": self.active_backend,
                    "ms": int((time.perf_counter() - t0) * 1000),
                }
            except Exception as exc:
                if self._backend_mode == "rapidocr":
                    return {"ok": False, "error": str(exc), "lines": [], "backend": self.active_backend, "ms": int((time.perf_counter() - t0) * 1000)}

        res = self._winrt.recognize(crop, ox=ox, oy=oy, lang=lang)
        return {
            **res,
            "backend": "winrt",
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def recognize_incremental(
        self,
        cur_bgr: np.ndarray,
        prev_bgr: np.ndarray | None,
        prev_lines: list[dict] | None,
        origin: tuple[int, int] = (0, 0),
        lang: str = "en",
        dpi: int = 96,
        ignore_bottom_px: int = 48,
        pad_px: int = 24,
        max_dirty_ratio: float = 0.45,
        dirty_rect_hint: tuple[int, int, int, int] | None = None,
    ) -> dict:
        """Re-run OCR only over the union dirty rectangle when <45% of the frame changed, merging unchanged lines."""
        h, w = cur_bgr.shape[:2]
        ox, oy = int(origin[0]), int(origin[1])
        if prev_lines is None or (prev_bgr is None and dirty_rect_hint is None):
            res = self.recognize_bgr(cur_bgr, region=None, origin=origin, lang=lang, dpi=dpi)
            res["incremental"] = False
            return res

        if dirty_rect_hint is not None:
            ux, uy, uw, uh = dirty_rect_hint
            only_noise = uw <= 0 or uh <= 0
            resized = False
        else:
            dr = extract_dirty_tiles(prev_bgr, cur_bgr, ignore_bottom_px=ignore_bottom_px)
            resized = bool(dr["resized"])
            only_noise = bool(dr["only_caret_or_noise"])
            if dr["union_rect"] is None:
                ux, uy, uw, uh = 0, 0, 0, 0
            else:
                ux, uy, uw, uh = dr["union_rect"]

        if resized:
            res = self.recognize_bgr(cur_bgr, region=None, origin=origin, lang=lang, dpi=dpi)
            res["incremental"] = False
            return res
        if only_noise:
            return {"ok": True, "lines": list(prev_lines), "error": None, "ms": 0, "engine_ms": 0, "backend": self.active_backend, "incremental": True, "skipped": True}

        rx = max(0, ux - pad_px)
        ry = max(0, uy - pad_px)
        rx2 = min(w, ux + uw + pad_px)
        ry2 = min(h, uy + uh + pad_px)
        # Расширяем патч до границ всех пересекающихся строк, чтобы не разрезать длинные подписи
        expanded = True
        while expanded:
            expanded = False
            abs_patch = (ox + rx, oy + ry, rx2 - rx, ry2 - ry)
            for ln in prev_lines:
                lx = int(ln.get("x", ln["cx"] - 4))
                ly = int(ln.get("y", ln["cy"] - 4))
                lw = int(ln.get("w", 8))
                lh = int(ln.get("h", 8))
                if _boxes_iou((lx, ly, lw, lh), abs_patch) > 0.0:
                    nx1 = max(0, min(rx, lx - ox))
                    ny1 = max(0, min(ry, ly - oy))
                    nx2 = min(w, max(rx2, lx + lw - ox))
                    ny2 = min(h, max(ry2, ly + lh - oy))
                    if nx1 != rx or ny1 != ry or nx2 != rx2 or ny2 != ry2:
                        rx, ry, rx2, ry2 = nx1, ny1, nx2, ny2
                        expanded = True
        rw = max(1, rx2 - rx)
        rh = max(1, ry2 - ry)
        if (rw * rh) / float(max(1, w * h)) >= max_dirty_ratio:
            res = self.recognize_bgr(cur_bgr, region=None, origin=origin, lang=lang, dpi=dpi)
            res["incremental"] = False
            return res

        patch_res = self.recognize_bgr(cur_bgr, region=(rx, ry, rw, rh), origin=origin, lang=lang, dpi=dpi)
        if not patch_res.get("ok"):
            return patch_res
        abs_patch = (ox + rx, oy + ry, rw, rh)
        kept = []
        for ln in prev_lines:
            lx = int(ln.get("x", ln["cx"] - 4))
            ly = int(ln.get("y", ln["cy"] - 4))
            lw = int(ln.get("w", 8))
            lh = int(ln.get("h", 8))
            if _boxes_iou((lx, ly, lw, lh), abs_patch) == 0.0:
                kept.append(ln)
        merged = kept + list(patch_res["lines"])
        merged.sort(key=lambda item: (item["y"], item["x"]))
        patch_res["lines"] = merged
        patch_res["incremental"] = True
        patch_res["dirty_region"] = [rx, ry, rw, rh]
        return patch_res

    def close(self) -> None:
        self._winrt.close()

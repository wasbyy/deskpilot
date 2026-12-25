"""Fast frame operations: tiled diff, ruled diff-crops, template matching, OCR filtering, route cache."""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time

import cv2
import numpy as np


def parse_region(
    region_str: str | None,
    width: int,
    height: int,
    origin: tuple[int, int] = (0, 0),
) -> tuple[int, int, int, int] | None:
    if not region_str:
        return None
    m = re.match(r"^\s*(-?\d+)\s*,\s*(-?\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$", str(region_str))
    if not m:
        raise ValueError(f"Invalid region format '{region_str}', expected 'x,y,w,h'")
    rx, ry, rw, rh = (int(m.group(i)) for i in range(1, 5))
    ox, oy = int(origin[0]), int(origin[1])
    if (ox != 0 or oy != 0) and (
        (ox <= rx < ox + width and oy <= ry < oy + height and (rx < 0 or ry < 0 or rx >= width or ry >= height))
        or (rx < 0 and ox < 0)
    ):
        # Автоматически переводим абсолютные виртуальные координаты бокового монитора в относительные
        rx -= ox
        ry -= oy
    rx = max(0, min(rx, width - 1))
    ry = max(0, min(ry, height - 1))
    rw = max(1, min(rw, width - rx))
    rh = max(1, min(rh, height - ry))
    return (rx, ry, rw, rh)


def compare_frames_bgr(
    prev_bgr: np.ndarray | None,
    cur_bgr: np.ndarray | None,
    ignore_bottom_px: int = 48,
    step: int = 2,
    threshold: int = 48,
    tile: int = 32,
    min_tile_hits: int = 10,
) -> dict:
    if prev_bgr is None or cur_bgr is None or prev_bgr.shape != cur_bgr.shape:
        h, w = cur_bgr.shape[:2] if cur_bgr is not None else (0, 0)
        return {
            "changed_samples": 999999,
            "total_samples": max(1, w * h // max(1, step * step)),
            "changed_ratio": 1.0,
            "min_x": 0,
            "min_y": 0,
            "max_x": max(0, w - 1),
            "max_y": max(0, h - 1),
            "resized": True,
        }

    h_full, w = cur_bgr.shape[:2]
    h = max(1, h_full - max(0, int(ignore_bottom_px)))
    a = prev_bgr[:h:step, :w:step].astype(np.int16)
    b = cur_bgr[:h:step, :w:step].astype(np.int16)
    diff = np.abs(a - b).sum(axis=2) > threshold
    sh, sw = diff.shape
    total = int(sh * sw)
    changed = int(diff.sum())

    if changed == 0:
        return {
            "changed_samples": 0,
            "total_samples": max(1, total),
            "changed_ratio": 0.0,
            "min_x": -1,
            "min_y": -1,
            "max_x": -1,
            "max_y": -1,
            "resized": False,
        }

    ts = max(1, tile // step)
    rows = (sh + ts - 1) // ts
    cols = (sw + ts - 1) // ts
    pad_h = rows * ts - sh
    pad_w = cols * ts - sw
    if pad_h or pad_w:
        padded = np.pad(diff, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=False)
    else:
        padded = diff
    hits = padded.reshape(rows, ts, cols, ts).sum(axis=(1, 3))
    ys, xs = np.where(hits >= min_tile_hits)
    if xs.size == 0:
        return {
            "changed_samples": changed,
            "total_samples": max(1, total),
            "changed_ratio": changed / max(1, total),
            "min_x": -1,
            "min_y": -1,
            "max_x": -1,
            "max_y": -1,
            "resized": False,
        }

    min_x = int(xs.min()) * tile
    min_y = int(ys.min()) * tile
    max_x = min(w - 1, (int(xs.max()) + 1) * tile - 1)
    max_y = min(h - 1, (int(ys.max()) + 1) * tile - 1)
    return {
        "changed_samples": changed,
        "total_samples": max(1, total),
        "changed_ratio": changed / max(1, total),
        "min_x": min_x,
        "min_y": min_y,
        "max_x": max_x,
        "max_y": max_y,
        "resized": False,
    }


def draw_ruler(
    img_bgr: np.ndarray,
    abs_origin_x: int = 0,
    abs_origin_y: int = 0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
) -> np.ndarray:
    pad_top = 22
    # 54 px left margin fits negative multi-monitor coordinates (e.g. -3000)
    pad_left = 54
    h, w = img_bgr.shape[:2]
    dst = np.full((h + pad_top, w + pad_left, 3), 30, dtype=np.uint8)
    dst[pad_top:, pad_left:] = img_bgr

    step_px = 200 if scale_x > 1.5 else 100
    text_color = (140, 245, 245)
    tick_color = (140, 140, 140)
    font = cv2.FONT_HERSHEY_SIMPLEX

    start_x = int(math.ceil(abs_origin_x / step_px) * step_px)
    end_x = abs_origin_x + int(round(w * scale_x))
    for ax in range(start_x, end_x + 1, step_px):
        lx = pad_left + int(round((ax - abs_origin_x) / scale_x))
        if pad_left <= lx < dst.shape[1] - 32:
            cv2.line(dst, (lx, pad_top - 6), (lx, pad_top), tick_color, 1)
            cv2.putText(dst, str(ax), (max(pad_left, lx - 14), 14), font, 0.38, text_color, 1, cv2.LINE_AA)

    start_y = int(math.ceil(abs_origin_y / step_px) * step_px)
    end_y = abs_origin_y + int(round(h * scale_y))
    for ay in range(start_y, end_y + 1, step_px):
        ly = pad_top + int(round((ay - abs_origin_y) / scale_y))
        if pad_top <= ly < dst.shape[0] - 8:
            cv2.line(dst, (pad_left - 6, ly), (pad_left, ly), tick_color, 1)
            cv2.putText(dst, str(ay), (2, ly + 4), font, 0.38, text_color, 1, cv2.LINE_AA)
    return dst


def save_image(path: str, img_bgr: np.ndarray, fmt: str | None = None) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    ext = (fmt or os.path.splitext(path)[1].lstrip(".") or "png").lower()
    if ext in ("jpg", "jpeg"):
        ok, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, 85])
    else:
        ok, buf = cv2.imencode(".png", img_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    if not ok:
        raise RuntimeError(f"Failed to encode image as {ext}")
    with open(path, "wb") as f:
        f.write(buf.tobytes())


def load_image(path: str) -> np.ndarray:
    # numpy.fromfile avoids OpenCV failures on Unicode paths on Windows
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"Failed to decode image: {path}")
    return img


def make_diff_crop(
    prev_bgr: np.ndarray | None,
    cur_bgr: np.ndarray,
    out_path: str,
    abs_origin: tuple[int, int] = (0, 0),
    ignore_bottom_px: int = 48,
    max_width: int = 1280,
    area_threshold: float = 0.45,
    pad: int = 40,
    fmt: str | None = None,
    min_samples: int = 25,
) -> dict:
    cap_h, cap_w = cur_bgr.shape[:2]
    ox, oy = int(abs_origin[0]), int(abs_origin[1])

    if prev_bgr is None or prev_bgr.shape != cur_bgr.shape:
        w_out = min(max_width, cap_w)
        h_out = max(1, int(round(cap_h * (w_out / float(cap_w)))))
        scaled = cv2.resize(cur_bgr, (w_out, h_out), interpolation=cv2.INTER_AREA) if w_out < cap_w else cur_bgr
        ruled = draw_ruler(scaled, ox, oy, cap_w / float(w_out), cap_h / float(h_out))
        save_image(out_path, ruled, fmt=fmt)
        return {
            "kind": "DIFF_INIT",
            "path": out_path,
            "full_scaled": f"{w_out}x{h_out}",
            "origin": [ox, oy],
            "resized": prev_bgr is not None,
        }

    dr = compare_frames_bgr(prev_bgr, cur_bgr, ignore_bottom_px=ignore_bottom_px, step=2, threshold=48)
    if dr["changed_samples"] < min_samples or dr["max_x"] < 0:
        return {
            "kind": "NO_CHANGE",
            "changed_samples": dr["changed_samples"],
            "changed_ratio": dr["changed_ratio"],
        }

    rx1 = max(0, dr["min_x"] - pad)
    ry1 = max(0, dr["min_y"] - pad)
    rx2 = min(cap_w - 1, dr["max_x"] + pad)
    ry2 = min(cap_h - 1, dr["max_y"] + pad)
    rw = rx2 - rx1 + 1
    rh = ry2 - ry1 + 1
    area_ratio = (rw * float(rh)) / max(1.0, cap_w * float(cap_h))

    if area_ratio < area_threshold:
        crop = cur_bgr[ry1 : ry1 + rh, rx1 : rx1 + rw]
        scale = 1.0
        if rw > max_width:
            scale = rw / float(max_width)
            crop = cv2.resize(crop, (max_width, max(1, int(round(rh / scale)))), interpolation=cv2.INTER_AREA)
        ruled = draw_ruler(crop, ox + rx1, oy + ry1, scale, scale)
        save_image(out_path, ruled, fmt=fmt)
        return {
            "kind": "DIFF_CROP",
            "path": out_path,
            "area_pct": round(area_ratio * 100.0, 1),
            "abs_box": [ox + rx1, oy + ry1, rw, rh],
            "scale": round(scale, 2),
            "changed_samples": dr["changed_samples"],
        }

    w_out = min(max_width, cap_w)
    h_out = max(1, int(round(cap_h * (w_out / float(cap_w)))))
    scaled = cv2.resize(cur_bgr, (w_out, h_out), interpolation=cv2.INTER_AREA) if w_out < cap_w else cur_bgr
    ruled = draw_ruler(scaled, ox, oy, cap_w / float(w_out), cap_h / float(h_out))
    save_image(out_path, ruled, fmt=fmt)
    return {
        "kind": "DIFF_FULL",
        "path": out_path,
        "area_pct": round(area_ratio * 100.0, 1),
        "full_scaled": f"{w_out}x{h_out}",
        "origin": [ox, oy],
        "changed_samples": dr["changed_samples"],
    }


def match_template_bgr(
    frame_bgr: np.ndarray,
    template_bgr: np.ndarray,
    region: tuple[int, int, int, int] | None = None,
    origin: tuple[int, int] = (0, 0),
    threshold: float = 0.85,
    max_matches: int = 5,
) -> list[dict]:
    ox, oy = int(origin[0]), int(origin[1])
    search = frame_bgr
    if region is not None:
        rx, ry, rw, rh = region
        search = frame_bgr[ry : ry + rh, rx : rx + rw]
        ox += rx
        oy += ry

    th, tw = template_bgr.shape[:2]
    sh, sw = search.shape[:2]
    if th > sh or tw > sw or th == 0 or tw == 0:
        return []

    res = cv2.matchTemplate(search, template_bgr, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(res >= float(threshold))
    if xs.size == 0:
        return []

    candidates = [(float(res[y, x]), x, y) for y, x in zip(ys.tolist(), xs.tolist())]
    candidates.sort(key=lambda t: t[0], reverse=True)

    kept: list[tuple[float, int, int]] = []
    min_dx = max(4, tw // 2)
    min_dy = max(4, th // 2)
    for score, x, y in candidates:
        if any(abs(x - kx) < min_dx and abs(y - ky) < min_dy for _, kx, ky in kept):
            continue
        kept.append((score, x, y))
        if len(kept) >= max_matches:
            break

    return [
        {
            "cx": ox + x + tw // 2,
            "cy": oy + y + th // 2,
            "x": ox + x,
            "y": oy + y,
            "w": tw,
            "h": th,
            "score": round(score, 4),
        }
        for score, x, y in kept
    ]


# Визуальные двойники кириллицы и латиницы для устойчивого regex-поиска по смешанным строкам
_HOMOGLYPH_MAP = str.maketrans(
    {
        "А": "A",
        "В": "B",
        "С": "C",
        "Е": "E",
        "Н": "H",
        "К": "K",
        "М": "M",
        "О": "O",
        "Р": "P",
        "Т": "T",
        "Х": "X",
        "а": "a",
        "е": "e",
        "о": "o",
        "р": "p",
        "с": "c",
        "у": "y",
        "х": "x",
        "і": "i",
        "І": "I",
        "ё": "е",
    }
)


def fold_homoglyphs(text: str) -> str:
    """Map visually identical Cyrillic/Latin homoglyphs to a shared canon for matching."""
    return (text or "").translate(_HOMOGLYPH_MAP)


def filter_ocr_lines(
    lines: list[dict] | None,
    find_re: str = "",
    diff_only: bool = False,
    prev_lines: list[dict] | None = None,
    max_lines: int = 120,
    fold_confusables: bool = True,
) -> tuple[list[dict], int]:
    filtered = list(lines or [])
    if diff_only and prev_lines:
        prev_set = {f"{item.get('text','')}|{item.get('cy',0)}" for item in prev_lines}
        filtered = [item for item in filtered if f"{item.get('text','')}|{item.get('cy',0)}" not in prev_set]
    if find_re:
        pat = re.compile(find_re, re.IGNORECASE)
        pat_fold = re.compile(fold_homoglyphs(find_re), re.IGNORECASE) if fold_confusables else None
        matched = []
        for item in filtered:
            txt = item.get("text", "")
            if pat.search(txt):
                matched.append(item)
            elif pat_fold is not None and pat_fold.search(fold_homoglyphs(txt)):
                matched.append(item)
        filtered = matched
    total = len(filtered)
    return filtered[:max_lines], total


class RouteCache:
    """Stores named UI targets and multi-step routes with normalized coordinates for resize resilience."""

    def __init__(self, json_path: str):
        self.json_path = json_path
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.json_path):
            self._data = {}
            return
        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                self._data = data if isinstance(data, dict) else {}
        except Exception:
            self._data = {}

    def _save_disk(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.json_path)), exist_ok=True)
        tmp = self.json_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.json_path)

    def save(self, name: str, entry: dict) -> dict:
        with self._lock:
            item = dict(entry)
            item["updated_at"] = int(time.time())
            self._data[name] = item
            self._save_disk()
            return item

    def get(self, name: str) -> dict | None:
        with self._lock:
            val = self._data.get(name)
            return dict(val) if isinstance(val, dict) else None

    def delete(self, name: str) -> bool:
        with self._lock:
            existed = name in self._data
            if existed:
                del self._data[name]
                self._save_disk()
            return existed

    def list_names(self) -> list[str]:
        with self._lock:
            return sorted(self._data.keys())

    def update_xy(
        self,
        name: str,
        x: int,
        y: int,
        ref_rect: tuple[int, int, int, int] | list[int] | None = None,
    ) -> None:
        with self._lock:
            item = self._data.get(name)
            if not isinstance(item, dict):
                return
            item["last_xy"] = [int(x), int(y)]
            if ref_rect and len(ref_rect) == 4 and ref_rect[2] > 0 and ref_rect[3] > 0:
                rx, ry, rw, rh = ref_rect
                item["norm_xy"] = [round((x - rx) / float(rw), 5), round((y - ry) / float(rh), 5)]
            item["updated_at"] = int(time.time())
            self._save_disk()

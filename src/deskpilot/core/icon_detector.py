"""Template-free icon detection (optional OpenVINO YOLO + built-in fast OpenCV proposal), resilient matching, and 3-layer grounding."""

from __future__ import annotations

import os
import time

import cv2
import numpy as np

from deskpilot.core.vision import draw_ruler, match_template_bgr, save_image


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix1, iy1 = max(ax, bx), max(ay, by)
    ix2, iy2 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / float(max(1, union))


def _edge_map(img_bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY) if img_bgr.ndim == 3 else img_bgr
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    return cv2.normalize(mag, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)


def match_template_resilient(
    frame_bgr: np.ndarray,
    template_bgr: np.ndarray,
    region: tuple[int, int, int, int] | None = None,
    origin: tuple[int, int] = (0, 0),
    threshold: float = 0.85,
    max_matches: int = 5,
    multiscale: bool = True,
    edge_fallback: bool = True,
) -> list[dict]:
    """Match an icon template with exact fast path, then multi-scale (100%<->175% DPI) and edge fallback (theme switch)."""
    hits = match_template_bgr(
        frame_bgr, template_bgr, region=region, origin=origin, threshold=threshold, max_matches=max_matches
    )
    if hits:
        for h in hits:
            h["match_mode"] = "exact"
            h["scale"] = 1.0
        return hits

    ox, oy = int(origin[0]), int(origin[1])
    search = frame_bgr
    if region is not None:
        rx, ry, rw, rh = region
        search = frame_bgr[ry : ry + rh, rx : rx + rw]
        ox += rx
        oy += ry
    sh, sw = search.shape[:2]
    th0, tw0 = template_bgr.shape[:2]
    if th0 == 0 or tw0 == 0 or sh == 0 or sw == 0:
        return []

    if multiscale:
        # Типовые коэффициенты перехода между 100%, 125%, 150%, 175% и 200% масштабом Windows
        scales = (0.57, 0.75, 0.85, 1.15, 1.25, 1.5, 1.75)
        best_hits: list[dict] = []
        best_score = 0.0
        ms_thr = max(0.72, float(threshold) - 0.08)
        for sc in scales:
            nw, nh = int(round(tw0 * sc)), int(round(th0 * sc))
            if nw < 8 or nh < 8 or nw > sw or nh > sh:
                continue
            interp = cv2.INTER_AREA if sc < 1.0 else cv2.INTER_CUBIC
            resized = cv2.resize(template_bgr, (nw, nh), interpolation=interp)
            cand = match_template_bgr(search, resized, region=None, origin=(ox, oy), threshold=ms_thr, max_matches=max_matches)
            if cand and cand[0]["score"] > best_score:
                best_score = cand[0]["score"]
                best_hits = cand
                for h in best_hits:
                    h["match_mode"] = "multiscale"
                    h["scale"] = sc
        if best_hits:
            return best_hits

    if edge_fallback:
        # Градиентное сопоставление устойчиво к переключению светлой и тёмной темы
        se = _edge_map(search)
        edge_thr = max(0.55, float(threshold) - 0.25)
        edge_scales = (1.0, 0.57, 1.75) if multiscale else (1.0,)
        best_hits = []
        best_score = 0.0
        for sc in edge_scales:
            nw, nh = int(round(tw0 * sc)), int(round(th0 * sc))
            if nw < 8 or nh < 8 or nw > sw or nh > sh:
                continue
            resized = template_bgr if sc == 1.0 else cv2.resize(template_bgr, (nw, nh), interpolation=cv2.INTER_CUBIC)
            te = _edge_map(resized)
            res = cv2.matchTemplate(se, te, cv2.TM_CCOEFF_NORMED)
            max_val = float(res.max())
            if max_val >= edge_thr and max_val > best_score:
                ys, xs = np.where(res >= edge_thr)
                cands = sorted(((float(res[y, x]), int(x), int(y)) for y, x in zip(ys.tolist(), xs.tolist())), reverse=True)
                kept: list[tuple[float, int, int]] = []
                for score, x, y in cands:
                    if any(abs(x - kx) < max(4, nw // 2) and abs(y - ky) < max(4, nh // 2) for _, kx, ky in kept):
                        continue
                    kept.append((score, x, y))
                    if len(kept) >= max_matches:
                        break
                best_score = max_val
                best_hits = [
                    {
                        "cx": ox + x + nw // 2,
                        "cy": oy + y + nh // 2,
                        "x": ox + x,
                        "y": oy + y,
                        "w": nw,
                        "h": nh,
                        "score": round(score, 4),
                        "match_mode": "edge",
                        "scale": sc,
                    }
                    for score, x, y in kept
                ]
        return best_hits

    return []


class OpenVinoIconDetector:
    """Optional external YOLO UI-icon detector (ONNX/OpenVINO IR) compiled on Intel Arc GPU or CPU with disk caching."""

    def __init__(self, model_path: str, device: str = "AUTO", cache_dir: str | None = None, input_size: int = 640):
        self.model_path = model_path
        self.input_size = int(input_size)
        import openvino as ov

        core = ov.Core()
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            core.set_property({"CACHE_DIR": cache_dir})
        avail = set(core.available_devices)
        if device.upper() == "AUTO":
            target = "GPU" if "GPU" in avail else "CPU"
        else:
            target = device.upper() if device.upper() in avail else "CPU"
        model = core.read_model(model_path)
        self.device = target
        self.compiled = core.compile_model(model, target)
        self.output_layer = self.compiled.output(0)

    def detect(self, frame_bgr: np.ndarray, conf_thr: float = 0.25, iou_thr: float = 0.45) -> list[dict]:
        h, w = frame_bgr.shape[:2]
        sz = self.input_size
        scale = min(sz / float(w), sz / float(h))
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(frame_bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((sz, sz, 3), 114, dtype=np.uint8)
        canvas[:nh, :nw] = resized
        blob = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        blob = np.transpose(blob, (2, 0, 1))[None, ...]

        out = self.compiled([blob])[self.output_layer]
        arr = np.squeeze(out)
        if arr.ndim != 2:
            return []
        if arr.shape[0] < arr.shape[1] and arr.shape[0] <= 128:
            arr = arr.T
        if arr.shape[1] < 5:
            return []

        boxes_xywh = []
        scores = []
        for row in arr:
            score = float(np.max(row[4:]))
            if score < conf_thr:
                continue
            cx, cy, bw, bh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
            x1 = max(0.0, (cx - bw / 2.0) / scale)
            y1 = max(0.0, (cy - bh / 2.0) / scale)
            rw = min(w - x1, bw / scale)
            rh = min(h - y1, bh / scale)
            if rw < 8 or rh < 8:
                continue
            boxes_xywh.append([int(x1), int(y1), int(rw), int(rh)])
            scores.append(score)
        if not boxes_xywh:
            return []
        idxs = cv2.dnn.NMSBoxes(boxes_xywh, scores, conf_thr, iou_thr)
        out_boxes: list[dict] = []
        for i in (idxs.flatten() if hasattr(idxs, "flatten") else []):
            bx, by, bw, bh = boxes_xywh[int(i)]
            out_boxes.append(
                {
                    "x": bx,
                    "y": by,
                    "w": bw,
                    "h": bh,
                    "cx": bx + bw // 2,
                    "cy": by + bh // 2,
                    "score": round(scores[int(i)], 3),
                    "src": "ov_yolo",
                }
            )
        return out_boxes


def detect_icons_opencv(
    frame_bgr: np.ndarray,
    min_px: int = 12,
    max_px: int = 96,
    max_icons: int = 60,
) -> list[dict]:
    """Zero-dependency fast morphological detector for textless icons and compact square buttons."""
    h, w = frame_bgr.shape[:2]
    gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
    # Адаптивные контуры работают одинаково в светлой и тёмной теме
    edges = cv2.Canny(gray, 50, 150)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=1)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    cands: list[dict] = []
    for cnt in contours:
        bx, by, bw, bh = cv2.boundingRect(cnt)
        if bw < min_px or bh < min_px or bw > max_px or bh > max_px:
            continue
        aspect = bw / float(max(1, bh))
        if aspect < 0.45 or aspect > 2.4:
            continue
        area_box = float(bw * bh)
        edge_density = float(np.count_nonzero(edges[by : by + bh, bx : bx + bw])) / area_box
        if edge_density < 0.04 or edge_density > 0.72:
            continue
        cands.append(
            {
                "x": int(bx),
                "y": int(by),
                "w": int(bw),
                "h": int(bh),
                "cx": int(bx + bw // 2),
                "cy": int(by + bh // 2),
                "score": round(min(1.0, edge_density * 2.5), 3),
                "src": "icon_cv",
            }
        )

    cands.sort(key=lambda b: b["w"] * b["h"], reverse=True)
    kept: list[dict] = []
    for c in cands:
        cb = (c["x"], c["y"], c["w"], c["h"])
        if any(_iou(cb, (k["x"], k["y"], k["w"], k["h"])) > 0.35 for k in kept):
            continue
        kept.append(c)
        if len(kept) >= max_icons:
            break
    return kept


def detect_icons_bgr(
    frame_bgr: np.ndarray,
    ocr_boxes: list[tuple[int, int, int, int]] | None = None,
    origin: tuple[int, int] = (0, 0),
    max_icons: int = 60,
    ov_detector: OpenVinoIconDetector | None = None,
) -> tuple[list[dict], int]:
    """Detect non-text interactive icon boxes using OpenVINO model (if configured) or fast OpenCV fallback."""
    t0 = time.perf_counter()
    raw = ov_detector.detect(frame_bgr) if ov_detector is not None else detect_icons_opencv(frame_bgr, max_icons=max_icons * 2)
    ox, oy = int(origin[0]), int(origin[1])
    filtered: list[dict] = []
    text_rects = list(ocr_boxes or [])
    for item in raw:
        abs_box = (item["x"] + ox, item["y"] + oy, item["w"], item["h"])
        cx, cy = abs_box[0] + item["w"] // 2, abs_box[1] + item["h"] // 2
        inside_text = False
        for tb in text_rects:
            tx, ty, tw, th = tb
            if _iou(abs_box, tb) > 0.25 or (tx <= cx <= tx + tw and ty <= cy <= ty + th):
                inside_text = True
                break
        if inside_text:
            continue
        filtered.append(
            {
                **item,
                "x": abs_box[0],
                "y": abs_box[1],
                "cx": cx,
                "cy": cy,
            }
        )
        if len(filtered) >= max_icons:
            break
    return filtered, int((time.perf_counter() - t0) * 1000)


def render_som_and_ground(
    frame_bgr: np.ndarray,
    uia_elements: list[dict] | None = None,
    ocr_lines: list[dict] | None = None,
    icon_boxes: list[dict] | None = None,
    origin: tuple[int, int] = (0, 0),
    som_out_path: str | None = None,
    zoom_region: tuple[int, int, int, int] | None = None,
    zoom_out_path: str | None = None,
    dpi: int = 96,
    max_elements: int = 120,
) -> dict:
    """Build 3-layer grounding payload: unified JSON index, edge-offset mini SoM marks (icons only), and optional 1:1/2x ruler zoom."""
    ox, oy = int(origin[0]), int(origin[1])
    unified: list[dict] = []
    eid = 0

    for u in uia_elements or []:
        if len(unified) >= max_elements:
            break
        eid += 1
        unified.append(
            {
                "id": eid,
                "src": "uia",
                "type": u.get("type", ""),
                "text": u.get("name", ""),
                "automation_id": u.get("automation_id", ""),
                "box": [int(u["x"]), int(u["y"]), int(u["w"]), int(u["h"])],
                "cx": int(u["cx"]),
                "cy": int(u["cy"]),
                "patterns": u.get("patterns", []),
            }
        )

    for ln in ocr_lines or []:
        if len(unified) >= max_elements:
            break
        eid += 1
        bx = int(ln.get("x", ln["cx"] - 10))
        by = int(ln.get("y", ln["cy"] - 8))
        bw = int(ln.get("w", 20))
        bh = int(ln.get("h", 16))
        unified.append(
            {
                "id": eid,
                "src": "ocr",
                "type": "Text",
                "text": ln.get("text", ""),
                "box": [bx, by, bw, bh],
                "cx": int(ln["cx"]),
                "cy": int(ln["cy"]),
                "score": ln.get("score", 1.0),
            }
        )

    som_targets: list[dict] = []
    for ic in icon_boxes or []:
        if len(unified) >= max_elements:
            break
        eid += 1
        entry = {
            "id": eid,
            "src": ic.get("src", "icon_cv"),
            "type": "Icon",
            "text": "",
            "box": [int(ic["x"]), int(ic["y"]), int(ic["w"]), int(ic["h"])],
            "cx": int(ic["cx"]),
            "cy": int(ic["cy"]),
            "score": ic.get("score", 0.0),
        }
        unified.append(entry)
        som_targets.append(entry)

    result: dict = {"elements": unified, "count": len(unified), "som_path": None, "zoom_path": None}

    if som_out_path:
        vis = frame_bgr.copy()
        h, w = vis.shape[:2]
        for item in som_targets:
            bx, by, bw, bh = item["box"]
            lx, ly = bx - ox, by - oy
            if lx < 0 or ly < 0 or lx >= w or ly >= h:
                continue
            cv2.rectangle(vis, (lx, ly), (min(w - 1, lx + bw), min(h - 1, ly + bh)), (0, 210, 120), 1)
            label = str(item["id"])
            # Компактная метка выносится за верхне-левый угол, не перекрывая саму мелкую иконку
            badge_w = 8 + 6 * len(label)
            badge_h = 11
            tx = max(0, min(w - badge_w - 1, lx))
            ty = ly - badge_h - 1 if ly >= badge_h + 2 else min(h - badge_h - 1, ly + bh + 1)
            cv2.rectangle(vis, (tx, ty), (tx + badge_w, ty + badge_h), (20, 20, 20), -1)
            cv2.putText(vis, label, (tx + 3, ty + 9), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (120, 255, 180), 1, cv2.LINE_AA)
        ruled = draw_ruler(vis, ox, oy, 1.0, 1.0)
        save_image(som_out_path, ruled, fmt="png")
        result["som_path"] = som_out_path

    if zoom_out_path and zoom_region is not None:
        rx, ry, rw, rh = zoom_region
        crop = frame_bgr[ry : ry + rh, rx : rx + rw]
        scale = 2.0 if dpi <= 110 and rw <= 800 and rh <= 600 else 1.0
        if scale > 1.0:
            crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        inv = 1.0 / scale
        ruled_z = draw_ruler(crop, ox + rx, oy + ry, inv, inv)
        save_image(zoom_out_path, ruled_z, fmt="png")
        result["zoom_path"] = zoom_out_path
        result["zoom_scale"] = scale
        result["zoom_box"] = [ox + rx, oy + ry, rw, rh]

    return result

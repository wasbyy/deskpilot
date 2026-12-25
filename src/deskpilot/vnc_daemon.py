"""Persistent VNC/RFB virtual-display daemon v0.2 (ZRLE, ContinuousUpdates, Fence, bilingual OCR, icon detection, speculative batch, SQLite graph)."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from deskpilot.core.icon_detector import (
    OpenVinoIconDetector,
    detect_icons_bgr,
    match_template_resilient,
    render_som_and_ground,
)
from deskpilot.core.key_backend import build_key_backend
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.rfb_client import RfbClient
from deskpilot.core.speculative import run_speculative_batch
from deskpilot.core.state_graph import UIStateGraph, compute_vnc_sig
from deskpilot.core.vision import (
    RouteCache,
    compare_frames_bgr,
    filter_ocr_lines,
    load_image,
    make_diff_crop,
    parse_region,
    save_image,
)

DEFAULT_PORT = 19899
DEFAULT_CACHE_DIR = os.path.join(os.path.expanduser("~"), ".deskpilot", "vnc_cache")


def _safe_name(name: str) -> str:
    if not name or not re.match(r"^[A-Za-z0-9_.\-]+$", name):
        raise ValueError(f"Invalid icon/route name: {name!r}")
    return name


def _maybe_load_icon_detector(cache_dir: str) -> OpenVinoIconDetector | None:
    model_path = os.environ.get("DESKPILOT_ICON_MODEL", "").strip()
    if not model_path:
        default_p = os.path.join(os.path.expanduser("~"), ".deskpilot", "models", "icon_detect.onnx")
        if os.path.exists(default_p):
            model_path = default_p
    if not model_path or not os.path.exists(model_path):
        return None
    try:
        return OpenVinoIconDetector(model_path, cache_dir=os.path.join(cache_dir, "ov_cache"))
    except Exception:
        return None


class VncState:
    def __init__(self, cache_dir: str, vnc_host: str, vnc_port: int, key_backend: str = "rfb"):
        self.cache_dir = cache_dir
        self.icons_dir = os.path.join(cache_dir, "icons")
        self.routes_file = os.path.join(cache_dir, "routes.json")
        self.graph_file = os.path.join(cache_dir, "state_graph.db")
        os.makedirs(self.cache_dir, exist_ok=True)
        os.makedirs(self.icons_dir, exist_ok=True)
        self.start_ts = time.time()
        self.rfb = RfbClient(vnc_host, vnc_port, poll_interval=0.03)
        self.rfb.start()
        self.keys = build_key_backend(self.rfb, mode=key_backend)
        self.ocr = OcrWorker(self.cache_dir)
        self.routes = RouteCache(self.routes_file)
        self.graph = UIStateGraph(self.graph_file)
        self.ov_detector = _maybe_load_icon_detector(self.cache_dir)
        self.lock = threading.Lock()
        self.prev_frames: dict = {}
        self.prev_ocr: dict = {}
        self.prev_seq: dict = {}
        self.prev_resize_seq: dict = {}
        self.server: ThreadingHTTPServer | None = None

    def get_frame(self):
        frame, w, h, seq, rseq = self.rfb.get_frame()
        if frame is None or w <= 0 or h <= 0:
            raise RuntimeError(f"RFB framebuffer not ready on {self.rfb.host}:{self.rfb.port}")
        return frame, w, h, seq, rseq

    def op_health(self) -> dict:
        meta = self.rfb.get_meta()
        return {
            "ok": True,
            "version": "0.2.0",
            "pid": os.getpid(),
            "vnc_host": self.rfb.host,
            "vnc_port": self.rfb.port,
            "rfb_connected": meta["connected"],
            "width": meta["width"],
            "height": meta["height"],
            "frame_seq": meta["frame_seq"],
            "resize_seq": meta["resize_seq"],
            "last_encoding": meta["last_encoding"],
            "bytes_received": meta["bytes_received"],
            "continuous_active": meta["continuous_active"],
            "fence_supported": meta["fence_supported"],
            "ocr_backend": self.ocr.active_backend,
            "icon_detector": "openvino" if self.ov_detector is not None else "opencv",
            "last_error": meta["last_error"],
            "uptime_sec": round(time.time() - self.start_ts, 1),
        }

    def op_screenshot(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, w, h, _, _ = self.get_frame()
        reg = parse_region(body.get("region", ""), w, h)
        if reg:
            rx, ry, rw, rh = reg
            frame = frame[ry : ry + rh, rx : rx + rw]
            w, h = rw, rh
        out = body.get("out") or os.path.join(self.cache_dir, "screen.png")
        save_image(out, frame, fmt=body.get("fmt"))
        return {"ok": True, "path": out, "width": w, "height": h, "ms": int((time.perf_counter() - t0) * 1000)}

    def op_ocr(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, w, h, seq, rseq = self.get_frame()
        reg = parse_region(body.get("region", ""), w, h)
        cache_key = body.get("cache_key") or "vnc"
        incremental = bool(body.get("incremental", True)) and reg is None
        with self.lock:
            prev_lines = self.prev_ocr.get(cache_key)
            prev_frame = self.prev_frames.get(cache_key)
            prev_seq = self.prev_seq.get(cache_key, -1)
            prev_rseq = self.prev_resize_seq.get(cache_key, -1)
        if incremental and prev_rseq == rseq and prev_lines is not None and prev_seq >= 0:
            _, union_rect, cur_seq = self.rfb.get_dirty_since(prev_seq)
            res = self.ocr.recognize_incremental(
                frame,
                prev_frame,
                prev_lines,
                origin=(0, 0),
                lang=body.get("lang") or "en",
                dpi=96,
                dirty_rect_hint=union_rect if union_rect is not None else (0, 0, 0, 0) if cur_seq == prev_seq else None,
            )
        else:
            res = self.ocr.recognize_bgr(frame, region=reg, origin=(0, 0), lang=body.get("lang") or "en", dpi=96)
        if not res["ok"]:
            return res
        with self.lock:
            self.prev_ocr[cache_key] = res["lines"]
            if reg is None:
                self.prev_frames[cache_key] = frame
                self.prev_seq[cache_key] = seq
                self.prev_resize_seq[cache_key] = rseq
        shown, total = filter_ocr_lines(
            res["lines"],
            find_re=body.get("find") or "",
            diff_only=bool(body.get("diff_only", False)),
            prev_lines=prev_lines,
            max_lines=int(body.get("max_lines", 120)),
        )
        return {
            "ok": True,
            "lines": shown,
            "total": total,
            "width": reg[2] if reg else w,
            "height": reg[3] if reg else h,
            "backend": res.get("backend", self.ocr.active_backend),
            "incremental": bool(res.get("incremental", False)),
            "ms": int((time.perf_counter() - t0) * 1000),
            "engine_ms": res.get("engine_ms", 0),
        }

    def op_ground(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, w, h, _, _ = self.get_frame()
        reg = parse_region(body.get("region", ""), w, h)
        origin = (0, 0)
        view = frame
        if reg:
            rx, ry, rw, rh = reg
            view = frame[ry : ry + rh, rx : rx + rw]
            origin = (rx, ry)
        ocr_res = self.ocr.recognize_bgr(view, region=None, origin=origin, lang=body.get("lang") or "en", dpi=96)
        ocr_lines = ocr_res.get("lines") or []
        ocr_boxes = [
            (int(ln["x"]), int(ln["y"]), int(ln["w"]), int(ln["h"]))
            for ln in ocr_lines
            if "x" in ln and len(ln.get("text", "").strip()) >= 2
        ]
        icons, icon_ms = detect_icons_bgr(view, ocr_boxes=ocr_boxes, origin=origin, ov_detector=self.ov_detector)
        som_out = body.get("som_out") or (os.path.join(self.cache_dir, "ground_som.png") if body.get("with_som", False) else None)
        zoom_reg = parse_region(body.get("zoom_region", ""), view.shape[1], view.shape[0])
        zoom_out = os.path.join(self.cache_dir, "ground_zoom.png") if zoom_reg else None
        payload = render_som_and_ground(
            view,
            ocr_lines=ocr_lines,
            icon_boxes=icons,
            origin=origin,
            som_out_path=som_out,
            zoom_region=zoom_reg,
            zoom_out_path=zoom_out,
            dpi=96,
            max_elements=int(body.get("max_elements", 120)),
        )
        sig = compute_vnc_sig(frame, ocr_lines=ocr_lines)
        return {
            "ok": True,
            **payload,
            "state_sig": sig["sig"],
            "sensitive": sig["sensitive"],
            "ocr_backend": ocr_res.get("backend", self.ocr.active_backend),
            "icon_ms": icon_ms,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def op_diff_crop(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, w, h, _, rseq = self.get_frame()
        cache_key = body.get("cache_key") or "vnc"
        out = body.get("out") or os.path.join(self.cache_dir, f"diff_{cache_key}.png")
        ignore_bottom = int(body.get("ignore_bottom_px", 48))
        with self.lock:
            prev = self.prev_frames.get(cache_key)
            if self.prev_resize_seq.get(cache_key) != rseq:
                prev = None
            res = make_diff_crop(prev, frame, out, abs_origin=(0, 0), ignore_bottom_px=ignore_bottom, fmt=body.get("fmt"))
            self.prev_frames[cache_key] = frame
            self.prev_resize_seq[cache_key] = rseq
        res["ok"] = True
        res["width"] = w
        res["height"] = h
        res["ms"] = int((time.perf_counter() - t0) * 1000)
        return res

    def op_wait_stable(self, body: dict) -> dict:
        t0 = time.perf_counter()
        stable_sec = float(body.get("stable_sec", 0.45))
        timeout_sec = float(body.get("timeout_sec", 30))
        ignore_bottom = int(body.get("ignore_bottom_px", 48))
        cache_key = body.get("cache_key") or "vnc"
        reg_str = body.get("region") or ""
        skip_ocr = bool(body.get("skip_ocr", False))

        last_frame, w, h, last_seq, rseq = self.get_frame()
        reg = parse_region(reg_str, w, h)
        stable_since = None
        deadline = time.perf_counter() + timeout_sec
        changes_seen = 0
        while time.perf_counter() < deadline:
            time.sleep(0.08)
            rects, union_rect, cur_seq = self.rfb.get_dirty_since(last_seq)
            if cur_seq != last_seq and rects:
                relevant = True
                if reg and union_rect:
                    rx, ry, rw, rh = reg
                    ux, uy, uw, uh = union_rect
                    relevant = not (ux + uw <= rx or rx + rw <= ux or uy + uh <= ry or ry + rh <= uy)
                elif ignore_bottom > 0 and union_rect:
                    relevant = union_rect[1] < max(1, h - ignore_bottom)
                last_seq = cur_seq
                if relevant:
                    changes_seen += 1
                    stable_since = None
                    continue
            if stable_since is None:
                stable_since = time.perf_counter()
            if time.perf_counter() - stable_since >= stable_sec:
                break

        last_frame, w, h, last_seq, rseq = self.get_frame()
        with self.lock:
            self.prev_frames[cache_key] = last_frame
            self.prev_seq[cache_key] = last_seq
            self.prev_resize_seq[cache_key] = rseq

        status = "STABLE" if stable_since is not None else "TIMEOUT"
        lines_out, total = [], 0
        if not skip_ocr:
            ocr_res = self.ocr.recognize_bgr(last_frame, region=reg, origin=(0, 0), lang=body.get("lang") or "en", dpi=96)
            if ocr_res["ok"]:
                with self.lock:
                    prev_lines = self.prev_ocr.get(cache_key)
                    self.prev_ocr[cache_key] = ocr_res["lines"]
                lines_out, total = filter_ocr_lines(
                    ocr_res["lines"],
                    find_re=body.get("find") or "",
                    diff_only=bool(body.get("diff_only", False)),
                    prev_lines=prev_lines,
                    max_lines=int(body.get("max_lines", 120)),
                )
        return {
            "ok": True,
            "status": status,
            "changes_seen": changes_seen,
            "lines": lines_out,
            "total": total,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def op_wait_text(self, body: dict) -> dict:
        t0 = time.perf_counter()
        find_re = body.get("find") or ""
        if not find_re:
            return {"ok": False, "error": "Specify find regex"}
        timeout_sec = float(body.get("timeout_sec", 30))
        poll_ms = max(80, int(body.get("poll_ms", 180)))
        reg_str = body.get("region") or ""
        cache_key = body.get("cache_key") or "vnc"
        deadline = time.perf_counter() + timeout_sec
        last_seq = -1
        last_view = None
        checks = 0
        while True:
            frame, w, h, seq, rseq = self.get_frame()
            reg = parse_region(reg_str, w, h)
            view = frame[reg[1] : reg[1] + reg[3], reg[0] : reg[0] + reg[2]] if reg else frame
            should_ocr = seq != last_seq or last_view is None
            if should_ocr and last_view is not None and last_view.shape == view.shape:
                dr = compare_frames_bgr(last_view, view, ignore_bottom_px=0, step=3, threshold=32)
                should_ocr = dr["changed_samples"] >= 15
            if should_ocr:
                last_seq = seq
                last_view = view
                checks += 1
                res = self.ocr.recognize_bgr(frame, region=reg, origin=(0, 0), lang=body.get("lang") or "en", dpi=96)
                if res["ok"]:
                    matches, total = filter_ocr_lines(res["lines"], find_re=find_re, max_lines=50)
                    if total > 0:
                        with self.lock:
                            self.prev_frames[cache_key] = frame
                            self.prev_seq[cache_key] = seq
                            self.prev_resize_seq[cache_key] = rseq
                            self.prev_ocr[cache_key] = res["lines"]
                        return {
                            "ok": True,
                            "found": True,
                            "matches": matches,
                            "total": total,
                            "checks": checks,
                            "ms": int((time.perf_counter() - t0) * 1000),
                        }
            if time.perf_counter() >= deadline:
                return {
                    "ok": False,
                    "found": False,
                    "error": f"Text not found within {timeout_sec}s: {find_re}",
                    "checks": checks,
                    "ms": int((time.perf_counter() - t0) * 1000),
                }
            time.sleep(poll_ms / 1000.0)

    def op_click(self, body: dict) -> dict:
        t0 = time.perf_counter()
        x, y = int(body.get("x", -1)), int(body.get("y", -1))
        button = int(body.get("button", 1))
        double = bool(body.get("double", False))
        if x < 0 or y < 0:
            return {"ok": False, "error": "Specify x and y >= 0"}
        if body.get("dry_run", False):
            _, w, h, _, _ = self.get_frame()
            if x >= w or y >= h:
                return {"ok": False, "error": f"Coordinates ({x},{y}) out of bounds {w}x{h}"}
            return {"ok": True, "dry_run": True, "x": x, "y": y, "button": button, "double": double, "ms": 0}
        self.rfb.pointer_click(x, y, button=button, double=double)
        if body.get("sync_fence", False):
            self.rfb.sync_fence(timeout=0.35)
        return {"ok": True, "x": x, "y": y, "button": button, "double": double, "via": "rfb", "ms": int((time.perf_counter() - t0) * 1000)}

    def op_move(self, body: dict) -> dict:
        x, y = int(body.get("x", -1)), int(body.get("y", -1))
        if x < 0 or y < 0:
            return {"ok": False, "error": "Specify x and y >= 0"}
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "x": x, "y": y}
        self.rfb.pointer_move(x, y)
        return {"ok": True, "x": x, "y": y, "via": "rfb"}

    def op_scroll(self, body: dict) -> dict:
        x, y, delta = body.get("x", -1), body.get("y", -1), int(body.get("delta", 0))
        if delta == 0:
            return {"ok": False, "error": "Specify non-zero delta"}
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "x": x, "y": y, "delta": delta}
        self.rfb.pointer_scroll(x, y, delta)
        return {"ok": True, "x": x, "y": y, "delta": delta, "via": "rfb"}

    def op_key(self, body: dict) -> dict:
        text = str(body.get("text") or body.get("ascii_text") or "")
        sequence = str(body.get("sequence") or "")
        hold_ms = int(body.get("hold_ms", 30))
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "text_len": len(text), "sequence": sequence}
        res = self.keys.send_key(text=text, sequence=sequence, hold_ms=hold_ms)
        if body.get("sync_fence", False):
            res["fence_ok"] = self.rfb.sync_fence(timeout=0.35)
        return res

    def op_clipboard(self, body: dict) -> dict:
        op = str(body.get("op") or "get").lower()
        if op == "set":
            ok = self.rfb.send_clipboard_text(str(body.get("text") or ""))
            return {"ok": ok, "via": "rfb_cut_text" if ok else "non_latin1_unsupported"}
        return {"ok": True, "text": self.rfb.server_clipboard, "encoding": "iso-8859-1"}

    def op_click_text(self, body: dict) -> dict:
        t0 = time.perf_counter()
        find_re = body.get("find") or ""
        if not find_re:
            return {"ok": False, "error": "Specify find regex"}
        frame, w, h, _, _ = self.get_frame()
        reg = parse_region(body.get("region", ""), w, h)
        res = self.ocr.recognize_bgr(frame, region=reg, origin=(0, 0), lang=body.get("lang") or "en", dpi=96)
        if not res["ok"]:
            return res
        matches, total = filter_ocr_lines(res["lines"], find_re=find_re, max_lines=50)
        if total == 0:
            return {"ok": False, "error": f"Text not found: {find_re}", "ms": int((time.perf_counter() - t0) * 1000)}
        idx = int(body.get("index", 0))
        if idx < 0 or idx >= len(matches):
            return {"ok": False, "error": f"Index {idx} out of range (matches={len(matches)})"}
        target = matches[idx]
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "target": target, "total": total, "ms": int((time.perf_counter() - t0) * 1000)}
        self.rfb.pointer_click(target["cx"], target["cy"], button=int(body.get("button", 1)), double=bool(body.get("double", False)))
        return {"ok": True, "target": target, "total": total, "via": "rfb", "ms": int((time.perf_counter() - t0) * 1000)}

    def op_icon_save(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        frame, w, h, _, _ = self.get_frame()
        reg = parse_region(body.get("region", ""), w, h)
        if not reg:
            return {"ok": False, "error": "Specify region x,y,w,h"}
        rx, ry, rw, rh = reg
        crop = frame[ry : ry + rh, rx : rx + rw]
        path = os.path.join(self.icons_dir, f"{name}.png")
        save_image(path, crop, fmt="png")
        return {"ok": True, "name": name, "path": path, "width": rw, "height": rh}

    def _find_icon(self, frame, name: str, region_str: str = "", threshold: float = 0.85, multiscale: bool = True):
        _safe_name(name)
        path = os.path.join(self.icons_dir, f"{name}.png")
        if not os.path.exists(path):
            raise FileNotFoundError(f"Icon template not found: {path}")
        tmpl = load_image(path)
        h, w = frame.shape[:2]
        reg = parse_region(region_str, w, h)
        return match_template_resilient(frame, tmpl, region=reg, origin=(0, 0), threshold=threshold, multiscale=multiscale, edge_fallback=True)

    def op_icon_find(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, _, _, _, _ = self.get_frame()
        matches = self._find_icon(
            frame,
            body.get("name", ""),
            body.get("region", ""),
            float(body.get("threshold", 0.85)),
            bool(body.get("multiscale", True)),
        )
        return {"ok": len(matches) > 0, "matches": matches, "ms": int((time.perf_counter() - t0) * 1000)}

    def op_icon_click(self, body: dict) -> dict:
        t0 = time.perf_counter()
        frame, _, _, _, _ = self.get_frame()
        matches = self._find_icon(
            frame,
            body.get("name", ""),
            body.get("region", ""),
            float(body.get("threshold", 0.85)),
            bool(body.get("multiscale", True)),
        )
        if not matches:
            return {"ok": False, "error": f"Icon not found: {body.get('name')}", "ms": int((time.perf_counter() - t0) * 1000)}
        idx = int(body.get("index", 0))
        if idx < 0 or idx >= len(matches):
            return {"ok": False, "error": f"Index {idx} out of range (matches={len(matches)})"}
        target = matches[idx]
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "target": target, "ms": int((time.perf_counter() - t0) * 1000)}
        self.rfb.pointer_click(target["cx"], target["cy"], button=int(body.get("button", 1)), double=bool(body.get("double", False)))
        return {"ok": True, "target": target, "via": "rfb", "ms": int((time.perf_counter() - t0) * 1000)}

    def op_route_save(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        entry = dict(body.get("route") or {})
        frame, w, h, _, _ = self.get_frame()
        sig = compute_vnc_sig(frame)
        norm_xy = None
        if "last_xy" in entry and isinstance(entry["last_xy"], list) and len(entry["last_xy"]) == 2 and w > 0 and h > 0:
            x, y = entry["last_xy"]
            norm_xy = [round(x / float(w), 5), round(y / float(h), 5)]
            entry["norm_xy"] = norm_xy
            entry["ref_size"] = [w, h]
        saved = self.routes.save(name, entry)
        cached = self.graph.save_edge(
            name=name,
            from_sig=sig["sig"],
            selector={k: v for k, v in entry.items() if k in ("icon", "text_regex", "region", "lang", "threshold", "button", "double")},
            anchor=entry.get("anchor"),
            norm_xy=norm_xy,
            ref_size=[w, h],
            sensitive=sig["sensitive"],
        )
        return {"ok": True, "name": name, "route": saved, "graph_cached": cached, "state_sig": sig["sig"]}

    def op_route_run(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        route = self.routes.get(name)
        if not route:
            return {"ok": False, "error": f"Route not found: {name}"}
        dry_run = bool(body.get("dry_run", False))
        if route.get("steps"):
            return self.op_batch({"steps": route["steps"], "stop_on_error": True, "dry_run": dry_run})

        edge = self.graph.get_edge(name)
        if edge and edge["status"] == "STALE" and not body.get("ignore_stale", False):
            return {"ok": False, "code": "ROUTE_STALE", "error": f"Route '{name}' is quarantined as STALE"}

        frame, w, h, _, _ = self.get_frame()
        reg_str = route.get("region") or ""
        target = None
        strategy = None
        if route.get("icon"):
            try:
                m = self._find_icon(frame, route["icon"], reg_str, float(route.get("threshold", 0.85)))
                if m:
                    target = (m[0]["cx"], m[0]["cy"])
                    strategy = f"icon:{m[0].get('match_mode', 'exact')}"
            except FileNotFoundError:
                pass
        if target is None and route.get("text_regex"):
            reg = parse_region(reg_str, w, h)
            res = self.ocr.recognize_bgr(frame, region=reg, origin=(0, 0), lang=route.get("lang") or "en", dpi=96)
            if res["ok"]:
                m, _ = filter_ocr_lines(res["lines"], find_re=route["text_regex"], max_lines=10)
                if m:
                    target = (m[0]["cx"], m[0]["cy"])
                    strategy = "ocr"
        if target is None and route.get("norm_xy") and len(route["norm_xy"]) == 2:
            nx, ny = route["norm_xy"]
            target = (max(0, min(w - 1, int(round(nx * w)))), max(0, min(h - 1, int(round(ny * h)))))
            strategy = "norm_xy"
        if target is None and route.get("last_xy") and len(route["last_xy"]) == 2:
            lx, ly = route["last_xy"]
            target = (max(0, min(w - 1, int(lx))), max(0, min(h - 1, int(ly))))
            strategy = "last_xy"

        if target is None:
            self.graph.record_edge_outcome(name, False)
            return {"ok": False, "error": f"Route target '{name}' not resolved"}
        if dry_run:
            return {"ok": True, "dry_run": True, "name": name, "strategy": strategy, "x": target[0], "y": target[1]}
        self.rfb.pointer_click(target[0], target[1], button=int(route.get("button", 1)), double=bool(route.get("double", False)))
        self.routes.update_xy(name, target[0], target[1], ref_rect=(0, 0, w, h))
        self.graph.record_edge_outcome(name, True)
        return {"ok": True, "name": name, "strategy": strategy, "x": target[0], "y": target[1], "via": "rfb"}

    def _exec_single_step(self, action: str, step: dict, step_dry: bool) -> dict:
        if action == "sleep":
            if step.get("ms") is not None:
                ms = int(step["ms"])
            elif step.get("seconds") is not None:
                ms = int(round(float(step["seconds"]) * 1000))
            elif step.get("sec") is not None:
                ms = int(round(float(step["sec"]) * 1000))
            else:
                ms = 100
            if not step_dry:
                time.sleep(max(0, ms) / 1000.0)
            return {"ok": True, "slept_ms": ms, "dry_run": step_dry}
        if action == "click":
            return self.op_click({**step, "dry_run": step_dry})
        if action == "move":
            return self.op_move({**step, "dry_run": step_dry})
        if action == "scroll":
            return self.op_scroll({**step, "dry_run": step_dry})
        if action in ("key", "type"):
            return self.op_key({**step, "dry_run": step_dry})
        if action == "ocr":
            return self.op_ocr(step)
        if action == "ground":
            return self.op_ground(step)
        if action == "diff_crop":
            return self.op_diff_crop(step)
        if action == "screenshot":
            return self.op_screenshot(step)
        if action == "wait_stable":
            return self.op_wait_stable(step)
        if action in ("wait_text", "expect_text"):
            req = dict(step)
            if action == "expect_text" and "timeout_sec" not in req:
                req["timeout_sec"] = 0.1
            return self.op_wait_text(req)
        if action == "click_text":
            return self.op_click_text({**step, "dry_run": step_dry})
        if action in ("find_icon", "expect_icon"):
            return self.op_icon_find(step)
        if action == "click_icon":
            return self.op_icon_click({**step, "dry_run": step_dry})
        if action == "route_run":
            return self.op_route_run({**step, "dry_run": step_dry})
        return {"ok": False, "error": f"Unknown batch action: {action}"}

    def op_batch(self, body: dict | list | str) -> dict:
        if isinstance(body, str):
            body = json.loads(body)
        if isinstance(body, list):
            body = {"steps": body}
        if not isinstance(body, dict):
            return {"ok": False, "error": "Invalid batch payload: expected JSON object or array of steps"}
        raw_steps = body.get("steps") or []
        if isinstance(raw_steps, dict):
            raw_steps = [raw_steps]

        def _cap():
            frame, _, _, _, _ = self.get_frame()
            return frame, (0, 0), 48

        def _ocr_fn(img, reg, origin, lang: str = ""):
            return self.ocr.recognize_bgr(img, region=reg, origin=origin, lang=lang or "en", dpi=96)

        def _env():
            meta = self.rfb.get_meta()
            return {"display": "vnc", "width": meta["width"], "height": meta["height"], "last_encoding": meta["last_encoding"]}

        return run_speculative_batch(
            steps=raw_steps,
            execute_step=self._exec_single_step,
            capture_frame=_cap,
            ocr_fn=_ocr_fn,
            check_interrupt=None,
            check_modal=None,
            get_env=_env,
            get_win_title=None,
            check_uia=None,
            get_clipboard=lambda: self.rfb.server_clipboard,
            get_state_sig=lambda f: compute_vnc_sig(f)["sig"],
            get_cursor_xy=None,
            cache_dir=self.cache_dir,
            state_graph=self.graph,
            stop_on_error=bool(body.get("stop_on_error", True)),
            global_dry=bool(body.get("dry_run", False)),
            abort_on_jump=bool(body.get("abort_on_screen_jump") or body.get("abort_on_unexpected_change") or False),
            jump_threshold=float(body.get("jump_threshold", 0.20)),
        )

    def op_graph_wal(self, body: dict) -> dict:
        return {"ok": True, "entries": self.graph.list_wal(body.get("batch_id"), int(body.get("limit", 50)))}

    def close(self) -> None:
        self.rfb.stop()
        if self.keys is not self.rfb and hasattr(self.keys, "close"):
            self.keys.close()
        self.ocr.close()
        self.graph.close()


def _make_handler(state: VncState, token: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            return

        def _send_json(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            return hmac.compare_digest(self.headers.get("X-Token", ""), token)

        def _read_body(self) -> dict:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self):
            if not self._check_auth():
                return self._send_json(403, {"ok": False, "error": "forbidden"})
            if self.path == "/health":
                return self._send_json(200, state.op_health())
            return self._send_json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            if not self._check_auth():
                return self._send_json(403, {"ok": False, "error": "forbidden"})
            try:
                body = self._read_body()
                if self.path == "/shutdown":
                    self._send_json(200, {"ok": True, "stopping": True})
                    assert state.server is not None
                    threading.Thread(target=state.server.shutdown, daemon=True).start()
                    return
                routes = {
                    "/screenshot": state.op_screenshot,
                    "/ocr": state.op_ocr,
                    "/ground": state.op_ground,
                    "/diff-crop": state.op_diff_crop,
                    "/wait-stable": state.op_wait_stable,
                    "/wait-text": state.op_wait_text,
                    "/click": state.op_click,
                    "/move": state.op_move,
                    "/scroll": state.op_scroll,
                    "/key": state.op_key,
                    "/clipboard": state.op_clipboard,
                    "/click-text": state.op_click_text,
                    "/icon/save": state.op_icon_save,
                    "/icon/find": state.op_icon_find,
                    "/icon/click": state.op_icon_click,
                    "/route/save": state.op_route_save,
                    "/route/run": state.op_route_run,
                    "/batch": state.op_batch,
                    "/graph/wal": state.op_graph_wal,
                }
                fn = routes.get(self.path)
                if fn is None:
                    return self._send_json(404, {"ok": False, "error": f"unknown endpoint: {self.path}"})
                return self._send_json(200, fn(body))
            except Exception as exc:
                return self._send_json(500, {"ok": False, "error": str(exc)})

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="DeskPilot VNC/RFB Virtual Display Daemon")
    parser.add_argument("--port", type=int, default=int(os.environ.get("DESKPILOT_VNC_DAEMON_PORT", DEFAULT_PORT)))
    parser.add_argument("--vnc-host", default=os.environ.get("DESKPILOT_VNC_HOST", "127.0.0.1"))
    parser.add_argument("--vnc-port", type=int, default=int(os.environ.get("DESKPILOT_VNC_PORT", 5999)))
    parser.add_argument("--key-backend", default=os.environ.get("DESKPILOT_VNC_KEY_BACKEND", "rfb"))
    parser.add_argument("--cache-dir", default=os.environ.get("DESKPILOT_VNC_CACHE_DIR", DEFAULT_CACHE_DIR))
    args = parser.parse_args(argv)

    os.makedirs(args.cache_dir, exist_ok=True)
    token = secrets.token_hex(24)
    pid_file = os.path.join(args.cache_dir, "daemon.pid")
    token_file = os.path.join(args.cache_dir, "daemon.token")
    with open(token_file, "w", encoding="ascii") as f:
        f.write(token)
    with open(pid_file, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))

    state = VncState(args.cache_dir, args.vnc_host, args.vnc_port, key_backend=args.key_backend)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _make_handler(state, token))
    state.server = server
    try:
        server.serve_forever()
    finally:
        state.close()
        try:
            os.remove(pid_file)
        except OSError:
            pass


if __name__ == "__main__":
    main()

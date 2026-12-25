"""Persistent Windows multi-monitor daemon (Monitor Fence, Human-Interrupt Guard, UIA, OCR, batch)."""

from __future__ import annotations

import argparse
import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from deskpilot.core import win_capture, win_input
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.uia_worker import UiaWorker
from deskpilot.core.vision import (
    RouteCache,
    compare_frames_bgr,
    filter_ocr_lines,
    load_image,
    make_diff_crop,
    match_template_bgr,
    parse_region,
    save_image,
)

DEFAULT_PORT = 19890
DEFAULT_CACHE_DIR = os.path.join(os.path.expanduser("~"), ".deskpilot", "desktop_cache")


def _safe_name(name: str) -> str:
    if not name or not re.match(r"^[A-Za-z0-9_.\-]+$", name):
        raise ValueError(f"Invalid icon/route name: {name!r}")
    return name


class DesktopState:
    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir
        self.icons_dir = os.path.join(cache_dir, "icons")
        self.routes_file = os.path.join(cache_dir, "routes.json")
        os.makedirs(self.cache_dir, exist_ok=True)
        os.makedirs(self.icons_dir, exist_ok=True)
        self.start_ts = time.time()
        self.uia = UiaWorker()
        self.ocr = OcrWorker(self.cache_dir)
        self.routes = RouteCache(self.routes_file)
        self.lock = threading.Lock()
        self.prev_frames: dict = {}
        self.prev_ocr: dict = {}
        # Scope can be a single monitor alias (left/center/right/primary) or "all"
        self.scope = {
            "display": "primary",
            "respect_user": True,
            "restore_cursor": False,
            "interrupt_px": 80,
        }
        self.server: ThreadingHTTPServer | None = None

    def _get_mon(self, display_override: str | None = None):
        spec = display_override if display_override else self.scope["display"]
        screens = win_capture.list_screens()
        return win_capture.resolve_display(spec, screens=screens), screens

    def _fence_point(self, x: int, y: int, mon: dict, allow_cross: bool = False) -> dict | None:
        if allow_cross or mon.get("is_all"):
            return None
        if not win_capture.point_in_monitor(x, y, mon):
            return {
                "ok": False,
                "code": "OUT_OF_MONITOR_SCOPE",
                "error": (
                    f"Point ({x},{y}) is outside scoped monitor '{mon['alias']}' "
                    f"({mon['x']},{mon['y']},{mon['w']}x{mon['h']})"
                ),
            }
        return None

    def _wait_if_user_active_elsewhere(self, mon: dict, max_wait_ms: int = 1500) -> None:
        if not self.scope.get("respect_user", True) or mon.get("is_all"):
            return
        deadline = time.perf_counter() + (max_wait_ms / 1000.0)
        while time.perf_counter() < deadline:
            cx, cy = win_input.get_cursor_pos()
            if win_capture.point_in_monitor(cx, cy, mon):
                return
            if win_input.get_user_idle_ms() >= 400:
                return
            time.sleep(0.08)

    def _check_user_interrupt(self, expected_xy: tuple[int, int] | None) -> dict | None:
        if expected_xy is None:
            return None
        ax, ay = expected_xy
        cx, cy = win_input.get_cursor_pos()
        dist = math.hypot(cx - ax, cy - ay)
        limit = int(self.scope.get("interrupt_px", 80))
        if dist > limit:
            return {
                "ok": False,
                "code": "USER_INTERRUPTED",
                "error": f"User moved mouse from ({ax},{ay}) to ({cx},{cy}) (dist={int(dist)}px > {limit}px)",
            }
        return None

    def op_health(self) -> dict:
        screens = win_capture.list_screens()
        mon = win_capture.resolve_display(self.scope["display"], screens=screens)
        return {
            "ok": True,
            "pid": os.getpid(),
            "scope": {**self.scope, "resolved_alias": mon["alias"], "rect": [mon["x"], mon["y"], mon["w"], mon["h"]]},
            "screens_count": len(screens),
            "uptime_sec": round(time.time() - self.start_ts, 1),
        }

    def op_scope_get(self) -> dict:
        mon, screens = self._get_mon()
        return {
            "ok": True,
            "scope": {**self.scope, "resolved_alias": mon["alias"], "rect": [mon["x"], mon["y"], mon["w"], mon["h"]]},
            "screens": screens,
        }

    def op_scope_set(self, body: dict) -> dict:
        if body.get("display"):
            self._get_mon(str(body["display"]))
            self.scope["display"] = str(body["display"]).lower()
        if "respect_user" in body:
            self.scope["respect_user"] = bool(body["respect_user"])
        if "restore_cursor" in body:
            self.scope["restore_cursor"] = bool(body["restore_cursor"])
        if "interrupt_px" in body:
            self.scope["interrupt_px"] = max(20, int(body["interrupt_px"]))
        mon, _ = self._get_mon()
        return {
            "ok": True,
            "scope": {**self.scope, "resolved_alias": mon["alias"], "rect": [mon["x"], mon["y"], mon["w"], mon["h"]]},
        }

    def op_screens(self, _body=None) -> dict:
        return {"ok": True, "screens": win_capture.list_screens(), "virtual": win_capture.virtual_screen_rect()}

    def op_windows(self, body: dict) -> dict:
        all_mon = bool(body.get("all_monitors", False))
        mon, screens = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        res = self.uia.call("windows", monitor_rect=mon_rect, window_regex=body.get("window") or "")
        if not res.get("ok"):
            return res
        wins = res.get("windows") or []
        if isinstance(wins, dict):
            wins = [wins]
        for w in wins:
            if w.get("cx") is not None and w.get("cy") is not None:
                w["monitor"] = win_capture.monitor_alias_for_point(w["cx"], w["cy"], screens=screens)
            else:
                w["monitor"] = "minimized"
        return {
            "ok": True,
            "windows": wins,
            "count": len(wins),
            "scope_display": "all" if mon_rect is None else mon["alias"],
            "ms": res.get("ms", 0),
        }

    def op_focus(self, body: dict) -> dict:
        all_mon = bool(body.get("all_monitors", False))
        mon, _ = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        return self.uia.call(
            "focus",
            hwnd=body.get("hwnd", 0),
            window_regex=body.get("window") or "",
            monitor_rect=mon_rect,
            allow_any_monitor=all_mon,
        )

    def op_tree(self, body: dict) -> dict:
        all_mon = bool(body.get("all_monitors", False))
        mon, _ = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        return self.uia.call(
            "tree",
            hwnd=body.get("hwnd", 0),
            window_regex=body.get("window") or "",
            monitor_rect=mon_rect,
            allow_any_monitor=all_mon,
            max_depth=int(body.get("max_depth", 6)),
            max_nodes=int(body.get("max_nodes", 120)),
            timeout_ms=int(body.get("timeout_ms", 800)),
            interactive_only=bool(body.get("interactive_only", True)),
            find_regex=body.get("find") or "",
            control_type=body.get("control_type") or "",
            automation_id=body.get("automation_id") or "",
        )

    def _capture_mon(self, display_override: str | None = None, region_str: str = ""):
        mon, _ = self._get_mon(display_override)
        frame = win_capture.capture_rect_bgr(mon["x"], mon["y"], mon["w"], mon["h"])
        reg = parse_region(region_str, mon["w"], mon["h"])
        if reg:
            rx, ry, rw, rh = reg
            view = frame[ry : ry + rh, rx : rx + rw]
            return view, frame, mon, (mon["x"] + rx, mon["y"] + ry), reg
        return frame, frame, mon, (mon["x"], mon["y"]), None

    def op_screenshot(self, body: dict) -> dict:
        t0 = time.perf_counter()
        view, _, mon, origin, _ = self._capture_mon(body.get("display"), body.get("region", ""))
        out = body.get("out") or os.path.join(self.cache_dir, f"screen_{mon['alias']}.png")
        save_image(out, view, fmt=body.get("fmt"))
        h, w = view.shape[:2]
        return {
            "ok": True,
            "path": out,
            "display": mon["alias"],
            "origin": list(origin),
            "width": w,
            "height": h,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def op_ocr(self, body: dict) -> dict:
        t0 = time.perf_counter()
        view, full, mon, origin, reg = self._capture_mon(body.get("display"), body.get("region", ""))
        cache_key = body.get("cache_key") or mon["alias"]
        lang = body.get("lang") or "en"
        res = self.ocr.recognize_bgr(view, region=None, origin=origin, lang=lang)
        if not res["ok"]:
            return res
        with self.lock:
            prev_lines = self.prev_ocr.get(cache_key)
            self.prev_ocr[cache_key] = res["lines"]
            if reg is None:
                self.prev_frames[cache_key] = full
        shown, total = filter_ocr_lines(
            res["lines"],
            find_re=body.get("find") or "",
            diff_only=bool(body.get("diff_only", False)),
            prev_lines=prev_lines,
            max_lines=int(body.get("max_lines", 120)),
        )
        vh, vw = view.shape[:2]
        return {
            "ok": True,
            "display": mon["alias"],
            "lines": shown,
            "total": total,
            "width": vw,
            "height": vh,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def op_diff_crop(self, body: dict) -> dict:
        t0 = time.perf_counter()
        _, full, mon, _, _ = self._capture_mon(body.get("display"), "")
        cache_key = body.get("cache_key") or mon["alias"]
        out = body.get("out") or os.path.join(self.cache_dir, f"diff_{cache_key}.png")
        ignore_bottom = (
            int(body["ignore_bottom_px"])
            if body.get("ignore_bottom_px") is not None
            else (mon["taskbar_h"] + 6 if mon["taskbar_h"] > 0 else 0)
        )
        with self.lock:
            prev = self.prev_frames.get(cache_key)
            res = make_diff_crop(
                prev, full, out, abs_origin=(mon["x"], mon["y"]), ignore_bottom_px=ignore_bottom, fmt=body.get("fmt")
            )
            self.prev_frames[cache_key] = full
        res["ok"] = True
        res["display"] = mon["alias"]
        res["ms"] = int((time.perf_counter() - t0) * 1000)
        return res

    def op_wait_stable(self, body: dict) -> dict:
        t0 = time.perf_counter()
        stable_sec = float(body.get("stable_sec", 2.0))
        timeout_sec = float(body.get("timeout_sec", 60))
        reg_str = body.get("region") or ""
        lang = body.get("lang") or "en"
        skip_ocr = bool(body.get("skip_ocr", False))

        last_view, last_full, mon, origin, reg = self._capture_mon(body.get("display"), reg_str)
        cache_key = body.get("cache_key") or mon["alias"]
        eff_ignore = 0 if reg else (mon["taskbar_h"] + 6 if mon["taskbar_h"] > 0 else 0)

        stable_since = None
        deadline = time.perf_counter() + timeout_sec
        changes_seen = 0
        while time.perf_counter() < deadline:
            time.sleep(0.25)
            cur_view, cur_full, mon, origin, reg = self._capture_mon(body.get("display"), reg_str)
            dr = compare_frames_bgr(last_view, cur_view, ignore_bottom_px=eff_ignore, step=2, threshold=36)
            last_view, last_full = cur_view, cur_full
            if dr["changed_samples"] < 25:
                if stable_since is None:
                    stable_since = time.perf_counter()
                if time.perf_counter() - stable_since >= stable_sec:
                    break
            else:
                changes_seen += 1
                stable_since = None

        with self.lock:
            self.prev_frames[cache_key] = last_full
        status = "STABLE" if stable_since is not None else "TIMEOUT"
        lines_out, total = [], 0
        if not skip_ocr:
            ocr_res = self.ocr.recognize_bgr(last_view, region=None, origin=origin, lang=lang)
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
            "display": mon["alias"],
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
        poll_ms = max(100, int(body.get("poll_ms", 250)))
        lang = body.get("lang") or "en"
        reg_str = body.get("region") or ""
        deadline = time.perf_counter() + timeout_sec
        last_view = None
        checks = 0
        while True:
            view, _, mon, origin, _ = self._capture_mon(body.get("display"), reg_str)
            should_ocr = last_view is None
            if not should_ocr:
                dr = compare_frames_bgr(last_view, view, ignore_bottom_px=0, step=3, threshold=32)
                should_ocr = dr["changed_samples"] >= 15
            if should_ocr:
                last_view = view
                checks += 1
                res = self.ocr.recognize_bgr(view, region=None, origin=origin, lang=lang)
                if res["ok"]:
                    matches, total = filter_ocr_lines(res["lines"], find_re=find_re, max_lines=50)
                    if total > 0:
                        return {
                            "ok": True,
                            "display": mon["alias"],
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

    def op_wait_element(self, body: dict) -> dict:
        t0 = time.perf_counter()
        timeout_sec = float(body.get("timeout_sec", 20))
        deadline = time.perf_counter() + timeout_sec
        all_mon = bool(body.get("all_monitors", False))
        mon, _ = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        while True:
            res = self.uia.call(
                "find_element",
                window_regex=body.get("window") or "",
                monitor_rect=mon_rect,
                allow_any_monitor=all_mon,
                name_regex=body.get("find") or body.get("name_regex") or "",
                control_type=body.get("control_type") or "",
                automation_id=body.get("automation_id") or "",
                index=int(body.get("index", 0)),
                dry_run=True,
            )
            if res.get("ok"):
                res["ms"] = int((time.perf_counter() - t0) * 1000)
                return res
            if time.perf_counter() >= deadline:
                return {"ok": False, "error": f"Element not found within {timeout_sec}s", "ms": int((time.perf_counter() - t0) * 1000)}
            time.sleep(0.2)

    def _physical_click(self, x: int, y: int, button: int = 1, double: bool = False, restore=None, allow_cross: bool = False):
        mon, _ = self._get_mon()
        err = self._fence_point(x, y, mon, allow_cross=allow_cross)
        if err:
            return err, None
        self._wait_if_user_active_elsewhere(mon)
        prev_pos = win_input.get_cursor_pos()
        win_input.click(x, y, button=button, double=double)
        do_restore = self.scope.get("restore_cursor", False) if restore is None else bool(restore)
        expected = (int(x), int(y))
        if do_restore and not win_capture.point_in_monitor(prev_pos[0], prev_pos[1], mon):
            time.sleep(0.02)
            win_input.move(prev_pos[0], prev_pos[1])
            expected = prev_pos
        return {"ok": True, "x": int(x), "y": int(y), "button": int(button), "double": bool(double), "via": "send_input"}, expected

    def op_click(self, body: dict) -> dict:
        x, y = int(body["x"]), int(body["y"])
        allow_cross = bool(body.get("allow_cross_monitor", False))
        mon, _ = self._get_mon()
        err = self._fence_point(x, y, mon, allow_cross=allow_cross)
        if err:
            return err
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "x": x, "y": y, "scope_display": mon["alias"]}
        res, _ = self._physical_click(x, y, int(body.get("button", 1)), bool(body.get("double", False)), body.get("restore_cursor"), allow_cross)
        return res

    def op_move(self, body: dict) -> dict:
        x, y = int(body["x"]), int(body["y"])
        allow_cross = bool(body.get("allow_cross_monitor", False))
        mon, _ = self._get_mon()
        err = self._fence_point(x, y, mon, allow_cross=allow_cross)
        if err:
            return err
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "x": x, "y": y, "scope_display": mon["alias"]}
        self._wait_if_user_active_elsewhere(mon)
        win_input.move(x, y)
        return {"ok": True, "x": x, "y": y}

    def op_drag(self, body: dict) -> dict:
        x1, y1, x2, y2 = int(body["x"]), int(body["y"]), int(body["x2"]), int(body["y2"])
        allow_cross = bool(body.get("allow_cross_monitor", False))
        mon, _ = self._get_mon()
        err1 = self._fence_point(x1, y1, mon, allow_cross=allow_cross)
        err2 = self._fence_point(x2, y2, mon, allow_cross=allow_cross)
        if err1 or err2:
            return err1 or err2  # type: ignore[return-value]
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "from": [x1, y1], "to": [x2, y2]}
        self._wait_if_user_active_elsewhere(mon)
        win_input.drag(x1, y1, x2, y2, int(body.get("duration_ms", 180)))
        return {"ok": True, "from": [x1, y1], "to": [x2, y2]}

    def op_scroll(self, body: dict) -> dict:
        x, y, delta = int(body["x"]), int(body["y"]), int(body["delta"])
        allow_cross = bool(body.get("allow_cross_monitor", False))
        mon, _ = self._get_mon()
        err = self._fence_point(x, y, mon, allow_cross=allow_cross)
        if err:
            return err
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "x": x, "y": y, "delta": delta}
        self._wait_if_user_active_elsewhere(mon)
        win_input.scroll(x, y, delta)
        return {"ok": True, "x": x, "y": y, "delta": delta}

    def op_type(self, body: dict) -> dict:
        text = str(body.get("text") or "")
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "len": len(text)}
        win_input.type_unicode(text, int(body.get("delay_ms", 2)))
        return {"ok": True, "len": len(text)}

    def op_key(self, body: dict) -> dict:
        seq = str(body.get("sequence") or "")
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "sequence": seq}
        win_input.send_keys(seq, int(body.get("hold_ms", 25)), int(body.get("gap_ms", 40)))
        return {"ok": True, "sequence": seq}

    def op_click_element(self, body: dict) -> dict:
        all_mon = bool(body.get("all_monitors", False))
        mon, _ = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        res = self.uia.call(
            "invoke_element",
            hwnd=body.get("hwnd", 0),
            window_regex=body.get("window") or "",
            monitor_rect=mon_rect,
            allow_any_monitor=all_mon,
            name_regex=body.get("find") or body.get("name_regex") or "",
            control_type=body.get("control_type") or "",
            automation_id=body.get("automation_id") or "",
            index=int(body.get("index", 0)),
            prefer_pattern=not bool(body.get("no_pattern", False)),
            dry_run=bool(body.get("dry_run", False)),
        )
        if res.get("ok") and res.get("fallback_click"):
            el = res["element"]
            cres, _ = self._physical_click(el["cx"], el["cy"], int(body.get("button", 1)), bool(body.get("double", False)), body.get("restore_cursor"), all_mon)
            return {**res, **cres, "fallback_click": True}
        return res

    def op_set_value(self, body: dict) -> dict:
        all_mon = bool(body.get("all_monitors", False))
        mon, _ = self._get_mon(body.get("display"))
        mon_rect = None if (all_mon or mon.get("is_all")) else [mon["x"], mon["y"], mon["w"], mon["h"]]
        val = str(body.get("value") or "")
        res = self.uia.call(
            "set_value",
            hwnd=body.get("hwnd", 0),
            window_regex=body.get("window") or "",
            monitor_rect=mon_rect,
            allow_any_monitor=all_mon,
            name_regex=body.get("find") or body.get("name_regex") or "",
            control_type=body.get("control_type") or "Edit",
            automation_id=body.get("automation_id") or "",
            index=int(body.get("index", 0)),
            value=val,
            prefer_pattern=not bool(body.get("no_pattern", False)),
            dry_run=bool(body.get("dry_run", False)),
        )
        if res.get("ok") and res.get("fallback_type"):
            el = res["element"]
            cres, _ = self._physical_click(el["cx"], el["cy"], 1, False, body.get("restore_cursor"), all_mon)
            if not cres.get("ok"):
                return cres
            win_input.send_keys("ctrl+a", 20, 30)
            win_input.type_unicode(val, 2)
            return {**res, "via": "click_and_type", "ok": True}
        return res

    def op_click_text(self, body: dict) -> dict:
        t0 = time.perf_counter()
        find_re = body.get("find") or ""
        if not find_re:
            return {"ok": False, "error": "Specify find regex"}
        view, _, mon, origin, _ = self._capture_mon(body.get("display"), body.get("region", ""))
        res = self.ocr.recognize_bgr(view, region=None, origin=origin, lang=body.get("lang") or "en")
        if not res["ok"]:
            return res
        matches, total = filter_ocr_lines(res["lines"], find_re=find_re, max_lines=50)
        if total == 0:
            return {"ok": False, "error": f"Text not found: {find_re}", "display": mon["alias"], "ms": int((time.perf_counter() - t0) * 1000)}
        idx = int(body.get("index", 0))
        if idx < 0 or idx >= len(matches):
            return {"ok": False, "error": f"Index {idx} out of range (matches={len(matches)})"}
        target = matches[idx]
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "display": mon["alias"], "target": target, "total": total, "ms": int((time.perf_counter() - t0) * 1000)}
        cres, _ = self._physical_click(target["cx"], target["cy"], int(body.get("button", 1)), bool(body.get("double", False)), body.get("restore_cursor"), bool(body.get("allow_cross_monitor", False)))
        return {**cres, "display": mon["alias"], "target": target, "total": total, "ms": int((time.perf_counter() - t0) * 1000)}

    def op_icon_save(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        view, _, mon, _, reg = self._capture_mon(body.get("display"), body.get("region", ""))
        if not reg:
            return {"ok": False, "error": "Specify region x,y,w,h"}
        path = os.path.join(self.icons_dir, f"{name}.png")
        save_image(path, view, fmt="png")
        h, w = view.shape[:2]
        return {"ok": True, "name": name, "path": path, "display": mon["alias"], "width": w, "height": h}

    def _find_icon(self, name: str, display_override: str | None = None, region_str: str = "", threshold: float = 0.85, max_matches: int = 5):
        _safe_name(name)
        path = os.path.join(self.icons_dir, f"{name}.png")
        if not os.path.exists(path):
            raise FileNotFoundError(f"Icon template not found: {path}")
        tmpl = load_image(path)
        view, _, mon, origin, _ = self._capture_mon(display_override, region_str)
        return match_template_bgr(view, tmpl, region=None, origin=origin, threshold=threshold, max_matches=max_matches), mon

    def op_icon_find(self, body: dict) -> dict:
        t0 = time.perf_counter()
        matches, mon = self._find_icon(body.get("name", ""), body.get("display"), body.get("region", ""), float(body.get("threshold", 0.85)))
        return {"ok": len(matches) > 0, "display": mon["alias"], "matches": matches, "ms": int((time.perf_counter() - t0) * 1000)}

    def op_icon_click(self, body: dict) -> dict:
        t0 = time.perf_counter()
        matches, mon = self._find_icon(body.get("name", ""), body.get("display"), body.get("region", ""), float(body.get("threshold", 0.85)))
        if not matches:
            return {"ok": False, "error": f"Icon not found: {body.get('name')}", "display": mon["alias"], "ms": int((time.perf_counter() - t0) * 1000)}
        idx = int(body.get("index", 0))
        if idx < 0 or idx >= len(matches):
            return {"ok": False, "error": f"Index {idx} out of range (matches={len(matches)})"}
        target = matches[idx]
        if body.get("dry_run", False):
            return {"ok": True, "dry_run": True, "display": mon["alias"], "target": target, "ms": int((time.perf_counter() - t0) * 1000)}
        cres, _ = self._physical_click(target["cx"], target["cy"], int(body.get("button", 1)), bool(body.get("double", False)), body.get("restore_cursor"), bool(body.get("allow_cross_monitor", False)))
        return {**cres, "display": mon["alias"], "target": target, "ms": int((time.perf_counter() - t0) * 1000)}

    def op_route_save(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        entry = dict(body.get("route") or {})
        mon, _ = self._get_mon(entry.get("display"))
        entry.setdefault("display", mon["alias"])
        if "last_xy" in entry and len(entry["last_xy"]) == 2:
            lx, ly = entry["last_xy"]
            ref = entry.get("window_rect") or [mon["x"], mon["y"], mon["w"], mon["h"]]
            if ref[2] > 0 and ref[3] > 0:
                entry["norm_xy"] = [round((lx - ref[0]) / float(ref[2]), 5), round((ly - ref[1]) / float(ref[3]), 5)]
        saved = self.routes.save(name, entry)
        return {"ok": True, "name": name, "route": saved}

    def op_route_run(self, body: dict) -> dict:
        name = _safe_name(body.get("name", ""))
        route = self.routes.get(name)
        if not route:
            return {"ok": False, "error": f"Route not found: {name}"}
        dry_run = bool(body.get("dry_run", False))
        if route.get("steps"):
            return self.op_batch({"steps": route["steps"], "stop_on_error": True, "dry_run": dry_run})

        display = route.get("display")
        mon, _ = self._get_mon(display)
        win_re = route.get("window_regex") or ""

        if route.get("uia_query"):
            uq = dict(route["uia_query"])
            res = self.op_click_element(
                {
                    "display": display,
                    "window": win_re,
                    "find": uq.get("name_regex", ""),
                    "control_type": uq.get("control_type", ""),
                    "automation_id": uq.get("automation_id", ""),
                    "dry_run": dry_run,
                }
            )
            if res.get("ok"):
                el = res.get("element") or {}
                win = res.get("window") or {}
                if not dry_run and el.get("cx") is not None:
                    self.routes.update_xy(name, el["cx"], el["cy"], ref_rect=win.get("rect"))
                return {**res, "strategy": "uia", "name": name}

        if route.get("icon"):
            try:
                m, _ = self._find_icon(route["icon"], display, route.get("region", ""), float(route.get("threshold", 0.85)))
                if m:
                    tx, ty = m[0]["cx"], m[0]["cy"]
                    if dry_run:
                        return {"ok": True, "dry_run": True, "name": name, "strategy": "icon", "x": tx, "y": ty}
                    cres, _ = self._physical_click(tx, ty, int(route.get("button", 1)), bool(route.get("double", False)))
                    self.routes.update_xy(name, tx, ty, ref_rect=[mon["x"], mon["y"], mon["w"], mon["h"]])
                    return {**cres, "strategy": "icon", "name": name}
            except FileNotFoundError:
                pass

        if route.get("text_regex"):
            res = self.op_click_text(
                {"display": display, "find": route["text_regex"], "region": route.get("region", ""), "lang": route.get("lang", "en"), "dry_run": dry_run}
            )
            if res.get("ok"):
                t = res.get("target") or {}
                if not dry_run and t.get("cx") is not None:
                    self.routes.update_xy(name, t["cx"], t["cy"], ref_rect=[mon["x"], mon["y"], mon["w"], mon["h"]])
                return {**res, "strategy": "ocr", "name": name}

        if route.get("norm_xy") and len(route["norm_xy"]) == 2:
            nx, ny = route["norm_xy"]
            ref = [mon["x"], mon["y"], mon["w"], mon["h"]]
            if win_re:
                wres = self.uia.call("windows", window_regex=win_re, monitor_rect=None)
                if wres.get("ok") and wres.get("windows"):
                    wr = wres["windows"][0].get("rect")
                    if wr and len(wr) == 4:
                        ref = wr
            tx = int(round(ref[0] + nx * ref[2]))
            ty = int(round(ref[1] + ny * ref[3]))
            if dry_run:
                return {"ok": True, "dry_run": True, "name": name, "strategy": "norm_xy", "x": tx, "y": ty}
            cres, _ = self._physical_click(tx, ty, int(route.get("button", 1)), bool(route.get("double", False)))
            return {**cres, "strategy": "norm_xy", "name": name}

        if route.get("last_xy") and len(route["last_xy"]) == 2:
            tx, ty = int(route["last_xy"][0]), int(route["last_xy"][1])
            if dry_run:
                return {"ok": True, "dry_run": True, "name": name, "strategy": "last_xy", "x": tx, "y": ty}
            cres, _ = self._physical_click(tx, ty, int(route.get("button", 1)), bool(route.get("double", False)))
            return {**cres, "strategy": "last_xy", "name": name}

        return {"ok": False, "error": f"Route target '{name}' not resolved"}

    def op_batch(self, body: dict) -> dict:
        t0 = time.perf_counter()
        steps = body.get("steps") or []
        stop_on_error = bool(body.get("stop_on_error", True))
        global_dry = bool(body.get("dry_run", False))
        abort_on_jump = bool(body.get("abort_on_unexpected_change", False))
        jump_threshold = float(body.get("jump_threshold", 0.35))

        expected_cursor: tuple[int, int] | None = None
        baseline_frame = None
        if abort_on_jump:
            _, baseline_frame, _, _, _ = self._capture_mon(body.get("display"), "")

        results = []
        ok_all = True
        for i, step in enumerate(steps):
            action = str(step.get("action") or step.get("op") or "").lower().replace("-", "_")
            step_dry = global_dry or bool(step.get("dry_run", False))

            if not step_dry and action in ("click", "move", "drag", "scroll", "type", "key", "click_text", "click_icon"):
                intr = self._check_user_interrupt(expected_cursor)
                if intr:
                    results.append({"step": i, "action": action, **intr})
                    ok_all = False
                    break

            if abort_on_jump and action in ("click", "click_text", "click_icon", "key", "type", "scroll") and baseline_frame is not None:
                _, cur_frame, cur_mon, _, _ = self._capture_mon(step.get("display") or body.get("display"), "")
                eff_ign = cur_mon["taskbar_h"] + 6 if cur_mon["taskbar_h"] > 0 else 0
                dr = compare_frames_bgr(baseline_frame, cur_frame, ignore_bottom_px=eff_ign, step=3, threshold=48)
                if dr["changed_ratio"] > jump_threshold or dr["resized"]:
                    out_p = os.path.join(self.cache_dir, "diff_unexpected_change.png")
                    crop = make_diff_crop(baseline_frame, cur_frame, out_p, abs_origin=(cur_mon["x"], cur_mon["y"]), ignore_bottom_px=eff_ign)
                    results.append({"step": i, "action": action, "ok": False, "code": "UNEXPECTED_CHANGE", "diff": crop})
                    ok_all = False
                    break

            try:
                if action == "sleep":
                    ms = int(step.get("ms", 100))
                    if not step_dry:
                        time.sleep(max(0, ms) / 1000.0)
                    r = {"ok": True, "slept_ms": ms, "dry_run": step_dry}
                elif action == "windows":
                    r = self.op_windows(step)
                elif action == "focus":
                    r = self.op_focus(step) if not step_dry else {"ok": True, "dry_run": True, "window": step.get("window", "")}
                elif action == "tree":
                    r = self.op_tree(step)
                elif action == "expect_window":
                    wres = self.op_windows(step)
                    r = {"ok": bool(wres.get("ok") and wres.get("count", 0) > 0), "count": wres.get("count", 0)}
                elif action == "click_element":
                    r = self.op_click_element({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry and r.get("fallback_click"):
                        expected_cursor = win_input.get_cursor_pos()
                elif action == "set_value":
                    r = self.op_set_value({**step, "dry_run": step_dry})
                elif action == "click":
                    r = self.op_click({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = win_input.get_cursor_pos()
                elif action == "move":
                    r = self.op_move({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = (int(step["x"]), int(step["y"]))
                elif action == "drag":
                    r = self.op_drag({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = (int(step["x2"]), int(step["y2"]))
                elif action == "scroll":
                    r = self.op_scroll({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = (int(step["x"]), int(step["y"]))
                elif action == "type":
                    r = self.op_type({**step, "dry_run": step_dry})
                elif action == "key":
                    r = self.op_key({**step, "dry_run": step_dry})
                elif action == "ocr":
                    r = self.op_ocr(step)
                elif action == "diff_crop":
                    r = self.op_diff_crop(step)
                elif action == "screenshot":
                    r = self.op_screenshot(step)
                elif action == "wait_stable":
                    r = self.op_wait_stable(step)
                elif action in ("wait_text", "expect_text"):
                    req = dict(step)
                    if action == "expect_text" and "timeout_sec" not in req:
                        req["timeout_sec"] = 0.1
                    r = self.op_wait_text(req)
                elif action == "wait_element":
                    r = self.op_wait_element(step)
                elif action == "click_text":
                    r = self.op_click_text({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = win_input.get_cursor_pos()
                elif action in ("find_icon", "expect_icon"):
                    r = self.op_icon_find(step)
                elif action == "click_icon":
                    r = self.op_icon_click({**step, "dry_run": step_dry})
                    if r.get("ok") and not step_dry:
                        expected_cursor = win_input.get_cursor_pos()
                elif action == "route_run":
                    r = self.op_route_run({**step, "dry_run": step_dry})
                else:
                    r = {"ok": False, "error": f"Unknown batch action: {action}"}
            except Exception as exc:
                r = {"ok": False, "error": str(exc)}

            results.append({"step": i, "action": action, **r})
            if not r.get("ok"):
                ok_all = False
                if stop_on_error:
                    break
            elif abort_on_jump and not step_dry and action in (
                "click",
                "click_text",
                "click_icon",
                "click_element",
                "key",
                "type",
                "scroll",
                "wait_stable",
                "wait_text",
            ):
                _, baseline_frame, _, _, _ = self._capture_mon(step.get("display") or body.get("display"), "")

        return {
            "ok": ok_all,
            "steps_done": len(results),
            "steps_total": len(steps),
            "results": results,
            "ms": int((time.perf_counter() - t0) * 1000),
        }

    def close(self) -> None:
        self.uia.close()
        self.ocr.close()


def _make_handler(state: DesktopState, token: str):
    class Handler(BaseHTTPRequestHandler):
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
            if self.path == "/scope":
                return self._send_json(200, state.op_scope_get())
            if self.path == "/screens":
                return self._send_json(200, state.op_screens())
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
                    "/scope": state.op_scope_set,
                    "/screens": state.op_screens,
                    "/windows": state.op_windows,
                    "/focus": state.op_focus,
                    "/tree": state.op_tree,
                    "/screenshot": state.op_screenshot,
                    "/ocr": state.op_ocr,
                    "/diff-crop": state.op_diff_crop,
                    "/wait-stable": state.op_wait_stable,
                    "/wait-text": state.op_wait_text,
                    "/wait-element": state.op_wait_element,
                    "/click": state.op_click,
                    "/move": state.op_move,
                    "/drag": state.op_drag,
                    "/scroll": state.op_scroll,
                    "/type": state.op_type,
                    "/key": state.op_key,
                    "/click-element": state.op_click_element,
                    "/set-value": state.op_set_value,
                    "/click-text": state.op_click_text,
                    "/icon/save": state.op_icon_save,
                    "/icon/find": state.op_icon_find,
                    "/icon/click": state.op_icon_click,
                    "/route/save": state.op_route_save,
                    "/route/run": state.op_route_run,
                    "/batch": state.op_batch,
                }
                fn = routes.get(self.path)
                if fn is None:
                    return self._send_json(404, {"ok": False, "error": f"unknown endpoint: {self.path}"})
                return self._send_json(200, fn(body))
            except Exception as exc:
                return self._send_json(500, {"ok": False, "error": str(exc)})

    return Handler


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="DeskPilot Windows Desktop Daemon")
    parser.add_argument("--port", type=int, default=int(os.environ.get("DESKPILOT_DESKTOP_PORT", DEFAULT_PORT)))
    parser.add_argument("--cache-dir", default=os.environ.get("DESKPILOT_CACHE_DIR", DEFAULT_CACHE_DIR))
    args = parser.parse_args(argv)

    os.makedirs(args.cache_dir, exist_ok=True)
    token = secrets.token_hex(24)
    pid_file = os.path.join(args.cache_dir, "daemon.pid")
    token_file = os.path.join(args.cache_dir, "daemon.token")
    with open(token_file, "w", encoding="ascii") as f:
        f.write(token)
    with open(pid_file, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))

    state = DesktopState(args.cache_dir)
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

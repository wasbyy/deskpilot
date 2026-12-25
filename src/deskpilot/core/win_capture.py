"""Per-Monitor DPI Aware v2 screen capture and multi-monitor geometry helpers for Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

import numpy as np

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
shcore = ctypes.windll.shcore

try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0
PW_RENDERFULLCONTENT = 0x00000002

user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
user32.GetWindowRect.restype = wintypes.BOOL
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.PrintWindow.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


_MonitorEnumProc = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
)


def assign_aliases(screens: list[dict]) -> list[dict]:
    ordered = sorted(screens, key=lambda m: (m["x"], m["y"]))
    count = len(ordered)
    result = []
    for i, m in enumerate(ordered):
        item = dict(m)
        item["index"] = i
        if count == 3:
            item["alias"] = ("left", "center", "right")[i]
        elif count == 2:
            item["alias"] = ("left", "right")[i]
        else:
            item["alias"] = "primary"
        result.append(item)
    return result


def list_screens() -> list[dict]:
    raw: list[dict] = []

    def cb(hmon, hdc, lprect, lparam):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
        try:
            shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        except Exception:
            pass
        r, w = mi.rcMonitor, mi.rcWork
        mon_h = int(r.bottom - r.top)
        work_h = int(w.bottom - w.top)
        raw.append(
            {
                "dev": mi.szDevice,
                "primary": bool(mi.dwFlags & 1),
                "x": int(r.left),
                "y": int(r.top),
                "w": int(r.right - r.left),
                "h": mon_h,
                "work_x": int(w.left),
                "work_y": int(w.top),
                "work_w": int(w.right - w.left),
                "work_h": work_h,
                "taskbar_h": max(0, mon_h - work_h),
                "dpi": int(dx.value),
            }
        )
        return True

    user32.EnumDisplayMonitors(0, 0, _MonitorEnumProc(cb), 0)
    return assign_aliases(raw)


def virtual_screen_rect() -> dict:
    return {
        "x": int(user32.GetSystemMetrics(76)),
        "y": int(user32.GetSystemMetrics(77)),
        "w": int(user32.GetSystemMetrics(78)),
        "h": int(user32.GetSystemMetrics(79)),
    }


def resolve_display(display_spec: str = "primary", screens: list[dict] | None = None) -> dict:
    if screens is None:
        screens = list_screens()
    spec = (display_spec or "primary").strip().lower()
    if spec == "all":
        vr = virtual_screen_rect()
        return {
            "index": -1,
            "alias": "all",
            "dev": "VIRTUAL",
            "primary": False,
            "is_all": True,
            "x": vr["x"],
            "y": vr["y"],
            "w": vr["w"],
            "h": vr["h"],
            "taskbar_h": 0,
            "dpi": 96,
        }
    if spec == "primary":
        for m in screens:
            if m["primary"]:
                return {**m, "is_all": False}
    for m in screens:
        if m["alias"] == spec:
            return {**m, "is_all": False}
    if spec.isdigit():
        idx = int(spec)
        if 0 <= idx < len(screens):
            return {**screens[idx], "is_all": False}
    for m in screens:
        if spec in m["dev"].lower():
            return {**m, "is_all": False}
    raise ValueError(
        f"Unknown display '{display_spec}'. Available: {[m['alias'] for m in screens] + ['primary', 'all']}"
    )


def point_in_monitor(x: int, y: int, mon: dict | None) -> bool:
    if mon is None or mon.get("is_all"):
        vr = virtual_screen_rect()
        return vr["x"] <= x < vr["x"] + vr["w"] and vr["y"] <= y < vr["y"] + vr["h"]
    return mon["x"] <= x < mon["x"] + mon["w"] and mon["y"] <= y < mon["y"] + mon["h"]


def monitor_alias_for_point(x: int, y: int, screens: list[dict] | None = None) -> str:
    if screens is None:
        screens = list_screens()
    for m in screens:
        if m["x"] <= x < m["x"] + m["w"] and m["y"] <= y < m["y"] + m["h"]:
            return m["alias"]
    best = None
    best_dist = None
    for m in screens:
        cx = m["x"] + m["w"] / 2.0
        cy = m["y"] + m["h"] / 2.0
        d = (x - cx) ** 2 + (y - cy) ** 2
        if best_dist is None or d < best_dist:
            best_dist = d
            best = m["alias"]
    return best or "unknown"


def capture_rect_bgr(x: int, y: int, w: int, h: int) -> np.ndarray:
    w, h = int(w), int(h)
    x, y = int(x), int(y)
    if w <= 0 or h <= 0:
        raise ValueError(f"Invalid capture size: {w}x{h}")

    hdc_screen = user32.GetDC(0)
    if not hdc_screen:
        raise RuntimeError("GetDC(0) failed")
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise RuntimeError("CreateCompatibleDC failed")
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hbmp:
            raise RuntimeError("CreateCompatibleBitmap failed")
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        if not gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY):
            raise RuntimeError("BitBlt failed")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down scanline order
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        rows = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows != h:
            raise RuntimeError(f"GetDIBits returned {rows}, expected {h}")
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4))
        return arr[:, :, :3].copy()
    finally:
        if old_obj and hdc_mem:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)


def capture_window_bgr(hwnd: int) -> tuple[np.ndarray, tuple[int, int, int, int]]:
    """Capture an unminimized (even occluded) window via PrintWindow(PW_RENDERFULLCONTENT) without focusing it."""
    h_ptr = wintypes.HWND(int(hwnd))
    if not h_ptr or user32.IsIconic(h_ptr):
        raise ValueError(f"Window {hwnd} is invalid or minimized")
    rc = RECT()
    if not user32.GetWindowRect(h_ptr, ctypes.byref(rc)):
        raise RuntimeError(f"GetWindowRect failed for hwnd={hwnd}")
    x, y = int(rc.left), int(rc.top)
    w, h = int(rc.right - rc.left), int(rc.bottom - rc.top)
    if w <= 0 or h <= 0:
        raise ValueError(f"Window {hwnd} has empty bounds: {w}x{h}")

    hdc_screen = user32.GetDC(0)
    if not hdc_screen:
        raise RuntimeError("GetDC(0) failed")
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hdc_mem or not hbmp:
            raise RuntimeError("CreateCompatibleDC/Bitmap failed")
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        ok_pw = bool(user32.PrintWindow(h_ptr, hdc_mem, PW_RENDERFULLCONTENT))
        if not ok_pw:
            # Фоллбэк на обычный BitBlt по видимой области экрана
            return capture_rect_bgr(x, y, w, h), (x, y, w, h)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        buf = ctypes.create_string_buffer(w * h * 4)
        rows = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows != h:
            return capture_rect_bgr(x, y, w, h), (x, y, w, h)
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4))[:, :, :3].copy()
        # Некоторые GPU-поверхности возвращают полностью чёрный кадр в PrintWindow — откатываемся на BitBlt
        if not np.any(arr):
            return capture_rect_bgr(x, y, w, h), (x, y, w, h)
        return arr, (x, y, w, h)
    finally:
        if old_obj and hdc_mem:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)


def extract_dirty_tiles(
    prev_bgr: np.ndarray | None,
    cur_bgr: np.ndarray | None,
    tile: int = 64,
    ignore_bottom_px: int = 48,
    step: int = 4,
    threshold: int = 36,
    min_tile_hits: int = 4,
    filter_caret: bool = True,
) -> dict:
    """Detect changed 64x64 tiles fast in NumPy, discarding taskbar strip and thin blinking carets."""
    if prev_bgr is None or cur_bgr is None or prev_bgr.shape != cur_bgr.shape:
        h, w = cur_bgr.shape[:2] if cur_bgr is not None else (0, 0)
        return {
            "resized": prev_bgr is not None and cur_bgr is not None,
            "dirty_rects": [(0, 0, w, h)] if w > 0 and h > 0 else [],
            "union_rect": (0, 0, w, h) if w > 0 and h > 0 else None,
            "changed_samples": 999999 if (w > 0 and h > 0) else 0,
            "changed_ratio": 1.0 if (w > 0 and h > 0) else 0.0,
            "only_caret_or_noise": False,
        }

    h_full, w = cur_bgr.shape[:2]
    h = max(1, h_full - max(0, int(ignore_bottom_px)))
    a = prev_bgr[:h:step, :w:step].astype(np.int16)
    b = cur_bgr[:h:step, :w:step].astype(np.int16)
    diff = np.abs(a - b).sum(axis=2) > threshold
    sh, sw = diff.shape
    total = max(1, int(sh * sw))
    changed = int(diff.sum())
    if changed == 0:
        return {
            "resized": False,
            "dirty_rects": [],
            "union_rect": None,
            "changed_samples": 0,
            "changed_ratio": 0.0,
            "only_caret_or_noise": True,
        }

    ts = max(1, tile // step)
    rows = (sh + ts - 1) // ts
    cols = (sw + ts - 1) // ts
    pad_h = rows * ts - sh
    pad_w = cols * ts - sw
    padded = np.pad(diff, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=False) if (pad_h or pad_w) else diff
    hits = padded.reshape(rows, ts, cols, ts).sum(axis=(1, 3))
    ys, xs = np.where(hits >= min_tile_hits)

    raw_rects: list[tuple[int, int, int, int]] = []
    for r_i, c_i in zip(ys.tolist(), xs.tolist()):
        tx = c_i * tile
        ty = r_i * tile
        tw = min(tile, w - tx)
        th = min(tile, h - ty)
        if filter_caret and hits[r_i, c_i] <= 96:
            # Узкая вертикальная полоса внутри одного тайла характерна для мигающей текстовой каретки
            sub = diff[r_i * ts : min(sh, (r_i + 1) * ts), c_i * ts : min(sw, (c_i + 1) * ts)]
            sy, sx = np.where(sub)
            if sx.size > 0:
                bw = (int(sx.max()) - int(sx.min()) + 1) * step
                bh = (int(sy.max()) - int(sy.min()) + 1) * step
                if bw <= 8 and bh <= 48:
                    continue
        raw_rects.append((tx, ty, tw, th))

    if not raw_rects:
        return {
            "resized": False,
            "dirty_rects": [],
            "union_rect": None,
            "changed_samples": changed,
            "changed_ratio": changed / total,
            "only_caret_or_noise": True,
        }

    ux1 = min(r[0] for r in raw_rects)
    uy1 = min(r[1] for r in raw_rects)
    ux2 = max(r[0] + r[2] for r in raw_rects)
    uy2 = max(r[1] + r[3] for r in raw_rects)
    return {
        "resized": False,
        "dirty_rects": raw_rects,
        "union_rect": (ux1, uy1, ux2 - ux1, uy2 - uy1),
        "changed_samples": changed,
        "changed_ratio": changed / total,
        "only_caret_or_noise": False,
    }

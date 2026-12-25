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

"""Multi-monitor DPI-aware Windows input (SetCursorPos + SendInput + Unicode + idle detection)."""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


_VK_MAP = {
    "ctrl": (0x11, False),
    "control": (0x11, False),
    "shift": (0x10, False),
    "alt": (0x12, False),
    "win": (0x5B, True),
    "super": (0x5B, True),
    "enter": (0x0D, False),
    "return": (0x0D, False),
    "esc": (0x1B, False),
    "escape": (0x1B, False),
    "tab": (0x09, False),
    "bs": (0x08, False),
    "backspace": (0x08, False),
    "del": (0x2E, True),
    "delete": (0x2E, True),
    "space": (0x20, False),
    "left": (0x25, True),
    "up": (0x26, True),
    "right": (0x27, True),
    "down": (0x28, True),
    "home": (0x24, True),
    "end": (0x23, True),
    "pgup": (0x21, True),
    "pageup": (0x21, True),
    "pgdn": (0x22, True),
    "pagedown": (0x22, True),
    "f1": (0x70, False),
    "f2": (0x71, False),
    "f3": (0x72, False),
    "f4": (0x73, False),
    "f5": (0x74, False),
    "f6": (0x75, False),
    "f7": (0x76, False),
    "f8": (0x77, False),
    "f9": (0x78, False),
    "f10": (0x79, False),
    "f11": (0x7A, False),
    "f12": (0x7B, False),
}


def virtual_screen_rect() -> tuple[int, int, int, int]:
    return (
        int(user32.GetSystemMetrics(76)),
        int(user32.GetSystemMetrics(77)),
        int(user32.GetSystemMetrics(78)),
        int(user32.GetSystemMetrics(79)),
    )


def abs_to_norm(x: int, y: int, vrect: tuple[int, int, int, int] | None = None) -> tuple[int, int]:
    """Normalize physical virtual-desktop coordinates into [0..65535]."""
    vx, vy, vw, vh = vrect if vrect is not None else virtual_screen_rect()
    if vw <= 1 or vh <= 1:
        return 0, 0
    nx = int(round((float(x) - vx) * 65535.0 / (vw - 1)))
    ny = int(round((float(y) - vy) * 65535.0 / (vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def get_cursor_pos() -> tuple[int, int]:
    pt = POINT()
    if not user32.GetCursorPos(ctypes.byref(pt)):
        return (0, 0)
    return (int(pt.x), int(pt.y))


def get_user_idle_ms() -> int:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 999999
    now = kernel32.GetTickCount() & 0xFFFFFFFF
    return int((now - (lii.dwTime & 0xFFFFFFFF)) & 0xFFFFFFFF)


def _send_mouse(flags: int, mouse_data: int = 0) -> None:
    inp = INPUT(
        type=INPUT_MOUSE,
        u=_INPUT_UNION(mi=MOUSEINPUT(0, 0, mouse_data & 0xFFFFFFFF, flags, 0, 0)),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_vk(vk: int, key_up: bool = False, extended: bool = False) -> None:
    scan = user32.MapVirtualKeyW(vk, 0) & 0xFFFF
    flags = (KEYEVENTF_KEYUP if key_up else 0) | (KEYEVENTF_EXTENDEDKEY if extended else 0)
    inp = INPUT(
        type=INPUT_KEYBOARD,
        u=_INPUT_UNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def _send_unicode_char(ch: str) -> None:
    code = ord(ch)
    down = INPUT(
        type=INPUT_KEYBOARD,
        u=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, 0)),
    )
    up = INPUT(
        type=INPUT_KEYBOARD,
        u=_INPUT_UNION(ki=KEYBDINPUT(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, 0)),
    )
    arr = (INPUT * 2)(down, up)
    user32.SendInput(2, arr, ctypes.sizeof(INPUT))


def move(x: int, y: int) -> None:
    # SetCursorPos inside a Per-Monitor-V2 process crosses mixed-DPI and negative-X boundaries accurately
    user32.SetCursorPos(int(x), int(y))


def click(x: int, y: int, button: int = 1, double: bool = False) -> None:
    move(x, y)
    time.sleep(0.01)
    if button == 3:
        down, up = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    elif button == 2:
        down, up = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    else:
        down, up = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
    reps = 2 if double else 1
    for i in range(reps):
        _send_mouse(down)
        time.sleep(0.02)
        _send_mouse(up)
        if i + 1 < reps:
            time.sleep(0.06)


def drag(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 180) -> None:
    move(x1, y1)
    time.sleep(0.02)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    steps = max(4, min(40, int(duration_ms // 15)))
    dt = max(0.005, (duration_ms / 1000.0) / steps)
    for i in range(1, steps + 1):
        t = i / float(steps)
        move(int(round(x1 + (x2 - x1) * t)), int(round(y1 + (y2 - y1) * t)))
        time.sleep(dt)
    _send_mouse(MOUSEEVENTF_LEFTUP)


def scroll(x: int | None, y: int | None, delta: int) -> None:
    if x is not None and y is not None:
        move(x, y)
        time.sleep(0.01)
    _send_mouse(MOUSEEVENTF_WHEEL, int(delta) * 120)


def type_unicode(text: str, delay_ms: int = 2) -> None:
    delay = max(0, int(delay_ms)) / 1000.0
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            _send_vk(0x0D, False, False)
            time.sleep(0.01)
            _send_vk(0x0D, True, False)
        else:
            _send_unicode_char(ch)
        if delay > 0:
            time.sleep(delay)


def _resolve_vk(tok: str) -> tuple[int, bool]:
    low = tok.strip().lower()
    if low in _VK_MAP:
        return _VK_MAP[low]
    if len(low) == 1 and ("a" <= low <= "z" or "0" <= low <= "9"):
        return (ord(low.upper()), False)
    raise ValueError(f"Unknown key token: {tok!r}")


def send_keys(sequence: str, hold_ms: int = 25, gap_ms: int = 40) -> None:
    hold = max(5, int(hold_ms)) / 1000.0
    gap = max(0, int(gap_ms)) / 1000.0
    for step in (sequence or "").split(","):
        tok = step.strip()
        if not tok:
            continue
        if tok.lower().startswith("wait:"):
            time.sleep(max(0, int(tok.split(":", 1)[1])) / 1000.0)
            continue
        parts = [p.strip() for p in tok.split("+") if p.strip()]
        if not parts:
            continue
        vks = [_resolve_vk(p) for p in parts]
        for vk, ext in vks[:-1]:
            _send_vk(vk, False, ext)
            time.sleep(hold)
        vk_last, ext_last = vks[-1]
        _send_vk(vk_last, False, ext_last)
        time.sleep(hold)
        _send_vk(vk_last, True, ext_last)
        for vk, ext in reversed(vks[:-1]):
            time.sleep(hold)
            _send_vk(vk, True, ext)
        if gap > 0:
            time.sleep(gap)

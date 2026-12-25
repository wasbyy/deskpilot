"""Fast native COM UI Automation worker (CUIAutomation8 on MTA thread) with PowerShell fallback."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import subprocess
import threading
import time
from ctypes import wintypes

CREATE_NO_WINDOW = 0x08000000

# Идентификаторы свойств и паттернов UIAutomationCore.dll
_UIA_PROP_BOUNDING_RECT = 30001
_UIA_PROP_PROCESS_ID = 30002
_UIA_PROP_CONTROL_TYPE = 30003
_UIA_PROP_NAME = 30005
_UIA_PROP_IS_ENABLED = 30010
_UIA_PROP_AUTOMATION_ID = 30011
_UIA_PROP_CLASS_NAME = 30012
_UIA_PROP_IS_PASSWORD = 30019
_UIA_PROP_HWND = 30020
_UIA_PROP_IS_OFFSCREEN = 30022
_UIA_PROP_VALUE_VALUE = 30045

_ALL_PROPS = (
    _UIA_PROP_BOUNDING_RECT,
    _UIA_PROP_PROCESS_ID,
    _UIA_PROP_CONTROL_TYPE,
    _UIA_PROP_NAME,
    _UIA_PROP_IS_ENABLED,
    _UIA_PROP_AUTOMATION_ID,
    _UIA_PROP_CLASS_NAME,
    _UIA_PROP_IS_PASSWORD,
    _UIA_PROP_HWND,
    _UIA_PROP_IS_OFFSCREEN,
    _UIA_PROP_VALUE_VALUE,
)

_PAT_INVOKE = 10000
_PAT_VALUE = 10002
_PAT_SELECTION_ITEM = 10010
_PAT_TOGGLE = 10015
_PAT_SCROLL_ITEM = 10017
_PAT_LEGACY = 10018

_ALL_PATTERNS = (
    _PAT_INVOKE,
    _PAT_VALUE,
    _PAT_SELECTION_ITEM,
    _PAT_TOGGLE,
    _PAT_SCROLL_ITEM,
    _PAT_LEGACY,
)

_TREE_SCOPE_DESCENDANTS = 4

_CONTROL_TYPE_NAMES = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

_INTERACTIVE_TYPES = {
    "Button",
    "Edit",
    "ComboBox",
    "CheckBox",
    "RadioButton",
    "TabItem",
    "MenuItem",
    "ListItem",
    "Hyperlink",
    "TreeItem",
    "Slider",
    "Document",
    "DataItem",
    "SplitButton",
}

_WM_GETOBJECT = 0x003D
_OBJID_CLIENT = -4
_SMTO_ABORTIFHUNG = 0x0002
_BM_CLICK = 0x00F5
_GW_OWNER = 4


def _init_win32_apis():
    user32 = ctypes.windll.user32
    ole32 = ctypes.oledll.ole32

    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.EnumChildWindows.argtypes = [wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumChildWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_size_t
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.IsWindowEnabled.argtypes = [wintypes.HWND]
    user32.IsWindowEnabled.restype = wintypes.BOOL
    return user32, ole32


_EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM) if os.name == "nt" else None


def _rect_dict(rc) -> dict | None:
    if rc is None:
        return None
    try:
        x1, y1, x2, y2 = int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
    except Exception:
        return None
    w, h = x2 - x1, y2 - y1
    if w <= 0 or h <= 0 or w > 30000 or h > 30000:
        return None
    return {"x": x1, "y": y1, "w": w, "h": h, "cx": x1 + w // 2, "cy": y1 + h // 2}


def _rect_in_monitor(sr: dict | None, mon_rect: list[int] | None) -> bool:
    if mon_rect is None or len(mon_rect) != 4:
        return True
    if sr is None:
        return False
    mx, my, mw, mh = (int(v) for v in mon_rect)
    return mx <= sr["cx"] < mx + mw and my <= sr["cy"] < my + mh


def _enum_top_windows(user32, mon_rect: list[int] | None = None, window_regex: str = "") -> list[dict]:
    """Enumerate visible top-level windows in <1ms via Win32 EnumWindows (avoids cross-process UIA root walk)."""
    wins: list[dict] = []
    pat = re.compile(window_regex, re.IGNORECASE) if window_regex else None
    t_buf = ctypes.create_unicode_buffer(512)
    c_buf = ctypes.create_unicode_buffer(256)

    def cb(hwnd, _lparam):
        h_int = int(hwnd or 0)
        if not h_int or not user32.IsWindowVisible(hwnd):
            return True
        user32.GetWindowTextW(hwnd, t_buf, 512)
        user32.GetClassNameW(hwnd, c_buf, 256)
        title = t_buf.value
        cls = c_buf.value
        if not title and cls not in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd"):
            return True
        if pat is not None and not pat.search(title) and not pat.search(cls):
            return True
        iconic = bool(user32.IsIconic(hwnd))
        sr = None
        if not iconic:
            rc = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                sr = _rect_dict(rc)
        if mon_rect is not None and not _rect_in_monitor(sr, mon_rect):
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        wins.append(
            {
                "hwnd": h_int,
                "title": title,
                "class": cls,
                "pid": int(pid.value),
                "minimized": iconic,
                "rect": [sr["x"], sr["y"], sr["w"], sr["h"]] if sr else None,
                "cx": sr["cx"] if sr else None,
                "cy": sr["cy"] if sr else None,
            }
        )
        return True

    user32.EnumWindows(_EnumProc(cb), 0)
    return wins


def _find_chromium_render_hwnds(user32, root_hwnd: int) -> list[int]:
    out: list[int] = []
    c_buf = ctypes.create_unicode_buffer(256)

    def cb(hwnd, _lparam):
        if hwnd:
            user32.GetClassNameW(hwnd, c_buf, 256)
            if "Chrome_RenderWidgetHostHWND" in c_buf.value:
                out.append(int(hwnd))
        return True

    user32.EnumChildWindows(wintypes.HWND(int(root_hwnd)), _EnumProc(cb), 0)
    return out


def _safe_pattern_names(el, mod) -> list[str]:
    names: list[str] = []
    checks = (
        (_PAT_INVOKE, "invoke"),
        (_PAT_SELECTION_ITEM, "select"),
        (_PAT_TOGGLE, "toggle"),
        (_PAT_VALUE, "value"),
        (_PAT_SCROLL_ITEM, "scroll"),
        (_PAT_LEGACY, "legacy"),
    )
    for pid, label in checks:
        try:
            pat = el.GetCachedPattern(pid)
            if pat:
                names.append(label)
        except Exception:
            pass
    return names


class _ComUiaThread:
    """Dedicated MTA thread owning CUIAutomation8 (required by Microsoft Learn for UIA event handling)."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._init_error: Exception | None = None
        self._thread = threading.Thread(target=self._run, name="deskpilot-uia-mta", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10.0)
        if self._init_error is not None:
            raise self._init_error

    def call(self, cmd: str, kwargs: dict, timeout: float = 15.0) -> dict:
        ev = threading.Event()
        box: list[dict] = []
        self._q.put((cmd, kwargs, ev, box))
        if not ev.wait(timeout=timeout):
            return {"ok": False, "error": f"UIA COM command timed out: {cmd}"}
        return box[0]

    def close(self) -> None:
        if self._thread.is_alive():
            self._q.put(("__quit__", {}, threading.Event(), []))
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        try:
            user32, ole32 = _init_win32_apis()
            try:
                user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except Exception:
                pass
            # Ставим COINIT_MULTITHREADED=0 до импорта comtypes, чтобы избежать ошибки RPC_E_CHANGED_MODE
            import sys

            if not hasattr(sys, "coinit_flags"):
                sys.coinit_flags = 0
            try:
                ole32.CoInitializeEx(None, 0)
            except OSError:
                pass
            import comtypes.client as cc

            mod = cc.GetModule("UIAutomationCore.dll")
            uia = cc.CreateObject(mod.CUIAutomation8, interface=mod.IUIAutomation)
            true_cond = uia.CreateTrueCondition()
            cr = uia.CreateCacheRequest()
            for prop_id in _ALL_PROPS:
                cr.AddProperty(prop_id)
            for pat_id in _ALL_PATTERNS:
                cr.AddPattern(pat_id)
        except Exception as exc:
            self._init_error = exc
            self._ready.set()
            return

        self._ready.set()
        try:
            while True:
                cmd, kw, ev, box = self._q.get()
                if cmd == "__quit__":
                    break
                try:
                    resp = self._dispatch(cmd, kw, user32, mod, uia, true_cond, cr)
                except Exception as exc:
                    resp = {"ok": False, "error": str(exc)}
                box.append(resp)
                ev.set()
        finally:
            # Освобождаем все COM-указатели строго ДО CoUninitialize(), чтобы __del__ не вызывал Release после закрытия апартамента
            cr = None
            true_cond = None
            uia = None
            import gc

            gc.collect()
            try:
                ole32.CoUninitialize()
            except Exception:
                pass

    def _find_target_window(self, kw: dict, user32) -> dict | None:
        hwnd_target = int(kw.get("hwnd") or 0)
        win_re = str(kw.get("window_regex") or "")
        mon_rect = kw.get("monitor_rect")
        if mon_rect is not None and len(mon_rect) != 4:
            mon_rect = None
        if hwnd_target > 0:
            for w in _enum_top_windows(user32, None, ""):
                if w["hwnd"] == hwnd_target:
                    return w
            return None
        wins = _enum_top_windows(user32, mon_rect, win_re)
        if wins:
            return wins[0]
        if mon_rect is not None and kw.get("allow_any_monitor"):
            all_wins = _enum_top_windows(user32, None, win_re)
            if all_wins:
                return all_wins[0]
        return None

    def _wake_chromium(self, user32, win: dict) -> bool:
        cls = win.get("class") or ""
        hwnd = int(win["hwnd"])
        targets = _find_chromium_render_hwnds(user32, hwnd)
        if not targets and not cls.startswith("Chrome_WidgetWin"):
            return False
        if not targets:
            targets = [hwnd]
        res = ctypes.c_size_t(0)
        woke = False
        for th in targets:
            # Точечный WM_GETOBJECT (OBJID_CLIENT) будит ленивое дерево рендерера без SPI_SETSCREENREADER
            ret = user32.SendMessageTimeoutW(
                wintypes.HWND(th),
                _WM_GETOBJECT,
                0,
                _OBJID_CLIENT,
                _SMTO_ABORTIFHUNG,
                80,
                ctypes.byref(res),
            )
            if ret:
                woke = True
        return woke

    def _collect_cached(
        self,
        hwnd: int,
        win: dict,
        user32,
        mod,
        uia,
        true_cond,
        cr,
        max_nodes: int = 120,
        timeout_ms: int = 800,
        interactive_only: bool = True,
        find_re: str = "",
        ctype_filter: str = "",
        auto_id_filter: str = "",
        wake_chromium: bool = True,
    ) -> list[tuple[dict, object]]:
        def _query() -> list[tuple[dict, object]]:
            t0 = time.perf_counter()
            root_el = uia.ElementFromHandleBuildCache(ctypes.c_void_p(hwnd), cr)
            arr = root_el.FindAllBuildCache(_TREE_SCOPE_DESCENDANTS, true_cond, cr)
            n = int(arr.Length)
            f_pat = re.compile(find_re, re.IGNORECASE) if find_re else None
            c_pat = re.compile(ctype_filter, re.IGNORECASE) if ctype_filter else None
            a_pat = re.compile(auto_id_filter, re.IGNORECASE) if auto_id_filter else None
            out: list[tuple[dict, object]] = []
            for i in range(n):
                if len(out) >= max_nodes or (time.perf_counter() - t0) * 1000.0 >= timeout_ms:
                    break
                el = arr.GetElement(i)
                try:
                    if el.CachedIsOffscreen:
                        continue
                    ct_id = int(el.CachedControlType)
                    ctype = _CONTROL_TYPE_NAMES.get(ct_id, str(ct_id))
                    name = str(el.CachedName or "")
                    aid = str(el.CachedAutomationId or "")
                    if interactive_only and ctype not in _INTERACTIVE_TYPES:
                        continue
                    if c_pat is not None and not c_pat.search(ctype):
                        continue
                    if a_pat is not None and not a_pat.search(aid):
                        continue
                    if f_pat is not None and not f_pat.search(name) and not f_pat.search(aid):
                        continue
                    sr = _rect_dict(el.CachedBoundingRectangle)
                    if sr is None:
                        continue
                    val_str = ""
                    try:
                        raw_v = el.GetCachedPropertyValue(_UIA_PROP_VALUE_VALUE)
                        if raw_v is not None:
                            val_str = str(raw_v)
                            if len(val_str) > 80:
                                val_str = val_str[:80] + "..."
                    except Exception:
                        pass
                    el_hwnd = 0
                    try:
                        el_hwnd = int(el.CachedNativeWindowHandle or 0)
                    except Exception:
                        pass
                    info = {
                        "idx": len(out),
                        "type": ctype,
                        "name": name,
                        "automation_id": aid,
                        "cx": sr["cx"],
                        "cy": sr["cy"],
                        "x": sr["x"],
                        "y": sr["y"],
                        "w": sr["w"],
                        "h": sr["h"],
                        "enabled": bool(el.CachedIsEnabled),
                        "is_password": bool(el.CachedIsPassword),
                        "value": val_str,
                        "hwnd": el_hwnd,
                        "patterns": _safe_pattern_names(el, mod),
                    }
                    out.append((info, el))
                except Exception:
                    continue
            return out

        items = _query()
        if wake_chromium and len(items) <= 1 and (win.get("class") or "").startswith("Chrome_WidgetWin"):
            if self._wake_chromium(user32, win):
                time.sleep(0.1)
                items = _query()
        return items

    def _dispatch(self, cmd: str, kw: dict, user32, mod, uia, true_cond, cr) -> dict:
        t0 = time.perf_counter()
        if cmd == "windows":
            mon_rect = kw.get("monitor_rect")
            if mon_rect is not None and len(mon_rect) != 4:
                mon_rect = None
            wins = _enum_top_windows(user32, mon_rect, str(kw.get("window_regex") or ""))
            return {"ok": True, "windows": wins, "ms": int((time.perf_counter() - t0) * 1000)}

        if cmd == "foreground":
            fg = user32.GetForegroundWindow()
            h_int = int(fg or 0)
            if not h_int:
                return {"ok": True, "hwnd": 0, "title": "", "class": "", "rect": None}
            t_buf = ctypes.create_unicode_buffer(512)
            c_buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(fg, t_buf, 512)
            user32.GetClassNameW(fg, c_buf, 256)
            rc = wintypes.RECT()
            sr = _rect_dict(rc) if user32.GetWindowRect(fg, ctypes.byref(rc)) else None
            return {
                "ok": True,
                "hwnd": h_int,
                "title": t_buf.value,
                "class": c_buf.value,
                "rect": [sr["x"], sr["y"], sr["w"], sr["h"]] if sr else None,
            }

        if cmd == "check_modal":
            mon_rect = kw.get("monitor_rect")
            if mon_rect is not None and len(mon_rect) != 4:
                mon_rect = None
            wins = _enum_top_windows(user32, mon_rect, "")
            owner_pid = int(kw.get("owner_pid") or 0)
            modals = []
            for w in wins:
                if w["minimized"]:
                    continue
                is_dlg = w["class"] == "#32770"
                # Канонический Win32 признак модального окна (.ShowDialog(), WPF, Qt, MFC): владелец видим, но заблокирован
                owned_disabled_owner = False
                owner = int(user32.GetWindow(wintypes.HWND(int(w["hwnd"])), _GW_OWNER) or 0)
                if owner:
                    owner_ptr = wintypes.HWND(owner)
                    if bool(user32.IsWindowVisible(owner_ptr)) and not bool(user32.IsWindowEnabled(owner_ptr)):
                        owned_disabled_owner = True
                same_proc_popup = owner_pid > 0 and w["pid"] == owner_pid and (
                    (w["class"] == "#32770" or w["class"].startswith("WindowsForms10.Window."))
                    and bool(re.search(r"confirm|error|warning|alert|подтверд|ошибк|вниман", w["title"], re.I))
                )
                if is_dlg or owned_disabled_owner or same_proc_popup:
                    modals.append(w)
            return {
                "ok": True,
                "modal_detected": len(modals) > 0,
                "modals": modals,
                "ms": int((time.perf_counter() - t0) * 1000),
            }

        if cmd == "focus":
            win = self._find_target_window(kw, user32)
            if not win:
                return {"ok": False, "error": "Window not found"}
            h_ptr = wintypes.HWND(int(win["hwnd"]))
            if user32.IsIconic(h_ptr):
                user32.ShowWindow(h_ptr, 9)
            ok_fg = bool(user32.SetForegroundWindow(h_ptr))
            return {"ok": True, "window": win, "foreground": ok_fg, "ms": int((time.perf_counter() - t0) * 1000)}

        if cmd in ("tree", "window_signature"):
            win = self._find_target_window(kw, user32)
            if not win:
                return {"ok": False, "error": "Window not found"}
            items = self._collect_cached(
                hwnd=int(win["hwnd"]),
                win=win,
                user32=user32,
                mod=mod,
                uia=uia,
                true_cond=true_cond,
                cr=cr,
                max_nodes=int(kw.get("max_nodes", 120)),
                timeout_ms=int(kw.get("timeout_ms", 800)),
                interactive_only=bool(kw.get("interactive_only", True)),
                find_re=str(kw.get("find_regex") or ""),
                ctype_filter=str(kw.get("control_type") or ""),
                auto_id_filter=str(kw.get("automation_id") or ""),
            )
            elements = [info for info, _ in items]
            return {
                "ok": True,
                "window": win,
                "elements": elements,
                "count": len(elements),
                "backend": "com_mta",
                "ms": int((time.perf_counter() - t0) * 1000),
            }

        if cmd in ("invoke_element", "find_element", "set_value"):
            win = self._find_target_window(kw, user32)
            if not win:
                return {"ok": False, "error": "Window not found"}
            items = self._collect_cached(
                hwnd=int(win["hwnd"]),
                win=win,
                user32=user32,
                mod=mod,
                uia=uia,
                true_cond=true_cond,
                cr=cr,
                max_nodes=40,
                timeout_ms=int(kw.get("timeout_ms", 1200)),
                interactive_only=False,
                find_re=str(kw.get("name_regex") or ""),
                ctype_filter=str(kw.get("control_type") or ""),
                auto_id_filter=str(kw.get("automation_id") or ""),
            )
            if not items:
                return {"ok": False, "error": "Element not found", "window": win, "ms": int((time.perf_counter() - t0) * 1000)}
            idx = int(kw.get("index", 0))
            if idx < 0 or idx >= len(items):
                return {"ok": False, "error": f"Element index {idx} out of range ({len(items)})"}
            info, el = items[idx]
            dry = bool(kw.get("dry_run", False))
            prefer_pat = bool(kw.get("prefer_pattern", True))

            if cmd == "find_element" or dry:
                return {
                    "ok": True,
                    "dry_run": dry,
                    "element": info,
                    "window": win,
                    "total": len(items),
                    "backend": "com_mta",
                    "ms": int((time.perf_counter() - t0) * 1000),
                }

            if cmd == "set_value":
                val = str(kw.get("value") or "")
                if prefer_pat:
                    try:
                        raw_vp = el.GetCachedPattern(_PAT_VALUE)
                        if raw_vp:
                            vp = raw_vp.QueryInterface(mod.IUIAutomationValuePattern)
                            vp.SetValue(val)
                            return {
                                "ok": True,
                                "via": "value_pattern",
                                "element": info,
                                "window": win,
                                "backend": "com_mta",
                                "ms": int((time.perf_counter() - t0) * 1000),
                            }
                    except Exception:
                        pass
                    try:
                        raw_lp = el.GetCachedPattern(_PAT_LEGACY)
                        if raw_lp:
                            lp = raw_lp.QueryInterface(mod.IUIAutomationLegacyIAccessiblePattern)
                            lp.SetValue(val)
                            return {
                                "ok": True,
                                "via": "legacy_set_value",
                                "element": info,
                                "window": win,
                                "backend": "com_mta",
                                "ms": int((time.perf_counter() - t0) * 1000),
                            }
                    except Exception:
                        pass
                return {
                    "ok": True,
                    "fallback_type": True,
                    "element": info,
                    "window": win,
                    "backend": "com_mta",
                    "ms": int((time.perf_counter() - t0) * 1000),
                }

            # invoke_element: для CheckBox предпочитаем TogglePattern, далее Invoke/Select/Legacy/BM_CLICK
            if prefer_pat:
                used = ""
                if info.get("type") == "CheckBox":
                    try:
                        raw_tp = el.GetCachedPattern(_PAT_TOGGLE)
                        if raw_tp:
                            raw_tp.QueryInterface(mod.IUIAutomationTogglePattern).Toggle()
                            used = "toggle_pattern"
                    except Exception:
                        pass
                if not used:
                    try:
                        raw_ip = el.GetCachedPattern(_PAT_INVOKE)
                        if raw_ip:
                            raw_ip.QueryInterface(mod.IUIAutomationInvokePattern).Invoke()
                            used = "invoke_pattern"
                    except Exception:
                        pass
                if not used:
                    try:
                        raw_sp = el.GetCachedPattern(_PAT_SELECTION_ITEM)
                        if raw_sp:
                            raw_sp.QueryInterface(mod.IUIAutomationSelectionItemPattern).Select()
                            used = "select_pattern"
                    except Exception:
                        pass
                if not used:
                    try:
                        raw_tp = el.GetCachedPattern(_PAT_TOGGLE)
                        if raw_tp:
                            raw_tp.QueryInterface(mod.IUIAutomationTogglePattern).Toggle()
                            used = "toggle_pattern"
                    except Exception:
                        pass
                if not used:
                    try:
                        raw_lp = el.GetCachedPattern(_PAT_LEGACY)
                        if raw_lp:
                            lp = raw_lp.QueryInterface(mod.IUIAutomationLegacyIAccessiblePattern)
                            def_act = str(lp.CurrentDefaultAction or "").strip()
                            if def_act:
                                lp.DoDefaultAction()
                                used = "legacy_default_action"
                    except Exception:
                        pass
                if not used and info.get("hwnd") and info.get("type") == "Button":
                    if user32.PostMessageW(wintypes.HWND(int(info["hwnd"])), _BM_CLICK, 0, 0):
                        used = "win32_bm_click"
                if used:
                    return {
                        "ok": True,
                        "via": used,
                        "element": info,
                        "window": win,
                        "backend": "com_mta",
                        "ms": int((time.perf_counter() - t0) * 1000),
                    }
            return {
                "ok": True,
                "fallback_click": True,
                "element": info,
                "window": win,
                "backend": "com_mta",
                "ms": int((time.perf_counter() - t0) * 1000),
            }

        return {"ok": False, "error": f"Unknown UIA COM cmd: {cmd}"}


class _Ps1UiaWorker:
    """Legacy PowerShell fallback kept behind DESKPILOT_UIA_BACKEND=ps1 for safe rollback."""

    def __init__(self, worker_ps1: str | None = None):
        if worker_ps1 is None:
            worker_ps1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uia_worker.ps1")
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

    def call(self, cmd: str, **kwargs) -> dict:
        with self._lock:
            self._seq += 1
            payload = {"id": self._seq, "cmd": cmd, **kwargs}
            try:
                return self._send_locked(payload)
            except Exception:
                self._stop_locked()
                return self._send_locked(payload)

    def _send_locked(self, payload: dict) -> dict:
        self._ensure_started()
        assert self._proc is not None and self._proc.stdin and self._proc.stdout
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()
        line = self._proc.stdout.readline()
        if not line:
            raise RuntimeError("UIA worker closed unexpectedly")
        return json.loads(line)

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


class UiaWorker:
    """Unified UI Automation façade: native COM CUIAutomation8 (MTA) with automatic PowerShell fallback."""

    def __init__(self, worker_ps1: str | None = None, backend: str | None = None):
        mode = (backend or os.environ.get("DESKPILOT_UIA_BACKEND", "com")).strip().lower()
        self._ps1 = _Ps1UiaWorker(worker_ps1=worker_ps1)
        self._com: _ComUiaThread | None = None
        self.backend = "ps1"
        if mode in ("com", "auto") and os.name == "nt":
            try:
                self._com = _ComUiaThread()
                self.backend = "com"
            except Exception:
                self._com = None
                self.backend = "ps1"

    def call(self, cmd: str, **kwargs) -> dict:
        if self._com is not None:
            res = self._com.call(cmd, kwargs)
            if res.get("ok") or cmd in ("check_modal", "foreground"):
                return res
            # Не запускаем ps1 fallback для штатных промахов вроде Element not found
            err = str(res.get("error") or "")
            if err in ("Element not found", "Window not found") or "out of range" in err:
                return res
            return self._ps1.call(cmd, **kwargs)
        if cmd in ("check_modal", "foreground"):
            return {"ok": True, "modal_detected": False, "modals": [], "hwnd": 0, "title": "", "class": ""}
        return self._ps1.call(cmd, **kwargs)

    def close(self) -> None:
        if self._com is not None:
            self._com.close()
        self._ps1.close()

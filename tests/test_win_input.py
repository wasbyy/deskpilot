"""Unit tests for multi-monitor aliases, Monitor Fence, coordinate normalization, and interrupt guard."""

from __future__ import annotations

from deskpilot.core import win_capture, win_input
from deskpilot.desktop_daemon import DesktopState


def test_abs_to_norm_mixed_negative_virtual_desktop():
    vrect = (-3072, 0, 7992, 2353)
    assert win_input.abs_to_norm(-3072, 0, vrect) == (0, 0)
    assert win_input.abs_to_norm(-3072 + 7991, 2352, vrect) == (65535, 65535)
    nx, ny = win_input.abs_to_norm(-1500, 1000, vrect)
    assert 0 < nx < 65535 and 0 < ny < 65535


def test_assign_aliases_and_resolve_three_monitors():
    raw = [
        {"dev": "D3", "primary": False, "x": 3840, "y": 111, "w": 1080, "h": 1920, "taskbar_h": 48, "dpi": 96},
        {"dev": "D1", "primary": False, "x": -3072, "y": 433, "w": 3072, "h": 1920, "taskbar_h": 84, "dpi": 168},
        {"dev": "D2", "primary": True, "x": 0, "y": 0, "w": 3840, "h": 2160, "taskbar_h": 84, "dpi": 168},
    ]
    screens = win_capture.assign_aliases(raw)
    assert [m["alias"] for m in screens] == ["left", "center", "right"]
    assert win_capture.resolve_display("left", screens)["x"] == -3072
    assert win_capture.resolve_display("primary", screens)["alias"] == "center"
    assert win_capture.resolve_display("right", screens)["dpi"] == 96


def test_point_in_monitor_fence():
    left = {"alias": "left", "is_all": False, "x": -3072, "y": 433, "w": 3072, "h": 1920}
    assert win_capture.point_in_monitor(-1500, 900, left) is True
    assert win_capture.point_in_monitor(500, 500, left) is False


def test_user_interrupt_guard(tmp_path):
    st = DesktopState(str(tmp_path))
    try:
        cur = win_input.get_cursor_pos()
        assert st._check_user_interrupt(cur) is None
        intr = st._check_user_interrupt((cur[0] + 400, cur[1] + 400))
        assert intr is not None and intr["code"] == "USER_INTERRUPTED"
    finally:
        st.close()

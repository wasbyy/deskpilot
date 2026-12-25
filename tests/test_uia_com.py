"""Tests for native COM CUIAutomation8 worker on dedicated MTA thread and fast Win32 EnumWindows."""

from __future__ import annotations

import os
import sys

import pytest

from deskpilot.core.uia_worker import UiaWorker


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UI Automation only")
def test_uia_com_windows_fast_and_modal_check():
    worker = UiaWorker(backend="com")
    try:
        assert worker.backend == "com"
        wres = worker.call("windows")
        assert wres["ok"] is True
        assert wres["ms"] < 150
        assert isinstance(wres["windows"], list)

        fg = worker.call("foreground")
        assert fg["ok"] is True

        m = worker.call("check_modal")
        assert m["ok"] is True and isinstance(m["modal_detected"], bool)
    finally:
        worker.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_uia_com_tray_tree_cached():
    worker = UiaWorker(backend="com")
    try:
        wres = worker.call("windows", window_regex="^Shell_TrayWnd$")
        if not wres.get("windows"):
            pytest.skip("Shell_TrayWnd not visible")
        hwnd = wres["windows"][0]["hwnd"]
        tres = worker.call("tree", hwnd=hwnd, max_nodes=30, interactive_only=False)
        assert tres["ok"] is True
        assert tres["backend"] == "com_mta"
        assert tres["count"] >= 1
    finally:
        worker.close()

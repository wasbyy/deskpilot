"""Tests for Verified Speculative Batching (pre/post, WAL, UNKNOWN_COMMIT, recovery_packet) and SQLite UIStateGraph."""

from __future__ import annotations

import numpy as np

from deskpilot.core.speculative import run_speculative_batch
from deskpilot.core.state_graph import UIStateGraph, compute_desktop_sig, compute_vnc_sig, hamming_distance


def test_state_graph_signatures_sensitive_and_quarantine(tmp_path):
    db = tmp_path / "graph.db"
    g = UIStateGraph(str(db))
    try:
        win_ok = {"class": "WinForm", "title": "Order #12345"}
        win_other = {"class": "WinForm", "title": "Order #99999"}
        s1 = compute_desktop_sig(win_ok, [{"type": "Button", "automation_id": "SaveBtn", "is_password": False}])
        s2 = compute_desktop_sig(win_other, [{"type": "Button", "automation_id": "SaveBtn", "is_password": False}])
        assert s1["sig"] == s2["sig"] and not s1["sensitive"]

        # Парольные окна никогда не кэшируются
        s_pw = compute_desktop_sig({"class": "WinForm", "title": "Sign In"}, [{"type": "Edit", "is_password": True}])
        assert s_pw["sensitive"] is True
        assert g.upsert_state(s_pw) is False
        assert g.save_edge("login_btn", s_pw["sig"], {"name_regex": "OK"}, sensitive=True) is False
        assert g.get_edge("login_btn") is None

        # Карантин после 2 подряд провалов
        assert g.save_edge("save_order", s1["sig"], {"automation_id": "SaveBtn"}, norm_xy=[0.5, 0.8]) is True
        assert g.record_edge_outcome("save_order", False) == "ACTIVE"
        assert g.record_edge_outcome("save_order", False) == "STALE"
        assert g.get_edge("save_order")["status"] == "STALE"
        assert g.record_edge_outcome("save_order", True) == "ACTIVE"

        # VNC dHash устойчив к изменению нижней панели часов
        f1 = np.full((240, 320, 3), 240, dtype=np.uint8)
        f1[40:120, 40:200] = 30
        f2 = f1.copy()
        f2[200:240, :] = 10  # часы/таскбар внизу
        v1 = compute_vnc_sig(f1, ocr_lines=[{"text": "Report 2026"}], ignore_bottom_px=48)
        v2 = compute_vnc_sig(f2, ocr_lines=[{"text": "Report 2026"}], ignore_bottom_px=48)
        assert hamming_distance(int(v1["dhash"], 16), int(v2["dhash"], 16)) == 0
        assert v1["sig"] == v2["sig"]
    finally:
        g.close()


def test_speculative_batch_modal_abort_and_irreversible_no_retry(tmp_path):
    db = tmp_path / "graph.db"
    g = UIStateGraph(str(db))
    try:
        frame = np.full((300, 400, 3), 200, dtype=np.uint8)
        calls = []

        # 1) Внезапная модалка останавливает шаг с dispatched=False
        res_modal = run_speculative_batch(
            steps=[
                {"id": "s0", "action": "click", "x": 100, "y": 100, "effect": "reversible"},
                {"id": "s1", "action": "click", "x": 200, "y": 150, "effect": "irreversible", "pre": {"no_modal": True}},
                {"id": "s2", "action": "click", "x": 250, "y": 200},
            ],
            execute_step=lambda a, s, d: (calls.append(s.get("id")) or {"ok": True}),
            capture_frame=lambda: (frame, (0, 0), 0),
            ocr_fn=None,
            check_interrupt=None,
            check_modal=lambda: {"modal_detected": len(calls) >= 1, "modals": [{"title": "Confirm?"}]},
            get_env=lambda: {"display": "right"},
            get_win_title=lambda: "Main",
            check_uia=None,
            get_clipboard=None,
            get_state_sig=lambda f: "sig1",
            get_cursor_xy=None,
            cache_dir=str(tmp_path),
            state_graph=g,
        )
        assert res_modal["ok"] is False
        assert calls == ["s0"]
        rp = res_modal["recovery_packet"]
        assert rp["status"] == "MODAL_BLOCKED"
        assert rp["failed_step"]["dispatched"] is False
        assert rp["remaining_ids"] == ["s1", "s2"]
        assert rp["committed_prefix"][0]["id"] == "s0"
        assert rp["evidence"]["crop_path"] is not None

        # 2) Необратимый шаг при провале post получает UNKNOWN_COMMIT и НЕ повторяется
        irrev_calls = 0

        def _exec_irrev(a, s, d):
            nonlocal irrev_calls
            irrev_calls += 1
            return {"ok": True}

        res_u = run_speculative_batch(
            steps=[
                {
                    "id": "submit_btn",
                    "action": "click",
                    "x": 120,
                    "y": 120,
                    "effect": "irreversible",
                    "retry": {"max": 2},
                    "post": {"roi_diff": {"r": 32, "min_samples": 10}},
                }
            ],
            execute_step=_exec_irrev,
            capture_frame=lambda: (frame, (0, 0), 0),  # кадр не поменялся -> post failed
            ocr_fn=None,
            check_interrupt=None,
            check_modal=None,
            get_env=lambda: {"display": "right"},
            get_win_title=None,
            check_uia=None,
            get_clipboard=None,
            get_state_sig=lambda f: "sig1",
            get_cursor_xy=None,
            cache_dir=str(tmp_path),
            state_graph=g,
        )
        assert res_u["ok"] is False
        assert irrev_calls == 1, "Irreversible step must never auto-retry after dispatch!"
        assert res_u["recovery_packet"]["status"] == "UNKNOWN_COMMIT"
        assert res_u["recovery_packet"]["failed_step"]["dispatched"] is True
        wal = g.list_wal(res_u["batch_id"])
        assert len(wal) == 1 and wal[0]["status"] == "UNKNOWN_COMMIT"
    finally:
        g.close()


def test_desktop_batch_bare_list_and_sleep_seconds(tmp_path):
    from deskpilot.desktop_daemon import DesktopState

    st = DesktopState(str(tmp_path))
    try:
        # Голый массив [...] и sleep с ключом "seconds" вместо "ms"
        res = st.op_batch([{"action": "sleep", "seconds": 0.02, "dry_run": True}])
        assert res["ok"] is True
        assert res["results"][0]["slept_ms"] == 20

        # Строка JSON с одним объектом шага
        res2 = st.op_batch('[{"action": "sleep", "sec": 0.05, "dry_run": true}]')
        assert res2["ok"] is True
        assert res2["results"][0]["slept_ms"] == 50
    finally:
        st.close()

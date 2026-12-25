"""Verified Speculative Batching (pre/post guards, adaptive settle, WAL for irreversible steps, recovery_packet)."""

from __future__ import annotations

import os
import re
import time
import uuid
from typing import Callable

import numpy as np

from deskpilot.core.vision import draw_ruler, filter_ocr_lines, save_image
from deskpilot.core.win_capture import extract_dirty_tiles

_DEFAULT_IRREVERSIBLE_RE = re.compile(
    r"\b(send|submit|delete|remove|pay|buy|confirm|overwrite|отправить|удалить|оплатить|купить|подтвердить|перезаписать)\b",
    re.IGNORECASE,
)


def _roi_changed(
    before_bgr: np.ndarray | None,
    after_bgr: np.ndarray | None,
    cx_rel: int,
    cy_rel: int,
    radius: int = 48,
    min_samples: int = 12,
    threshold: int = 36,
) -> tuple[bool, int]:
    if before_bgr is None or after_bgr is None or before_bgr.shape != after_bgr.shape:
        return True, 999999
    h, w = before_bgr.shape[:2]
    x1 = max(0, int(cx_rel) - radius)
    y1 = max(0, int(cy_rel) - radius)
    x2 = min(w, int(cx_rel) + radius)
    y2 = min(h, int(cy_rel) + radius)
    if x2 <= x1 or y2 <= y1:
        return False, 0
    a = before_bgr[y1:y2:2, x1:x2:2].astype(np.int16)
    b = after_bgr[y1:y2:2, x1:x2:2].astype(np.int16)
    cnt = int((np.abs(a - b).sum(axis=2) > threshold).sum())
    return cnt >= min_samples, cnt


def _infer_effect(step: dict, action: str) -> tuple[str, bool]:
    eff = str(step.get("effect") or "").strip().lower()
    if eff not in ("readonly", "reversible", "irreversible"):
        if action in ("windows", "tree", "ocr", "diff_crop", "screenshot", "wait_stable", "wait_text", "expect_text", "wait_element", "find_icon", "expect_icon", "expect_window", "sleep"):
            eff = "readonly"
        else:
            blob = " ".join(str(step.get(k) or "") for k in ("id", "find", "name_regex", "text", "automation_id"))
            eff = "irreversible" if _DEFAULT_IRREVERSIBLE_RE.search(blob) else "reversible"
    if "idempotent" in step:
        idem = bool(step["idempotent"])
    else:
        idem = eff == "readonly" or action in ("set_value", "focus", "move")
    return eff, idem


def _eval_rel_region(region_spec: str, frame_w: int, frame_h: int) -> tuple[int, int, int, int] | None:
    if not region_spec:
        return None
    s = str(region_spec).strip()
    if s.startswith("rel:"):
        parts = [float(p) for p in s[4:].split(",")]
        if len(parts) == 4:
            rx = max(0, min(frame_w - 1, int(round(parts[0] * frame_w))))
            ry = max(0, min(frame_h - 1, int(round(parts[1] * frame_h))))
            rw = max(1, min(frame_w - rx, int(round(parts[2] * frame_w))))
            rh = max(1, min(frame_h - ry, int(round(parts[3] * frame_h))))
            return (rx, ry, rw, rh)
    m = re.match(r"^\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*$", s)
    if m:
        rx, ry, rw, rh = (int(m.group(i)) for i in range(1, 5))
        return (
            max(0, min(frame_w - 1, rx)),
            max(0, min(frame_h - 1, ry)),
            max(1, min(frame_w - rx, rw)),
            max(1, min(frame_h - ry, rh)),
        )
    return None


def _call_ocr(ocr_fn: Callable, img: np.ndarray, reg: tuple[int, int, int, int] | None, origin: tuple[int, int], lang: str = "") -> dict:
    if lang:
        try:
            return ocr_fn(img, reg, origin, lang)
        except TypeError:
            pass
    return ocr_fn(img, reg, origin)


def _check_cheap_post_ready(
    post: dict,
    get_win_title: Callable[[], str] | None,
    check_uia: Callable[[dict], dict] | None,
    get_clipboard: Callable[[], str] | None,
) -> bool:
    if not post:
        return False
    # Если заданы визуальные условия, досрочный выход из settle небезопасен
    if post.get("roi_diff") or post.get("ocr_crop"):
        return False
    has_cheap = False
    if post.get("win_title_re") and get_win_title is not None:
        has_cheap = True
        if not re.search(str(post["win_title_re"]), get_win_title(), re.IGNORECASE):
            return False
    if post.get("uia_exists") and check_uia is not None:
        has_cheap = True
        if not check_uia(post["uia_exists"]).get("ok"):
            return False
    if post.get("uia_gone") and check_uia is not None:
        has_cheap = True
        if check_uia(post["uia_gone"]).get("ok"):
            return False
    if post.get("clipboard_re") and get_clipboard is not None:
        has_cheap = True
        if not re.search(str(post["clipboard_re"]), get_clipboard(), re.IGNORECASE):
            return False
    return has_cheap


def _save_evidence_crop(
    frame_bgr: np.ndarray | None,
    out_path: str,
    focus_xy_rel: tuple[int, int] | None,
    origin: tuple[int, int],
    box_size: int = 540,
) -> tuple[str | None, list[int] | None]:
    if frame_bgr is None or frame_bgr.size == 0:
        return None, None
    h, w = frame_bgr.shape[:2]
    ox, oy = int(origin[0]), int(origin[1])
    if focus_xy_rel is not None:
        fx, fy = focus_xy_rel
        half = box_size // 2
        x1 = max(0, min(w - 1, fx - half))
        y1 = max(0, min(h - 1, fy - half))
        x2 = min(w, x1 + box_size)
        y2 = min(h, y1 + box_size)
    else:
        x1, y1, x2, y2 = 0, 0, min(w, 960), min(h, 640)
    crop = frame_bgr[y1:y2, x1:x2]
    ruled = draw_ruler(crop, ox + x1, oy + y1, 1.0, 1.0)
    save_image(out_path, ruled, fmt="png")
    return out_path, [ox + x1, oy + y1, x2 - x1, y2 - y1]


def run_speculative_batch(
    *,
    steps: list[dict],
    execute_step: Callable[[str, dict, bool], dict],
    capture_frame: Callable[[], tuple[np.ndarray, tuple[int, int], int]],
    ocr_fn: Callable[[np.ndarray, tuple[int, int, int, int] | None, tuple[int, int]], dict] | None,
    check_interrupt: Callable[[tuple[int, int] | None], dict | None] | None,
    check_modal: Callable[[], dict] | None,
    get_env: Callable[[], dict],
    get_win_title: Callable[[], str] | None,
    check_uia: Callable[[dict], dict] | None,
    get_clipboard: Callable[[], str] | None,
    get_state_sig: Callable[[np.ndarray], str] | None,
    get_cursor_xy: Callable[[], tuple[int, int] | None] | None,
    cache_dir: str,
    state_graph=None,
    stop_on_error: bool = True,
    global_dry: bool = False,
    abort_on_jump: bool = False,
    jump_threshold: float = 0.25,
) -> dict:
    """Execute a step batch with fast CPU pre/post guards, adaptive settle, WAL commits, and recovery_packet."""
    t0 = time.perf_counter()
    batch_id = f"b_{uuid.uuid4().hex[:6]}"
    results: list[dict] = []
    committed_prefix: list[dict] = []
    expected_cursor: tuple[int, int] | None = None
    baseline_frame: np.ndarray | None = None
    baseline_origin: tuple[int, int] = (0, 0)
    baseline_ign = 48

    if abort_on_jump or any(isinstance(s, dict) and (s.get("pre") or s.get("post") or s.get("settle")) for s in steps):
        try:
            baseline_frame, baseline_origin, baseline_ign = capture_frame()
        except Exception:
            baseline_frame = None

    def _build_recovery(
        status: str,
        step_idx: int,
        step_id: str,
        action: str,
        effect: str,
        dispatched: bool,
        violated_guard: dict,
        focus_abs_xy: tuple[int, int] | None,
        cur_frame: np.ndarray | None,
        cur_origin: tuple[int, int],
        resume_hint: str,
    ) -> dict:
        focus_rel = (
            (focus_abs_xy[0] - cur_origin[0], focus_abs_xy[1] - cur_origin[1])
            if focus_abs_xy is not None
            else None
        )
        crop_out = os.path.join(cache_dir, f"fail_{batch_id}_s{step_idx}.png")
        crop_path, crop_box = _save_evidence_crop(cur_frame, crop_out, focus_rel, cur_origin)
        env = get_env() if get_env else {}
        sig_now = None
        if cur_frame is not None and get_state_sig is not None:
            try:
                sig_now = get_state_sig(cur_frame)
            except Exception:
                sig_now = None
        env["state_sig"] = sig_now
        env["modal_detected"] = bool(violated_guard.get("kind") == "no_modal" or env.get("modal_detected"))
        remaining_ids = [
            str(steps[j].get("id") or f"s{j}") if isinstance(steps[j], dict) else f"s{j}"
            for j in range(step_idx, len(steps))
        ]
        return {
            "status": status,
            "batch_id": batch_id,
            "failed_step": {
                "index": step_idx,
                "id": step_id,
                "op": action,
                "effect": effect,
                "dispatched": dispatched,
            },
            "violated_guard": violated_guard,
            "committed_prefix": committed_prefix,
            "remaining_ids": remaining_ids,
            "env": env,
            "evidence": {
                "crop_path": crop_path,
                "crop_box": crop_box,
            },
            "resume_hint": resume_hint,
        }

    ok_all = True
    recovery_packet: dict | None = None

    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            cur_f, cur_o = baseline_frame, baseline_origin
            if cur_f is None:
                try:
                    cur_f, cur_o, _ = capture_frame()
                except Exception:
                    pass
            violated = {"phase": "pre", "kind": "invalid_step", "expected": "dict", "actual": type(step).__name__}
            recovery_packet = _build_recovery(
                "INVALID_STEP", i, f"s{i}", "", "readonly", False, violated, None, cur_f, cur_o, "fix_step_json_object"
            )
            results.append({"step": i, "id": f"s{i}", "action": "", "ok": False, "code": "INVALID_STEP", "error": "Step must be a JSON object"})
            ok_all = False
            if stop_on_error:
                break
            continue
        action = str(step.get("action") or step.get("op") or "").lower().replace("-", "_")
        step_id = str(step.get("id") or f"s{i}")
        step_dry = global_dry or bool(step.get("dry_run", False))
        effect, idempotent = _infer_effect(step, action)
        pre = step.get("pre") or {}
        post = step.get("post") or {}
        settle_cfg = step.get("settle") or {}
        retry_cfg = step.get("retry") or {}
        max_retry = int(retry_cfg.get("max", 0))
        if effect == "irreversible":
            # Необратимый шаг никогда не повторяется после отправки
            max_retry = 0
        else:
            max_retry = max(0, min(2, max_retry))

        target_xy: tuple[int, int] | None = None
        if "x" in step and "y" in step and int(step.get("x", -1)) >= 0 and int(step.get("y", -1)) >= 0:
            target_xy = (int(step["x"]), int(step["y"]))

        # 1. Проверка перехвата мыши пользователем (включая pattern-шаги)
        if not step_dry and check_interrupt is not None and action not in ("sleep", "windows", "tree", "ocr", "diff_crop", "screenshot"):
            intr = check_interrupt(expected_cursor)
            if intr:
                cur_f, cur_o = baseline_frame, baseline_origin
                try:
                    cur_f, cur_o, _ = capture_frame()
                except Exception:
                    pass
                recovery_packet = _build_recovery(
                    "USER_INTERRUPTED",
                    i,
                    step_id,
                    action,
                    effect,
                    False,
                    {"phase": "pre", "kind": "user_interrupt", "actual": intr.get("error")},
                    target_xy,
                    cur_f,
                    cur_o,
                    "user_took_mouse_confirm_before_resuming",
                )
                results.append({"step": i, "id": step_id, "action": action, **intr})
                ok_all = False
                break

        # 2. Предусловия (pre) и защита от внезапного модального окна / скачка экрана
        pre_frame = baseline_frame
        pre_origin = baseline_origin
        pre_ign = baseline_ign
        if (abort_on_jump or pre or post) and action != "sleep":
            try:
                pre_frame, pre_origin, pre_ign = capture_frame()
            except Exception:
                pass

        if abort_on_jump and pre.get("max_jump") is None and action in ("click", "click_element", "set_value", "click_text", "click_icon", "key", "type", "scroll"):
            pre = {**pre, "max_jump": jump_threshold}

        if pre and not step_dry:
            guard_fail = None
            status_code = "ABORTED_PRE"

            if pre.get("no_modal") and check_modal is not None:
                mres = check_modal()
                if mres.get("modal_detected"):
                    modals = mres.get("modals") or []
                    mtitle = modals[0].get("title", "modal") if modals else "modal"
                    guard_fail = {"phase": "pre", "kind": "no_modal", "expected": True, "actual": f"Dialog: {mtitle}"}
                    status_code = "MODAL_BLOCKED"

            if guard_fail is None and pre.get("win_title_re") and get_win_title is not None:
                actual_title = get_win_title()
                if not re.search(str(pre["win_title_re"]), actual_title, re.IGNORECASE):
                    guard_fail = {"phase": "pre", "kind": "win_title_re", "expected": pre["win_title_re"], "actual": actual_title}

            if guard_fail is None and pre.get("max_jump") is not None and baseline_frame is not None and pre_frame is not None:
                dr = extract_dirty_tiles(baseline_frame, pre_frame, ignore_bottom_px=pre_ign)
                if dr["changed_ratio"] > float(pre["max_jump"]) or dr["resized"]:
                    guard_fail = {
                        "phase": "pre",
                        "kind": "max_jump",
                        "expected": float(pre["max_jump"]),
                        "actual": round(dr["changed_ratio"], 3),
                    }
                    status_code = "SCREEN_JUMP"

            if guard_fail is None and pre.get("state_sig") and pre_frame is not None and get_state_sig is not None:
                sig_actual = get_state_sig(pre_frame)
                if sig_actual != str(pre["state_sig"]):
                    guard_fail = {"phase": "pre", "kind": "state_sig", "expected": pre["state_sig"], "actual": sig_actual}

            if guard_fail is None and pre.get("uia_exists") and check_uia is not None:
                ures = check_uia(pre["uia_exists"])
                if not ures.get("ok"):
                    guard_fail = {"phase": "pre", "kind": "uia_exists", "expected": pre["uia_exists"], "actual": "missing"}

            if guard_fail is None and pre.get("ocr_crop") and ocr_fn is not None and pre_frame is not None:
                oc = pre["ocr_crop"]
                fh, fw = pre_frame.shape[:2]
                reg = _eval_rel_region(oc.get("region", ""), fw, fh)
                ores = _call_ocr(ocr_fn, pre_frame, reg, pre_origin, str(oc.get("lang") or ""))
                _, cnt = filter_ocr_lines(ores.get("lines"), find_re=str(oc.get("match_re") or ""))
                if cnt == 0:
                    guard_fail = {"phase": "pre", "kind": "ocr_crop", "expected": oc.get("match_re"), "actual": "no_match"}

            if guard_fail is not None:
                recovery_packet = _build_recovery(
                    status_code,
                    i,
                    step_id,
                    action,
                    effect,
                    False,
                    guard_fail,
                    target_xy,
                    pre_frame,
                    pre_origin,
                    "step_not_dispatched_safe_to_retry_after_handling_guard",
                )
                results.append({"step": i, "id": step_id, "action": action, "ok": False, "code": status_code, "guard": guard_fail})
                ok_all = False
                if stop_on_error:
                    break
                continue

        # 3. Выполнение шага (с записью WAL INTENT перед необратимой операцией)
        attempt = 0
        step_ok = False
        dispatched = False
        wal_id = None
        last_r: dict = {}
        last_guard: dict | None = None
        after_frame = pre_frame

        while attempt <= max_retry:
            attempt += 1
            if effect == "irreversible" and not step_dry and state_graph is not None and wal_id is None:
                wal_id = f"w_{uuid.uuid4().hex[:8]}"
                sig_b = get_state_sig(pre_frame) if (pre_frame is not None and get_state_sig is not None) else None
                state_graph.write_wal_intent(wal_id, batch_id, i, step_id, action, state_sig_before=sig_b)

            dispatched = True
            try:
                last_r = execute_step(action, step, step_dry)
            except Exception as exc:
                last_r = {"ok": False, "error": str(exc)}

            if not last_r.get("ok"):
                if effect == "irreversible" or not idempotent or attempt > max_retry:
                    break
                time.sleep(0.08)
                continue

            # Обновляем ожидаемый курсор, если шаг двигал физическую мышь
            if not step_dry and get_cursor_xy is not None:
                if action in ("click", "move", "drag", "scroll", "click_text", "click_icon") or last_r.get("fallback_click"):
                    expected_cursor = get_cursor_xy()
                    if action == "move" and "x" in step and "y" in step:
                        expected_cursor = (int(step["x"]), int(step["y"]))
            el = last_r.get("element") or last_r.get("target") or {}
            if el.get("cx") is not None and el.get("cy") is not None:
                target_xy = (int(el["cx"]), int(el["cy"]))

            # 4. Адаптивное ожидание покоя (event-driven settle) с ранним выходом по post
            if not step_dry and settle_cfg.get("mode") == "auto":
                min_ms = max(0, int(settle_cfg.get("min_ms", 30)))
                quiet_ms = max(40, int(settle_cfg.get("quiet_ms", 120)))
                max_ms = max(min_ms + quiet_ms, int(settle_cfg.get("max_ms", 1500)))
                time.sleep(min_ms / 1000.0)
                t_settle = time.perf_counter()
                deadline = t_settle + (max_ms / 1000.0)
                quiet_since: float | None = None
                prev_sf = pre_frame
                while time.perf_counter() < deadline:
                    try:
                        cur_sf, pre_origin, pre_ign = capture_frame()
                    except Exception:
                        break
                    dr_s = extract_dirty_tiles(prev_sf, cur_sf, ignore_bottom_px=pre_ign)
                    prev_sf = cur_sf
                    after_frame = cur_sf
                    if _check_cheap_post_ready(post, get_win_title, check_uia, get_clipboard):
                        break
                    if dr_s["only_caret_or_noise"]:
                        if quiet_since is None:
                            quiet_since = time.perf_counter()
                        if (time.perf_counter() - quiet_since) * 1000.0 >= quiet_ms:
                            break
                    else:
                        quiet_since = None
                    time.sleep(0.03)
            elif not step_dry and post:
                try:
                    after_frame, pre_origin, pre_ign = capture_frame()
                except Exception:
                    after_frame = pre_frame

            # 5. Быстрые постусловия (post) на CPU (2-15 мс, кроме опционального ocr_crop на commit-границах)
            last_guard = None
            if post and not step_dry:
                if post.get("roi_diff") and pre_frame is not None and after_frame is not None:
                    rd = post["roi_diff"]
                    radius = int(rd.get("r", 48))
                    min_s = int(rd.get("min_samples", 12))
                    if target_xy is not None:
                        tx_rel, ty_rel = target_xy[0] - pre_origin[0], target_xy[1] - pre_origin[1]
                    else:
                        tx_rel, ty_rel = after_frame.shape[1] // 2, after_frame.shape[0] // 2
                    changed, cnt = _roi_changed(pre_frame, after_frame, tx_rel, ty_rel, radius=radius, min_samples=min_s)
                    if not changed:
                        last_guard = {"phase": "post", "kind": "roi_diff", "expected": f">={min_s}", "actual": cnt}

                if last_guard is None and post.get("win_title_re") and get_win_title is not None:
                    actual_title = get_win_title()
                    if not re.search(str(post["win_title_re"]), actual_title, re.IGNORECASE):
                        last_guard = {"phase": "post", "kind": "win_title_re", "expected": post["win_title_re"], "actual": actual_title}

                if last_guard is None and post.get("uia_exists") and check_uia is not None:
                    if not check_uia(post["uia_exists"]).get("ok"):
                        last_guard = {"phase": "post", "kind": "uia_exists", "expected": post["uia_exists"], "actual": "missing"}

                if last_guard is None and post.get("uia_gone") and check_uia is not None:
                    if check_uia(post["uia_gone"]).get("ok"):
                        last_guard = {"phase": "post", "kind": "uia_gone", "expected": "absent", "actual": "still_present"}

                if last_guard is None and post.get("clipboard_re") and get_clipboard is not None:
                    clip = get_clipboard()
                    if not re.search(str(post["clipboard_re"]), clip, re.IGNORECASE):
                        last_guard = {"phase": "post", "kind": "clipboard_re", "expected": post["clipboard_re"], "actual": clip[:80]}

                if last_guard is None and post.get("ocr_crop") and ocr_fn is not None and after_frame is not None:
                    oc = post["ocr_crop"]
                    fh, fw = after_frame.shape[:2]
                    reg = _eval_rel_region(oc.get("region", ""), fw, fh)
                    ores = _call_ocr(ocr_fn, after_frame, reg, pre_origin, str(oc.get("lang") or ""))
                    _, cnt = filter_ocr_lines(ores.get("lines"), find_re=str(oc.get("match_re") or ""))
                    if cnt == 0:
                        last_guard = {"phase": "post", "kind": "ocr_crop", "expected": oc.get("match_re"), "actual": "no_match"}

            if last_guard is None:
                step_ok = True
                break
            # Повторять неидемпотентный шаг нельзя, если ROI уже изменился
            if effect == "irreversible" or (not idempotent and last_guard.get("kind") != "roi_diff") or attempt > max_retry:
                break
            time.sleep(0.08)

        if step_ok:
            if wal_id and state_graph is not None:
                state_graph.update_wal_status(wal_id, "COMMITTED")
            cp_item = {"index": i, "id": step_id, "effect": effect, "ok": True}
            if wal_id:
                cp_item["wal_id"] = wal_id
            if effect != "readonly":
                committed_prefix.append(cp_item)
            results.append({"step": i, "id": step_id, "action": action, **last_r})
            if not step_dry and after_frame is not None:
                baseline_frame = after_frame
                baseline_origin = pre_origin
                baseline_ign = pre_ign
        else:
            if after_frame is None:
                try:
                    after_frame, pre_origin, pre_ign = capture_frame()
                except Exception:
                    pass
            status_code = "UNKNOWN_COMMIT" if (effect == "irreversible" and dispatched) else "POST_FAILED"
            if wal_id and state_graph is not None:
                state_graph.update_wal_status(wal_id, status_code, detail=str(last_guard or last_r.get("error") or ""))
            hint = (
                "irreversible_step_dispatched_verify_before_retry"
                if status_code == "UNKNOWN_COMMIT"
                else "inspect_crop_and_resume_from_failed_step"
            )
            violated = last_guard or {"phase": "exec", "kind": "error", "actual": last_r.get("error", "failed")}
            recovery_packet = _build_recovery(
                status_code, i, step_id, action, effect, dispatched, violated, target_xy, after_frame, pre_origin, hint
            )
            results.append({"step": i, "id": step_id, "action": action, **last_r, "ok": False, "code": status_code, "guard": violated})
            ok_all = False
            if stop_on_error:
                break

    resp = {
        "ok": ok_all,
        "batch_id": batch_id,
        "steps_done": len(results),
        "steps_total": len(steps),
        "results": results,
        "ms": int((time.perf_counter() - t0) * 1000),
    }
    if recovery_packet is not None:
        resp["recovery_packet"] = recovery_packet
    return resp

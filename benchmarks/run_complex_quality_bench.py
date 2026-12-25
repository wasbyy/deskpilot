"""Complex 5-phase live quality benchmark (right monitor only) + 20-card multi-category RU+EN vision suite."""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import tempfile
import threading
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from deskpilot.core import win_capture, win_input
from deskpilot.core.icon_detector import detect_icons_bgr
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.vision import fold_homoglyphs
from deskpilot.daemon_client import DaemonClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMPLEX_APP_PS1 = os.path.join(REPO_ROOT, "benchmarks", "complex_app.ps1")
OUT_JSON = os.path.join(REPO_ROOT, "benchmarks", "complex_quality_results.json")


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = cur
    return prev[-1]


def _pctl(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(float(s[idx]), 2)


def _eval_lines(gt_lines: list[dict], pred_lines: list[dict]) -> dict:
    strict_errs = 0
    fold_errs = 0
    total_chars = 0
    bbox_hits = 0
    for g in gt_lines:
        txt = g["text"]
        gx, gy, gw, gh = g["x"], g["y"], g["w"], g["h"]
        gcx, gcy = gx + gw / 2.0, gy + gh / 2.0
        total_chars += len(txt)
        best = min(pred_lines, key=lambda ln: abs(ln["cy"] - gcy)) if pred_lines else None
        if best is None or abs(best["cy"] - gcy) > max(32, gh * 2):
            strict_errs += len(txt)
            fold_errs += len(txt)
            continue
        strict_errs += _levenshtein(txt, best["text"])
        fold_errs += _levenshtein(fold_homoglyphs(txt), fold_homoglyphs(best["text"]))
        bx, by, bw, bh = best["x"], best["y"], best["w"], best["h"]
        if bx <= gcx <= bx + bw and by <= gcy <= by + bh:
            bbox_hits += 1
    return {
        "strict_errs": strict_errs,
        "fold_errs": fold_errs,
        "chars": total_chars,
        "bbox_hits": bbox_hits,
        "lines": len(gt_lines),
    }


def _render_category_card(category: str, idx: int) -> tuple[np.ndarray, list[dict], list[tuple[int, int, int, int]]]:
    dark = "dark" in category or (category == "175dpi_mixed" and idx % 2 == 1)
    font_px = 23 if "175dpi" in category else (12 if "dense" in category else 14)
    w, h = (760, 290) if "175dpi" in category else (680, 250)
    bg = (26, 28, 34) if dark else (246, 247, 250)
    fg = (238, 240, 245) if dark else (22, 24, 30)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    fp = r"C:\Windows\Fonts\segoeui.ttf"
    font = ImageFont.truetype(fp, font_px) if os.path.exists(fp) else ImageFont.load_default()

    texts_map = {
        "96dpi_light": [
            f"Заказ №{100 + idx} — В обработке",
            f"Client: Vector-M #{idx + 1}",
            f"Город: Новосибирск-{10 + idx}",
            f"Status: Ready ({20 + idx}%)",
            f"Сумма: {12000 + idx * 350},50 ₽",
        ],
        "96dpi_dark": [
            f"Статус: Готово #{90 + idx}",
            f"Node-{idx + 2} / Online (OK)",
            f"ООО «Альфа-{idx + 1}»",
            "Проверка схемы: PASS",
            f"Время ответа: {14 + idx * 3} мс",
        ],
        "175dpi_mixed": [
            f"Модуль #{idx + 1}: Активен",
            f"Build 2026.0{idx + 1} (OK)",
            f"Команда: sync-node-{idx}",
            f"Ошибка: 0 / {50 + idx * 10}",
            f"Каталог: Склад-{idx + 3}",
        ],
        "dense_table_96dpi": [
            f"ID-{1000 + idx} | Вектор-М | 45 200 ₽",
            f"ID-{1010 + idx} | Альфа-С | 18 900 ₽",
            f"ID-{1020 + idx} | Норд-ИТ | 73 410 ₽",
            f"ID-{1030 + idx} | Дельта | 12 050 ₽",
            f"Итого строк: {4 + idx} шт.",
        ],
        "codes_punctuation_dark": [
            f"INV-2026/0{idx + 1}-№{40 + idx}",
            f"C:\\App\\v2\\cfg_{idx}.json",
            f"Цена: 128 450,00 ₽ (-{idx + 5}%)",
            f"user_{idx}@example.org",
            f"SHA: 9a3f-{10 + idx}c8b (VALID)",
        ],
    }
    gt = []
    y = 20
    step = font_px + (16 if "dense" in category else 22)
    for txt in texts_map[category]:
        bb = draw.textbbox((24, y), txt, font=font)
        draw.text((24, y), txt, fill=fg, font=font)
        gt.append({"text": txt, "x": bb[0], "y": bb[1], "w": bb[2] - bb[0], "h": bb[3] - bb[1]})
        y += step

    # Две мелкие бессловесные иконки на карточку (всего 40 иконок на 20 карточек)
    isz = 32 if "175dpi" in category else (18 if "dense" in category else 24)
    icons = []
    ix = w - 120
    # Иконка A: галочка
    iy1 = 44
    draw.rectangle([ix, iy1, ix + isz, iy1 + isz], fill=(16, 185, 129), outline=(10, 120, 80), width=2)
    draw.line(
        [(ix + isz * 0.2, iy1 + isz * 0.52), (ix + isz * 0.42, iy1 + isz * 0.78), (ix + isz * 0.82, iy1 + isz * 0.24)],
        fill=(255, 255, 255),
        width=max(2, isz // 8),
    )
    icons.append((ix, iy1, isz, isz))
    # Иконка B: лупа
    iy2 = 44 + isz + 44
    draw.rectangle([ix, iy2, ix + isz, iy2 + isz], fill=(59, 130, 246), outline=(29, 78, 216), width=2)
    draw.ellipse([ix + isz * 0.2, iy2 + isz * 0.2, ix + isz * 0.65, iy2 + isz * 0.65], outline=(255, 255, 255), width=2)
    draw.line([(ix + isz * 0.62, iy2 + isz * 0.62), (ix + isz * 0.84, iy2 + isz * 0.84)], fill=(255, 255, 255), width=2)
    icons.append((ix, iy2, isz, isz))

    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR), gt, icons


def bench_vision_20_cards() -> dict:
    categories = [
        "96dpi_light",
        "96dpi_dark",
        "175dpi_mixed",
        "dense_table_96dpi",
        "codes_punctuation_dark",
    ]
    cards = []
    for cat in categories:
        for i in range(4):
            img, gt, icons = _render_category_card(cat, i)
            cards.append((cat, img, gt, icons))

    out = {}
    with tempfile.TemporaryDirectory() as td:
        configs = [
            ("rapidocr_openvino", "rapidocr", "en"),
            ("winrt_en", "winrt", "en"),
            ("winrt_ru", "winrt", "ru"),
        ]
        for label, backend, lang in configs:
            worker = OcrWorker(td, backend=backend, warmup=False)
            try:
                # Прогрев
                worker.recognize_bgr(cards[0][1], dpi=96, lang=lang)
                per_cat = {c: {"strict_errs": 0, "fold_errs": 0, "chars": 0, "bbox_hits": 0, "lines": 0, "icon_hits": 0, "icon_total": 0, "lat_ms": []} for c in categories}
                for cat, img, gt, icons in cards:
                    dpi = 168 if "175dpi" in cat else 96
                    t0 = time.perf_counter()
                    res = worker.recognize_bgr(img, dpi=dpi, lang=lang)
                    dt = (time.perf_counter() - t0) * 1000.0
                    pred = res.get("lines") or []
                    st = _eval_lines(gt, pred)
                    pc = per_cat[cat]
                    for k in ("strict_errs", "fold_errs", "chars", "bbox_hits", "lines"):
                        pc[k] += st[k]
                    pc["lat_ms"].append(dt)
                    tboxes = [(ln["x"], ln["y"], ln["w"], ln["h"]) for ln in pred if "x" in ln and len(ln.get("text", "").strip()) >= 2]
                    found_icons, _ = detect_icons_bgr(img, ocr_boxes=tboxes)
                    for ix, iy, iw, ih in icons:
                        pc["icon_total"] += 1
                        if any(ix <= ic["cx"] <= ix + iw and iy <= ic["cy"] <= iy + ih for ic in found_icons):
                            pc["icon_hits"] += 1

                tot_strict = sum(v["strict_errs"] for v in per_cat.values())
                tot_fold = sum(v["fold_errs"] for v in per_cat.values())
                tot_chars = sum(v["chars"] for v in per_cat.values())
                tot_bh = sum(v["bbox_hits"] for v in per_cat.values())
                tot_ln = sum(v["lines"] for v in per_cat.values())
                tot_ih = sum(v["icon_hits"] for v in per_cat.values())
                tot_it = sum(v["icon_total"] for v in per_cat.values())
                all_lat = [x for v in per_cat.values() for x in v["lat_ms"]]
                cat_summary = {}
                for cat, v in per_cat.items():
                    cat_summary[cat] = {
                        "strict_cer_pct": round(100.0 * v["strict_errs"] / max(1, v["chars"]), 2),
                        "folded_cer_pct": round(100.0 * v["fold_errs"] / max(1, v["chars"]), 2),
                        "bbox_hit_pct": round(100.0 * v["bbox_hits"] / max(1, v["lines"]), 1),
                        "icon_hit_pct": round(100.0 * v["icon_hits"] / max(1, v["icon_total"]), 1),
                        "p50_ms": _pctl(v["lat_ms"], 50),
                    }
                out[label] = {
                    "active_backend": worker.active_backend,
                    "cards": len(cards),
                    "lines": tot_ln,
                    "icons": tot_it,
                    "strict_cer_pct": round(100.0 * tot_strict / max(1, tot_chars), 2),
                    "folded_cer_pct": round(100.0 * tot_fold / max(1, tot_chars), 2),
                    "click_in_bbox_pct": round(100.0 * tot_bh / max(1, tot_ln), 1),
                    "icon_hit_pct": round(100.0 * tot_ih / max(1, tot_it), 1),
                    "p50_ms": _pctl(all_lat, 50),
                    "p95_ms": _pctl(all_lat, 95),
                    "by_category": cat_summary,
                }
            finally:
                worker.close()
    return out


def bench_complex_live_right_monitor() -> dict:
    screens = win_capture.list_screens()
    target_alias = "right" if any(m["alias"] == "right" for m in screens) else "primary"
    mon = win_capture.resolve_display(target_alias, screens=screens)
    start_xy = win_input.get_cursor_pos()

    stop_mon = threading.Event()
    cursor_violations = [0]
    watching = [False]

    def _watch():
        while not stop_mon.is_set():
            if watching[0]:
                cx, cy = win_input.get_cursor_pos()
                if not win_capture.point_in_monitor(start_xy[0], start_xy[1], mon) and win_capture.point_in_monitor(cx, cy, mon):
                    cursor_violations[0] += 1
            time.sleep(0.005)

    w_th = threading.Thread(target=_watch, daemon=True)
    w_th.start()

    client = DaemonClient("desktop")
    phases: dict = {"display": mon["alias"]}
    app_proc = None
    occ_proc = None
    try:
        client.ensure_started()
        client.post("/scope", {"display": mon["alias"], "respect_user": False})
        with tempfile.TemporaryDirectory() as td:
            res_file = os.path.join(td, "complex_res.json")
            layout_file = os.path.join(td, "canvas_layout.json")
            app_proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    COMPLEX_APP_PS1,
                    "-X",
                    str(mon["x"] + 60),
                    "-Y",
                    str(mon["y"] + 80),
                    "-ResultFile",
                    res_file,
                    "-LayoutFile",
                    layout_file,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            we = client.post("/wait-element", {"window": "DeskPilot Complex Workbench", "find": "Validate", "timeout_sec": 10})
            assert we.get("ok"), f"complex_app failed to appear: {we}"
            win_info = client.post("/windows", {"window": "DeskPilot Complex Workbench"})
            main_hwnd = int(win_info["windows"][0]["hwnd"])

            # Фаза 1: UIA-заполнение смешанных RU+EN полей без скриншотов
            t1 = time.perf_counter()
            watching[0] = True
            p1 = client.post(
                "/batch",
                {
                    "steps": [
                        {"id": "client", "action": "set_value", "window": "DeskPilot Complex Workbench", "automation_id": "ClientName", "value": "ООО «Вектор-М»"},
                        {"id": "code", "action": "set_value", "window": "DeskPilot Complex Workbench", "automation_id": "OrderCode", "value": "INV-2026/09-№42"},
                        {"id": "city", "action": "set_value", "window": "DeskPilot Complex Workbench", "automation_id": "CityField", "value": "Новосибирск-14"},
                        {"id": "comment", "action": "set_value", "window": "DeskPilot Complex Workbench", "automation_id": "CommentField", "value": "Скидка 12% — urgent"},
                        {"id": "chk", "action": "click_element", "window": "DeskPilot Complex Workbench", "automation_id": "ApproveCheck"},
                    ],
                    "stop_on_error": True,
                },
            )
            watching[0] = False
            phases["phase1_uia_ru_en"] = {
                "ok": bool(p1.get("ok")),
                "ms": int((time.perf_counter() - t1) * 1000),
                "cursor_fence_violations": cursor_violations[0],
            }
            assert p1.get("ok"), p1

            # Фаза 2: реальный WinForms ShowDialog модальный блок + WAL
            p2 = client.post(
                "/batch",
                {
                    "steps": [
                        {"id": "val", "action": "click_element", "window": "DeskPilot Complex Workbench", "automation_id": "ValidateBtn"},
                        {"id": "wait_mod", "action": "sleep", "ms": 650},
                        {"id": "blocked", "action": "click_element", "window": "DeskPilot Complex Workbench", "automation_id": "ClientName", "effect": "irreversible", "pre": {"no_modal": True}},
                    ],
                    "stop_on_error": True,
                },
            )
            rp2 = p2.get("recovery_packet") or {}
            crop_ok = bool(rp2.get("evidence", {}).get("crop_path") and os.path.exists(rp2["evidence"]["crop_path"]))
            phases["phase2_real_modal_guard"] = {
                "blocked": (not p2.get("ok")) and rp2.get("status") == "MODAL_BLOCKED",
                "dispatched": rp2.get("failed_step", {}).get("dispatched"),
                "crop_exists": crop_ok,
                "modal_actual": rp2.get("violated_guard", {}).get("actual"),
            }
            # Подтверждаем модалку
            c_mod = client.post("/click-element", {"window": "Limit Warning|Подтверждение лимита", "automation_id": "ConfirmLimitBtn"})
            phases["phase2_modal_confirmed"] = bool(c_mod.get("ok"))
            time.sleep(0.25)

            # Фаза 3: PrintWindow по перекрытому окну + маршрут, переживающий сдвиг (+85,+60) и тёмную тему
            occ_proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    COMPLEX_APP_PS1,
                    "-X",
                    str(mon["x"] + 50),
                    "-Y",
                    str(mon["y"] + 70),
                    "-Occluder",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.6)
            ocr_occ = client.post("/ocr", {"hwnd": main_hwnd, "lang": "en", "incremental": False})
            occ_text = " ".join(ln.get("text", "") for ln in (ocr_occ.get("lines") or []))
            occ_recalled = ("ALPHA" in occ_text.upper() and "904" in occ_text)
            occ_proc.terminate()
            try:
                occ_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                occ_proc.kill()
            occ_proc = None
            client.post("/focus", {"hwnd": main_hwnd})
            time.sleep(0.25)

            # Переходим на вкладку Catalog, сохраняем маршрут на ApplyTargetBtn, сдвигаем в тёмную тему и запускаем route-run
            tab_cat = client.post("/click-element", {"window": "DeskPilot Complex Workbench", "find": "^Catalog$", "control_type": "TabItem"})
            assert tab_cat.get("ok"), tab_cat
            time.sleep(0.15)
            client.post("/route/save", {
                "name": "_complex_apply_btn",
                "route": {"display": mon["alias"], "window_regex": "DeskPilot Complex Workbench", "uia_query": {"automation_id": "ApplyTargetBtn"}},
            })
            # Сохраняем также чисто визуальный маршрут на кнопку по тексту для проверки смены темы/сдвига
            client.post("/route/save", {
                "name": "_complex_apply_ocr",
                "route": {"display": mon["alias"], "text_regex": "ApplyTarget", "lang": "en"},
            })
            shift_res = client.post("/click-element", {"window": "DeskPilot Complex Workbench", "automation_id": "MoveDarkBtn"})
            assert shift_res.get("ok"), shift_res
            time.sleep(0.3)
            rr_res = client.post("/route/run", {"name": "_complex_apply_ocr"})
            phases["phase3_occluded_and_shifted_route"] = {
                "printwindow_ocr_ok": bool(ocr_occ.get("ok")),
                "printwindow_marker_recalled": occ_recalled,
                "printwindow_backend": ocr_occ.get("backend"),
                "route_after_shift_dark_ok": bool(rr_res.get("ok")),
                "route_strategy": rr_res.get("strategy"),
            }

            # Фаза 4: закрытый тёмный Owner-Drawn холст (0 UIA-кнопок!) + сравнение OCR + wait-stable + ground + клик по галочке
            client.post("/focus", {"hwnd": main_hwnd})
            time.sleep(0.2)
            tab_can = client.post("/click-element", {"window": "DeskPilot Complex Workbench", "find": "^Canvas$", "control_type": "TabItem"})
            assert tab_can.get("ok"), tab_can
            time.sleep(0.45)
            with open(layout_file, "r", encoding="utf-8-sig") as lf:
                layout = json.load(lf)
            cx0, cy0, cw, ch = layout["canvas_screen_rect"]
            reg_rel = f"{cx0 - mon['x']},{cy0 - mon['y']},{cw},{ch}"
            client.post("/focus", {"hwnd": main_hwnd})
            time.sleep(0.15)
            canvas_bgr = win_capture.capture_rect_bgr(cx0, cy0, cw, ch)

            live_ocr_cmp = {}
            for label, backend, lang in [("rapidocr_openvino", "rapidocr", "en"), ("winrt_en", "winrt", "en"), ("winrt_ru", "winrt", "ru")]:
                w = OcrWorker(td, backend=backend, warmup=False)
                try:
                    w.recognize_bgr(canvas_bgr, dpi=96, lang=lang)
                    t0 = time.perf_counter()
                    r_c = w.recognize_bgr(canvas_bgr, dpi=96, lang=lang)
                    dt_c = (time.perf_counter() - t0) * 1000.0
                    pred = r_c.get("lines") or []
                    ev = _eval_lines(layout["lines"], pred)
                    tboxes = [(ln["x"], ln["y"], ln["w"], ln["h"]) for ln in pred if "x" in ln and len(ln.get("text", "").strip()) >= 2]
                    f_icons, _ = detect_icons_bgr(canvas_bgr, ocr_boxes=tboxes)
                    static_icons = layout["icons"][:3]
                    ih = sum(1 for ic in static_icons if any(ic["x"] <= fi["cx"] <= ic["x"] + ic["w"] and ic["y"] <= fi["cy"] <= ic["y"] + ic["h"] for fi in f_icons))
                    live_ocr_cmp[label] = {
                        "strict_cer_pct": round(100.0 * ev["strict_errs"] / max(1, ev["chars"]), 2),
                        "folded_cer_pct": round(100.0 * ev["fold_errs"] / max(1, ev["chars"]), 2),
                        "bbox_hit_pct": round(100.0 * ev["bbox_hits"] / max(1, ev["lines"]), 1),
                        "static_icons_hit": f"{ih}/{len(static_icons)}",
                        "ms": round(dt_c, 1),
                    }
                finally:
                    w.close()

            # Кликаем кнопку "Запуск / Run" на холсте и ждём окончания 700 мс спиннер-анимации
            client.post("/focus", {"hwnd": main_hwnd})
            time.sleep(0.1)
            rx, ry, rw, rh = layout["run_button_rel"]
            client.post("/click", {"x": cx0 + rx + rw // 2, "y": cy0 + ry + rh // 2, "allow_cross_monitor": False})
            time.sleep(0.15)
            t_ws = time.perf_counter()
            ws = client.post("/wait-stable", {"display": mon["alias"], "region": reg_rel, "stable_sec": 0.45, "timeout_sec": 5.0, "skip_ocr": True})
            ws_ms = int((time.perf_counter() - t_ws) * 1000)

            # Находим появившуюся зелёную галочку БЕЗ шаблона через /ground
            gr = client.post("/ground", {"display": mon["alias"], "region": reg_rel, "with_som": False, "max_elements": 80})
            target_ic = layout["icons"][3]
            abs_ix1 = cx0 + target_ic["x"]
            abs_iy1 = cy0 + target_ic["y"]
            abs_ix2 = abs_ix1 + target_ic["w"]
            abs_iy2 = abs_iy1 + target_ic["h"]
            hit_el = next(
                (el for el in (gr.get("elements") or []) if el.get("src", "").startswith("icon") and abs_ix1 - 4 <= el["cx"] <= abs_ix2 + 4 and abs_iy1 - 4 <= el["cy"] <= abs_iy2 + 4),
                None,
            )
            clicked_via_ground = False
            if hit_el is not None:
                client.post("/click", {"x": hit_el["cx"], "y": hit_el["cy"]})
                clicked_via_ground = True
            time.sleep(0.25)

            with open(res_file, "r", encoding="utf-8-sig") as rf:
                app_log = json.load(rf)

            phases["phase4_closed_canvas"] = {
                "live_ocr_comparison": live_ocr_cmp,
                "wait_stable_status": ws.get("status"),
                "wait_stable_ms": ws_ms,
                "ground_found_check_icon": hit_el is not None,
                "clicked_via_ground": clicked_via_ground,
                "ground_ms": gr.get("ms"),
            }
            phases["ground_truth_app"] = {
                "ok": app_log.get("ok"),
                "status": app_log.get("status"),
                "modal_confirmed": app_log.get("modal_confirmed"),
                "dark_shifted": app_log.get("dark_shifted"),
                "applied_after_shift": app_log.get("applied_after_shift"),
                "canvas_icon_clicked": app_log.get("canvas_icon_clicked"),
                "total_ms": app_log.get("total_ms"),
            }
    finally:
        stop_mon.set()
        w_th.join(timeout=1.0)
        if occ_proc is not None:
            occ_proc.terminate()
            try:
                occ_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                occ_proc.kill()
        if app_proc is not None:
            app_proc.terminate()
            try:
                app_proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                app_proc.kill()
        try:
            rf_path = os.path.join(client.cache_dir, "routes.json")
            if os.path.exists(rf_path):
                with open(rf_path, "r", encoding="utf-8") as rf:
                    rdata = json.load(rf)
                for rk in ("_complex_apply_btn", "_complex_apply_ocr"):
                    rdata.pop(rk, None)
                with open(rf_path, "w", encoding="utf-8") as rf:
                    json.dump(rdata, rf, ensure_ascii=False, indent=2)
            client.post("/scope", {"display": "primary", "respect_user": True})
            client.stop()
        except Exception:
            pass
        client.close()
    return phases


def main() -> None:
    report = {
        "vision_20_cards": bench_vision_20_cards(),
        "live_complex_5phase": bench_complex_live_right_monitor(),
    }
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    vals = [v["p50_ms"] for v in report["vision_20_cards"].values()]
    assert vals and statistics.mean(vals) >= 0


if __name__ == "__main__":
    main()

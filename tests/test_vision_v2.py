"""Tests for v0.2 vision: homoglyph folding, bilingual RapidOCR on 96 DPI/dark UI, resilient icon match, OpenCV icon detector, and 3-layer grounding."""

from __future__ import annotations

import os

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from deskpilot.core.icon_detector import detect_icons_bgr, match_template_resilient, render_som_and_ground
from deskpilot.core.ocr_worker import OcrWorker
from deskpilot.core.vision import filter_ocr_lines, fold_homoglyphs
from deskpilot.core.win_capture import extract_dirty_tiles


def _make_ui_sample(dark: bool = False) -> np.ndarray:
    bg = (28, 30, 36) if dark else (245, 246, 248)
    fg = (238, 240, 244) if dark else (22, 24, 28)
    img = Image.new("RGB", (520, 180), bg)
    draw = ImageDraw.Draw(img)
    fp = r"C:\Windows\Fonts\segoeui.ttf"
    font = ImageFont.truetype(fp, 14) if os.path.exists(fp) else ImageFont.load_default()
    draw.text((20, 20), "Ready: #42", fill=fg, font=font)
    draw.text((20, 62), "WISE MALL", fill=fg, font=font)
    draw.text((20, 104), "Статус: Готово #42", fill=fg, font=font)
    # Рисуем компактную зелёную кнопку-иконку (галочку) без текста справа
    draw.rectangle([420, 50, 460, 90], fill=(34, 177, 76), outline=(20, 120, 50), width=2)
    draw.line([(428, 70), (437, 80), (452, 58)], fill=(255, 255, 255), width=4)
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def test_homoglyph_folding_filter():
    assert fold_homoglyphs("МОСКВА") == "MOCKBA"
    # Смешанная кириллическая 'О' и 'А' в латинском слове должна находиться по латинскому regex
    lines = [{"text": "WІSЕ MАLL", "cx": 100, "cy": 50}]
    shown, total = filter_ocr_lines(lines, find_re="WISE MALL")
    assert total == 1 and shown[0]["text"] == "WІSЕ MАLL"


def test_dirty_tiles_filters_blinking_caret():
    base = np.full((240, 320, 3), 240, dtype=np.uint8)
    caret = base.copy()
    caret[60:84, 100:104] = 20  # узкая вертикальная каретка 4x24
    dr_c = extract_dirty_tiles(base, caret, ignore_bottom_px=0, step=2, min_tile_hits=4, filter_caret=True)
    assert dr_c["only_caret_or_noise"] is True

    modal = base.copy()
    modal[60:140, 80:200] = 50
    dr_m = extract_dirty_tiles(base, modal, ignore_bottom_px=0, step=2, min_tile_hits=4, filter_caret=True)
    assert dr_m["only_caret_or_noise"] is False
    assert dr_m["union_rect"] is not None


def test_resilient_icon_match_scale_and_theme():
    rng = np.random.default_rng(42)
    # Создаём высококонтрастную пиктограмму 24x24
    tmpl = np.full((24, 24, 3), 255, dtype=np.uint8)
    cv2.rectangle(tmpl, (3, 3), (20, 20), (20, 20, 20), 2)
    cv2.line(tmpl, (6, 12), (10, 17), (30, 180, 40), 3)
    cv2.line(tmpl, (10, 17), (18, 7), (30, 180, 40), 3)
    _ = rng

    # Масштаб 1.75x + инверсия темы (имитация 175% dark mode)
    big_dark = 255 - cv2.resize(tmpl, (42, 42), interpolation=cv2.INTER_CUBIC)
    canvas = np.full((200, 300, 3), 20, dtype=np.uint8)
    canvas[70:112, 120:162] = big_dark

    hits = match_template_resilient(canvas, tmpl, threshold=0.82, multiscale=True, edge_fallback=True)
    assert hits, "Expected resilient match across 1.75x scale and dark-theme inversion"
    assert abs(hits[0]["cx"] - 141) <= 6 and abs(hits[0]["cy"] - 91) <= 6


def test_bilingual_rapidocr_and_grounding(tmp_path):
    worker = OcrWorker(str(tmp_path))
    try:
        # До первого вызова /ocr active_backend уже должен отражать rapidocr (а не winrt)
        assert worker.active_backend.startswith("rapidocr:")
        for dark in (False, True):
            frame = _make_ui_sample(dark=dark)
            res = worker.recognize_bgr(frame, dpi=96)
            assert res["ok"] is True
            joined = " | ".join(ln["text"] for ln in res["lines"])
            assert "Ready: #42" in joined, f"dark={dark} got: {joined}"
            assert "WISE MALL" in joined, f"dark={dark} got: {joined}"
            assert "Статус" in joined and "Готово" in joined, f"dark={dark} got: {joined}"

            text_boxes = [(ln["x"], ln["y"], ln["w"], ln["h"]) for ln in res["lines"]]
            icons, _ = detect_icons_bgr(frame, ocr_boxes=text_boxes)
            assert any(410 <= ic["cx"] <= 470 and 45 <= ic["cy"] <= 95 for ic in icons), f"Icon missed on dark={dark}: {icons}"

            som_p = str(tmp_path / f"som_{int(dark)}.png")
            zoom_p = str(tmp_path / f"zoom_{int(dark)}.png")
            g = render_som_and_ground(
                frame,
                ocr_lines=res["lines"],
                icon_boxes=icons,
                som_out_path=som_p,
                zoom_region=(390, 30, 100, 80),
                zoom_out_path=zoom_p,
                dpi=96,
            )
            assert g["count"] >= 4 and os.path.exists(som_p) and os.path.exists(zoom_p)
    finally:
        worker.close()

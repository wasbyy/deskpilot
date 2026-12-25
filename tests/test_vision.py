"""Unit tests for frame diffing, negative-coordinate rulers, template matching, OCR filtering, and RouteCache."""

from __future__ import annotations

import numpy as np

from deskpilot.core.vision import (
    RouteCache,
    compare_frames_bgr,
    draw_ruler,
    filter_ocr_lines,
    make_diff_crop,
    match_template_bgr,
    parse_region,
)


def test_parse_region_clamps():
    assert parse_region("10,20,100,50", 80, 60) == (10, 20, 70, 40)
    assert parse_region("", 100, 100) is None


def test_compare_frames_identical_patch_and_resize():
    a = np.full((240, 320, 3), 20, dtype=np.uint8)
    b = a.copy()
    assert compare_frames_bgr(a, b, ignore_bottom_px=20)["changed_samples"] == 0

    b[40:100, 60:140] = 240
    dr = compare_frames_bgr(a, b, ignore_bottom_px=20)
    assert dr["changed_samples"] > 100
    assert not dr["resized"]
    assert 32 <= dr["min_x"] <= 64
    assert 128 <= dr["max_x"] <= 160

    c = np.zeros((300, 400, 3), dtype=np.uint8)
    assert compare_frames_bgr(a, c)["resized"] is True


def test_draw_ruler_negative_origin():
    img = np.zeros((120, 200, 3), dtype=np.uint8)
    ruled = draw_ruler(img, abs_origin_x=-3072, abs_origin_y=433, scale_x=1.0, scale_y=1.0)
    assert ruled.shape == (142, 254, 3)


def test_make_diff_crop_modes(tmp_path):
    out = str(tmp_path / "diff.png")
    a = np.full((400, 600, 3), 10, dtype=np.uint8)
    r_init = make_diff_crop(None, a, out, abs_origin=(-1000, 200))
    assert r_init["kind"] == "DIFF_INIT"

    r_same = make_diff_crop(a, a.copy(), out)
    assert r_same["kind"] == "NO_CHANGE"

    b = a.copy()
    b[80:140, 100:180] = 250
    r_crop = make_diff_crop(a, b, out, abs_origin=(-1000, 200))
    assert r_crop["kind"] == "DIFF_CROP"
    assert r_crop["abs_box"][0] < -850

    c = np.full((400, 600, 3), 250, dtype=np.uint8)
    r_full = make_diff_crop(a, c, out)
    assert r_full["kind"] == "DIFF_FULL"


def test_match_template_with_nms():
    frame = np.zeros((200, 300, 3), dtype=np.uint8)
    rng = np.random.default_rng(7)
    icon = rng.integers(30, 250, size=(24, 24, 3), dtype=np.uint8)
    frame[20:44, 30:54] = icon
    frame[120:144, 200:224] = icon
    matches = match_template_bgr(frame, icon, origin=(-500, 100), threshold=0.95)
    assert len(matches) == 2
    coords = sorted((m["cx"], m["cy"]) for m in matches)
    assert coords == [(-458, 132), (-288, 232)]


def test_filter_ocr_lines():
    prev = [{"text": "Header", "cy": 10}, {"text": "Old row", "cy": 40}]
    cur = [{"text": "Header", "cy": 10}, {"text": "New Status: OK", "cy": 40}]
    shown, total = filter_ocr_lines(cur, find_re="status", diff_only=True, prev_lines=prev)
    assert total == 1
    assert shown[0]["text"] == "New Status: OK"


def test_route_cache(tmp_path):
    rc = RouteCache(str(tmp_path / "routes.json"))
    rc.save("submit", {"text_regex": "Submit", "last_xy": [100, 200]})
    rc.update_xy("submit", 300, 400, ref_rect=(0, 0, 1000, 1000))
    got = rc.get("submit")
    assert got is not None
    assert got["last_xy"] == [300, 400]
    assert got["norm_xy"] == [0.3, 0.4]
    assert rc.list_names() == ["submit"]
    assert rc.delete("submit") is True
    assert rc.get("submit") is None

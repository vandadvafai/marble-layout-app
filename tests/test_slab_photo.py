"""The photo step: one slab photo + its stock data -> a suggested usable
rectangle. Every photo here is drawn by the test (see
``slab_photo_helpers``); nothing real is used.

Tests that need real photos are at the end. They read the folder from the
environment and are skipped without it.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from shapely.geometry import Point, Polygon, box

from placement_engine.api.main import app
from placement_engine.slab_photo.sides import straighten
from placement_engine.slab_photo import duplicates
from placement_engine.slab_photo.analyse import PhotoInputError, analyse_photo
from placement_engine.slab_photo.benchmark import load_benchmark, run_benchmark
from placement_engine.slab_photo.note import read_note
from placement_engine.slab_photo.rectangle import (
    EDGE_CORNER, INNER_CORNER, NEEDS_CUSTOMER, NEEDS_INSPECTION, OTHER, READY,
    Sticker, overlap_with, suggest_rectangle,
)
from placement_engine.slab_photo.settings import PhotoSettings
from placement_engine.slab_photo.stickers import find_blue_stickers
from tests.slab_photo_helpers import (
    DARK_STONE, MM_PER_PX, STICKER_BLUE, broken_stone, draw_photo, encode, photo_bytes, rect_stone,
)

URL = "/api/v1/slab-photos/analyse"
client = TestClient(app)

# A made-up stone of 3200 x 2100 mm for the geometry tests.
STONE = Polygon([(100, 100), (3300, 100), (3300, 2200), (100, 2200)])


def _rect(p):
    return box(p.x, p.y, p.x + p.size_x, p.y + p.size_y)


def _by_id(p):
    return {s.id: s for s in p.stickers}


def _iou(points, truth):
    a, b = Polygon(points), Polygon(truth)
    return a.intersection(b).area / a.union(b).area


# ---------------------------------------------------------------------------
# The rectangle: plain geometry
# ---------------------------------------------------------------------------


def test_rectangle_is_the_stock_size_centred_and_not_rotated():
    p = suggest_rectangle(STONE, [], 3000, 2000)
    assert (p.size_x, p.size_y, p.length_along) == (3000, 2000, "x")
    assert (p.x, p.y) == (200, 150)                    # centred on the stone
    assert p.status == READY and p.inside_stone and p.clear_of_damaged_corners
    assert not p.hints and not p.warnings


def test_length_runs_along_the_longer_side_of_the_stone():
    tall = Polygon([(0, 0), (2100, 0), (2100, 3200), (0, 3200)])
    p = suggest_rectangle(tall, [], 3000, 2000)
    assert (p.size_x, p.size_y, p.length_along) == (2000, 3000, "y")
    assert p.status == READY


def test_rectangle_is_never_turned_to_make_it_fit():
    # 2000 long and 3000 wide only fits turned: it is not turned.
    p = suggest_rectangle(STONE, [], 2000, 3000)
    assert (p.size_x, p.size_y) == (2000, 3000)
    assert p.status == NEEDS_INSPECTION and not p.inside_stone


def test_sticker_kinds():
    stickers = [
        Sticker("near-edge", 250, 160),        # corner zone, 60 mm from the edge
        Sticker("inner", 350, 350),            # corner zone, 250 mm from the edge
        Sticker("middle", 1700, 1100),         # nowhere near a corner
        Sticker("side", 1700, 130),            # on an edge, far from the corners
        Sticker("far-corner", 3200, 2100),     # bottom right
    ]
    s = _by_id(suggest_rectangle(STONE, stickers, 2000, 1000))
    assert (s["near-edge"].kind, s["near-edge"].corner) == (EDGE_CORNER, "top_left")
    assert (s["inner"].kind, s["inner"].corner) == (INNER_CORNER, "top_left")
    assert (s["middle"].kind, s["middle"].corner) == (OTHER, None)
    assert s["side"].kind == OTHER
    assert (s["far-corner"].kind, s["far-corner"].corner) == (EDGE_CORNER, "bottom_right")
    assert s["inner"].edge_distance_mm == 250


def test_corner_zone_and_edge_band_are_settings():
    sticker = [Sticker("s", 350, 350)]
    small_zone = suggest_rectangle(STONE, sticker, 2000, 1000,
                                   settings=PhotoSettings(corner_zone_mm=200))
    assert small_zone.stickers[0].kind == OTHER
    wide_band = suggest_rectangle(STONE, sticker, 2000, 1000,
                                  settings=PhotoSettings(edge_band_mm=300))
    assert wide_band.stickers[0].kind == EDGE_CORNER


def test_rectangle_stays_out_of_an_edge_corner_sticker():
    p = suggest_rectangle(STONE, [Sticker("b1", 250, 160)], 3000, 2000)
    assert p.status == READY
    assert not p.stickers[0].inside_rectangle
    assert not _rect(p).buffer(-10).contains(Point(250, 160))
    assert STONE.buffer(0.01).contains(_rect(p))


def test_damaged_corner_is_the_shape_joining_the_corner_and_its_stickers():
    stickers = [Sticker("b1", 500, 120), Sticker("b2", 120, 450)]
    p = suggest_rectangle(STONE, stickers, 2900, 1900)
    area = Polygon(p.damaged_corners["top_left"])
    assert area.equals(Polygon([(100, 100), (500, 120), (120, 450)]))
    assert p.status == READY and p.clear_of_damaged_corners
    # The whole area is avoided, not only the two stickers: without the
    # area the rectangle could sit with its corner between them.
    assert _rect(p).buffer(-10).intersection(area).area == 0
    between = box(250, 250, 250 + 2900, 250 + 1900)
    assert not between.contains(Point(500, 120)) and not between.contains(Point(120, 450))
    assert between.intersection(area).area > 0


def test_inner_corner_sticker_is_avoided_when_possible():
    p = suggest_rectangle(STONE, [Sticker("b1", 350, 350)], 2800, 1900)
    assert p.status == READY
    assert not p.stickers[0].inside_rectangle


def test_inner_corner_sticker_that_cannot_be_avoided_needs_the_customer():
    p = suggest_rectangle(STONE, [Sticker("b1", 420, 420)], 3100, 2050)
    assert p.status == NEEDS_CUSTOMER
    assert "b1" in p.reason
    assert p.stickers[0].inside_rectangle and p.stickers[0].show_customer
    assert p.inside_stone and not p.hints


def test_stock_size_that_does_not_fit_clear_of_a_damaged_corner_needs_inspection():
    stickers = [Sticker("b1", 150, 480), Sticker("b2", 520, 150)]
    p = suggest_rectangle(STONE, stickers, 3150, 2050)
    assert p.status == NEEDS_INSPECTION
    assert "stock size does not fit clear of corner damage" in p.warnings
    # Never shrunk silently: the best position is still the stock size.
    assert (p.size_x, p.size_y) == (3150, 2050)
    assert p.inside_stone and not p.clear_of_damaged_corners
    # Two hints: shorter length, or shorter width. Both really fit.
    area = Polygon(p.damaged_corners["top_left"])
    kinds = {h.kind: h for h in p.hints}
    assert set(kinds) == {"shorter_length", "shorter_width"}
    assert kinds["shorter_length"].width_mm == 2050
    assert kinds["shorter_width"].length_mm == 3150
    assert kinds["shorter_length"].length_mm < 3150
    assert kinds["shorter_width"].width_mm < 2050
    for h in p.hints:
        assert h.length_mm % 10 == 0 and h.width_mm % 10 == 0     # whole cm
        r = box(h.x, h.y, h.x + h.length_mm, h.y + h.width_mm)
        assert STONE.buffer(0.01).contains(r)
        assert r.intersection(area).area == 0


def test_the_hint_is_the_largest_size_that_fits():
    # Damage across the top left: the corner triangle (100,100) (550,100)
    # (100,300). Keeping the full width, the length must start right of it.
    stickers = [Sticker("b1", 550, 100), Sticker("b2", 100, 300)]
    p = suggest_rectangle(STONE, stickers, 3200, 2100)
    kinds = {h.kind: h for h in p.hints}
    assert p.status == NEEDS_INSPECTION
    assert 2720 <= kinds["shorter_length"].length_mm <= 2750      # 3300 - 550
    assert 1870 <= kinds["shorter_width"].width_mm <= 1900        # 2200 - 300


def test_other_stickers_are_kept_out_when_the_policy_is_avoid():
    sticker = [Sticker("b1", 400, 1100)]                 # left side, mid height
    p = suggest_rectangle(STONE, sticker, 2800, 2000)
    assert p.status == READY and not p.stickers[0].inside_rectangle
    assert p.x >= 400 - 10                               # moved right of it
    assert not p.warnings


def test_other_sticker_that_cannot_be_avoided_is_a_warning():
    p = suggest_rectangle(STONE, [Sticker("b1", 1700, 1100)], 3000, 2000)
    assert p.status == READY
    assert p.stickers[0].inside_rectangle and not p.stickers[0].show_customer
    assert any("could not be kept out" in w and "b1" in w for w in p.warnings)


def test_allow_and_flag_uses_the_sticker_and_marks_it():
    sticker = [Sticker("b1", 400, 1100)]
    p = suggest_rectangle(STONE, sticker, 2800, 2000, policy="allow_and_flag")
    assert (p.x, p.y) == (300, 150)                      # stays centred
    assert p.stickers[0].inside_rectangle and p.stickers[0].show_customer
    assert any("show customer before use" in w for w in p.warnings)
    assert p.status == READY


def test_corner_stickers_matter_more_than_other_stickers():
    # Avoiding the inner corner sticker (top left) means taking the
    # ordinary one on the right.
    stickers = [Sticker("corner", 420, 420), Sticker("plain", 3200, 1100)]
    p = suggest_rectangle(STONE, stickers, 2850, 2050)
    s = _by_id(p)
    assert not s["corner"].inside_rectangle
    assert s["plain"].inside_rectangle
    assert p.status == READY


def test_centred_between_two_damaged_corners():
    stickers = [Sticker("l", 300, 130), Sticker("r", 3100, 130)]
    p = suggest_rectangle(STONE, stickers, 3000, 2000)
    assert p.status == READY
    assert p.x == 200                                    # the middle


def test_a_side_named_in_the_note_is_only_a_hint():
    # Half of the way from the middle (200, 150), never fully to one side.
    assert suggest_rectangle(STONE, [], 3000, 2000, note_sides=["left"]).x == 250
    assert suggest_rectangle(STONE, [], 3000, 2000, note_sides=["right"]).x == 150
    assert suggest_rectangle(STONE, [], 3000, 2000, note_sides=["top"]).y in (174, 176)
    # Damage on both sides: centred.
    assert suggest_rectangle(STONE, [], 3000, 2000, note_sides=["left", "right"]).x == 200
    # Corner stickers decide: what the note says about that direction is
    # left out.
    marks = [Sticker("r", 3200, 130)]
    plain = suggest_rectangle(STONE, marks, 3000, 2000)
    noted = suggest_rectangle(STONE, marks, 3000, 2000, note_sides=["left"])
    assert (noted.x, noted.y) == (plain.x, plain.y)
    both = [Sticker("l", 200, 130), Sticker("r", 3200, 130)]
    assert suggest_rectangle(STONE, both, 3000, 2000, note_sides=["left"]).x == 200


def test_stone_smaller_than_the_stock_size():
    p = suggest_rectangle(STONE, [], 3300, 2000)
    assert p.status == NEEDS_INSPECTION and not p.inside_stone
    assert "stone is smaller than the stock size" in p.warnings
    assert (p.size_x, p.size_y) == (3300, 2000)          # not shrunk
    assert [h.kind for h in p.hints] == ["shorter_length"]
    assert 3180 <= p.hints[0].length_mm <= 3200


def test_touch_tolerance_is_a_setting():
    # 10 mm longer than the stone: inside the default tolerance.
    assert suggest_rectangle(STONE, [], 3210, 2000).status == READY
    strict = suggest_rectangle(STONE, [], 3210, 2000,
                               settings=PhotoSettings(touch_tolerance_mm=0))
    assert strict.status == NEEDS_INSPECTION


def test_a_broken_corner_is_respected():
    stone = Polygon([(100, 100), (2600, 100), (3300, 900), (3300, 2200), (100, 2200)])
    p = suggest_rectangle(stone, [], 2500, 2000)
    assert p.status == READY
    assert stone.buffer(0.01).contains(_rect(p).buffer(-10))


def test_unknown_policy_is_refused():
    with pytest.raises(ValueError):
        suggest_rectangle(STONE, [], 3000, 2000, policy="whatever")


def test_overlap_with_another_rectangle():
    same = overlap_with((0, 0, 1000, 500), (0, 0, 1000, 500))
    assert same == {"overlap_pct": 100.0, "dx_mm": 0.0, "dy_mm": 0.0}
    moved = overlap_with((100, -50, 1000, 500), (0, 0, 1000, 500))
    assert moved == {"overlap_pct": 81.0, "dx_mm": 100.0, "dy_mm": -50.0}


# ---------------------------------------------------------------------------
# The note
# ---------------------------------------------------------------------------


def test_note_side_problem_and_repair():
    r = read_note("ترک در سمت چپ و راست - قابل ترمیم")
    assert r.sides == ["left", "right"] and r.problems == ["crack"]
    assert r.repairable is True and not r.unread


def test_note_corner_and_not_repairable():
    r = read_note("گوشه بالا سمت راست شکسته، غیر قابل ترمیم")
    assert r.corners == ["top_right"] and r.sides == []
    assert r.problems == ["broken"] and r.repairable is False
    assert r.damaged_sides == {"top", "right"}


def test_note_size_not_reduced():
    r = read_note("پایین شکستگی دارد. از ابعاد کم نشده")
    assert r.sides == ["bottom"] and r.problems == ["broken"]
    assert r.size_not_reduced and not r.size_reduced


def test_note_arabic_letters_digits_and_joiners():
    r = read_note("لب‌پريدگي گوشه‌ي پايين چپ، با رزين ترميم مي‌شود ۲۰ سانت")
    assert r.corners == ["bottom_left"] and r.problems == ["chipped"]
    assert r.repairable is True and not r.unread


def test_note_two_corners():
    r = read_note("بالا راست و پایین چپ ترک")
    assert r.corners == ["top_right", "bottom_left"]


def test_note_text_that_is_not_understood_comes_back():
    r = read_note("سنگ طلایی زیبا")
    assert r.unread == "طلایی زیبا"
    assert not r.sides and not r.problems and r.repairable is None


def test_note_reduced_and_size_before_reduction_do_not_warn():
    r = read_note("ابعاد کسرشده - ابعاد کم نشده 183*255")
    assert r.size_reduced and not r.size_not_reduced and not r.unread
    assert r.size_before_reduction_cm == (183, 255)
    alone = read_note("ابعاد کم نشده ۱۸۳×۲۵۵")
    assert alone.size_not_reduced and alone.size_before_reduction_cm == (183, 255)
    assert read_note("ابعاد کسرنشده").size_not_reduced
    result, _ = analyse_photo(photo_bytes(), 150, 120, mm_per_px=MM_PER_PX,
                              note="ابعاد کسرشده، ابعاد کم نشده 183*255")
    assert "designer must decide the size" not in result.warnings
    assert result.note.size_before_reduction_cm == (183, 255)


def test_note_words_from_the_factory():
    r = read_note("شکستگی شدید و خرابی گوشه بالا راست")
    assert (r.severity, r.problems, r.corners) == ("severe", ["broken", "damage"], ["top_right"])
    r = read_note("سوراخ جزئی وسط، رگه، رزین")
    assert (r.severity, r.problems, r.in_middle) == ("minor", ["hole", "vein"], True)
    assert r.repairable is True and not r.unread
    assert read_note("ابعاد مفید 180*250").usable_size_cm == (180, 250)


def test_note_thickness():
    r = read_note("اختلاف ضخامت 2 میل، ضخامت 1/8 سانت")
    assert r.problems == ["uneven_thickness"]
    assert (r.thickness, r.thickness_unit) == (1.8, "cm")
    r = read_note("ضخامت ۱۸")                    # no unit written: none is guessed
    assert (r.thickness, r.thickness_unit) == (18, None) and not r.unread


def test_places_in_a_thickness_list_are_not_damage():
    r = read_note("سمت چپ پایین ترک/اختلاف ضخامت در چهار گوشه اسلب.بالای اسلب 14،"
                  "پایین سمت راست 13 ،پایین سمت چپ12")
    assert r.corners == ["bottom_left"] and r.sides == [] and not r.unread
    assert r.thickness_at == {"top": 14, "bottom_right": 13, "bottom_left": 12}
    assert r.thickness is None and r.problems == ["crack", "uneven_thickness"]


def test_note_corners_in_the_plural():
    assert read_note("گوشه های پایین ترک").corners == ["bottom_left", "bottom_right"]
    assert len(read_note("گوشه های اسلب ترک دارد").corners) == 4
    r = read_note("گوشه های پایین اسلب و سمت چپ بالا ترک")
    assert r.corners == ["bottom_left", "bottom_right", "top_left"] and not r.sides
    r = read_note("سمت چپ بالا و پایین ترک و سمت راست پایین خرابی")
    assert r.corners == ["top_left", "bottom_left", "bottom_right"] and not r.sides


def test_not_reduced_without_a_size_is_about_another_damage():
    # The left crack was not taken off, the right one was: still a decision.
    r = read_note("سمت چپ ترک جزئی،ابعاد کسرنشده،سمت راست پایین ترک شدید،ابعاد کسرشده")
    assert r.size_not_reduced and r.size_reduced and r.severity == "severe"
    r = read_note("ابعاد کسرشده/ابعاد کم نشده ترک  150*210")
    assert r.size_before_reduction_cm == (150, 210) and not r.size_not_reduced and not r.unread


def test_empty_note():
    for empty in (None, "", "   "):
        r = read_note(empty)
        assert not r.sides and not r.corners and not r.unread


# ---------------------------------------------------------------------------
# Whole photos (drawn here)
# ---------------------------------------------------------------------------

# One sticker by the top-left corner, one on the right side, one at the
# bottom: all three can be kept out of a 1400 x 1100 rectangle.
BLUE = [(500, 280), (2150, 900), (1300, 1540)]


@pytest.fixture(scope="module")
def light_photo():
    return photo_bytes(stone=broken_stone(), blue=BLUE, black=[(1500, 1000)],
                       rings=[(600, 1400), (1700, 400)])


@pytest.fixture(scope="module")
def light(light_photo):
    result, _ = analyse_photo(light_photo, 140, 110, mm_per_px=MM_PER_PX)
    return result


@pytest.fixture(scope="module")
def dark():
    data = photo_bytes(stone=broken_stone(), colour=DARK_STONE, blue=BLUE[:2])
    result, _ = analyse_photo(data, 150, 120, mm_per_px=MM_PER_PX)
    return result


def test_light_stone_outline(light):
    assert _iou(light.stone_outline_mm, broken_stone()) > 0.98
    x0, y0, x1, y1 = Polygon(light.stone_outline_mm).bounds
    # The rails and yellow rollers around the stone are not stone.
    assert abs(x0 - 350) < 15 and abs(y0 - 200) < 15
    assert abs(x1 - 2250) < 15 and abs(y1 - 1600) < 15
    assert light.stone_outline_confidence > 0.5
    assert set(light.stone_corners_mm) == {"top_left", "top_right", "bottom_right", "bottom_left"}


def test_dark_stone_outline(dark):
    assert _iou(dark.stone_outline_mm, broken_stone()) > 0.98
    assert len(dark.stickers) == 2


def test_blue_stickers_are_found_and_nothing_else(light):
    found = sorted((round(s.x_mm), round(s.y_mm)) for s in light.stickers)
    assert len(found) == 3                # not the black dot, not the ring marks
    for (fx, fy), (tx, ty) in zip(found, sorted(BLUE)):
        assert abs(fx - tx) <= 3 and abs(fy - ty) <= 3
    assert all(s.colour == "blue" and 0.5 < s.confidence <= 1 for s in light.stickers)
    kinds = {(round(s.x_mm, -2), round(s.y_mm, -2)): s.kind for s in light.stickers}
    assert kinds[(500, 300)] == EDGE_CORNER
    assert kinds[(1300, 1500)] == OTHER


def test_black_and_white_stickers_are_listed_as_not_supported(light):
    assert light.sticker_colours_supported == ["blue"]
    assert light.sticker_colours_not_supported == ["black", "white"]
    assert any("black and white stickers" in w and "not supported" in w for w in light.warnings)


def test_result_is_a_suggestion_in_mm(light, light_photo):
    assert light.approved is False
    assert light.sha256 == hashlib.sha256(light_photo).hexdigest()
    assert (light.mm_per_px, light.mm_per_px_source) == (MM_PER_PX, "given")
    assert (light.image_width_px, light.image_height_px) == (2600, 1800)
    r = light.usable_rectangle
    assert (r.size_x_mm, r.size_y_mm, r.rotated) == (1400, 1100, False)
    assert (r.length_mm, r.width_mm, r.length_along) == (1400, 1100, "x")
    stone = Polygon(light.stone_outline_mm)
    assert stone.buffer(10).contains(box(r.x_mm, r.y_mm, r.x_mm + 1400, r.y_mm + 1100))
    assert light.status == "ready_for_designer"
    # Clear of the edge corner sticker, and the plain ones were avoided.
    assert not any(s.inside_rectangle for s in light.stickers)


def test_the_same_photo_gives_the_same_answer(light, light_photo):
    again, _ = analyse_photo(light_photo, 140, 110, mm_per_px=MM_PER_PX)
    assert again.model_dump() == light.model_dump()


def test_scale_from_the_dpi_tag():
    img = draw_photo()
    for fmt in ("PNG", "JPEG"):
        result, _ = analyse_photo(encode(img, fmt=fmt, dpi=96), 30, 20)
        assert result.mm_per_px == 0.264583
        assert result.mm_per_px_source == "dpi_tag"
        assert result.stone_outline_mm
    # A scale that is sent wins over the tag.
    result, _ = analyse_photo(encode(img, dpi=96), 150, 120, mm_per_px=1.0)
    assert (result.mm_per_px, result.mm_per_px_source) == (1.0, "given")


def test_unknown_scale_returns_nothing_in_mm():
    data = photo_bytes()
    result, _ = analyse_photo(data, 150, 120)
    assert result.mm_per_px is None and result.mm_per_px_source == "unknown"
    assert result.reason == "scale unknown" and result.status is None
    assert result.stone_outline_mm is None and result.usable_rectangle is None
    assert result.stickers == [] and result.damaged_corners_mm == {}
    assert any(w.startswith("scale unknown") for w in result.warnings)
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert result.approved is False


def test_note_is_read_and_used():
    data = photo_bytes()
    plain, _ = analyse_photo(data, 150, 120, mm_per_px=MM_PER_PX)
    noted, _ = analyse_photo(
        data, 150, 120, mm_per_px=MM_PER_PX,
        note="شکستگی سمت چپ، غیر قابل ترمیم. از ابعاد کم نشده. رگه طلایی",
    )
    assert noted.note.sides == ["left"] and noted.note.problems == ["broken", "vein"]
    assert noted.note.repairable is False and noted.note.size_not_reduced
    assert noted.usable_rectangle.x_mm > plain.usable_rectangle.x_mm + 50
    assert "designer must decide the size" in noted.warnings
    # "Size not reduced" does not shrink the rectangle.
    assert (noted.usable_rectangle.size_x_mm, noted.usable_rectangle.size_y_mm) == (1500, 1200)
    assert any("not understood" in w and "طلایی" in w for w in noted.warnings)
    assert "designer must decide the size" not in plain.warnings


def test_stone_smaller_than_the_stock_size_in_a_photo():
    result, _ = analyse_photo(photo_bytes(), 220, 120, mm_per_px=MM_PER_PX)
    assert result.status == "needs_inspection"
    assert "stone is smaller than the stock size" in result.warnings
    assert result.usable_rectangle.size_x_mm == 2200          # never shrunk
    assert [h.kind for h in result.smaller_sizes_hint] == ["shorter_length"]


def _with_dark_veins(img, stone):
    """Dark veins that run out at the edge: across the top, at the right
    side, and one that takes the bottom-left corner."""
    layer = img.copy()
    for a, b, width in (((1000, 150), (1150, 700), 90), ((2300, 900), (1700, 1000), 70),
                        ((300, 1400), (620, 1650), 150)):
        cv2.line(layer, a, b, (48, 42, 40), width)
    mask = np.zeros(img.shape[:2], np.uint8)
    cv2.fillPoly(mask, [np.array(stone, np.int32)], 255)
    img = img.copy()
    img[mask > 0] = layer[mask > 0]
    return img


def test_dark_veins_at_the_edge_are_stone_and_a_broken_corner_is_not():
    # The table under these is lighter than the veins, so the stone's edge
    # can be seen across them.
    whole = _with_dark_veins(draw_photo(stone=rect_stone()), rect_stone())
    result, _ = analyse_photo(encode(whole), 185, 135, mm_per_px=MM_PER_PX)
    assert _iou(result.stone_outline_mm, rect_stone()) > 0.98
    assert result.status == "ready_for_designer"
    broken = _with_dark_veins(draw_photo(stone=broken_stone()), broken_stone())
    result, _ = analyse_photo(encode(broken), 185, 135, mm_per_px=MM_PER_PX)
    assert _iou(result.stone_outline_mm, broken_stone()) > 0.98
    assert result.status == "needs_inspection"           # the corner is really gone


def test_a_notch_with_the_table_showing_through_is_kept():
    stone = [(350, 200), (1000, 200), (1050, 330), (1250, 330), (1300, 200),
             (2250, 200), (2250, 1600), (350, 1600)]
    result, _ = analyse_photo(encode(draw_photo(stone=stone)), 185, 135, mm_per_px=MM_PER_PX)
    assert not Polygon(result.stone_outline_mm).contains(Point(1150, 250))


def _stone_on_a_table(break_at_corner=False):
    """1 mm per pixel: a dark, grainy stone (x 200-1400, y 150-900) on a
    smooth dark table, with a light rail right under it, interrupted by
    rollers. ``(picture, true stone mask, rollers)``."""
    rng = np.random.default_rng(3)
    img = np.full((1100, 1600, 3), 45, np.uint8)
    img[900:925] = 170                                        # the rail
    rollers = np.zeros(img.shape[:2], np.uint8)
    for x in (300, 700, 1100, 1330):
        rollers[800:980, x:x + 90] = 255
    img[rollers > 0] = (60, 205, 232)
    stone = np.zeros(img.shape[:2], np.uint8)
    outline = [(200, 150), (1400, 150), (1400, 900), (200, 900)]
    if break_at_corner:
        outline[2:3] = [(1400, 780), (1180, 900)]
    cv2.fillPoly(stone, [np.array(outline)], 255)
    grain = np.repeat(np.repeat(rng.integers(20, 130, (367, 534)), 3, 0), 3, 1)[:1100, :1600]
    img[stone > 0] = np.repeat(grain[..., None], 3, 2)[stone > 0]
    return img, stone, rollers


# Every side of that stone within 5 mm.
WITHIN_5_MM = (1190 * 740) / (1200 * 750)


def _same(a, b):
    a, b = a > 0, b > 0
    return (a & b).sum() / (a | b).sum()


def test_a_rail_under_the_stone_is_not_stone():
    img, stone, rollers = _stone_on_a_table()
    wrong = stone.copy()
    wrong[900:925, 200:1400] = 255                            # the rail taken for stone
    got = straighten(wrong, img, 1.0, rollers).mask
    assert _same(got, stone) > WITHIN_5_MM and not got[906:].any()


def test_a_broken_corner_next_to_a_dark_vein():
    # Colour alone lost the whole corner. The grainy part is given back,
    # the part where table and roller show through is not.
    img, stone, rollers = _stone_on_a_table(break_at_corner=True)
    lost = stone.copy()
    cv2.fillPoly(lost, [np.array([(1400, 500), (1400, 900), (800, 900)])], 0)
    got = straighten(lost, img, 1.0, rollers).mask
    assert _same(got, stone) > WITHIN_5_MM
    assert got[700, 1300] and not got[880, 1380] and not got[885, 1290]


def test_stickers_at_the_scale_of_the_real_photos():
    """9 to 26 mm across at 0.264583 mm per pixel, one cut by a pen line."""
    k = 0.264583
    img = np.full((2400, 3200, 3), 225, np.uint8)
    spots = [(100, 100, 9), (400, 100, 13), (700, 100, 26), (400, 400, 12)]
    for x, y, d in spots:
        cv2.circle(img, (int(x / k), int(y / k)), int(d / 2 / k), STICKER_BLUE, -1, cv2.LINE_AA)
    cv2.line(img, (1500, 1400), (1520, 1620), (225, 225, 225), 3)
    cv2.circle(img, (int(100 / k), int(400 / k)), 8, STICKER_BLUE, -1)          # 4 mm: a speck
    cv2.rectangle(img, (2300, 1500), (2900, 1530), STICKER_BLUE, -1)            # tape
    found = find_blue_stickers(img, k)
    assert len(found) == len(spots)
    for x, y, d in spots:
        assert any(abs(f.x_px * k - x) < 2 and abs(f.y_px * k - y) < 2 for f in found)
    # The same picture at half the resolution gives the same stickers.
    half = cv2.resize(img, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
    assert len(find_blue_stickers(half, 2 * k)) == len(spots)


def test_stone_that_reaches_the_edge_of_the_photo_is_a_warning():
    data = photo_bytes(stone=rect_stone(x0=700, x1=2600))
    result, _ = analyse_photo(data, 150, 120, mm_per_px=MM_PER_PX)
    assert any("reaches the right edge of the photo" in w for w in result.warnings)


def test_coarse_photo_warns_about_stickers():
    result, _ = analyse_photo(photo_bytes(), 300, 240, mm_per_px=2.0)
    assert any("too coarse to find stickers" in w for w in result.warnings)


def test_bad_input_is_refused():
    data = photo_bytes()
    with pytest.raises(PhotoInputError):
        analyse_photo(b"not a picture", 150, 120, mm_per_px=1.0)
    with pytest.raises(PhotoInputError):
        analyse_photo(b"", 150, 120)
    with pytest.raises(PhotoInputError):
        analyse_photo(data, 0, 120)
    with pytest.raises(PhotoInputError):
        analyse_photo(data, 150, 120, defect_policy="ignore")
    with pytest.raises(PhotoInputError):
        analyse_photo(data, 150, 120, mm_per_px=-1)


# ---------------------------------------------------------------------------
# The endpoint
# ---------------------------------------------------------------------------


def _post(data: bytes, **form):
    form.setdefault("stock_length_cm", "140")
    form.setdefault("stock_width_cm", "110")
    return client.post(URL, files={"image": ("made-up.png", data, "image/png")}, data=form)


def test_endpoint_returns_the_analysis(light_photo, light):
    response = _post(light_photo, mm_per_px=str(MM_PER_PX))
    assert response.status_code == 200
    body = response.json()
    assert body == json.loads(light.model_dump_json())
    assert body["approved"] is False
    assert body["contract_version"] == "1"
    assert body["status"] == "ready_for_designer"
    assert len(body["stickers"]) == 3


def test_endpoint_policy_note_and_settings(light_photo):
    response = _post(
        light_photo, mm_per_px=str(MM_PER_PX), defect_policy="allow_and_flag",
        note="ترک بالا", corner_zone_mm="300", edge_band_mm="100", touch_tolerance_mm="5",
    )
    assert response.status_code == 200
    body = response.json()
    assert body["defect_policy"] == "allow_and_flag"
    assert body["note"]["sides"] == ["top"] and body["note"]["problems"] == ["crack"]
    assert body["settings_used"]["corner_zone_mm"] == 300
    assert body["settings_used"]["edge_band_mm"] == 100
    assert body["settings_used"]["touch_tolerance_mm"] == 5


def test_endpoint_scale_unknown(light_photo):
    body = _post(light_photo).json()
    assert body["reason"] == "scale unknown" and body["status"] is None
    assert body["usable_rectangle"] is None and body["stone_outline_mm"] is None


def test_endpoint_refuses_bad_requests(light_photo):
    assert _post(light_photo, defect_policy="ignore").status_code == 422
    assert _post(b"not a picture", mm_per_px="1").status_code == 422
    assert _post(light_photo, stock_length_cm="0").status_code == 422
    assert client.post(URL, data={"stock_length_cm": "1", "stock_width_cm": "1"}).status_code == 422


def test_endpoint_keeps_nothing(light_photo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert _post(light_photo, mm_per_px=str(MM_PER_PX)).status_code == 200
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------------------
# Photos that are the same file under different names
# ---------------------------------------------------------------------------


def test_duplicate_photos_are_found_and_nothing_is_changed(tmp_path, capsys):
    one, two = photo_bytes(), photo_bytes(seed=8)
    (tmp_path / "slab-15.png").write_bytes(one)
    (tmp_path / "slab-16.png").write_bytes(one)
    (tmp_path / "slab-17.png").write_bytes(two)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "copy.png").write_bytes(one)
    (tmp_path / "notes.txt").write_bytes(one)             # not a photo
    before = sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                    for p in tmp_path.rglob("*"))
    groups = duplicates.find_duplicates(tmp_path)
    assert [[p.name for p in g] for g in groups] == [["slab-15.png", "slab-16.png", "copy.png"]]
    assert duplicates.main(["x", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "slab-15.png" in out and "slab-16.png" in out and "slab-17.png" not in out
    after = sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                   for p in tmp_path.rglob("*"))
    assert after == before                                # read only


def test_duplicate_command_without_duplicates_or_folder(tmp_path, capsys):
    (tmp_path / "a.png").write_bytes(b"a")
    assert duplicates.main(["x", str(tmp_path)]) == 0
    assert "No photos with identical content" in capsys.readouterr().out
    assert duplicates.main(["x", str(tmp_path / "missing")]) == 2
    assert duplicates.main(["x"]) == 2


# ---------------------------------------------------------------------------
# The benchmark runner (on made-up photos)
# ---------------------------------------------------------------------------


def test_benchmark_runner(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    data = photo_bytes(blue=[(1200, 1000)])
    (photos / "made-up-a.png").write_bytes(data)
    (photos / "made-up-b.png").write_bytes(data)                 # the same file
    (photos / "made-up-c.png").write_bytes(photo_bytes(stone=broken_stone()))
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps({"slabs": [
        {"slab": 15, "file": "made-up-a.png", "length_cm": 150, "width_cm": 120,
         "mm_per_px": 1.0, "designer_rectangle": {"x": 500, "y": 300, "width": 1500, "height": 1200},
         "blue_stickers": [[1200, 1000], [2000, 500]]},
        {"slab": 16, "file": "made-up-b.png", "length_cm": 150, "width_cm": 120, "mm_per_px": 1.0},
        {"slab": 17, "file": "made-up-c.png", "length_cm": 230, "width_cm": 120, "mm_per_px": 1.0},
        {"slab": 18, "file": "missing.png", "length_cm": 150, "width_cm": 120},
    ]}), encoding="utf-8")
    assert [s.number for s in load_benchmark(bench)] == ["15", "16", "17", "18"]
    out = tmp_path / "overlays"
    report = run_benchmark(photos, bench, out)
    rows = {s.number: s for s in report.slabs}
    assert rows["16"].same_file_as == "15" and rows["15"].same_file_as is None
    assert report.duplicate_groups == [["15 (made-up-a.png)", "16 (made-up-b.png)"]]
    assert rows["15"].overlap["overlap_pct"] > 80
    assert (rows["15"].stickers_listed, rows["15"].stickers_found, rows["15"].stickers_false) == (2, 1, 0)
    assert rows["17"].result.status == "needs_inspection"
    assert rows["18"].error == "photo not found"
    assert sorted(p.name for p in out.iterdir()) == ["slab_15.jpg", "slab_16.jpg", "slab_17.jpg"]
    text = "\n".join(report.lines())
    assert "same file: 15 (made-up-a.png) = 16 (made-up-b.png)" in text
    assert "blue stickers: 1 of 2 listed found, 0 false." in text
    # The missed one, (2000, 500), lies in the top-right corner of the stone.
    assert [c for _, _, c in rows["15"].stickers_missed] == ["top_right"]
    assert "slab 15: missed corner sticker at 2000, 500 mm (top right)" in text
    assert "ready for designer: 15" in text
    assert "inspection: 17" in text
    assert "18 (photo not found)" in text


def test_a_photo_marked_not_reliable_is_reported_and_never_counted(tmp_path):
    photos = tmp_path / "photos"
    photos.mkdir()
    data = photo_bytes(blue=[(1200, 1000)])
    for name in "abc":
        (photos / f"made-up-{name}.png").write_bytes(data)
    size = {"length_cm": 150, "width_cm": 120, "mm_per_px": 1.0,
            "blue_stickers": [[1200, 1000]],
            "designer_rectangle": {"x": 500, "y": 300, "width": 1500, "height": 1200}}
    bench = tmp_path / "bench.json"
    bench.write_text(json.dumps([
        {"slab": 15, "file": "made-up-a.png", **size, "photo_reliable": False},
        {"slab": 16, "file": "made-up-b.png", **size},
        {"slab": 17, "file": "made-up-c.png", **size},
    ]), encoding="utf-8")
    assert [s.photo_reliable for s in load_benchmark(bench)] == [False, True, True]
    report = run_benchmark(photos, bench, not_reliable=["16"])
    lines = report.lines()
    for number in ("15", "16"):
        said = [line for line in lines if line.startswith(f"slab {number}:")]
        assert len(said) == 1 and "photo not reliable" in said[0]
    assert not any("ready for designer" in line and "15" in line for line in lines)
    with pytest.raises(ValueError):
        run_benchmark(photos, bench, not_reliable=["99"])


def test_overlays_are_never_written_into_the_repository(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    with pytest.raises(ValueError):
        run_benchmark(tmp_path, out_dir=repo / "examples" / "photo_overlays")
    assert not (repo / "examples" / "photo_overlays").exists()


# ---------------------------------------------------------------------------
# Real photos: only when a folder is given. Nothing real is in the repo.
#   SLAB_PHOTO_DIR        folder of slab photos
#   SLAB_PHOTO_BENCHMARK  photo_benchmark.json (optional)
#   SLAB_PHOTO_SIZE_FROM_NAME  regular expression with groups length, width
#                              (cm), when there is no benchmark file
# ---------------------------------------------------------------------------

REAL_DIR = os.environ.get("SLAB_PHOTO_DIR")
REAL_BENCHMARK = os.environ.get("SLAB_PHOTO_BENCHMARK")
real_photos = pytest.mark.skipif(
    not REAL_DIR or not Path(REAL_DIR).is_dir(),
    reason="set SLAB_PHOTO_DIR to a folder of real slab photos to run this",
)


@real_photos
def test_real_photos_all_get_an_answer():
    report = run_benchmark(
        Path(REAL_DIR), Path(REAL_BENCHMARK) if REAL_BENCHMARK else None,
        size_from_name=os.environ.get("SLAB_PHOTO_SIZE_FROM_NAME"),
        default_size_cm=(200, 150),
    )
    assert report.slabs
    crashed = [s.number for s in report.slabs if s.error and s.error != "photo not found"]
    assert not crashed
    for s in report.slabs:
        if s.result is None:
            continue
        assert s.result.approved is False
        if s.result.mm_per_px is None:
            assert s.result.usable_rectangle is None
        elif s.result.usable_rectangle is not None:
            r = s.result.usable_rectangle
            assert (r.length_mm, r.width_mm) == (s.result.stock_length_mm, s.result.stock_width_mm)


@real_photos
@pytest.mark.skipif(not REAL_BENCHMARK, reason="set SLAB_PHOTO_BENCHMARK to run this")
def test_real_benchmark_designer_rectangles_and_stickers():
    report = run_benchmark(Path(REAL_DIR), Path(REAL_BENCHMARK))
    compared = [s for s in report.slabs if s.overlap and not s.same_file_as]
    assert compared, "the benchmark file has no designer rectangles"
    assert all(s.overlap["overlap_pct"] >= 85 for s in compared), report.lines()
    counted = [s for s in report.slabs if s.stickers_listed and not s.same_file_as]
    if counted:
        listed = sum(s.stickers_listed for s in counted)
        found = sum(s.stickers_found for s in counted)
        assert found >= 0.9 * listed, report.lines()

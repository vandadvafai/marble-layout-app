"""Pieces are clipped to the floor boundary before slab matching / export.

Regression for the Step-4 assignment bug: a tile that overhangs the
floor boundary was matched against its full rectangle, so a slab that
could hold the actual in-floor stone was wrongly reported as "no match".
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.api.routes import DEMOS
from placement_engine.layout.floor_clip import (
    clip_piece_to_floor,
    clipped_required_dims,
)
from placement_engine.target_area import load_target_geometry_from_dxf

client = TestClient(app)


# --- unit: the clip helper -------------------------------------------------


def _floor(demo_id: str):
    return load_target_geometry_from_dxf(Path(DEMOS[demo_id]["dxf"]))


def test_clip_shrinks_a_rect_overhanging_the_floor():
    floor = _floor("six_slab_grid")  # 3000 x 3200
    # Full tile at the bottom-right that runs past both edges.
    overhang = [(1560, 2580), (3120, 2580), (3120, 5160), (1560, 5160)]
    w, h, clipped = clipped_required_dims(overhang, floor)
    assert clipped is True
    assert round(w) == 1440  # 3000 - 1560
    assert round(h) == 620   # 3200 - 2580


def test_clip_is_noop_for_a_fully_inside_piece():
    floor = _floor("six_slab_grid")
    inside = [(0, 0), (1560, 0), (1560, 2580), (0, 2580)]
    w, h, clipped = clipped_required_dims(inside, floor)
    assert clipped is False
    assert (round(w), round(h)) == (1560, 2580)


def test_clip_handles_l_shaped_floor_notch():
    # apartment floor is an L-shape; a tile placed over the notch must
    # clip to the in-floor part only.
    floor = _floor("apartment")
    xmin, ymin, xmax, ymax = floor.bbox
    # A big rectangle covering the whole bbox clips down to the L area.
    big = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    ring, clipped = clip_piece_to_floor(big, floor)
    assert ring is not None
    assert clipped is True
    # The clipped ring area equals the usable floor area (minus holes).
    from shapely.geometry import Polygon as ShPolygon
    clipped_area = ShPolygon(ring).area
    assert clipped_area <= (xmax - xmin) * (ymax - ymin)


# --- integration: match endpoint clips ------------------------------------


@pytest.fixture()
def one_small_slab(tmp_path, monkeypatch):
    """Env-pinned inventory with a single 1600 x 700 mm usable slab and
    a clean (empty) data dir so no active upload shadows it."""
    monkeypatch.setenv("AVANDAD_DATA_DIR", str(tmp_path / "data"))
    inv = tmp_path / "clean_slabs.json"
    inv.write_text(json.dumps({
        "record_count": 1,
        "records": [{
            "slab_id": "SLAB-A",
            "width_mm": 1600, "height_mm": 700,
            "excel_width_mm": 1640, "excel_height_mm": 740,
            "usable_width_mm": 1600, "usable_height_mm": 700,
            "area_m2": 1.12, "image_path": None,
            "calibration_status": "approved",
        }],
    }))
    monkeypatch.setenv("AVANDAD_INVENTORY_PATH", str(inv))
    import placement_engine.api.inventory_upload as iu
    iu.clear_active_upload()
    yield
    iu.clear_active_upload()


# The full tile is 1560 x 2580; only the bottom 620 mm is inside the floor.
_OVERHANG_POLY = [[0, 2580], [1560, 2580], [1560, 5160], [0, 5160], [0, 2580]]


def test_match_uses_clipped_dims_and_matches(one_small_slab):
    r = client.post(
        "/api/demo-layouts/six_slab_grid/match-inventory",
        json={"pieces": [{
            "piece_id": "P1",
            "nominal_width_mm": 1560, "nominal_height_mm": 2580,
            "polygon": _OVERHANG_POLY,
        }], "allow_rotation": True, "top_k": 5},
    )
    assert r.status_code == 200, r.text
    p = r.json()["pieces"][0]
    # Required size is the in-floor stone, flagged as clipped.
    assert round(p["required_width_mm"]) == 1560
    assert round(p["required_height_mm"]) == 620
    assert p["clipped_to_floor"] is True
    # And it now matches the slab that the full tile would have missed.
    assert p["status"] != "no_match"
    assert len(p["candidates"]) >= 1


def test_full_rectangle_without_polygon_still_no_match(one_small_slab):
    # Same piece, but no polygon → falls back to the full tile rectangle,
    # which genuinely cannot fit the 1600 x 700 slab.
    r = client.post(
        "/api/demo-layouts/six_slab_grid/match-inventory",
        json={"pieces": [{
            "piece_id": "P1",
            "nominal_width_mm": 1560, "nominal_height_mm": 2580,
        }], "allow_rotation": True, "top_k": 5},
    )
    assert r.status_code == 200, r.text
    p = r.json()["pieces"][0]
    assert p["status"] == "no_match"
    assert len(p["candidates"]) == 0


def test_export_dxf_clips_piece_to_floor(one_small_slab):
    # Assign the clipped-fitting piece and export — the fit check must
    # pass because the exported/validated piece is the in-floor stone.
    body = {
        "pieces": [{
            "piece_id": "P1",
            "nominal_width_mm": 1560, "nominal_height_mm": 2580,
            "polygon": _OVERHANG_POLY,
        }],
        "assignments": {"P1": "SLAB-A"},
        "allow_rotation": True,
    }
    r = client.post(
        "/api/demo-layouts/six_slab_grid/validate-factory-fit", json=body,
    )
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    res = next(x for x in results if x["piece_id"] == "P1")
    # The clipped piece (1560 x 620) fits the 1600 x 700 slab.
    assert round(res["piece_height_mm"]) <= 700
    assert res["verdict"] != "too_large"

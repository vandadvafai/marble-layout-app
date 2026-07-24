"""Inventory-driven auto-layout: the working slab must come from the
uploaded standardized USABLE median, and the L-shape must stay 6+4.

Uses a synthetic standardized clean_slabs.json pinned via
AVANDAD_INVENTORY_PATH — no customer data, CI-safe.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.layout.l_shape import generate_l_shape_6_4, LEFT_COLS

client = TestClient(app)

# The 14 real usable dims (Excel − 40) → median 1560 × 2520 mm. Each
# record carries excel_* that are DELIBERATELY inconsistent with the
# usable dims to prove the layout never reads excel_*.
_USABLE = [
    (1550, 1550), (1550, 1940), (1510, 2000), (1550, 2160), (1530, 2280),
    (1560, 2460), (1570, 2580), (1560, 2650), (1570, 2650), (1570, 2670),
    (1570, 2670), (1560, 2730), (1560, 2440), (1580, 2730),
]


def _write_synthetic_inventory(path: Path) -> None:
    records = []
    for i, (w, h) in enumerate(_USABLE):
        records.append({
            "slab_id": f"SYN-{i:02d}",
            "width_mm": w, "height_mm": h,            # USABLE
            "excel_width_mm": 9000 + i, "excel_height_mm": 9000 + i,  # bogus
            "usable_width_mm": w, "usable_height_mm": h,
            "area_m2": (w * h) / 1_000_000.0,
            "image_path": None,
            "calibration_status": "approved",
        })
    path.write_text(json.dumps({"record_count": len(records), "records": records}))


@pytest.fixture()
def pinned_inventory(tmp_path, monkeypatch):
    from placement_engine.api.inventory_upload import clear_active_upload
    clear_active_upload()
    inv = tmp_path / "clean_slabs.json"
    _write_synthetic_inventory(inv)
    monkeypatch.setenv("AVANDAD_INVENTORY_PATH", str(inv))
    yield inv
    clear_active_upload()


def _fits_any(w, h, slabs):
    return any(
        (sw >= w and sh >= h) or (sw >= h and sh >= w) for sw, sh in slabs
    )


def test_working_slab_is_uploaded_usable_median_not_demo(pinned_inventory):
    r = client.get("/api/demo-layouts/l_shape")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["layout_source"] == "uploaded_inventory"
    ws = body["working_slab_mm"]
    # Usable median — NOT the 1590×2200 demo median.
    assert round(ws["width"]) == 1560
    assert round(ws["height"]) == 2520
    assert (round(ws["width"]), round(ws["height"])) != (1590, 2200)


def test_raw_excel_dims_are_not_used_for_layout(pinned_inventory):
    # excel_* are 9000+ in the fixture; if they leaked into the median
    # the working slab would be ~9000, not 1560×2520.
    body = client.get("/api/demo-layouts/l_shape").json()
    assert body["working_slab_mm"]["width"] < 5000
    assert body["working_slab_mm"]["height"] < 5000


def test_l_shape_is_six_left_four_right(pinned_inventory):
    body = client.get("/api/demo-layouts/l_shape").json()
    pieces = body["layout"]["pieces"]
    assert len(pieces) == 10
    ws = body["working_slab_mm"]
    left_edge = LEFT_COLS * ws["width"]
    left = right = 0
    for p in pieces:
        xs = [pt[0] for pt in p["polygon"]]
        cx = (min(xs) + max(xs)) / 2
        if cx < left_edge:
            left += 1
        else:
            right += 1
    assert left == 6
    assert right == 4


def test_every_generated_piece_fits_a_real_usable_slab(pinned_inventory):
    body = client.get("/api/demo-layouts/l_shape").json()
    slabs = _USABLE
    for p in body["layout"]["pieces"]:
        xs = [pt[0] for pt in p["polygon"]]
        ys = [pt[1] for pt in p["polygon"]]
        w = max(xs) - min(xs)
        h = max(ys) - min(ys)
        assert _fits_any(w, h, slabs), f"piece {p['piece_id']} {w}x{h} fits no slab"


def test_response_carries_inventory_fingerprint(pinned_inventory):
    body = client.get("/api/demo-layouts/l_shape").json()
    assert body["inventory_fingerprint"]
    assert len(body["inventory_fingerprint"]) == 16


def test_generator_is_deterministic_6_4():
    # Direct generator check independent of the API.
    layout = generate_l_shape_6_4(1560, 2520)
    assert len(layout.pieces) == 10


def test_no_inventory_falls_back_to_demo(monkeypatch):
    from placement_engine.api.inventory_upload import clear_active_upload
    clear_active_upload()
    monkeypatch.delenv("AVANDAD_INVENTORY_PATH", raising=False)
    monkeypatch.delenv("STONELAYOUT_INVENTORY_PATH", raising=False)
    body = client.get("/api/demo-layouts/l_shape").json()
    assert body["layout_source"] == "demo"

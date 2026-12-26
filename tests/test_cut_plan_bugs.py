"""The four known factory-export bugs, each reproduced by a test.

1. ``build_single_slab_dxf_bytes`` stacked every piece in one column.
2. ``validate_factory_fit`` checked each piece alone.
3. The blade kerf was added as an offset even in the "exact" profile.
4. ``build_factory_dxf_bytes`` drew one slab per piece.

All serials and ids here are made up.
"""
from __future__ import annotations

import io

import ezdxf
import pytest

from placement_engine.api.factory_layout import (
    AssignmentInput,
    MarginPolicy,
    all_factory_ready,
    build_factory_dxf_bytes,
    build_single_slab_dxf_bytes,
    validate_factory_fit,
)

SLAB = "TEST-SLAB-01"


def _rect(w: float, h: float, x0: float = 0.0, y0: float = 0.0):
    return [(x0, y0), (x0 + w, y0), (x0 + w, y0 + h), (x0, y0 + h)]


def _assignment(piece_id: str, w: float, h: float, slab_w=1550.0, slab_h=2000.0,
                slab_id: str = SLAB, x0: float = 0.0) -> AssignmentInput:
    return AssignmentInput(
        piece_id=piece_id, polygon=_rect(w, h, x0=x0),
        cut_width_mm=w, cut_height_mm=h,
        slab_id=slab_id, slab_width_mm=slab_w, slab_height_mm=slab_h,
        slab_serial="MADE-UP-0001",
    )


def _layer_polylines(payload: bytes, layer: str):
    doc = ezdxf.read(io.StringIO(payload.decode("utf-8")))
    return [
        [(v[0], v[1]) for v in lw.vertices()]
        for lw in doc.modelspace().query("LWPOLYLINE") if lw.dxf.layer == layer
    ]


def _bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def test_bug1_two_pieces_that_fit_side_by_side_stay_on_the_slab():
    """Two 700 x 1500 pieces fit side by side on a 1550 x 2000 slab. The
    old writer stacked them and the drawing reached y = 3008."""
    pair = [_assignment("P1", 700, 1500), _assignment("P2", 700, 1500, x0=900)]
    payload = build_single_slab_dxf_bytes(pair, MarginPolicy())
    cuts = _layer_polylines(payload, "CUT_PIECES")
    assert len(cuts) == 2
    for poly in cuts:
        x1, y1, x2, y2 = _bbox(poly)
        assert x1 >= -0.01 and y1 >= -0.01
        assert x2 <= 1550.01, f"piece reaches x = {x2}"
        assert y2 <= 2000.01, f"piece reaches y = {y2}"
    (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = sorted(_bbox(p) for p in cuts)
    overlap_x = min(ax2, bx2) - max(ax1, bx1)
    overlap_y = min(ay2, by2) - max(ay1, by1)
    assert overlap_x <= 0 or overlap_y <= 0, "pieces overlap"


def test_bug2_fit_check_looks_at_all_pieces_on_a_slab_together():
    """Each 1500 x 1500 piece fits a 1550 x 2000 slab alone; both cannot.
    The old check called both 'ready'."""
    pair = [_assignment("P1", 1500, 1500), _assignment("P2", 1500, 1500)]
    results = validate_factory_fit(pair, MarginPolicy())
    assert not all_factory_ready(results)
    assert all(not r.factory_ready for r in results)
    assert all(SLAB in r.reason for r in results)
    assert all("P1" in r.reason and "P2" in r.reason for r in results)

    # ...while two pieces that DO fit together are still ready.
    ok = [_assignment("P1", 700, 1500), _assignment("P2", 700, 1500)]
    assert all_factory_ready(validate_factory_fit(ok, MarginPolicy()))


def test_bug2_export_refuses_pieces_that_do_not_fit_together():
    pair = [_assignment("P1", 1500, 1500), _assignment("P2", 1500, 1500)]
    with pytest.raises(ValueError) as exc:
        build_single_slab_dxf_bytes(pair, MarginPolicy())
    assert SLAB in str(exc.value) and "P1" in str(exc.value) and "P2" in str(exc.value)
    with pytest.raises(ValueError):
        build_factory_dxf_bytes("demo", pair, MarginPolicy())


@pytest.mark.parametrize("builder", ["single", "overview"])
def test_bug3_exact_profile_adds_no_kerf_offset(builder):
    """A 1550 x 2000 piece on a 1550 x 2000 slab was drawn out to
    1553 x 2003 because the 3 mm kerf was used as an offset."""
    one = [_assignment("P1", 1550, 2000)]
    policy = MarginPolicy()  # default profile is "exact"
    assert policy.profile == "exact"
    payload = (
        build_single_slab_dxf_bytes(one, policy) if builder == "single"
        else build_factory_dxf_bytes("demo", one, policy)
    )
    (piece,) = _layer_polylines(payload, "CUT_PIECES")
    x1, y1, x2, y2 = _bbox(piece)
    assert (x1, y1) == pytest.approx((0.0, 0.0), abs=0.01)
    assert (x2, y2) == pytest.approx((1550.0, 2000.0), abs=0.01)


def test_bug4_overview_draws_each_slab_once():
    """A slab with two pieces appeared twice in the overview DXF."""
    items = [
        _assignment("P1", 700, 1500),
        _assignment("P2", 700, 1500),
        _assignment("P3", 1000, 1000, slab_id="TEST-SLAB-02"),
    ]
    payload = build_factory_dxf_bytes("demo", items, MarginPolicy())
    boundaries = _layer_polylines(payload, "SLAB_BOUNDARY")
    assert len(boundaries) == 2, "one boundary per slab, not per piece"
    pieces = _layer_polylines(payload, "CUT_PIECES")
    assert len(pieces) == 3
    # Every piece lies inside exactly one slab boundary.
    boxes = [_bbox(b) for b in boundaries]
    for poly in pieces:
        px1, py1, px2, py2 = _bbox(poly)
        inside = [
            b for b in boxes
            if px1 >= b[0] - 0.01 and py1 >= b[1] - 0.01
            and px2 <= b[2] + 0.01 and py2 <= b[3] + 0.01
        ]
        assert len(inside) == 1

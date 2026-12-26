"""The single cm -> mm / top-left -> bottom-left conversion."""
from __future__ import annotations

import pytest

from placement_engine.cutting.plan_models import DefectIn, PieceIn, SlabIn
from placement_engine.cutting.units import (
    cm_to_mm, defect_to_mm, job_from_request, outline_to_mm, pieces_to_mm, slab_to_mm,
)


def test_cm_to_mm_without_float_noise():
    assert cm_to_mm(155) == 1550.0
    assert cm_to_mm(15.55) == 155.5
    assert cm_to_mm(0.35) == 3.5


def test_slab_length_runs_along_x():
    spec, _ = slab_to_mm(SlabIn(slab_id="os-1", serial="MADE-UP-7", length_cm=300,
                                width_cm=200, thickness_cm=2, material="granite"))
    assert (spec.length_mm, spec.width_mm, spec.thickness_mm) == (3000.0, 2000.0, 20.0)
    assert spec.material == "granite" and spec.serial == "MADE-UP-7"


def test_defect_xy_is_the_centre_and_y_is_flipped_from_top_left():
    """STEP 2 B4: x, y is the CENTRE of the mark. x=0.1, y=0.25 from the
    TOP LEFT of a 300 x 200 cm slab, box 20 x 10 cm: centre 300 mm from
    the left and 500 mm below the top = 1500 mm up, so the box spans
    x 200-400, y 1450-1550 in the engine's bottom-left frame."""
    d = DefectIn(id="d1", type="crack", action="avoid", x=0.1, y=0.25,
                 length_cm=20, width_cm=10)
    spec, warning = defect_to_mm(d, 3000.0, 2000.0)
    assert warning is None
    assert (spec.x, spec.y, spec.w, spec.h) == pytest.approx((200.0, 1450.0, 200.0, 100.0))


def test_defect_centred_on_the_top_left_corner_lands_at_the_top():
    d = DefectIn(id="d", x=0.0, y=0.0, length_cm=10, width_cm=10)
    spec, _ = defect_to_mm(d, 3000.0, 2000.0)
    assert (spec.x, spec.y) == pytest.approx((-50.0, 1950.0))
    assert (spec.x + spec.w / 2, spec.y + spec.h / 2) == pytest.approx((0.0, 2000.0))


def test_defect_at_the_bottom_edge_is_kept_whole():
    """A mark near the edge is not cut down to the usable rectangle: the
    real stone may reach past it (stone outline)."""
    d = DefectIn(id="d", x=0.5, y=0.99, length_cm=10, width_cm=10)
    spec, _ = defect_to_mm(d, 3000.0, 2000.0)
    assert (spec.x, spec.y, spec.w, spec.h) == pytest.approx((1450.0, -30.0, 100.0, 100.0))


@pytest.mark.parametrize("kwargs", [
    {"x": None, "y": 0.5, "length_cm": 10, "width_cm": 10},
    {"x": 0.5, "y": None},
    {},
])
def test_defect_without_position_is_a_warning_never_guessed(kwargs):
    spec, warning = defect_to_mm(DefectIn(id="mystery", **kwargs), 3000.0, 2000.0)
    assert spec is None
    assert "mystery" in warning and "not guessed" in warning


@pytest.mark.parametrize("kwargs", [
    {"x": 0.25, "y": 0.25, "length_cm": None, "width_cm": 10},
    {"x": 0.25, "y": 0.25},
])
def test_sticker_without_a_size_marks_a_point_and_asks_for_the_size(kwargs):
    """UPDATE 4: a sticker marks a point. The size is never guessed."""
    spec, warning = defect_to_mm(DefectIn(id="st-1", type="resin", **kwargs), 3000.0, 2000.0)
    assert (spec.x, spec.y, spec.w, spec.h) == (750.0, 1500.0, 0.0, 0.0)   # y flipped
    assert spec.size_known is False and spec.action == "show"
    assert "NOT guessed" in warning and "Please measure it" in warning


def test_blue_is_always_avoided_and_resin_is_allowed():
    blue, warning = defect_to_mm(
        DefectIn(id="b", type="blue", action="show", x=0.1, y=0.1, length_cm=10, width_cm=10),
        3000.0, 2000.0)
    assert blue.action == "avoid" and "ignored" in warning
    resin, _ = defect_to_mm(
        DefectIn(id="r", type="resin", x=0.1, y=0.1, length_cm=10, width_cm=10), 3000.0, 2000.0)
    assert resin.action == "show"
    other, _ = defect_to_mm(
        DefectIn(id="o", type="crack", x=0.1, y=0.1, length_cm=10, width_cm=10), 3000.0, 2000.0)
    assert other.action == "avoid"


def test_outline_is_flipped_to_bottom_left():
    # L-shape drawn from the piece's top-left, y down, in cm.
    pts = outline_to_mm([(0, 0), (100, 0), (100, 30), (40, 30), (40, 60), (0, 60)], 600.0)
    assert pts[0] == (0.0, 600.0)
    assert pts[2] == (1000.0, 300.0)
    assert pts[5] == (0.0, 0.0)


def test_codes_kept_verbatim_and_instances_numbered():
    specs, _ = pieces_to_mm([
        PieceIn(code=" A-01 ", quantity=2, length_cm=100, width_cm=50),
        PieceIn(code="b/۲", quantity=1, length_cm=60, width_cm=60),
        PieceIn(code=" A-01 ", quantity=1, length_cm=100, width_cm=50),
    ])
    assert [(p.code, p.instance) for p in specs] == [
        (" A-01 ", 1), (" A-01 ", 2), ("b/۲", 1), (" A-01 ", 3)]
    assert specs[0].length_mm == 1000.0 and specs[0].width_mm == 500.0


def test_duplicate_slab_id_is_rejected_but_duplicate_serial_is_fine():
    a = SlabIn(slab_id="os-1", serial="SAME", length_cm=300, width_cm=200)
    b = SlabIn(slab_id="os-2", serial="SAME", length_cm=300, width_cm=200)
    c = SlabIn(slab_id="os-3", serial="", length_cm=300, width_cm=200)
    assert len(job_from_request([a, b, c], []).slabs) == 3
    with pytest.raises(ValueError):
        job_from_request([a, a], [])

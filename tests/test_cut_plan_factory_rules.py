"""The rules confirmed by the factory manager: lifting pieces, the longest
cut, stone moves, blades, the order of priorities, and what the factory
drawing says about them.

Every id, serial and size here is made up.
"""
from __future__ import annotations

import io

import ezdxf
import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.cutting import checker
from placement_engine.cutting.plan_export import (
    slab_dxf_bytes, slab_png_bytes, work_lines,
)
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import suggest_cut_plans

from tests.cut_plan_helpers import hand_plan, hcut, piece, slab, vcut

RULES = CuttingRules()                    # run-out 100 mm, a hard rule
LIFT = RULES.with_overrides({"pieces_can_be_moved_between_cuts": True})
URL = "/api/v1/cut-plans"
client = TestClient(app)


def _passed(option):
    assert option.check.passed, [e.message for e in option.check.errors]
    return option


def _steps_job():
    """Three pieces of different heights that only fit side by side."""
    return slab("STEP-1", 3020.0, 800.0), [
        piece("A", 1000, 500, can_rotate=False), piece("B", 1000, 620, can_rotate=False),
        piece("C", 1000, 740, can_rotate=False),
    ]


# ---------------------------------------------------------------------------
# Lifting
# ---------------------------------------------------------------------------


def test_lifting_is_offered_only_when_asked_for_and_only_when_it_gains():
    s, pcs = _steps_job()
    fixed = suggest_cut_plans([s], pcs, RULES)
    assert all(not o.lifting and o.figures.lifting_stops == 0 for o in fixed)
    assert _passed(fixed[0]).figures.pieces_not_placed > 0

    both = suggest_cut_plans([s], pcs, LIFT)
    best = _passed(both[0])
    assert best.objective == "with_lifting" and best.lifting and best.lifting_reason
    assert best.figures.pieces_not_placed == 0 and best.figures.run_out_clashes == 0
    assert any(not o.lifting for o in both[1:])              # "no lifting" stays on offer

    # Nothing to gain: no lifting option at all.
    easy = suggest_cut_plans([slab()], [piece("E", 1000, 500, i) for i in (1, 2)], LIFT)
    assert all(not o.lifting for o in easy)


def test_every_stop_says_which_piece_and_after_which_cut_and_is_needed():
    s, pcs = _steps_job()
    best = suggest_cut_plans([s], pcs, LIFT)[0]
    (plan,) = best.slabs
    assert plan.lifting_stops == len({st.after_cut for st in plan.lifting_steps}) >= 1
    for st in plan.lifting_steps:
        assert st.action == "lift_piece" and st.pieces and st.makes_room_for
        assert f"cut {st.after_cut}" in st.text and st.pieces[0] in st.text
        assert min(st.makes_room_for) > st.after_cut
    # Leave out any one stop and the independent checker refuses the plan.
    for n in range(len(plan.lifting_steps)):
        less = best.model_copy(deep=True)
        del less.slabs[0].lifting_steps[n]
        assert "run_out_clear" in {e.rule for e in checker.check_plan([s], pcs, LIFT, less).errors}


@pytest.mark.parametrize("step", [0.0, 0.4, 0.5, 3.0])
def test_neighbours_whose_tops_differ_by_less_than_the_blade_can_be_cut(step):
    """The bug behind "27 pieces unplaced": tops 0.4 mm apart leave the
    second cut almost wholly inside the first one. All pieces stay locked
    where the designer put them; the plan has to come back complete."""
    body = {
        "slabs": [{"slab_id": "SLIVER-1", "length_cm": 300, "width_cm": 150,
                   "status": "ok_to_cut", "material": "granite"}],
        "pieces": [
            {"code": "L", "length_cm": 140, "width_cm": 120, "slab_id": "SLIVER-1",
             "vein_locked": True, "x_mm": 20, "y_mm": 20 + step, "rotation_deg": 0},
            {"code": "R1", "length_cm": 140, "width_cm": 70, "slab_id": "SLIVER-1",
             "vein_locked": True, "x_mm": 1423.5, "y_mm": 20, "rotation_deg": 0},
            {"code": "R2", "length_cm": 90, "width_cm": 49.65, "slab_id": "SLIVER-1",
             "vein_locked": True, "x_mm": 1423.5, "y_mm": 723.5, "rotation_deg": 0},
        ],
        "pattern": "vein_matched",
        "rules": {"pieces_can_be_moved_between_cuts": True},
    }
    r = client.post(URL, json=body)
    assert r.status_code == 200, r.text
    best = r.json()["options"][0]
    assert best["check"]["passed"] is True, best["check"]["errors"]
    assert best["unplaced"] == [] and best["figures"]["pieces_placed"] == 3


# ---------------------------------------------------------------------------
# The longest cut
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("length, near", [(3100.0, False), (3101.0, True), (3200.0, True)])
def test_a_cut_up_to_the_limit_is_made_in_one_go(length, near):
    s = slab("LONG-1", length, 1000.0)
    half = (length - 3.5) / 2
    best = _passed(suggest_cut_plans([s], [piece("P", half, 600, i) for i in (1, 2)], RULES)[0])
    longest = max(best.slabs[0].cuts, key=lambda c: c.machine_length_mm)
    assert longest.machine_length_mm == length
    assert longest.near_machine_limit is near and not longest.parts
    assert best.figures.cuts_near_machine_limit == int(near)
    assert best.figures.stone_moves == best.figures.cuts_over_machine_limit == 0


def test_a_longer_cut_is_made_in_parts_with_a_stone_move():
    s = slab("LONG-2", 3300.0, 1000.0)
    pcs = [piece("P", 1648, 600, i) for i in (1, 2)]
    best = _passed(suggest_cut_plans([s], pcs, RULES)[0])
    (long,) = [c for c in best.slabs[0].cuts if c.parts]
    assert best.figures.pieces_not_placed == 0
    assert long.stone_moves == best.slabs[0].stone_moves == best.figures.stone_moves == 1
    assert best.figures.cuts_over_machine_limit == 1 and not long.near_machine_limit
    one, two = long.parts
    assert (one.start_mm, two.end_mm) == (long.start_mm, long.end_mm)
    assert one.end_mm == two.start_mm
    assert one.length_mm <= 3200 and two.length_mm <= 3200
    assert one.length_mm + two.length_mm == pytest.approx(3300)

    # The checker wants the parts, and only where they are needed.
    whole = best.model_copy(deep=True)
    cut = next(c for c in whole.slabs[0].cuts if c.parts)
    cut.parts, cut.stone_moves = [], 0
    assert "cut_length" in {e.rule for e in checker.check_plan([s], pcs, RULES, whole).errors}
    # Editable: with a longer machine it is one cut again.
    big = RULES.with_overrides({"cut_length_max_mm": 3400})
    assert _passed(suggest_cut_plans([s], pcs, big)[0]).figures.stone_moves == 0


def test_a_line_is_shortened_before_the_stone_is_moved():
    """The slab is 3300 mm long, the piece is not: no need to cut the
    whole length and move the stone."""
    s = slab("LONG-3", 3300.0, 1000.0)
    best = _passed(suggest_cut_plans([s], [piece("P", 2000, 600)], RULES)[0])
    assert best.figures.stone_moves == 0
    assert max(c.machine_length_mm for c in best.slabs[0].cuts) <= 3200


def test_the_length_is_measured_to_the_real_stone_edge():
    def longest(usable, left, right):
        """The longest cut with two pieces side by side, on a slab without
        and with the outline of the real stone."""
        outline = ((left, -5.0), (right, -5.0), (right, 1005.0), (left, 1005.0))
        half = (usable - 3.5) / 2
        out = []
        for kw in ({}, {"outline": outline}):
            o = _passed(suggest_cut_plans(
                [slab("EDGE-1", usable, 1000.0, **kw)],
                [piece("P", half, 600, i) for i in (1, 2)], RULES)[0])
            out.append(max(o.slabs[0].cuts, key=lambda c: c.machine_length_mm))
        return out

    # Usable 3000 mm, but the stone the saw goes through is 3090 mm.
    plain, real = longest(3000.0, -30.0, 3060.0)
    assert (plain.machine_length_mm, real.machine_length_mm) == (3000.0, 3090.0)
    # Usable 3090, stone 3150: the line stops where the pieces stop, so it
    # stays a normal cut. Usable 3110 cannot be shortened below 3100.
    assert not longest(3090.0, -30.0, 3120.0)[1].near_machine_limit
    assert longest(3110.0, -30.0, 3140.0)[1].near_machine_limit


# ---------------------------------------------------------------------------
# Run-out, blade, priority
# ---------------------------------------------------------------------------


def test_run_out_into_waste_or_past_the_slab_edge_is_fine():
    a = piece("A", 1000, 500)
    s = slab()
    plan = hand_plan(s, [(a, 0, 0, 0)], [hcut(1, 500, 0, 1000), vcut(2, 1000, 0, 500)])
    # Cut 2 ends at A's own corner, cut 1 in waste, both start at the edge.
    report = checker.check_plan([s], [a], RULES, plan)
    assert report.passed, [e.message for e in report.errors]


@pytest.mark.parametrize("blade", [3.0, 3.2, 3.5])
def test_the_blade_is_chosen_per_job(blade):
    rules = RULES.with_overrides({"blade_width_mm": blade})
    pcs = [piece("P", 1000, 500, i, can_rotate=False) for i in (1, 2)]
    best = _passed(suggest_cut_plans([slab("BL", 2000 + blade, 500.0)], pcs, rules)[0])
    assert best.figures.pieces_not_placed == 0
    assert {c.blade_width_mm for c in best.slabs[0].cuts} == {blade}
    assert "blade_width_mm" not in rules.unconfirmed()


def test_priority_pieces_then_slabs_before_stops():
    """One slab with stops is ranked before two slabs without."""
    s, pcs = _steps_job()
    two = [s, slab("STEP-2", 3020.0, 800.0)]
    best = _passed(suggest_cut_plans(two, pcs, LIFT)[0])
    assert (best.figures.pieces_not_placed, best.figures.slabs_used) == (0, 1)
    assert best.figures.lifting_stops > 0 and "slab" in best.lifting_reason
    fixed = _passed(suggest_cut_plans(two, pcs, RULES)[0])
    assert (fixed.figures.pieces_not_placed, fixed.figures.slabs_used) == (0, 2)


# ---------------------------------------------------------------------------
# The factory drawing
# ---------------------------------------------------------------------------


def _texts(data: bytes, layer: str) -> list[str]:
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    return [t.dxf.text for t in doc.modelspace().query("TEXT") if t.dxf.layer == layer]


def test_the_drawing_numbers_every_cut_and_writes_out_every_stop():
    s, pcs = _steps_job()
    (plan,) = suggest_cut_plans([s], pcs, LIFT)[0].slabs
    dxf = slab_dxf_bytes(plan, LIFT)
    assert {str(c.order) for c in plan.cuts} <= set(_texts(dxf, "CUT_LINES"))
    lifting = _texts(dxf, "LIFTING")
    for st in plan.lifting_steps:
        assert f"STOP {st.stop}: LIFT {', '.join(st.pieces)}" in lifting        # the list
        assert f"STOP {st.stop}: LIFT after cut {st.after_cut}" in lifting      # on the piece
    labels = " ".join(_texts(dxf, "LABELS"))
    assert "Cut order is a suggestion" in labels and "Never cut past a STOP" in labels
    assert any(f"{plan.lifting_stops} STOP(S) FOR LIFTING" in t for t in _texts(dxf, "DIMENSIONS"))
    # In the list a stop comes right after its cut.
    lines = [text for _kind, text in work_lines(plan)]
    first = plan.lifting_steps[0]
    at = next(i for i, text in enumerate(lines) if text.startswith("STOP 1"))
    assert lines[at - 1].startswith(f"{first.after_cut}. ")
    assert slab_png_bytes(plan, LIFT, dpi=50).startswith(b"\x89PNG")


def test_the_drawing_shows_both_parts_and_where_to_move_the_stone():
    s = slab("LONG-4", 3300.0, 1000.0)
    (plan,) = suggest_cut_plans([s], [piece("P", 1648, 600, i) for i in (1, 2)], RULES)[0].slabs
    dxf = slab_dxf_bytes(plan, RULES)
    (long,) = [c for c in plan.cuts if c.parts]
    moves = _texts(dxf, "STONE_MOVES")
    assert f"move stone here (cut {long.order})" in moves
    assert any("MOVE STONE HERE" in t for t in moves)
    listed = [text.strip() for kind, text in work_lines(plan) if kind == "part"]
    assert [t.split(":")[0] for t in listed] == ["part 1", "part 2"]
    assert any("1 STONE MOVE(S)" in t for t in _texts(dxf, "DIMENSIONS"))
    assert slab_png_bytes(plan, RULES, dpi=50).startswith(b"\x89PNG")

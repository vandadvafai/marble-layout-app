"""STEP 2 - work on real projects.

Rules as "prefer", moving pieces between cuts, the free 10 mm allowance,
things that need approval, slab size not confirmed, defect centre /
polygon / "ask", plans drawn by hand, DRAFT on drawings.

Every id and serial here is made up.
"""
from __future__ import annotations

import io
import random
import zipfile

import ezdxf
import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.cutting import checker
from placement_engine.cutting.plan_models import DefectIn, SlabIn
from placement_engine.cutting.plan_types import DefectSpec
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.spread import spread_for_blade
from placement_engine.cutting.suggest import suggest_cut_plans
from placement_engine.cutting.units import defect_to_mm, slab_to_mm

from tests.cut_plan_helpers import hand_plan, hcut, piece, slab, vcut

RULES = CuttingRules()
HARD = RULES.with_overrides({"run_out_mm": {"value": 100, "kind": "never_break"}})
SOFT = RULES.with_overrides({"run_out_mm": {"value": 100, "kind": "prefer"}})
MOVE = HARD.with_overrides({"pieces_can_be_moved_between_cuts": True})
URL = "/api/v1/cut-plans"
client = TestClient(app)


def _all_pass(options):
    assert options
    for o in options:
        assert o.check is not None and o.check.passed, [e.message for e in o.check.errors]
        assert o.approved is False


# ---------------------------------------------------------------------------
# A1 - run-out as "prefer": the kind changes what the planner does
# ---------------------------------------------------------------------------


def test_run_out_kind_changes_the_plan():
    """Nine pieces that only fit on one slab when cuts may end next to a
    piece. "prefer": all nine placed, every clash listed. "never_break":
    no clash, so fewer pieces on the slab."""
    pcs = [piece("A", 990, 640, i, can_rotate=False) for i in range(1, 8)]
    pcs += [piece("B", 990, 500, i, can_rotate=False) for i in range(1, 3)]
    no_allowance = {"outside_usable_free_mm": 0}
    prefer = suggest_cut_plans([slab()], pcs, SOFT.with_overrides(no_allowance))
    hard = suggest_cut_plans([slab()], pcs, HARD.with_overrides(no_allowance))
    _all_pass(prefer)
    _all_pass(hard)
    best = prefer[0]
    assert best.figures.pieces_not_placed == 0
    assert best.figures.run_out_clashes > 0
    listed = [w for w in best.check.warnings if w.rule == "run_out_clear"]
    assert len(listed) == best.figures.run_out_clashes          # each clash listed
    assert all(o.figures.run_out_clashes == 0 for o in hard)
    assert all(o.figures.pieces_not_placed > 0 for o in hard)
    # Among plans that place everything, the fewest clashes win.
    assert best.figures.run_out_clashes == min(
        o.figures.run_out_clashes for o in prefer if o.figures.pieces_not_placed == 0)


# ---------------------------------------------------------------------------
# A2 - pieces can be moved between cuts
# ---------------------------------------------------------------------------


def test_moving_pieces_between_cuts_lets_the_planner_pack_tight_under_a_hard_run_out():
    pcs = [piece("A", 990, 640, i, can_rotate=False) for i in range(1, 8)]
    pcs += [piece("B", 990, 500, i, can_rotate=False) for i in range(1, 3)]
    rules = {"outside_usable_free_mm": 0}
    fixed = suggest_cut_plans([slab()], pcs, HARD.with_overrides(rules))
    moved = suggest_cut_plans([slab()], pcs, MOVE.with_overrides(rules))
    _all_pass(moved)
    assert all(o.figures.pieces_not_placed > 0 for o in fixed)
    best = moved[0]
    assert best.figures.pieces_not_placed == 0 and best.figures.run_out_clashes == 0
    # One stop is enough, and it is listed: which pieces, after which cut.
    (plan,) = best.slabs
    assert best.objective == "with_lifting" and best.lifting
    assert best.figures.lifting_stops == plan.lifting_stops == 1
    assert best.figures.parts_moved_aside == 0
    (step,) = plan.lifting_steps
    assert step.action == "lift_piece" and step.pieces
    assert 1 <= step.after_cut < len(plan.cuts)
    # No cut is described as running through a separated part.
    assert not any(c.through_part for c in plan.cuts)


def test_moving_pieces_between_cuts_still_counts_a_cut_that_cannot_run_through():
    """A pinwheel has no cut right through it: moving pieces does not
    help, so with a hard run-out it is not suggested as drawn."""
    s = slab("PIN", 1503.5, 1503.5)
    # Four 1000 x 500 pieces round a hole: no straight line crosses clear.
    pin = [                                   # (piece, x, y, w, h, rotation)
        (piece("P", 1000, 500, 1), 0.0, 0.0, 1000.0, 500.0, 0),
        (piece("P", 1000, 500, 2), 1003.5, 0.0, 500.0, 1000.0, 90),
        (piece("P", 1000, 500, 3), 503.5, 1003.5, 1000.0, 500.0, 0),
        (piece("P", 1000, 500, 4), 0.0, 503.5, 500.0, 1000.0, 90),
    ]
    from placement_engine.cutting.suggest import build_slab_plan
    plan, problems = build_slab_plan(s, pin, MOVE, "through")
    assert plan is None and problems                       # cannot be cut clear
    soft = MOVE.with_overrides({"run_out_mm": {"value": 100, "kind": "prefer"}})
    plan, problems = build_slab_plan(s, pin, soft, "through")
    assert plan is not None and plan.run_out_clashes > 0
    assert any(c.stops_inside_slab for c in plan.cuts)


def test_random_jobs_with_moved_pieces_pass_the_checker_and_never_do_worse():
    rng = random.Random(4242)
    for n in range(40):
        slabs = [slab(f"MV-{i}", float(rng.choice([2800, 3000, 3200])),
                      float(rng.choice([1600, 1800, 2000]))) for i in range(rng.randint(1, 3))]
        pcs = [piece(f"MP-{i}", float(rng.choice([450, 600, 900, 1200, 1500])),
                     float(rng.choice([300, 450, 600, 800])), can_rotate=rng.random() < 0.6)
               for i in range(rng.randint(3, 14))]
        fixed = suggest_cut_plans(slabs, pcs, HARD)
        moved = suggest_cut_plans(slabs, pcs, MOVE)
        _all_pass(moved)
        assert all(o.figures.run_out_clashes == 0 for o in moved), n
        key = lambda o: (o.figures.pieces_not_placed, o.figures.slabs_used)
        assert key(moved[0]) <= key(fixed[0]), n


# ---------------------------------------------------------------------------
# A3 / B1 - the free 10 mm allowance, and the stone outline
# ---------------------------------------------------------------------------


def test_the_allowance_stops_where_the_stone_stops():
    """Stone that reaches only 4 mm past the usable size on the right: a
    piece may use those 4 mm (and 10 on the left), never more."""
    stone = ((-30.0, 0.0), (3004.0, 0.0), (3004.0, 2000.0), (-30.0, 2000.0))
    s = slab("EDGE", outline=stone)
    options = suggest_cut_plans([s], [piece("LONG", 3014, 500, can_rotate=False)], RULES)
    _all_pass(options)
    (p,) = options[0].slabs[0].pieces                      # 10 left + 4 right
    assert (p.x_mm, p.x_mm + p.length_mm) == (-10.0, 3004.0)
    assert p.outside_usable_mm == 10.0 and not p.needs_approval
    assert not options[0].needs_approval
    # 1 mm longer no longer fits without approval; the stone has room on
    # the left, so it is offered as something to approve.
    options = suggest_cut_plans([s], [piece("LONG", 3015, 500, can_rotate=False)], RULES)
    _all_pass(options)
    assert options[0].unplaced and not options[0].needs_approval
    extra = options[1]
    assert extra.objective == "with_approval" and extra.needs_approval
    (p,) = extra.slabs[0].pieces
    assert p.needs_approval and p.outside_usable_mm == 11.0
    assert p.x_mm + p.length_mm <= 3004.0 + 1e-6           # never off the stone


def test_pieces_stay_inside_the_usable_size_when_they_fit_there():
    options = suggest_cut_plans([slab()], [piece("A", 1000, 500, i) for i in range(1, 7)], RULES)
    _all_pass(options)
    assert all(o.stays_inside_usable for o in options)


# ---------------------------------------------------------------------------
# A4 - things that need approval are a suggestion, never the only answer
# ---------------------------------------------------------------------------


def test_what_needs_approval_is_offered_only_when_it_gains_something():
    stone = ((-40.0, 0.0), (3040.0, 0.0), (3040.0, 2000.0), (-40.0, 2000.0))
    s = slab("WIDE", outline=stone)
    # Fits inside: nothing to approve is offered.
    options = suggest_cut_plans([s], [piece("A", 1000, 500)], RULES)
    assert all(not o.needs_approval and o.objective != "with_approval" for o in options)
    # Fits only past the allowance: offered second, with the distance.
    options = suggest_cut_plans([s], [piece("LONG", 3060, 500, can_rotate=False)], RULES)
    _all_pass(options)
    assert [o.needs_approval for o in options][:2] == [False, True]
    with_approval = options[1]
    assert "places 1 more piece" in with_approval.approval_reason
    (p,) = with_approval.slabs[0].pieces
    assert p.outside_usable_mm == 30.0 and "needs_approval" in p.flags
    assert with_approval.figures.pieces_needing_approval == 1


# ---------------------------------------------------------------------------
# B2 - slab size not confirmed
# ---------------------------------------------------------------------------


def test_unconfirmed_slab_size_warns_and_needs_approval():
    spec, warnings = slab_to_mm(SlabIn(slab_id="u", length_cm=300, width_cm=200,
                                       status="ok_to_cut", size_confirmed=False))
    assert spec.size_confirmed is False
    assert any("size is not confirmed" in w for w in warnings)

    unsure, sure = slab("UNSURE", size_confirmed=False), slab("SURE")
    a = [piece("A", 1000, 500)]
    # A confirmed slab is used first.
    (option, *_) = suggest_cut_plans([unsure, sure], a, RULES)
    assert option.slabs[0].slab_id == "SURE" and not option.needs_approval
    # Only an unconfirmed slab: used, warned, marked.
    options = suggest_cut_plans([unsure], a, RULES)
    _all_pass(options)
    option = options[0]
    assert option.needs_approval and option.figures.slabs_needing_approval == 1
    assert option.slabs[0].needs_approval and not option.slabs[0].size_confirmed
    assert any("not confirmed" in w for w in option.slabs[0].warnings)
    assert any(w.rule == "slab_size" for w in option.check.warnings)
    assert not option.slabs[0].pieces[0].needs_approval    # the slab, not the piece


def test_checker_refuses_an_unconfirmed_slab_that_is_not_marked():
    unsure = slab("UNSURE", size_confirmed=False)
    a = piece("A", 1000, 500)
    plan = hand_plan(unsure, [(a, 0, 0, 0)], [vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000)])
    assert checker.check_plan([unsure], [a], RULES, plan).passed
    plan.slabs[0].needs_approval = False
    report = checker.check_plan([unsure], [a], RULES, plan)
    assert "slab_size" in {e.rule for e in report.errors}


# ---------------------------------------------------------------------------
# B3 - locked pieces drawn touching
# ---------------------------------------------------------------------------


def test_locked_pieces_drawn_touching_are_moved_apart_by_the_blade_and_reported():
    locked = [
        piece("L", 1000, 500, 1, vein_locked=True, slab_id="TEST-SLAB-A", locked_x=0, locked_y=0),
        piece("L", 1000, 500, 2, vein_locked=True, slab_id="TEST-SLAB-A", locked_x=1000, locked_y=0),
        piece("L", 1000, 500, 3, vein_locked=True, slab_id="TEST-SLAB-A", locked_x=0, locked_y=500),
    ]
    options = suggest_cut_plans([slab()], locked + [piece("F", 800, 400)], RULES)
    _all_pass(options)
    got = {p.instance: p for p in options[0].slabs[0].pieces if p.code == "L"}
    assert (got[1].x_mm, got[1].y_mm, got[1].moved_mm) == (0.0, 0.0, None)
    assert (got[2].x_mm, got[2].y_mm, got[2].moved_mm) == (1003.5, 0.0, (3.5, 0.0))
    assert (got[3].x_mm, got[3].y_mm, got[3].moved_mm) == (0.0, 503.5, (0.0, 3.5))
    assert any("Moved 3.5 mm right" in w for w in got[2].warnings)
    assert any("drawn touching" in w for w in options[0].slabs[0].warnings)
    # The checker does not accept a locked piece that moved further.
    plan = options[0].model_copy(deep=True)
    for p in plan.slabs[0].pieces:
        if p.code == "L" and p.instance == 2:
            p.moved_mm = (60.0, 0.0)
    report = checker.check_plan([slab()], locked + [piece("F", 800, 400)], RULES, plan)
    assert "vein_locked" in {e.rule for e in report.errors}


# ---------------------------------------------------------------------------
# B4 - defects: centre, polygon, "ask", point
# ---------------------------------------------------------------------------


def test_defect_polygon_is_read_in_the_same_fractions_as_x_and_y():
    """A broken top-right corner: a triangle given from the top left."""
    d = DefectIn(id="corner", type="broken corner", action="avoid",
                 polygon=[(0.9, 0.0), (1.0, 0.0), (1.0, 0.2)])
    spec, warning = defect_to_mm(d, 3000.0, 2000.0)
    assert warning is None
    assert spec.polygon == ((2700.0, 2000.0), (3000.0, 2000.0), (3000.0, 1600.0))
    assert (spec.x, spec.y, spec.w, spec.h) == (2700.0, 1600.0, 300.0, 400.0)   # its box
    assert spec.size_known


def test_a_polygon_defect_blocks_only_its_own_shape():
    corner = DefectSpec("corner", "broken corner", "avoid", 2600.0, 1600.0, 400.0, 400.0,
                        polygon=((2600.0, 2000.0), (3000.0, 2000.0), (3000.0, 1600.0)))
    s = slab("BROKEN", defects=(corner,))
    # Inside the defect's box but clear of the triangle: allowed.
    near = piece("NEAR", 200, 150, slab_id="BROKEN", vein_locked=True,
                 locked_x=2600.0, locked_y=1600.0)
    options = suggest_cut_plans([s], [near], RULES)
    _all_pass(options)
    assert not options[0].unplaced
    # On the triangle: a locked piece is refused, a free one goes elsewhere.
    on_it = piece("ON", 350, 350, slab_id="BROKEN", vein_locked=True,
                  locked_x=2650.0, locked_y=1650.0)
    (option, *_) = suggest_cut_plans([s], [on_it], RULES)
    assert option.unplaced and "defect 'corner'" in option.unplaced[0].reason
    free = [piece("T", 1000, 650, i, can_rotate=False) for i in range(1, 10)]
    options = suggest_cut_plans([s], free, RULES.with_overrides({"outside_usable_free_mm": 0}))
    _all_pass(options)                                     # the checker sees the triangle too
    assert options[0].figures.pieces_not_placed >= 1
    assert options[0].slabs[0].defects[0].polygon_mm == [
        (2600.0, 2000.0), (3000.0, 2000.0), (3000.0, 1600.0)]
    # A hand-made plan that puts a piece on the triangle is refused.
    t = piece("T", 1000, 650)
    plan = hand_plan(s, [(t, 2000.0, 1350.0, 0)], [
        vcut(1, 1996.5, 0, 2000), hcut(2, 1346.5, 0, 3000)])
    assert "avoid_defects" in {e.rule for e in checker.check_plan([s], [t], RULES, plan).errors}


def test_ask_defect_is_kept_clear_when_possible_and_needs_approval_otherwise():
    ask = DefectSpec("q1", "mark", "ask", 1400.0, 900.0, 200.0, 200.0)
    s = slab("ASK", defects=(ask,))
    # Room to keep off it: kept off, nothing to approve.
    options = suggest_cut_plans([s], [piece("A", 1000, 500, i) for i in range(1, 5)], RULES)
    _all_pass(options)
    assert all(not o.needs_approval for o in options)
    for p in options[0].slabs[0].pieces:
        assert not (p.x_mm < 1600 and p.x_mm + p.length_mm > 1400
                    and p.y_mm < 1100 and p.y_mm + p.width_mm > 900)
    # No way round it: one option leaves the piece out, the next uses the
    # defect and is marked.
    options = suggest_cut_plans([s], [piece("BIG", 2900, 1900)], RULES)
    _all_pass(options)
    assert options[0].unplaced and not options[0].needs_approval
    used = options[1]
    assert used.objective == "with_approval" and used.needs_approval
    (p,) = used.slabs[0].pieces
    assert p.needs_approval and "needs_approval" in p.flags and p.outside_usable_mm == 0
    assert any("defect 'q1'" in w and "needs approval" in w for w in p.warnings)
    assert any(w.rule == "avoid_defects" and "needs approval" in w.message
               for w in used.check.warnings)
    # The checker refuses the same plan with the mark removed.
    plan = used.model_copy(deep=True)
    plan.slabs[0].pieces[0].needs_approval = False
    report = checker.check_plan([s], [piece("BIG", 2900, 1900)], RULES, plan)
    assert "needs_approval" in {e.rule for e in report.errors}


def test_ask_is_accepted_from_the_os_and_blue_stays_blocked():
    spec, warning = defect_to_mm(DefectIn(id="q", type="vein", action="ask", x=0.5, y=0.5), 3000, 2000)
    assert spec.action == "ask" and spec.size_known is False     # a mark with no size is a point
    assert (spec.x, spec.y) == (1500.0, 1000.0)
    spec, warning = defect_to_mm(DefectIn(id="b", type="blue", action="ask", x=0.5, y=0.5), 3000, 2000)
    assert spec.action == "avoid" and "blue" in warning.lower()


# ---------------------------------------------------------------------------
# D - plans drawn by hand
# ---------------------------------------------------------------------------


def test_spread_moves_touching_pieces_apart_by_the_blade():
    row = [("A", [(0, 0, 1000, 500)]), ("B", [(1000, 0, 1000, 500)]),
           ("C", [(2001, 0, 900, 500)]), ("D", [(0, 500, 1500, 400)])]
    result = spread_for_blade(row, 3.5, (-10, -10, 3010, 2010))
    # B moves one blade, C (drawn 1 mm from B) the rest of the way.
    assert result.moves == {"B": (3.5, 0.0), "C": (6.0, 0.0), "D": (0.0, 3.5)}
    assert result.no_room == []
    # Pieces that already have their gap do not move.
    apart = [("A", [(0, 0, 1000, 500)]), ("B", [(1003.5, 0, 1000, 500)])]
    assert spread_for_blade(apart, 3.5, (0, 0, 3000, 2000)).moves == {}


def test_spread_reports_no_room_once_and_moves_nothing_there():
    full = [("A", [(0, 0, 1000, 500)]), ("B", [(1000, 0, 1000, 500)]),
            ("C", [(2000, 0, 1000, 500)])]
    result = spread_for_blade(full, 3.5, (0, 0, 3000, 2000))
    assert result.moves == {}
    assert result.no_room == [{"along": "length", "pieces": ["A", "B", "C"], "needed_mm": 7.0}]
    # Room on the left only: the row slides back instead of off the stone.
    right = [("A", [(1000, 0, 1000, 500)]), ("B", [(2000, 0, 1000, 500)])]
    assert spread_for_blade(right, 3.5, (0, 0, 3000, 2000)).moves == {"A": (-3.5, 0.0)}


def _hand_drawn_request(**extra):
    """Two slabs drawn the way designers draw: pieces touching, no blade
    gap, no cuts, no instance numbers, no sizes."""
    body = {
        "slabs": [
            {"slab_id": "HD-1", "serial": "MADE-UP-HD1", "length_cm": 300, "width_cm": 200,
             "status": "ok_to_cut"},
            {"slab_id": "HD-2", "serial": "MADE-UP-HD2", "length_cm": 300, "width_cm": 200,
             "status": "ok_to_cut"},
        ],
        "pieces": [
            {"code": "W", "quantity": 6, "length_cm": 100, "width_cm": 50},
            {"code": "N", "quantity": 4, "length_cm": 140, "width_cm": 90},
        ],
        "plan": {"slabs": [
            {"slab_id": "HD-1", "pieces": [
                {"code": "W", "x_mm": x * 1000, "y_mm": y * 500}
                for y in range(2) for x in range(3)]},
            {"slab_id": "HD-2", "pieces": [
                {"code": "N", "x_mm": x * 1400, "y_mm": y * 900}
                for y in range(2) for x in range(2)]},
        ]},
    }
    body.update(extra)
    return body


def test_check_reads_a_hand_drawn_plan_and_moves_touching_pieces_apart():
    r = client.post(f"{URL}/check", json=_hand_drawn_request())
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["approved"] is False and data["cuts_were_derived"] is True
    assert data["check"]["passed"] is True, data["check"]["errors"]
    moved = {(m["slab_id"], m["code"], m["instance"]): (m["dx_mm"], m["dy_mm"])
             for m in data["moved_pieces"]}
    assert moved == {
        ("HD-1", "W", 2): (3.5, 0.0), ("HD-1", "W", 3): (7.0, 0.0),
        ("HD-1", "W", 4): (0.0, 3.5), ("HD-1", "W", 5): (3.5, 3.5),
        ("HD-1", "W", 6): (7.0, 3.5),
        ("HD-2", "N", 2): (3.5, 0.0), ("HD-2", "N", 3): (0.0, 3.5),
        ("HD-2", "N", 4): (3.5, 3.5),
    }
    assert any("drawn closer than the blade" in w and "8 piece(s)" in w for w in data["warnings"])
    # The plan that comes back has the pieces one blade apart, the move
    # written on each, and its cuts worked out.
    hd1 = data["plan"]["slabs"][0]
    by_inst = {p["instance"]: p for p in hd1["pieces"]}
    assert (by_inst[2]["x_mm"], by_inst[2]["moved_mm"]) == (1003.5, [3.5, 0.0])
    assert by_inst[1]["moved_mm"] is None
    assert hd1["cuts"] and hd1["shared_cuts"] > 0
    assert (by_inst[1]["length_mm"], by_inst[1]["width_mm"]) == (1000.0, 500.0)


def test_check_reports_one_problem_once_not_hundreds_of_times():
    body = _hand_drawn_request(spread_for_blade=False)
    data = client.post(f"{URL}/check", json=body).json()
    check = data["check"]
    assert check["passed"] is False and data["moved_pieces"] == []
    # 11 touching pairs and 22 piece sides without a cut: said in a few
    # lines, one per kind of problem per slab, with the count.
    assert len(check["errors"]) <= 4
    assert {(e["rule"], e["slab_id"]) for e in check["errors"]} == {
        ("blade_gap", "HD-1"), ("blade_gap", "HD-2")}
    assert check["summary"] == [
        "ERROR: 11 x pair(s) of pieces closer than the blade on 2 slab(s): HD-1, HD-2."]
    first = next(e for e in check["errors"] if e["slab_id"] == "HD-1")
    assert "(+6 more of this kind on this slab)" in first["message"]
    assert sorted(first["pieces"]) == [f"W#{i}" for i in range(1, 7)]


def test_check_says_when_there_is_no_room_to_move_pieces_apart():
    """Slab HD-1 filled edge to edge: 3 x 1000 on a 3000 slab leaves no
    room for two blade widths once the 10 mm allowance is switched off."""
    body = _hand_drawn_request(rules={"outside_usable_free_mm": 0})
    data = client.post(f"{URL}/check", json=body).json()
    check = data["check"]
    assert check["passed"] is False
    no_room = [e for e in check["errors"] if "no room to move them apart" in e["message"]]
    assert len(no_room) == 1 and no_room[0]["slab_id"] == "HD-1"
    assert "7 mm more is needed" in no_room[0]["message"]
    # Slab HD-2 had room, and was still moved.
    assert {m["slab_id"] for m in data["moved_pieces"]} >= {"HD-2"}
    assert len(check["errors"]) <= 4


def test_check_leaves_pieces_alone_that_are_further_apart_than_the_blade():
    body = _hand_drawn_request()
    body["plan"]["slabs"][0]["pieces"] = [
        {"code": "W", "x_mm": x * 1003.5, "y_mm": y * 503.5} for y in range(2) for x in range(2)]
    body["pieces"][0]["quantity"] = 4
    data = client.post(f"{URL}/check", json=body).json()
    assert not [m for m in data["moved_pieces"] if m["slab_id"] == "HD-1"]


def test_check_reports_real_findings_of_a_hand_drawn_plan_briefly():
    """A real mistake in a drawn plan - two pieces overlapping, one on a
    slab that is not cleared - comes back as a short list."""
    body = _hand_drawn_request()
    body["slabs"].append({"slab_id": "HD-3", "length_cm": 300, "width_cm": 200,
                          "status": "not_cleared"})
    body["pieces"].append({"code": "X", "quantity": 2, "length_cm": 80, "width_cm": 40})
    body["plan"]["slabs"].append({"slab_id": "HD-3", "pieces": [
        {"code": "X", "x_mm": 0, "y_mm": 0}, {"code": "X", "x_mm": 400, "y_mm": 200}]})
    data = client.post(f"{URL}/check", json=body).json()
    check = data["check"]
    assert check["passed"] is False
    rules = {e["rule"] for e in check["errors"]}
    assert {"slab_status", "no_overlap"} <= rules
    assert len(check["errors"]) <= 5 and len(check["summary"]) <= 6
    assert all(e["slab_id"] == "HD-3" for e in check["errors"])


# ---------------------------------------------------------------------------
# E - approval and DRAFT
# ---------------------------------------------------------------------------


def _texts(dxf_bytes: bytes) -> list[str]:
    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    return [e.dxf.text for e in doc.modelspace().query("TEXT")]


def _plan_body():
    return {
        "slabs": [{"slab_id": "DR-1", "serial": "MADE-UP-DR1", "length_cm": 300,
                   "width_cm": 200, "status": "ok_to_cut"},
                  {"slab_id": "DR-2", "serial": "MADE-UP-DR2", "length_cm": 300,
                   "width_cm": 200, "status": "ok_to_cut"}],
        "pieces": [{"code": "D", "quantity": 5, "length_cm": 140, "width_cm": 90}],
    }


def test_every_result_says_approved_false_and_cannot_be_talked_into_true():
    body = _plan_body()
    data = client.post(URL, json=body).json()
    assert data["approved"] is False
    assert all(o["approved"] is False for o in data["options"])
    plan = dict(data["options"][0], approved=True)                # sent back "approved"
    checked = client.post(f"{URL}/check", json={**body, "plan": plan}).json()
    assert checked["approved"] is False and checked["plan"]["approved"] is False


def test_dxf_writes_draft_on_every_drawing_unless_the_request_says_approved():
    body = _plan_body()
    body["language"] = "en"
    option = client.post(URL, json=_plan_body()).json()["options"][0]
    assert len(option["slabs"]) == 2

    r = client.post(f"{URL}/dxf", json={**body, "plan": option, "include_png": False})
    assert r.status_code == 200, r.text
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    dxfs = [n for n in zf.namelist() if n.endswith(".dxf")]
    assert len(dxfs) == 2
    for name in dxfs:
        texts = _texts(zf.read(name))
        assert "DRAFT" in texts, name                             # the big stamp
        assert any("DRAFT - not approved" in t for t in texts)

    r = client.post(f"{URL}/dxf", json={**body, "plan": option, "include_png": False,
                                        "approved": True})
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    for name in (n for n in zf.namelist() if n.endswith(".dxf")):
        texts = _texts(zf.read(name))
        assert "DRAFT" not in texts
        assert any("approved by the designer" in t for t in texts)

    # "approved" in the plan itself does not count: only the request does.
    r = client.post(f"{URL}/dxf", json={**body, "plan": dict(option, approved=True),
                                        "include_png": False})
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert all("DRAFT" in _texts(zf.read(n)) for n in zf.namelist() if n.endswith(".dxf"))


# ---------------------------------------------------------------------------
# 500 random jobs: groups, locked pieces, outlines, polygon defects, "ask",
# unconfirmed sizes, both kinds of run-out, pieces moved between cuts or not
# ---------------------------------------------------------------------------


def _random_job(rng: random.Random):
    groups = [None, "g1", "g2"]
    slabs = []
    for i in range(rng.randint(1, 5)):
        length = float(rng.choice([2400, 2800, 3000, 3200]))
        width = float(rng.choice([1400, 1600, 1800, 2000]))
        outline = None
        if rng.random() < 0.45:
            l, r, b, t = (float(rng.choice([0, 4, 15, 40])) for _ in range(4))
            outline = [(-l, -b), (length + r, -b), (length + r, width + t), (-l, width + t)]
            if rng.random() < 0.3:                        # a slanted corner
                outline[2:3] = [(length + r, width + t - 200.0), (length + r - 300.0, width + t)]
            outline = tuple(outline)
        defects = []
        for d in range(rng.randint(0, 3)):
            roll = rng.random()
            if roll < 0.3:                                # a broken corner
                size = float(rng.randint(100, 400))
                poly = ((length - size, width), (length, width), (length, width - size))
                defects.append(DefectSpec(
                    f"d{i}-{d}", "broken corner", rng.choice(["avoid", "ask"]),
                    length - size, width - size, size, size, polygon=poly))
                continue
            kind, action = rng.choice([("blue", "avoid"), ("resin", "show"), ("mark", "ask")])
            sized = rng.random() < 0.6
            w, h = (float(rng.randint(40, 250)), float(rng.randint(40, 250))) if sized else (0.0, 0.0)
            defects.append(DefectSpec(
                f"d{i}-{d}", kind, action,
                float(rng.randint(0, int(length - w))), float(rng.randint(0, int(width - h))),
                w, h, size_known=sized))
        slabs.append(slab(
            f"R2-{i}", length, width, outline=outline, defects=tuple(defects),
            status=rng.choice(["ok_to_cut", "ok_to_cut", "checked_ok", "cracked_ok", "not_cleared", None]),
            slab_group=rng.choice(groups), plus_mark=rng.random() < 0.2,
            size_confirmed=rng.random() < 0.8,
            ownership=rng.choice(["company", "customer"]),
        ))
    pieces = []
    for i in range(rng.randint(1, 14)):
        length = float(rng.choice([300, 450, 600, 900, 1200, 1500, 2000, 3010]))
        width = float(rng.choice([200, 300, 450, 600, 800]))
        kw = {}
        roll = rng.random()
        target = rng.choice(slabs)
        if roll < 0.2:
            # Locked pieces sit on a 500 mm grid, so some are drawn touching.
            kw = dict(slab_id=target.slab_id, vein_locked=True,
                      locked_x=float(rng.choice([0, 300, 600, 900, 1200, 1500])),
                      locked_y=float(rng.choice([0, 200, 300, 450, 600, 800])),
                      locked_rotation=rng.choice([0, 90, 180, 270]))
        elif roll < 0.3:
            kw = dict(slab_id=target.slab_id)
        elif roll < 0.5:
            kw = dict(required_group=rng.choice(["g1", "g2"]))
        if rng.random() < 0.2:
            kw["outline"] = ((0, 0), (length, 0), (length, width / 2), (length / 2, width / 2),
                             (length / 2, width), (0, width))
            kw["cut_whole"] = rng.random() < 0.5
        pieces.append(piece(f"R2P-{i}", length, width, can_rotate=rng.random() < 0.7, **kw))
    return slabs, pieces


@pytest.mark.parametrize("part", range(4))
def test_500_random_jobs_with_every_step_2_rule_pass_the_independent_checker(part):
    """The same 500 jobs, 125 per part, so that parts can run side by side."""
    rng = random.Random(20261226)
    cleared = ("ok_to_cut", "cracked_ok", "checked_ok")
    rule_sets = [SOFT, HARD, MOVE,
                 SOFT.with_overrides({"pieces_can_be_moved_between_cuts": True})]
    seen = {"approval": 0, "locked_moved": 0, "polygon": 0, "ask": 0, "unsure": 0,
            "outline": 0, "group": 0, "allowance": 0}
    for n in range(500):
        slabs, pieces = _random_job(rng)
        rules = rule_sets[n % 4]
        pattern = rng.choice(["random", "vein_matched", "fixed"])
        if n // 125 != part:
            continue
        options = suggest_cut_plans(slabs, pieces, rules, pattern=pattern)
        assert 1 <= len(options) <= 3
        by_id = {s.slab_id: s for s in slabs}
        want = {p.key: p for p in pieces}
        for o in options:
            assert o.check is not None and o.check.passed, (n, [e.message for e in o.check.errors])
            assert o.approved is False
            assert o.figures.pieces_placed + o.figures.pieces_not_placed == len(pieces)
            if rules.run_out_is_hard:
                assert o.figures.run_out_clashes == 0, n
            assert o.needs_approval == (
                o.figures.pieces_needing_approval > 0 or o.figures.slabs_needing_approval > 0), n
            for sp in o.slabs:
                spec_slab = by_id[sp.slab_id]
                assert spec_slab.status in cleared, n
                assert sp.needs_approval == (not spec_slab.size_confirmed), n
                seen["unsure"] += sp.needs_approval
                seen["outline"] += spec_slab.outline is not None
                seen["polygon"] += any(d.polygon for d in spec_slab.defects)
                for p in sp.pieces:
                    spec = want[f"{p.code}#{p.instance}"]
                    if spec.required_group is not None:
                        assert spec_slab.slab_group == spec.required_group, n
                        seen["group"] += 1
                    if spec.slab_id is not None:
                        assert sp.slab_id == spec.slab_id, n
                    if spec.vein_locked:
                        dx, dy = p.moved_mm or (0.0, 0.0)
                        assert (round(p.x_mm - dx, 2), round(p.y_mm - dy, 2), p.rotation_deg) == (
                            spec.locked_x, spec.locked_y, spec.locked_rotation), n
                        seen["locked_moved"] += p.moved_mm is not None
                    else:
                        assert p.moved_mm is None, n
                    if p.needs_approval:
                        seen["approval"] += 1
                        seen["ask"] += any("Lies over defect" in w for w in p.warnings)
                    elif p.outside_usable_mm > 3.0:
                        seen["allowance"] += 1
                        assert p.outside_usable_mm <= 10.0 + 1e-6 or spec.vein_locked, n
        # One option with nothing to approve in its pieces comes first, if
        # there is one.
        assert options[0].figures.pieces_needing_approval == 0 or all(
            o.figures.pieces_needing_approval for o in options), n
        if n % 50 == 0:
            again = suggest_cut_plans(slabs, pieces, rules, pattern=pattern)
            assert [o.model_dump() for o in again] == [o.model_dump() for o in options]
    # The random jobs really do reach every new rule.
    assert all(count > 0 for count in seen.values()), seen


def test_twenty_slabs_sixty_pieces_stay_under_ten_seconds():
    import time
    rng = random.Random(7)
    slabs = [slab(f"T-{i:02d}", 3000.0 + rng.choice([0, 100, 200]),
                  1900.0 + rng.choice([0, 50, 100]), slab_group=rng.choice(["a", "b"]))
             for i in range(20)]
    pcs = [piece(f"TP-{i:02d}", float(rng.choice([600, 800, 1000, 1200, 1500])),
                 float(rng.choice([300, 400, 500, 600])),
                 required_group=rng.choice([None, "a", "b"])) for i in range(60)]
    for rules in (SOFT, HARD, MOVE):
        start = time.perf_counter()
        options = suggest_cut_plans(slabs, pcs, rules)
        assert time.perf_counter() - start < 10.0
        _all_pass(options)
        assert options[0].figures.pieces_not_placed == 0

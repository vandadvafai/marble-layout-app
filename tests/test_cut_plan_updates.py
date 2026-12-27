"""Tests for UPDATE 2, 3 and 4 of the cut-plan engine, on made-up data.

Run-out as a warning, blade-only spacing, slab groups, patterns, slab
status, the stone outline and going past the usable area, approval
flags, blue / resin defects, vein-locked pieces, real outlines,
cut-whole pieces and the cutting tolerance.
"""
from __future__ import annotations

import random

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.cutting import checker
from placement_engine.cutting.plan_models import PieceIn, SlabIn
from placement_engine.cutting.plan_types import DefectSpec
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import PatternNotSupported, suggest_cut_plans
from placement_engine.cutting.units import job_from_request, pieces_to_mm, slab_to_mm

from tests.cut_plan_helpers import hand_plan, hcut, piece, slab, vcut

RULES = CuttingRules()
HARD = RULES.with_overrides({"run_out_mm": {"value": 100, "kind": "never_break"}})
SOFT = RULES.with_overrides({"run_out_mm": {"value": 100, "kind": "prefer"}})
URL = "/api/v1/cut-plans"
client = TestClient(app)

# The real stone reaches past the 3000 x 2000 usable rectangle: 20 mm on
# the left, 40 mm on the right, 10 mm below and 15 mm above.
STONE = ((-20.0, -10.0), (3040.0, -10.0), (3040.0, 2015.0), (-20.0, 2015.0))
# An L: 1000 x 600 with the top-right 600 x 300 corner missing.
L_SHAPE = ((0, 0), (1000, 0), (1000, 300), (400, 300), (400, 600), (0, 600))


def _errors(report):
    return sorted({e.rule for e in report.errors})


def _placed(option):
    return {f"{p.code}#{p.instance}": (s.slab_id, p) for s in option.slabs for p in s.pieces}


def _all_pass(options):
    for o in options:
        assert o.check.passed, [e.message for e in o.check.errors]
        assert o.approved is False


# ---------------------------------------------------------------------------
# UPDATE 2.2 - the run-out is a warning, reported per slab, switchable
# ---------------------------------------------------------------------------


def _clash_job():
    # Three pieces of different heights that only fit side by side.
    s = slab("WALL-01", 3020.0, 800.0)
    pcs = [piece("A", 1000, 500, can_rotate=False), piece("B", 1000, 620, can_rotate=False),
           piece("C", 1000, 740, can_rotate=False)]
    return s, pcs


def test_run_out_clash_is_a_warning_counted_per_slab_when_the_rule_is_prefer():
    s, pcs = _clash_job()
    options = suggest_cut_plans([s], pcs, SOFT)
    _all_pass(options)
    best = options[0]
    assert best.figures.pieces_not_placed == 0
    assert best.figures.run_out_clashes >= 1
    assert best.slabs[0].run_out_clashes == best.figures.run_out_clashes
    warnings = [w for w in best.check.warnings if w.rule == "run_out_clear"]
    assert len(warnings) == best.figures.run_out_clashes
    assert all(w.slab_id == "WALL-01" and w.pieces for w in warnings)
    assert any("run into a piece" in w for w in best.slabs[0].warnings)


def test_run_out_as_a_hard_rule_refuses_the_same_layout():
    s, pcs = _clash_job()
    options = suggest_cut_plans([s], pcs, HARD)
    _all_pass(options)
    for o in options:
        assert o.figures.run_out_clashes == 0
        assert o.figures.pieces_not_placed >= 1     # they no longer all fit


def test_a_clash_free_option_is_offered_when_one_places_as_many_pieces():
    rng = random.Random(11)
    slabs = [slab(f"S{i}", 3000.0, 1800.0) for i in range(6)]
    pcs = [piece(f"P{i}", rng.choice([600, 800, 1000, 1200]), rng.choice([300, 450, 600]))
           for i in range(24)]
    options = suggest_cut_plans(slabs, pcs, RULES)
    _all_pass(options)
    assert all(o.figures.pieces_not_placed == 0 for o in options)
    assert min(o.figures.run_out_clashes for o in options) == 0
    assert options[0].figures.slabs_used == min(o.figures.slabs_used for o in options)


# ---------------------------------------------------------------------------
# UPDATE 2.3 - no joint, no extra gap: the blade only
# ---------------------------------------------------------------------------


def test_pieces_sharing_a_cut_are_exactly_one_blade_apart():
    s = slab("TIGHT", 2003.5, 500.0)
    pcs = [piece("A", 1000, 500, 1), piece("A", 1000, 500, 2)]
    (option, *_) = suggest_cut_plans([s], pcs, RULES)
    assert option.check.passed and not option.unplaced
    a, b = sorted(option.slabs[0].pieces, key=lambda p: p.x_mm)
    assert b.x_mm - (a.x_mm + a.length_mm) == pytest.approx(3.5)
    # 1 mm narrower and the second piece no longer fits inside the usable
    # size: nothing but the blade may be squeezed.
    no_allowance = RULES.with_overrides({"outside_usable_free_mm": 0})
    (short, *_) = suggest_cut_plans([slab("TIGHT", 2002.5 - 3.5, 500.0)], pcs, no_allowance)
    assert len(short.unplaced) == 1
    # With the 10 mm allowance (STEP 2 A3) it fits, the blade gap intact.
    (eased, *_) = suggest_cut_plans([slab("TIGHT", 2002.5 - 3.5, 500.0)], pcs, RULES)
    assert eased.check.passed and not eased.unplaced and not eased.needs_approval
    a, b = sorted(eased.slabs[0].pieces, key=lambda p: p.x_mm)
    assert b.x_mm - (a.x_mm + a.length_mm) == pytest.approx(3.5)


# ---------------------------------------------------------------------------
# UPDATE 2.4 - slab_group / required_group
# ---------------------------------------------------------------------------


def test_a_piece_only_comes_from_a_slab_of_its_group():
    slabs = [slab("S-H", slab_group="horizontal"), slab("S-V", slab_group="vertical")]
    pcs = [piece("H", 1000, 500, required_group="horizontal"),
           piece("V", 1000, 500, required_group="vertical"),
           piece("ANY", 800, 400)]
    options = suggest_cut_plans(slabs, pcs, RULES)
    _all_pass(options)
    for o in options:
        where = _placed(o)
        assert where["H#1"][0] == "S-H" and where["V#1"][0] == "S-V"
        assert o.slabs[0].slab_group in ("horizontal", "vertical")


def test_no_slab_of_the_group_is_reported_with_a_plain_reason():
    (option, *_) = suggest_cut_plans(
        [slab("S-H", slab_group="horizontal")],
        [piece("V", 1000, 500, required_group="vertical")], RULES)
    assert option.check.passed
    assert "group 'vertical'" in option.unplaced[0].reason


def test_checker_refuses_a_piece_on_a_slab_of_the_wrong_group():
    s = slab("S-H", slab_group="horizontal")
    v = piece("V", 1000, 500, required_group="vertical")
    plan = hand_plan(s, [(v, 0, 0, 0)], [vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000)])
    assert "slab_group" in _errors(checker.check_plan([s], [v], RULES, plan))


# ---------------------------------------------------------------------------
# UPDATE 2.5 / 4.1 - pattern
# ---------------------------------------------------------------------------


def test_pattern_fixed_keeps_every_piece_on_its_slab():
    slabs = [slab("S1"), slab("S2")]
    pcs = [piece("A", 1000, 500, slab_id="S2"), piece("B", 1000, 500)]
    (option, *_) = suggest_cut_plans(slabs, pcs, RULES, pattern="fixed")
    assert option.check.passed
    assert _placed(option)["A#1"][0] == "S2"
    (left_out,) = option.unplaced
    assert left_out.code == "B" and "'fixed'" in left_out.reason
    # The same job as "random" places both.
    (free, *_) = suggest_cut_plans(slabs, pcs, RULES, pattern="random")
    assert not free.unplaced


def test_pattern_bookmatch_is_not_supported_yet():
    with pytest.raises(PatternNotSupported, match="not supported yet"):
        suggest_cut_plans([slab()], [piece("A", 1000, 500)], RULES, pattern="bookmatch")
    body = {"slabs": [{"slab_id": "s", "length_cm": 300, "width_cm": 200, "status": "ok_to_cut"}],
            "pieces": [{"code": "A", "length_cm": 100, "width_cm": 50}],
            "pattern": "bookmatch"}
    r = client.post(URL, json=body)
    assert r.status_code == 422 and "not supported yet" in r.json()["detail"]
    for pattern in ("random", "fixed", "vein_matched"):
        ok = client.post(URL, json={**body, "pattern": pattern})
        assert ok.status_code == 200 and ok.json()["pattern"] == pattern


# ---------------------------------------------------------------------------
# UPDATE 3.4 - slab status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [None, "not_cleared"])
def test_a_slab_that_is_not_cleared_is_never_used(status):
    slabs = [slab("BAD", status=status), slab("GOOD", 1200.0, 600.0)]
    pcs = [piece("A", 1000, 500), piece("BIG", 2500, 1500), piece("P", 500, 500, slab_id="BAD")]
    options = suggest_cut_plans(slabs, pcs, RULES)
    _all_pass(options)
    for o in options:
        assert [s.slab_id for s in o.slabs] == ["GOOD"]
        assert "BAD" in o.unused_slab_ids
        reasons = {u.code: u.reason for u in o.unplaced}
        assert "not cleared" in reasons["P"] and "not moved" in reasons["P"]
        assert "BIG" in reasons          # only fits the slab that may not be used


def test_cracked_ok_is_used_with_a_warning_and_checked_ok_without():
    for status, warned in (("cracked_ok", True), ("checked_ok", False), ("ok_to_cut", False)):
        (option, *_) = suggest_cut_plans([slab("S", status=status)], [piece("A", 1000, 500)], RULES)
        assert option.check.passed and not option.unplaced
        assert option.slabs[0].status == status
        assert any("cracked" in w for w in option.slabs[0].warnings) is warned
        assert any(w.rule == "slab_status" for w in option.check.warnings) is warned


def test_checker_refuses_a_plan_that_cuts_a_slab_that_is_not_cleared():
    bad = slab("BAD", status="not_cleared")
    a = piece("A", 1000, 500)
    plan = hand_plan(bad, [(a, 0, 0, 0)], [vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000)])
    assert "slab_status" in _errors(checker.check_plan([bad], [a], RULES, plan))


def test_missing_status_is_said_in_the_response():
    _, warnings = slab_to_mm(SlabIn(slab_id="s", length_cm=300, width_cm=200))
    assert any("has no status" in w and "NOT used" in w for w in warnings)


# ---------------------------------------------------------------------------
# UPDATE 3.1-3.3 / 4.3-4.4 - the stone outline and the usable rectangle
# ---------------------------------------------------------------------------


def test_without_an_outline_suggestions_stay_inside_the_usable_size_plus_10_mm():
    """STEP 2 A3 / B1: without a stone outline a piece may reach up to
    10 mm past the usable size on each side, no approval needed - and
    never further."""
    options = suggest_cut_plans([slab()], [piece("LONG", 3010, 500, can_rotate=False)], RULES)
    _all_pass(options)
    option = options[0]
    assert not option.unplaced and not option.needs_approval
    (p,) = option.slabs[0].pieces
    assert p.outside_usable_mm == 5.0 and not p.needs_approval      # 5 mm each side
    assert "outside_usable" in p.flags and not option.stays_inside_usable
    assert any("allowance" in w and "no approval" in w for w in p.warnings)
    assert all(o.objective != "with_approval" for o in options)

    options = suggest_cut_plans([slab()], [piece("LONG", 3030, 500, can_rotate=False)], RULES)
    _all_pass(options)
    assert all(o.unplaced and not o.needs_approval for o in options)
    reason = options[0].unplaced[0].reason
    assert "larger than" in reason and "10 mm" in reason

    # The allowance is a setting: 0 switches it off.
    none = RULES.with_overrides({"outside_usable_free_mm": 0})
    (option, *_) = suggest_cut_plans([slab()], [piece("LONG", 3010, 500, can_rotate=False)], none)
    assert option.check.passed and option.stays_inside_usable and option.unplaced


def test_cutting_tolerance_is_used_to_compare_sizes_never_to_shrink():
    (option, *_) = suggest_cut_plans([slab()], [piece("LONG", 3002, 500, can_rotate=False)], RULES)
    assert option.check.passed and not option.unplaced
    (p,) = option.slabs[0].pieces
    assert p.length_mm == 3002.0                     # not made smaller
    assert p.outside_usable_mm == 2.0 and not p.needs_approval
    assert option.stays_inside_usable
    assert any("cutting tolerance" in w for w in p.warnings)


def test_going_outside_places_a_piece_that_would_not_fit_and_needs_approval():
    s = slab("STONE", outline=STONE)
    options = suggest_cut_plans([s], [piece("LONG", 3030, 500, can_rotate=False)], RULES)
    _all_pass(options)
    inside, outside = options[0], options[1]
    assert inside.stays_inside_usable and len(inside.unplaced) == 1
    assert outside.objective == "with_approval" and not outside.stays_inside_usable
    assert not inside.needs_approval and outside.needs_approval
    assert "places 1 more piece" in outside.approval_reason
    (p,) = outside.slabs[0].pieces
    assert 10 < p.outside_usable_mm <= 30.0
    assert p.needs_approval and "needs_approval" in p.flags
    assert outside.figures.pieces_needing_approval == 1
    assert any(w.rule == "outside_usable" and "needs approval" in w.message
               for w in outside.check.warnings)


def test_up_to_10_mm_outside_needs_no_approval_when_the_piece_stays_on_the_stone():
    s = slab("STONE", outline=STONE)
    options = suggest_cut_plans([s], [piece("LONG", 3008, 500, can_rotate=False)], RULES)
    _all_pass(options)
    outside = options[0]                    # an ordinary option: no approval
    assert outside.objective == "least_waste" and not outside.needs_approval
    (p,) = outside.slabs[0].pieces
    assert 3.0 < p.outside_usable_mm <= 10.0
    assert not p.needs_approval and "outside_usable" in p.flags
    assert any("stays on the stone" in w for w in p.warnings)
    assert outside.figures.pieces_outside_usable == 1
    assert outside.figures.pieces_needing_approval == 0
    # The allowance is a setting.
    strict = RULES.with_overrides({"outside_usable_free_mm": 2})
    options = suggest_cut_plans([s], [piece("LONG", 3008, 500, can_rotate=False)], strict)
    _all_pass(options)
    assert options[0].unplaced and not options[0].needs_approval
    outside = next(o for o in options if o.objective == "with_approval")
    assert outside.slabs[0].pieces[0].needs_approval


def test_max_outside_usable_mm_limits_how_far_a_suggestion_goes():
    s = slab("STONE", outline=STONE)
    long = [piece("LONG", 3040, 500, can_rotate=False)]
    free = suggest_cut_plans([s], long, RULES)
    assert any(not o.unplaced for o in free)                   # the stone is 3060 wide
    capped = suggest_cut_plans([s], long, RULES.with_overrides({"max_outside_usable_mm": 15}))
    _all_pass(capped)
    assert all(o.unplaced for o in capped)


def test_going_outside_is_offered_when_it_saves_a_slab_and_one_option_stays_inside():
    slabs = [slab("STONE", outline=STONE, plus_mark=True), slab("PLAIN")]
    pcs = [piece("HALF", 1510, 2000, 1, can_rotate=False),
           piece("HALF", 1510, 2000, 2, can_rotate=False)]
    options = suggest_cut_plans(slabs, pcs, RULES)
    _all_pass(options)
    assert options[0].stays_inside_usable and options[0].figures.slabs_used == 2
    assert not options[0].needs_approval
    outside = next(o for o in options if o.objective == "with_approval")
    assert outside.figures.slabs_used == 1 and "saves 1 slab" in outside.approval_reason
    # plus_mark no longer blocks it: it is a note only (UPDATE 4.3).
    assert any("plus mark" in w for w in outside.slabs[0].warnings)


def test_going_outside_is_not_offered_when_it_gains_nothing():
    s = slab("STONE", outline=STONE)
    options = suggest_cut_plans([s], [piece("A", 1000, 500), piece("B", 800, 400)], RULES)
    _all_pass(options)
    assert all(o.stays_inside_usable for o in options)
    assert all(o.figures.pieces_outside_usable == 0 for o in options)


def test_no_piece_ever_leaves_the_stone():
    s = slab("STONE", outline=STONE)
    a = piece("A", 1000, 500)
    cuts = [vcut(1, 950, -10, 2015, slab_width=2015), hcut(2, 500, -20, 3040, slab_length=3040),
            hcut(3, -3.5, -20, 3040, slab_length=3040)]
    plan = hand_plan(s, [(a, -50, 0, 0)], cuts, outside={"A#1": (50.0, True)})
    report = checker.check_plan([s], [a], RULES, plan)
    assert "on_stone" in _errors(report)
    assert any("30.0 mm past the stone outline" in e.message for e in report.errors)


def test_a_notch_in_the_stone_is_kept_clear():
    notch = ((0, 0), (3000, 0), (3000, 2000), (2000, 2000), (2000, 1500),
             (1000, 1500), (1000, 2000), (0, 2000))
    s = slab("NOTCHED", outline=notch)
    pcs = [piece("T", 900, 600, i, can_rotate=False) for i in range(1, 8)]
    options = suggest_cut_plans([s], pcs, RULES)
    _all_pass(options)
    for o in options:
        for p in o.slabs[0].pieces:
            in_notch = (p.x_mm < 2000 and p.x_mm + p.length_mm > 1000
                        and p.y_mm + p.width_mm > 1500)
            assert not in_notch, p
    (whole, *_) = suggest_cut_plans([s], [piece("FULL", 3000, 2000)], RULES)
    assert whole.unplaced and "leaving the stone" in whole.unplaced[0].reason


# ---------------------------------------------------------------------------
# UPDATE 3.5 - every result is a suggestion
# ---------------------------------------------------------------------------


def test_nothing_is_ever_approved():
    (option, *_) = suggest_cut_plans([slab()], [piece("A", 1000, 500)], RULES)
    assert option.approved is False
    forged = option.model_copy(update={"approved": True})
    assert "approved" in _errors(checker.check_plan([slab()], [piece("A", 1000, 500)], RULES, forged))

    body = {"slabs": [{"slab_id": "s", "length_cm": 300, "width_cm": 200, "status": "ok_to_cut"}],
            "pieces": [{"code": "A", "length_cm": 100, "width_cm": 50}]}
    data = client.post(URL, json=body).json()
    assert data["approved"] is False and all(o["approved"] is False for o in data["options"])
    plan = {**data["options"][0], "approved": True}
    checked = client.post(f"{URL}/check", json={**body, "plan": plan}).json()
    assert checked["approved"] is False and checked["plan"]["approved"] is False
    assert checked["check"]["passed"] is True


# ---------------------------------------------------------------------------
# UPDATE 4.2 - blue and resin defects, stickers
# ---------------------------------------------------------------------------


def test_blue_is_never_covered_and_resin_is_allowed_with_a_warning():
    blue = DefectSpec("blue-1", "blue", "avoid", 0.0, 0.0, 300.0, 300.0)
    resin = DefectSpec("resin-1", "resin", "show", 0.0, 0.0, 300.0, 300.0)
    a = piece("A", 1000, 500)

    (on_blue, *_) = suggest_cut_plans([slab(defects=(blue,))], [a], RULES)
    p = on_blue.slabs[0].pieces[0]
    assert on_blue.check.passed and (p.x_mm >= 300 or p.y_mm >= 300)

    (on_resin, *_) = suggest_cut_plans([slab(defects=(resin,))], [a], RULES)
    assert on_resin.check.passed
    assert (on_resin.slabs[0].pieces[0].x_mm, on_resin.slabs[0].pieces[0].y_mm) == (0.0, 0.0)
    assert any("resin-1" in w and "allowed" in w for w in on_resin.slabs[0].warnings)
    assert any(w.rule == "avoid_defects" for w in on_resin.check.warnings)

    plan = hand_plan(slab(defects=(blue,)), [(a, 0, 0, 0)],
                     [vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000)])
    assert "avoid_defects" in _errors(checker.check_plan([slab(defects=(blue,))], [a], RULES, plan))


def test_a_sticker_marks_a_point_and_the_size_is_asked_for_not_guessed():
    blue_pt = DefectSpec("blue-pt", "blue", "avoid", 500.0, 250.0, 0.0, 0.0, size_known=False)
    resin_pt = DefectSpec("resin-pt", "resin", "show", 500.0, 250.0, 0.0, 0.0, size_known=False)
    a = piece("A", 1000, 500)

    (option, *_) = suggest_cut_plans([slab(defects=(blue_pt,))], [a], RULES)
    p = option.slabs[0].pieces[0]
    assert option.check.passed
    assert not (p.x_mm < 500 < p.x_mm + p.length_mm and p.y_mm < 250 < p.y_mm + p.width_mm)
    assert option.slabs[0].defects[0].size_known is False

    (option, *_) = suggest_cut_plans([slab(defects=(resin_pt,))], [a], RULES)
    assert option.check.passed
    assert any("resin-pt" in w and "not known" in w for w in option.slabs[0].warnings)

    job = job_from_request(
        [SlabIn(slab_id="s", length_cm=300, width_cm=200, status="ok_to_cut",
                defects=[{"id": "st", "type": "resin", "x": 0.5, "y": 0.5}])], [])
    assert any("NOT guessed" in w and "Please measure it" in w for w in job.warnings)


# ---------------------------------------------------------------------------
# UPDATE 4.1 - vein-locked pieces
# ---------------------------------------------------------------------------


def _locked(code, length, width, x, y, rot=0, slab_id="FLOOR-1", **kw):
    return piece(code, length, width, slab_id=slab_id, vein_locked=True,
                 locked_x=x, locked_y=y, locked_rotation=rot, **kw)


def test_vein_locked_pieces_stay_put_and_the_rest_fills_the_space():
    s = slab("FLOOR-1")
    pcs = [_locked("V1", 1200, 800, 900.0, 600.0), _locked("V2", 600, 1200, 2200.0, 700.0, rot=90),
           piece("R", 800, 500, 1), piece("R", 800, 500, 2), piece("R", 800, 500, 3),
           piece("R", 800, 500, 4)]
    for rules in (RULES, HARD):
        options = suggest_cut_plans([s], pcs, rules, pattern="vein_matched")
        _all_pass(options)
        for o in options:
            where = _placed(o)
            v1, v2 = where["V1#1"][1], where["V2#1"][1]
            assert (v1.x_mm, v1.y_mm, v1.rotation_deg) == (900.0, 600.0, 0)
            assert (v2.x_mm, v2.y_mm, v2.rotation_deg, v2.length_mm) == (2200.0, 700.0, 90, 1200.0)
            assert v1.vein_locked and "vein_locked" in v1.flags
    assert options[0].figures.pieces_placed >= 5


def test_a_locked_piece_that_breaks_a_hard_rule_is_reported_never_moved():
    hole = DefectSpec("hole-1", "hole", "avoid", 1000.0, 700.0, 100.0, 100.0)
    s = slab("FLOOR-1", defects=(hole,))
    pcs = [_locked("V1", 1200, 800, 900.0, 600.0), _locked("V2", 500, 500, 0.0, 0.0),
           _locked("V3", 500, 500, 400.0, 0.0)]
    (option, *_) = suggest_cut_plans([s], pcs, RULES, pattern="vein_matched")
    assert option.check.passed
    reasons = {u.code: u.reason for u in option.unplaced}
    assert "hole-1" in reasons["V1"] and "never moved" in reasons["V1"]
    assert "overlaps locked piece V2#1" in reasons["V3"]
    assert list(_placed(option)) == ["V2#1"]


def test_a_locked_piece_over_a_blue_sticker_stays_and_needs_approval():
    for known in (True, False):          # a sticker with a size, and only a point
        size = 100.0 if known else 0.0
        blue = DefectSpec("blue-1", "blue", "avoid", 1000.0, 700.0, size, size, size_known=known)
        s = slab("FLOOR-1", defects=(blue,))
        pcs = [_locked("V1", 1200, 800, 900.0, 600.0)] + [
            piece("R", 800, 500, i) for i in range(1, 5)]
        options = suggest_cut_plans([s], pcs, RULES, pattern="vein_matched")
        _all_pass(options)
        for option in options:
            v1 = _placed(option)["V1#1"][1]
            assert (v1.x_mm, v1.y_mm) == (900.0, 600.0)
            assert v1.needs_approval and "needs_approval" in v1.flags
            assert any("blue-1" in w and "needs approval" in w for w in v1.warnings)
            assert option.needs_approval and option.approved is False
            # The other pieces are still kept off the sticker, and need nothing.
            assert option.figures.pieces_needing_approval == 1
            assert any(w.rule == "avoid_defects" and "V1#1" in w.message
                       for w in option.check.warnings)
        # The checker insists on the mark.
        bare = options[0].model_copy(deep=True)
        for sp in bare.slabs:
            for pp in sp.pieces:
                pp.needs_approval = False
        assert "needs_approval" in _errors(checker.check_plan([s], pcs, RULES, bare))
        # The same piece, not locked, never goes over the sticker.
        (free, *_) = suggest_cut_plans([s], [piece("V1", 1200, 800)], RULES)
        assert free.check.passed and not free.needs_approval


def test_checker_refuses_a_moved_locked_piece_and_units_refuse_a_locked_piece_without_a_position():
    s = slab("FLOOR-1")
    v = _locked("V1", 1000, 500, 0.0, 0.0)
    moved = hand_plan(s, [(v, 100, 0, 0)],
                      [vcut(1, 96.5, 0, 2000), vcut(2, 1100, 0, 2000), hcut(3, 500, 0, 3000)])
    assert "vein_locked" in _errors(checker.check_plan([s], [v], RULES, moved))
    with pytest.raises(ValueError, match="vein_locked but has no x_mm / y_mm"):
        pieces_to_mm([PieceIn(code="V", length_cm=100, width_cm=50, vein_locked=True, slab_id="s")])
    with pytest.raises(ValueError, match="quantity"):
        pieces_to_mm([PieceIn(code="V", length_cm=100, width_cm=50, vein_locked=True,
                              slab_id="s", x_mm=0, y_mm=0, quantity=2)])


# ---------------------------------------------------------------------------
# UPDATE 4.5 / 4.6 - real outlines and cut-whole pieces
# ---------------------------------------------------------------------------


def test_overlap_is_checked_on_the_real_outline_not_the_bounding_rectangle():
    """Two L-shapes locked into each other: their bounding rectangles
    overlap, their outlines do not."""
    s = slab("FLOOR-1")
    l1 = _locked("L1", 1000, 600, 0.0, 0.0, outline=L_SHAPE)
    l2 = _locked("L2", 1000, 600, 403.5, 303.5, rot=180, outline=L_SHAPE)
    filler = [piece("R", 700, 400, i) for i in range(1, 5)]
    options = suggest_cut_plans([s], [l1, l2, *filler], RULES, pattern="vein_matched")
    _all_pass(options)
    best = options[0]
    assert not best.unplaced
    where = _placed(best)
    assert where["L2#1"][1].rotation_deg == 180 and where["L2#1"][1].outline_mm
    for key in ("L1#1", "L2#1"):
        assert {"needs_dxf", "inside_corner", "hand_finish"} <= set(where[key][1].flags)

    # 2 mm closer and the outlines are nearer than the blade.
    close = _locked("L2", 1000, 600, 401.0, 301.0, rot=180, outline=L_SHAPE)
    (option, *_) = suggest_cut_plans([s], [l1, close], RULES, pattern="vein_matched")
    assert "locked piece L1#1" in option.unplaced[0].reason


def test_cut_whole_reserves_the_full_rectangle_and_says_it_is_shaped_later():
    s = slab("FLOOR-1")
    # A small piece locked inside the L's missing corner. Its cuts end next
    # to the L, so the run-out only warns here: this test is about outlines.
    in_the_notch = _locked("R", 500, 250, 450.0, 325.0)

    whole = _locked("L1", 1000, 600, 0.0, 0.0, outline=L_SHAPE, cut_whole=True)
    (option, *_) = suggest_cut_plans([s], [whole, in_the_notch], SOFT, pattern="vein_matched")
    assert option.check.passed
    assert "overlaps locked piece L1#1" in option.unplaced[0].reason   # the corner is taken
    (p,) = option.slabs[0].pieces
    assert p.cut_whole and "cut_whole" in p.flags and p.outline_mm
    assert any("shaped later" in w for w in p.warnings)
    # The full rectangle is sawn out: cuts along its right and top sides.
    assert {(c.orientation, c.start_mm[0] if c.orientation == "vertical" else c.start_mm[1])
            for c in option.slabs[0].cuts} == {("vertical", 1001.75), ("horizontal", 601.75)}

    # Kept to its outline, the same L is cut from the DXF instead, and
    # the stone in its missing corner can be used.
    kept = _locked("L1", 1000, 600, 0.0, 0.0, outline=L_SHAPE)
    (option, *_) = suggest_cut_plans([s], [kept, in_the_notch], SOFT, pattern="vein_matched")
    assert option.check.passed and not option.unplaced
    assert all(c.serves == ["R#1"] for c in option.slabs[0].cuts)
    assert "needs_dxf" in _placed(option)["L1#1"][1].flags


def test_curves_and_slanted_edges_are_flagged():
    tri = ((0, 0), (1000, 0), (1000, 600), (0, 300))               # one slanted edge
    (option, *_) = suggest_cut_plans([slab()], [piece("SL", 1000, 600, outline=tri)], RULES)
    p = option.slabs[0].pieces[0]
    assert option.check.passed and "needs_dxf" in p.flags and "waterjet" not in p.flags
    assert any("slanted edge" in w for w in p.warnings)
    (option, *_) = suggest_cut_plans(
        [slab()], [piece("CV", 1000, 600, outline=tri, has_curved_edges=True)], RULES)
    assert {"needs_dxf", "waterjet"} <= set(option.slabs[0].pieces[0].flags)


def test_a_floating_piece_with_an_outline_is_nested_by_its_rectangle_but_keeps_the_outline():
    pcs = [piece("L", 1000, 600, i, outline=L_SHAPE) for i in (1, 2)] + [piece("R", 900, 500)]
    options = suggest_cut_plans([slab()], pcs, RULES)
    _all_pass(options)
    assert not options[0].unplaced
    for key, (_, p) in _placed(options[0]).items():
        if key.startswith("L#"):
            assert p.outline_mm and len(p.outline_mm) == 6


# ---------------------------------------------------------------------------
# UPDATE 4.7 - the cutting tolerance when comparing sizes
# ---------------------------------------------------------------------------


def test_sizes_are_compared_with_the_cutting_tolerance():
    a = piece("A", 1000, 500)
    cuts = [vcut(1, 998, 0, 2000), hcut(2, 500, 0, 3000)]
    plan = hand_plan(slab(), [(a, 0, 0, 0)], cuts)
    plan.slabs[0].pieces[0].length_mm = 998.0          # 2 mm off: inside the tolerance
    plan.slabs[0].used_area_m2 = 998 * 500 / 1e6
    plan.slabs[0].waste_pct = 100 * (1 - 998 * 500 / 6e6)
    report = checker.check_plan([slab()], [a], RULES, plan)
    assert report.passed, [e.message for e in report.errors]
    assert any(w.rule == "sizes_unchanged" and "2.00 mm off" in w.message for w in report.warnings)

    plan.slabs[0].pieces[0].length_mm = 995.0          # 5 mm off: not the same piece
    plan.slabs[0].used_area_m2 = 995 * 500 / 1e6
    plan.slabs[0].waste_pct = 100 * (1 - 995 * 500 / 6e6)
    plan.slabs[0].cuts[0] = vcut(1, 995, 0, 2000)
    assert "sizes_unchanged" in _errors(checker.check_plan([slab()], [a], RULES, plan))


# ---------------------------------------------------------------------------
# Everything together, at random
# ---------------------------------------------------------------------------


def _random_job(rng: random.Random):
    groups = [None, "g1", "g2"]
    slabs = []
    for i in range(rng.randint(1, 5)):
        length = float(rng.choice([2400, 2800, 3000, 3200]))
        width = float(rng.choice([1400, 1600, 1800, 2000]))
        outline = None
        if rng.random() < 0.4:
            l, r, b, t = (float(rng.choice([0, 5, 15, 40])) for _ in range(4))
            outline = ((-l, -b), (length + r, -b), (length + r, width + t), (-l, width + t))
        defects = []
        for d in range(rng.randint(0, 2)):
            kind = rng.choice(["blue", "resin"])
            sized = rng.random() < 0.6
            w, h = (float(rng.randint(40, 250)), float(rng.randint(40, 250))) if sized else (0.0, 0.0)
            defects.append(DefectSpec(
                f"d{i}-{d}", kind, "avoid" if kind == "blue" else "show",
                float(rng.randint(0, int(length - w))), float(rng.randint(0, int(width - h))),
                w, h, size_known=sized))
        slabs.append(slab(
            f"RS-{i}", length, width, outline=outline, defects=tuple(defects),
            status=rng.choice(["ok_to_cut", "ok_to_cut", "checked_ok", "cracked_ok", "not_cleared", None]),
            slab_group=rng.choice(groups), plus_mark=rng.random() < 0.2,
            ownership=rng.choice(["company", "customer"]),
        ))
    pieces = []
    for i in range(rng.randint(1, 14)):
        length = float(rng.choice([300, 450, 600, 900, 1200, 1500, 2000, 3010]))
        width = float(rng.choice([200, 300, 450, 600, 800]))
        kw = {}
        roll = rng.random()
        target = rng.choice(slabs)
        if roll < 0.15:
            kw = dict(slab_id=target.slab_id, vein_locked=True,
                      locked_x=float(rng.randint(0, 2000)), locked_y=float(rng.randint(0, 1200)),
                      locked_rotation=rng.choice([0, 90, 180, 270]))
        elif roll < 0.3:
            kw = dict(slab_id=target.slab_id)
        elif roll < 0.5:
            kw = dict(required_group=rng.choice(["g1", "g2"]))
        if rng.random() < 0.2:
            kw["outline"] = ((0, 0), (length, 0), (length, width / 2), (length / 2, width / 2),
                             (length / 2, width), (0, width))
            kw["cut_whole"] = rng.random() < 0.5
        pieces.append(piece(f"RP-{i}", length, width, can_rotate=rng.random() < 0.7, **kw))
    return slabs, pieces


def test_random_jobs_with_every_new_rule_always_pass_the_independent_checker():
    rng = random.Random(20261227)
    cleared = ("ok_to_cut", "cracked_ok", "checked_ok")
    for n in range(300):
        slabs, pieces = _random_job(rng)
        rules = HARD if n % 3 == 0 else RULES
        pattern = rng.choice(["random", "vein_matched", "fixed"])
        options = suggest_cut_plans(slabs, pieces, rules, pattern=pattern)
        assert 1 <= len(options) <= 3
        by_id = {s.slab_id: s for s in slabs}
        want = {p.key: p for p in pieces}
        for o in options:
            assert o.check is not None and o.check.passed, (n, [e.message for e in o.check.errors])
            assert o.approved is False
            assert o.figures.pieces_placed + o.figures.pieces_not_placed == len(pieces)
            if rules is HARD:
                assert o.figures.run_out_clashes == 0, n
            for sp in o.slabs:
                assert by_id[sp.slab_id].status in cleared, n
                for p in sp.pieces:
                    spec = want[f"{p.code}#{p.instance}"]
                    if spec.required_group is not None:
                        assert by_id[sp.slab_id].slab_group == spec.required_group, n
                    if spec.slab_id is not None:
                        assert sp.slab_id == spec.slab_id, n
                    if spec.vein_locked:
                        dx, dy = p.moved_mm or (0.0, 0.0)
                        assert (round(p.x_mm - dx, 2), round(p.y_mm - dy, 2),
                                p.rotation_deg) == (
                            spec.locked_x, spec.locked_y, spec.locked_rotation), n
                    if by_id[sp.slab_id].outline is None and not spec.vein_locked:
                        assert not p.needs_approval, n       # never suggested outside
        if n % 25 == 0:
            again = suggest_cut_plans(slabs, pieces, rules, pattern=pattern)
            assert [o.model_dump() for o in again] == [o.model_dump() for o in options]
        # One option without anything to approve comes first, if any.
        assert not options[0].needs_approval or all(
            o.needs_approval for o in options), n

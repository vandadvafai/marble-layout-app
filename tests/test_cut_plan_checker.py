"""The independent checker, driven with hand-written plans (no planner).

The collision rule gets its own section: the blade runs ``run_out_mm``
past the end of a cut, and that strip must not touch any piece.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from placement_engine.cutting import checker
from placement_engine.cutting.plan_models import OffcutOut, UnplacedPiece
from placement_engine.cutting.plan_types import DefectSpec
from placement_engine.cutting.rules import CuttingRules

from tests.cut_plan_helpers import hand_plan, hcut, piece, slab, vcut

RULES = CuttingRules()
# The run-out rule switched back to a hard rule (it is a warning by default).
HARD = RULES.with_overrides({"run_out_mm": {"value": 100, "kind": "never_break"}})
SLAB = slab()  # 3000 x 2000 mm


def _rules_hit(report):
    return sorted({e.rule for e in report.errors})


def test_checker_does_not_reuse_the_planner():
    """The checker must not import the planner's logic."""
    src = Path(checker.__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
    for banned in ("cuts", "offcuts", "shapes", "suggest", "planner", "service", "legacy"):
        assert not any(m.endswith("cutting." + banned) for m in imported), banned


# ---------------------------------------------------------------------------
# The collision rule
# ---------------------------------------------------------------------------

A = piece("A", 1000, 500)


def test_collision_two_aligned_pieces_sharing_a_cut_pass():
    b = piece("B", 1000, 500)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 1003.5, 0, 0)], [
        hcut(1, 500, 0, 3000, shared=True),       # one full cut along both tops
        vcut(2, 1000, 0, 2000, shared=True),      # the shared cut between them
        vcut(3, 2003.5, 0, 2000),
    ])
    report = checker.check_plan([SLAB], [A, b], RULES, plan)
    assert report.passed, [e.message for e in report.errors]


def test_collision_ends_differ_by_20mm_with_no_run_out_space_fails():
    """B is 20 mm taller than A and sits one blade away. The cut along
    A's top stops at the cut line between them, and the blade would run
    on into B."""
    b = piece("B", 1000, 520)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 1003.5, 0, 0)], [
        vcut(1, 1000, 0, 2000, shared=True),
        vcut(2, 2003.5, 0, 2000),
        hcut(3, 500, 0, 1000),          # stops at the earlier cut line
        hcut(4, 520, 1003.5, 3000),
    ])
    plan.slabs[0].run_out_clashes = plan.figures.run_out_clashes = 1
    report = checker.check_plan([SLAB], [A, b], HARD, plan)
    assert not report.passed
    assert _rules_hit(report) == ["run_out_clear"]
    (err,) = report.errors
    assert err.pieces == ["B#1"] and "Cut 3" in err.message

    # UPDATE 2: by default the same clash is a WARNING, reported with its
    # slab and pieces, and counted.
    soft = checker.check_plan([SLAB], [A, b], RULES, plan)
    assert soft.passed
    (warning,) = [w for w in soft.warnings if w.rule == "run_out_clear"]
    assert warning.slab_id == SLAB.slab_id and warning.pieces == ["B#1"]
    assert "Cut 3" in warning.message

    # ... and the clash count in the plan has to be the real one.
    plan.slabs[0].run_out_clashes = plan.figures.run_out_clashes = 0
    assert "figures" in _rules_hit(checker.check_plan([SLAB], [A, b], RULES, plan))


def test_collision_same_pair_with_100mm_clearance_passes():
    b = piece("B", 1000, 520)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 1100, 0, 0)], [
        vcut(1, 1000, 0, 2000),
        vcut(2, 1096.5, 0, 2000),
        vcut(3, 2100, 0, 2000),
        hcut(4, 500, 0, 1000),          # 100 mm of clear run-out before B
        hcut(5, 520, 1100, 3000),
    ])
    for rules in (RULES, HARD):
        report = checker.check_plan([SLAB], [A, b], rules, plan)
        assert report.passed, [e.message for e in report.errors]
        assert not [w for w in report.warnings if w.rule == "run_out_clear"]


def test_collision_99mm_clearance_still_fails():
    b = piece("B", 1000, 520)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 1099, 0, 0)], [
        vcut(1, 1000, 0, 2000), vcut(2, 1095.5, 0, 2000), vcut(3, 2099, 0, 2000),
        hcut(4, 500, 0, 1000), hcut(5, 520, 1099, 3000),
    ], clashes=1)
    assert _rules_hit(checker.check_plan([SLAB], [A, b], HARD, plan)) == ["run_out_clear"]


def test_collision_run_out_may_cross_waste_cut_lines_and_the_slab_edge():
    """One piece in the corner: the top cut stops inside the slab and
    runs out over waste and across the vertical cut line. Allowed."""
    plan = hand_plan(SLAB, [(A, 0, 0, 0)], [
        vcut(1, 1000, 0, 2000),
        hcut(2, 500, 0, 1000),
    ])
    assert checker.check_plan([SLAB], [A], RULES, plan).passed


def test_collision_rule_follows_the_run_out_setting():
    b = piece("B", 1000, 520)
    cuts = [
        vcut(1, 1000, 0, 2000), vcut(2, 1046.5, 0, 2000), vcut(3, 2050, 0, 2000),
        hcut(4, 500, 0, 1000), hcut(5, 520, 1050, 3000),
    ]
    b_cuts = [(A, 0, 0, 0), (b, 1050, 0, 0)]
    clash = hand_plan(SLAB, b_cuts, cuts, clashes=1)
    assert _rules_hit(checker.check_plan([SLAB], [A, b], HARD, clash)) == ["run_out_clear"]
    short = HARD.with_overrides({"run_out_mm": {"value": 50, "kind": "never_break"}})
    assert checker.check_plan([SLAB], [A, b], short, hand_plan(SLAB, b_cuts, cuts)).passed


def test_collision_moving_pieces_between_cuts_lifts_it_only_at_a_full_cut():
    """STEP 2 A2: when pieces are moved between cuts, a cut that runs
    right through the part it lies in separates that part - no run-out to
    check. The same plan is refused when pieces stay where they are."""
    b = piece("B", 1000, 520)
    placed = [(A, 0, 0, 0), (b, 1003.5, 0, 0)]

    def cuts(through):
        return [
            vcut(1, 1000, 0, 2000, shared=True), vcut(2, 2003.5, 0, 2000),
            hcut(3, 500, 0, 1000, through=through),
            hcut(4, 520, 1003.5, 2003.5, through=through),
        ]

    may_move = HARD.with_overrides({"pieces_can_be_moved_between_cuts": True})
    report = checker.check_plan([SLAB], [A, b], may_move, hand_plan(SLAB, placed, cuts(True)))
    assert report.passed, [e.message for e in report.errors]
    # Fixed pieces: cut 3 stops 3.5 mm from piece B and would run into it.
    fixed = checker.check_plan([SLAB], [A, b], HARD, hand_plan(SLAB, placed, cuts(False), clashes=1))
    assert _rules_hit(fixed) == ["run_out_clear"]
    # The claim itself is checked: a cut cannot be called "through its
    # part" when the factory does not move pieces, nor left unmarked when
    # it does.
    wrong = checker.check_plan([SLAB], [A, b], HARD, hand_plan(SLAB, placed, cuts(True)))
    assert "edge_to_edge_claims" in _rules_hit(wrong)
    unmarked = checker.check_plan([SLAB], [A, b], may_move, hand_plan(SLAB, placed, cuts(False)))
    assert "edge_to_edge_claims" in _rules_hit(unmarked)


def test_moving_pieces_between_cuts_does_not_lift_a_cut_that_stops_inside_its_part():
    """An L-shaped layout has no cut right through: the short cut stops
    inside its part and its run-out still counts."""
    b = piece("B", 1000, 520)
    c = piece("C", 2003.5, 600)
    may_move = HARD.with_overrides({"pieces_can_be_moved_between_cuts": True})
    # A and B side by side, C right above them; the cut between A and B
    # stops under C (3.5 mm away) - it does not run through the part.
    placed = [(A, 0, 0, 0), (b, 1003.5, 0, 0), (c, 0, 523.5, 0)]
    plan = hand_plan(SLAB, placed, [
        vcut(1, 2003.5, 0, 2000, shared=True), hcut(2, 1123.5, 0, 2003.5, through=True),
        hcut(3, 520, 0, 2003.5, through=True, shared=True),
        vcut(4, 1000, 0, 520, through=True, shared=True),
        hcut(5, 500, 0, 1000, through=True),
    ])
    report = checker.check_plan([SLAB], [A, b, c], may_move, plan)
    assert report.passed, [e.message for e in report.errors]
    # Same layout, but the cut between A and B is made first, while C is
    # still attached above it: it stops inside the part and would run on
    # into C. (Once cut 4 frees the strip, A and B are apart, so cut 5
    # runs right through its part again.)
    early = hand_plan(SLAB, placed, [
        vcut(1, 2003.5, 0, 2000, shared=True), hcut(2, 1123.5, 0, 2003.5, through=True),
        vcut(3, 1000, 0, 520, shared=True),
        hcut(4, 520, 0, 2003.5, through=True, shared=True),
        hcut(5, 500, 0, 1000, through=True),
    ], clashes=1)
    report = checker.check_plan([SLAB], [A, b, c], may_move, early)
    assert [e.message for e in report.errors if e.rule != "run_out_clear"] == []
    assert _rules_hit(report) == ["run_out_clear"]
    assert _rules_hit(checker.check_plan([SLAB], [A, b, c], may_move, early)) == ["run_out_clear"]


# ---------------------------------------------------------------------------
# Everything else the checker verifies
# ---------------------------------------------------------------------------


def _one_piece_plan(x=0.0, y=0.0, rot=0, p=A, cuts=None):
    if cuts is None:
        cuts = [vcut(1, x + 1000, 0, 2000), hcut(2, y + 500, 0, 3000)]
    return hand_plan(SLAB, [(p, x, y, rot)], cuts)


def test_valid_single_piece_passes():
    assert checker.check_plan([SLAB], [A], RULES, _one_piece_plan()).passed


def test_piece_outside_the_usable_area_is_a_warning_with_the_distance():
    """UPDATE 2 / 3: in a hand-edited plan a piece past the usable area is
    a warning with the distance in mm, not an error - but it has to be
    marked as needing approval."""
    cuts = [hcut(1, 500, 0, 3000), vcut(2, 2496.5, 0, 2000)]
    unmarked = hand_plan(SLAB, [(A, 2500, 0, 0)], cuts)
    hit = _rules_hit(checker.check_plan([SLAB], [A], RULES, unmarked))
    assert "needs_approval" in hit            # not marked: refused

    marked = hand_plan(SLAB, [(A, 2500, 0, 0)], cuts, outside={"A#1": (500.0, True)})
    report = checker.check_plan([SLAB], [A], RULES, marked)
    assert report.passed, [e.message for e in report.errors]
    (warning,) = [w for w in report.warnings if w.rule == "outside_usable"]
    assert "500.0 mm" in warning.message and "needs approval" in warning.message
    assert warning.pieces == ["A#1"]


def test_edge_trim_shrinks_the_usable_area():
    trimmed = RULES.with_overrides({"edge_trim_mm": 20})
    assert "needs_approval" in _rules_hit(
        checker.check_plan([SLAB], [A], trimmed, _one_piece_plan()))
    marked = hand_plan(
        SLAB, [(A, 0, 0, 0)], [vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000)],
        outside={"A#1": (20.0, True)}, trim=20.0)
    report = checker.check_plan([SLAB], [A], trimmed, marked)
    assert report.passed, [e.message for e in report.errors]
    assert any("20.0 mm" in w.message for w in report.warnings)


def test_overlap_fails():
    b = piece("B", 1000, 500)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 900, 0, 0)], [])
    assert "no_overlap" in _rules_hit(checker.check_plan([SLAB], [A, b], RULES, plan))


def test_gap_smaller_than_the_blade_fails():
    b = piece("B", 1000, 500)
    plan = hand_plan(SLAB, [(A, 0, 0, 0), (b, 1002, 0, 0)], [
        hcut(1, 500, 0, 3000, shared=True), vcut(2, 2002, 0, 2000)])
    assert "blade_gap" in _rules_hit(checker.check_plan([SLAB], [A, b], RULES, plan))


def test_no_gap_needed_at_the_slab_edge():
    full = piece("FULL", 3000, 2000)
    plan = hand_plan(SLAB, [(full, 0, 0, 0)], [])
    assert checker.check_plan([SLAB], [full], RULES, plan).passed


def test_avoid_defect_touched_fails_but_show_defect_does_not():
    bad = slab(defects=(DefectSpec("crack-1", "crack", "avoid", 400, 200, 100, 100),))
    assert "avoid_defects" in _rules_hit(checker.check_plan([bad], [A], RULES, _one_piece_plan()))
    shown = slab(defects=(DefectSpec("vein-1", "vein", "show", 400, 200, 100, 100),))
    assert checker.check_plan([shown], [A], RULES, _one_piece_plan()).passed


def test_changed_size_fails():
    plan = _one_piece_plan()
    plan.slabs[0].pieces[0].length_mm = 990.0
    assert "sizes_unchanged" in _rules_hit(checker.check_plan([SLAB], [A], RULES, plan))


def test_rotation_only_where_allowed():
    fixed = piece("A", 1000, 500, can_rotate=False)
    cuts = [vcut(1, 500, 0, 2000), hcut(2, 1000, 0, 3000)]
    plan = hand_plan(SLAB, [(fixed, 0, 0, 90)], cuts)
    assert "sizes_unchanged" in _rules_hit(checker.check_plan([SLAB], [fixed], RULES, plan))
    assert checker.check_plan([SLAB], [A], RULES, hand_plan(SLAB, [(A, 0, 0, 90)], cuts)).passed
    no_rot = RULES.with_overrides({"allow_rotation_90": False})
    assert not checker.check_plan([SLAB], [A], no_rot, hand_plan(SLAB, [(A, 0, 0, 90)], cuts)).passed


def test_pinned_piece_on_the_wrong_slab_fails():
    pinned = piece("A", 1000, 500, slab_id="TEST-SLAB-B")
    other = slab("TEST-SLAB-B")
    report = checker.check_plan([SLAB, other], [pinned], RULES, _one_piece_plan(p=pinned))
    assert "slab_assignment" in _rules_hit(report)


def test_every_piece_placed_once_or_reported():
    b = piece("B", 400, 400)
    missing = checker.check_plan([SLAB], [A, b], RULES, _one_piece_plan())
    assert "every_piece_once" in _rules_hit(missing)

    plan = _one_piece_plan()
    plan.unplaced.append(UnplacedPiece(code="B", instance=1, length_mm=400, width_mm=400,
                                       reason="made-up reason"))
    plan.figures.pieces_not_placed = 1
    assert checker.check_plan([SLAB], [A, b], RULES, plan).passed

    twice = _one_piece_plan()
    twice.unplaced.append(UnplacedPiece(code="A", instance=1, length_mm=1000, width_mm=500,
                                        reason="also listed as not placed"))
    twice.figures.pieces_not_placed = 1
    assert "every_piece_once" in _rules_hit(checker.check_plan([SLAB], [A], RULES, twice))


def test_piece_side_without_a_cut_fails():
    plan = _one_piece_plan(cuts=[vcut(1, 1000, 0, 2000)])  # top side never cut
    report = checker.check_plan([SLAB], [A], RULES, plan)
    assert "cuts_cover_pieces" in _rules_hit(report)


def test_cut_through_a_piece_fails():
    plan = _one_piece_plan(cuts=[vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 3000),
                                 hcut(3, 250, 0, 3000)])
    assert "cuts_clear_of_pieces" in _rules_hit(checker.check_plan([SLAB], [A], RULES, plan))


def test_edge_to_edge_claim_is_verified():
    plan = _one_piece_plan(cuts=[vcut(1, 1000, 0, 2000), hcut(2, 500, 0, 1000)])
    plan.slabs[0].cuts[1].edge_to_edge = True
    plan.slabs[0].cuts[1].stops_inside_slab = False
    assert "edge_to_edge_claims" in _rules_hit(checker.check_plan([SLAB], [A], RULES, plan))


def test_offcut_must_be_real_leftover_and_correctly_classified():
    def with_offcut(**kw):
        plan = _one_piece_plan()
        base = dict(x_mm=1100, y_mm=600, length_mm=1800, width_mm=1300,
                    area_m2=2.34, classification="keep_as_stock")
        plan.slabs[0].offcuts.append(OffcutOut(**{**base, **kw}))
        return checker.check_plan([SLAB], [A], RULES, plan)

    assert with_offcut().passed
    assert "offcuts" in _rules_hit(with_offcut(x_mm=500, area_m2=2.34))       # over the piece
    assert "offcuts" in _rules_hit(with_offcut(classification="sample"))       # wrong class


@pytest.mark.parametrize("length,width,ownership,expected", [
    (1201, 601, "company", "keep_as_stock"),
    (1200, 601, "company", "sample"),        # long side not STRICTLY over
    (1201, 600, "company", "sample"),        # short side not STRICTLY over
    (601, 1201, "company", "keep_as_stock"),  # orientation does not matter
    (3000, 201, "customer", "return_to_customer"),
    (3000, 200, "customer", "discard"),      # short side not STRICTLY over
    (150, 3000, "customer", "discard"),
])
def test_offcut_classification_lines(length, width, ownership, expected):
    assert checker._classify(length, width, ownership, RULES) == expected


def test_min_piece_side_and_max_cut_length_when_set():
    strict = RULES.with_overrides({"min_piece_side_mm": 600, "max_cut_length_mm": 2500})
    report = checker.check_plan([SLAB], [A], strict, _one_piece_plan())
    hit = _rules_hit(report)
    assert "min_piece_side" in hit and "cut_length" in hit
    assert "min_piece_side_mm" not in report.not_checked
    assert "min_piece_side_mm" in checker.check_plan([SLAB], [A], RULES, _one_piece_plan()).not_checked

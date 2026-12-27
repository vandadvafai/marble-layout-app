"""The cut-plan planner: suggestions built on the rectangular-split idea."""
from __future__ import annotations

import random
import time

import pytest

from placement_engine.cutting import build_cut_plan_options, checker
from placement_engine.cutting.plan_types import DefectSpec
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import suggest_cut_plans

from tests.cut_plan_helpers import BLADE, piece, slab

RULES = CuttingRules()


def _placed(option):
    return {
        f"{p.code}#{p.instance}": (sp.slab_id, p)
        for sp in option.slabs for p in sp.pieces
    }


def test_exported_beside_build_cutting_plan():
    options = build_cut_plan_options([slab()], [piece("A", 1000, 500)])
    assert options and options[0].check.passed


def test_simple_job_places_everything_and_passes_the_check():
    pieces = [piece("A", 1000, 500, n) for n in (1, 2, 3)] + [piece("B", 600, 600)]
    options = suggest_cut_plans([slab()], pieces, RULES)
    assert 1 <= len(options) <= 3
    for o in options:
        assert o.check.passed
        assert o.figures.pieces_placed == 4 and not o.unplaced
        assert o.figures.cuts == len(o.slabs[0].cuts)
        assert [c.order for c in o.slabs[0].cuts] == list(range(1, o.figures.cuts + 1))


def test_options_are_different_and_labelled():
    pieces = [piece("A", 1000, 500, n) for n in (1, 2)] + [piece("B", 1000, 520), piece("C", 600, 600)]
    options = suggest_cut_plans([slab()], pieces, RULES)
    objectives = [o.objective for o in options]
    assert len(set(objectives)) == len(objectives)
    covered = set(objectives) | {x for o in options for x in o.also_best_for}
    assert covered == {"least_waste", "largest_offcut", "fewest_cuts"}
    layouts = {
        tuple((p.code, p.instance, p.x_mm, p.y_mm, p.rotation_deg) for p in o.slabs[0].pieces)
        + tuple((c.start_mm, c.end_mm) for c in o.slabs[0].cuts)
        for o in options
    }
    assert len(layouts) == len(options), "duplicate options returned"


def test_one_possible_plan_returns_one_option():
    options = suggest_cut_plans([slab()], [piece("FULL", 3000, 2000)], RULES)
    assert len(options) == 1
    assert set(options[0].also_best_for) == {"largest_offcut", "fewest_cuts"}
    assert options[0].figures.cuts == 0  # exact fit: nothing to cut


def test_same_input_gives_same_output():
    rng = random.Random(3)
    slabs = [slab(f"TEST-SLAB-{i}", rng.choice([2800, 3000]), rng.choice([1600, 2000])) for i in range(4)]
    pieces = [piece(f"P{c}", rng.choice([600, 900, 1200]), rng.choice([300, 500]), n)
              for c in range(6) for n in (1, 2)]
    a = [o.model_dump() for o in suggest_cut_plans(slabs, pieces, RULES)]
    b = [o.model_dump() for o in suggest_cut_plans(slabs, pieces, RULES)]
    assert a == b


def test_neighbours_sharing_a_cut_are_one_blade_apart():
    pieces = [piece("A", 1000, 500, 1), piece("A", 1000, 500, 2)]
    option = suggest_cut_plans([slab()], pieces, RULES)[0]
    (p1, p2) = sorted(option.slabs[0].pieces, key=lambda p: (p.x_mm, p.y_mm))
    gap = max(p2.x_mm - (p1.x_mm + p1.length_mm), p2.y_mm - (p1.y_mm + p1.width_mm))
    assert gap == pytest.approx(BLADE)
    assert option.figures.shared_cuts >= 1
    assert p1.x_mm == 0 and p1.y_mm == 0  # no gap at the slab edge


def test_blade_width_comes_from_the_rules():
    pieces = [piece("A", 1000, 500, 1), piece("A", 1000, 500, 2)]
    rules = RULES.with_overrides({"blade_width_mm": 3.25})
    option = suggest_cut_plans([slab()], pieces, rules)[0]
    (p1, p2) = sorted(option.slabs[0].pieces, key=lambda p: (p.x_mm, p.y_mm))
    gap = max(p2.x_mm - (p1.x_mm + p1.length_mm), p2.y_mm - (p1.y_mm + p1.width_mm))
    assert gap == pytest.approx(3.25)
    assert all(c.blade_width_mm == 3.25 for c in option.slabs[0].cuts)


def test_edge_trim_is_respected():
    rules = RULES.with_overrides({"edge_trim_mm": 20})
    option = suggest_cut_plans([slab()], [piece("A", 1000, 500)], rules)[0]
    p = option.slabs[0].pieces[0]
    assert p.x_mm >= 20 and p.y_mm >= 20
    full = suggest_cut_plans([slab()], [piece("FULL", 3000, 2000)], rules)[0]
    assert full.unplaced and "usable area is 2960 x 1960 mm" in full.unplaced[0].reason, full.unplaced[0].reason


def test_rotation_is_used_when_needed_and_refused_when_not_allowed():
    tall = slab(length=1000, width=2000)
    option = suggest_cut_plans([tall], [piece("LONG", 1500, 400)], RULES)[0]
    assert option.slabs[0].pieces[0].rotation_deg == 90

    fixed = suggest_cut_plans([tall], [piece("LONG", 1500, 400, can_rotate=False)], RULES)[0]
    assert not fixed.slabs
    assert "rotation is not allowed" in fixed.unplaced[0].reason

    no_rot = RULES.with_overrides({"allow_rotation_90": False})
    assert suggest_cut_plans([tall], [piece("LONG", 1500, 400)], no_rot)[0].unplaced


def test_pinned_piece_never_leaves_its_slab():
    small, big = slab("TEST-SMALL", 1200, 800), slab("TEST-BIG", 3000, 2000)
    pinned = piece("PIN", 1000, 500, slab_id="TEST-SMALL")
    floating = piece("FREE", 1000, 500)
    option = suggest_cut_plans([big, small], [pinned, floating], RULES)[0]
    assert _placed(option)["PIN#1"][0] == "TEST-SMALL"

    too_big = piece("PIN2", 2000, 1000, slab_id="TEST-SMALL")
    option = suggest_cut_plans([big, small], [too_big], RULES)[0]
    assert not option.slabs, "must not be moved to the big slab silently"
    (u,) = option.unplaced
    assert u.slab_id == "TEST-SMALL" and "TEST-SMALL" in u.reason and "larger than" in u.reason


def test_piece_without_slab_id_is_grouped_onto_any_slab():
    slabs = [slab("TEST-1", 1100, 600), slab("TEST-2", 1100, 600)]
    pieces = [piece("A", 1000, 500, 1), piece("A", 1000, 500, 2)]
    option = suggest_cut_plans(slabs, pieces, RULES)[0]
    assert {sid for sid, _ in _placed(option).values()} == {"TEST-1", "TEST-2"}


def test_unknown_slab_id_is_reported_not_moved():
    option = suggest_cut_plans([slab()], [piece("A", 500, 500, slab_id="NOT-HERE")], RULES)[0]
    assert not option.slabs and "NOT-HERE" in option.unplaced[0].reason


def test_piece_that_does_not_fit_is_reported_never_dropped_or_shrunk():
    pieces = [piece("OK", 1000, 500), piece("HUGE", 4000, 500)]
    for option in suggest_cut_plans([slab()], pieces, RULES):
        assert option.check.passed
        assert "OK#1" in _placed(option)
        (u,) = option.unplaced
        assert (u.code, u.length_mm, u.width_mm) == ("HUGE", 4000, 500)
        assert "larger than every slab" in u.reason
        assert option.figures.pieces_not_placed == 1


def test_no_room_reason_names_the_slab():
    crowded = slab("TEST-CROWDED", 1100, 600)
    pieces = [piece("A", 1000, 500, 1, slab_id="TEST-CROWDED"),
              piece("A", 1000, 500, 2, slab_id="TEST-CROWDED")]
    option = suggest_cut_plans([crowded], pieces, RULES)[0]
    assert option.figures.pieces_placed == 1
    assert "no room left" in option.unplaced[0].reason
    assert "TEST-CROWDED" in option.unplaced[0].reason


def test_avoid_defect_is_never_overlapped():
    s = slab(defects=(DefectSpec("crack-1", "crack", "avoid", 200, 200, 300, 300),))
    pieces = [piece("A", 1000, 500, n) for n in (1, 2, 3)]
    for option in suggest_cut_plans([s], pieces, RULES):
        assert option.figures.pieces_placed == 3
        for p in option.slabs[0].pieces:
            clear = (p.x_mm >= 500 or p.x_mm + p.length_mm <= 200
                     or p.y_mm >= 500 or p.y_mm + p.width_mm <= 200)
            assert clear, f"{p.code}#{p.instance} overlaps the defect"
        assert option.slabs[0].defects[0].id == "crack-1"


def test_defect_covering_the_slab_blocks_placement_with_a_plain_reason():
    s = slab(defects=(DefectSpec("stain", "stain", "avoid", 0, 0, 3000, 2000),))
    option = suggest_cut_plans([s], [piece("A", 1000, 500)], RULES)[0]
    assert "defect that must be avoided" in option.unplaced[0].reason


def test_show_defect_only_warns():
    s = slab(defects=(DefectSpec("vein-1", "vein", "show", 100, 100, 200, 200),))
    option = suggest_cut_plans([s], [piece("A", 1000, 500)], RULES)[0]
    assert option.figures.pieces_placed == 1
    assert any("vein-1" in w for w in option.slabs[0].warnings)


def test_non_rectangular_piece_keeps_outline_and_is_flagged():
    # L-shape inside a 1000 x 600 box (bottom-left frame, mm).
    outline = ((0, 0), (1000, 0), (1000, 300), (400, 300), (400, 600), (0, 600))
    ell = piece("L", 1000, 600, outline=outline)
    option = suggest_cut_plans([slab()], [ell], RULES)[0]
    p = option.slabs[0].pieces[0]
    assert (p.length_mm, p.width_mm) == (1000, 600)        # nested by bounding box
    assert len(p.outline_mm) == 6                          # real outline kept
    assert "inside_corner" in p.flags and "hand_finish" in p.flags
    assert any("70 mm before the corner" in w for w in p.warnings)
    assert any("NOT checked for manufacturability" in w for w in p.warnings)
    assert option.check.passed, "an inside corner must not block a plan"
    # Used area is the real outline, not the box.
    assert option.slabs[0].used_area_m2 == pytest.approx(0.42)


def test_rotated_outline_stays_inside_its_box():
    outline = ((0, 0), (1500, 0), (1500, 200), (300, 200), (300, 400), (0, 400))
    ell = piece("L", 1500, 400, outline=outline)
    option = suggest_cut_plans([slab(length=1000, width=2000)], [ell], RULES)[0]
    p = option.slabs[0].pieces[0]
    assert p.rotation_deg == 90
    xs = [pt[0] for pt in p.outline_mm]
    ys = [pt[1] for pt in p.outline_mm]
    assert min(xs) >= p.x_mm and max(xs) <= p.x_mm + p.length_mm
    assert min(ys) >= p.y_mm and max(ys) <= p.y_mm + p.width_mm
    assert option.check.passed


def test_curved_edge_is_flagged_waterjet():
    curved = piece("ARC", 800, 800, has_curved_edges=True)
    option = suggest_cut_plans([slab()], [curved], RULES)[0]
    assert "waterjet" in option.slabs[0].pieces[0].flags
    assert option.check.passed


def test_material_minimum_width_warnings():
    def warned(length, width, **stone):
        o = suggest_cut_plans([slab(**stone)], [piece("N", length, width)], RULES)[0]
        assert o.check.passed and o.figures.pieces_placed == 1    # never a refusal
        return " ".join(o.slabs[0].pieces[0].warnings)

    # (stone, length, the factory's minimum width up to that length)
    marble, dense = {"material": "marble"}, {"material": "granite", "dense": True}
    light, quartz = {"material": "granite", "dense": False}, {"material": "quartzite"}
    for stone, length, minimum in (
        (marble, 1000, 50), (marble, 1001, 60), (marble, 2000, 60), (marble, 2900, 70),
        (dense, 1000, 40), (dense, 1001, 50), (dense, 2000, 50), (dense, 2900, 70),
        (light, 500, 60), (light, 1500, 60), (quartz, 1500, 60),
    ):
        assert warned(length, minimum, **stone) == "", (stone, length)
        assert f"under the minimum {minimum} mm" in warned(length, minimum - 1, **stone)

    # Longer than the list goes: likely to break. A wide piece is fine.
    for stone in (light, quartz):
        assert "likely to break" in warned(1501, 60, **stone)
        assert warned(1501, 400, **stone) == ""
    # "dense" left out, or the stone not named: the stricter rule.
    assert "under the minimum 60 mm" in warned(900, 45, material="granite")
    assert "under the minimum 60 mm" in warned(900, 55, material="other")

    # Editable, and only ever a warning.
    own = RULES.with_overrides({"min_piece_width_by_length_mm": {"marble": [[3000, 30]]}})
    o = suggest_cut_plans([slab(material="marble")], [piece("N", 1500, 30)], own)[0]
    assert not o.slabs[0].pieces[0].warnings
    with pytest.raises(ValueError):
        RULES.with_overrides({"min_piece_width_by_length_mm": {
            "value": {"marble": [[3000, 30]]}, "kind": "never_break"}})


def test_offcuts_are_classified_by_ownership():
    company = suggest_cut_plans([slab()], [piece("A", 1000, 500)], RULES)[0]
    kinds = {o.classification for o in company.slabs[0].offcuts}
    assert "keep_as_stock" in kinds and kinds <= {"keep_as_stock", "sample"}

    customer = suggest_cut_plans([slab(ownership="customer")], [piece("A", 1000, 500)], RULES)[0]
    kinds = {o.classification for o in customer.slabs[0].offcuts}
    assert "return_to_customer" in kinds and kinds <= {"return_to_customer", "discard"}


def test_min_piece_side_never_break_keeps_the_piece_out():
    rules = RULES.with_overrides({"min_piece_side_mm": 100})
    option = suggest_cut_plans([slab()], [piece("THIN", 1000, 50)], rules)[0]
    assert "minimum piece side of 100 mm" in option.unplaced[0].reason


def test_randomised_jobs_all_pass_the_independent_checker():
    """At least 500 made-up jobs, fixed seed: every option that comes
    back must pass the independent checker, and every piece must be
    placed once or reported."""
    rng = random.Random(20261226)
    materials = ["marble", "granite", "quartzite", "other"]
    jobs = options_seen = 0
    for j in range(520):
        slabs = []
        for i in range(rng.randint(1, 5)):
            length = rng.choice([1550, 2400, 2800, 3000, 3200])
            width = rng.choice([1400, 1600, 1800, 2000])
            defects = []
            for d in range(rng.choice([0, 0, 1, 2])):
                w, h = rng.randint(40, 500), rng.randint(40, 500)
                defects.append(DefectSpec(
                    f"D{i}-{d}", "crack", rng.choice(["avoid", "show"]),
                    round(rng.uniform(0, length - w), 1), round(rng.uniform(0, width - h), 1), w, h,
                ))
            slabs.append(slab(
                f"RND-{j}-{i}", length, width, ownership=rng.choice(["company", "customer"]),
                material=rng.choice(materials), defects=tuple(defects),
            ))
        pieces = []
        for c in range(rng.randint(1, 8)):
            length = rng.choice([300, 450, 600, 800, 1000, 1200, 1500, 2000, rng.randint(100, 3300)])
            width = rng.choice([60, 100, 300, 400, 500, 600, 700, rng.randint(30, 1500)])
            pin = rng.choice([None, None, rng.choice(slabs).slab_id])
            can_rotate = rng.random() < 0.8
            outline = None
            if rng.random() < 0.15 and length > 200 and width > 200:
                outline = ((0, 0), (length, 0), (length, width / 2), (length / 2, width / 2),
                           (length / 2, width), (0, width))
            for n in range(rng.randint(1, 4)):
                pieces.append(piece(f"RP{c}", length, width, n + 1, slab_id=pin,
                                    can_rotate=can_rotate, outline=outline))
        overrides = {}
        if rng.random() < 0.2:
            overrides["edge_trim_mm"] = rng.choice([5, 20])
        if rng.random() < 0.2:
            overrides["blade_width_mm"] = 3.25
        if rng.random() < 0.1:
            overrides["allow_rotation_90"] = False
        rules = RULES.with_overrides(overrides)

        options = suggest_cut_plans(slabs, pieces, rules)
        assert 1 <= len(options) <= 3
        jobs += 1
        for option in options:
            options_seen += 1
            # Re-run the checker from scratch; do not trust the stored report.
            report = checker.check_plan(slabs, pieces, rules, option)
            assert report.passed, (j, option.objective, [e.message for e in report.errors][:3])
            assert option.figures.pieces_placed + len(option.unplaced) == len(pieces)
            assert all(u.reason for u in option.unplaced)
    assert jobs >= 500 and options_seen >= jobs


def test_typical_job_of_20_slabs_and_60_pieces_is_fast():
    rng = random.Random(1)
    slabs = [slab(f"PERF-{i}", rng.choice([2800, 3000, 3200]), rng.choice([1600, 1800, 2000]))
             for i in range(20)]
    pieces = [piece(f"K{c}", length, width, n + 1)
              for c, (length, width) in enumerate(
                  (rng.choice([600, 800, 1000, 1200, 1500, 1800]), rng.choice([300, 400, 500, 600, 700]))
                  for _ in range(15))
              for n in range(4)]
    assert len(slabs) == 20 and len(pieces) == 60
    start = time.perf_counter()
    options = suggest_cut_plans(slabs, pieces, RULES)
    elapsed = time.perf_counter() - start
    assert elapsed < 10.0, f"took {elapsed:.2f} s"
    assert all(o.check.passed for o in options)
    assert options[0].figures.pieces_placed == 60

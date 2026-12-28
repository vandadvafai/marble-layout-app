"""How pieces are moved: machine vacuum, by hand, hand vacuum; and
two-stage plans, where the workers finish the pieces by hand.

All slabs and pieces here are made up.
"""
from __future__ import annotations

import io
import random

import ezdxf
import pytest

from placement_engine.cutting import checker
from placement_engine.cutting.cuts import POLICY_THROUGH, derive_cuts_lifting
from placement_engine.cutting.drawing_text import plain
from placement_engine.cutting.plan_export import slab_dxf_bytes, slab_png_bytes, work_lines
from placement_engine.cutting.plan_types import SlabSpec
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import Ways, build_slab_plan, suggest_cut_plans
from placement_engine.cutting.two_stage import derive_two_stage

from tests.cut_plan_helpers import piece

RULES = CuttingRules().with_overrides({
    "pieces_can_be_moved_between_cuts": True,
    "run_out_mm": {"value": 100, "kind": "never_break"},
})


def stone(name="M-1", length=3020, width=800, **more) -> SlabSpec:
    return SlabSpec(slab_id=name, length_mm=length, width_mm=width,
                    status="ok_to_cut", material="granite", **more)


# Three pieces of different heights that only fit side by side: the cut
# along the top of each runs on into a taller one.
STEPS = [piece("P1", 1000, 700, can_rotate=False), piece("P2", 1000, 600, can_rotate=False),
         piece("P3", 1000, 500, can_rotate=False)]


def best_of(slabs, pieces, rules=RULES):
    options = suggest_cut_plans(slabs, pieces, rules)
    for o in options:
        assert o.check.passed, [e.message for e in o.check.errors]
    return options


def moved(option):
    return [(st, q) for s in option.slabs for st in s.lifting_steps for q in st.lifted]


def errors(slabs, pieces, plan, rules=RULES):
    return [(e.rule, e.message) for e in checker.check_plan(slabs, pieces, rules, plan).errors]


# -- the rules ---------------------------------------------------------------


@pytest.mark.parametrize("own, finish, answer", [
    (None, "Polished", "yes"), (None, "honed", "yes"), (None, "Hydro", "yes"),
    (None, "LEATHER", "yes"), (None, "Linear", "yes"), (None, "Rock", "no"),
    (None, "super-rock", "no"), (None, "Bush", "unknown"), (None, "", "unknown"),
    ("yes", "Bush", "yes"), ("yes", "Super Rock", "no"), ("no", "Polished", "no"),
    ("unknown", "Polished", "yes"), ("unknown", "Bush", "unknown"),
])
def test_can_the_vacuum_hold_it(own, finish, answer):
    assert RULES.vacuum_for(own, finish) == answer


def test_the_numbers_are_settings():
    assert RULES.vacuum_fits(3000, 300)
    assert not RULES.vacuum_fits(3001, 300) and not RULES.vacuum_fits(3000, 299)
    assert not RULES.is_large(1550, 1420) and RULES.is_large(1551, 400)
    assert RULES.is_large(1500, 1421)
    assert RULES.weight_kg(1000, 500, 20) == pytest.approx(27.0)
    # By hand: too narrow for the vacuum, or not a smooth surface.
    assert RULES.by_hand_ok(1000, 250, 20, "yes") and not RULES.by_hand_ok(1000, 300, 20, "yes")
    assert RULES.by_hand_ok(1000, 300, 20, "no") and not RULES.by_hand_ok(1000, 1000, 20, "no")
    # No thickness sent: judged as if it were 30 mm.
    assert RULES.by_hand_ok(1000, 600, None, "no") and not RULES.by_hand_ok(1000, 620, None, "no")
    other = RULES.with_overrides({
        "vacuum_min_short_side_mm": 200, "hand_lift_max_kg": 5,
        "vacuum_by_finish": {"Bush": "yes"}, "stone_density_t_m3": 3.0,
    })
    assert other.vacuum_fits(1000, 200) and not other.by_hand_ok(1000, 150, 20, "yes")
    assert other.vacuum_for(None, "bush") == "yes" and other.vacuum_for(None, "rock") == "no"
    assert other.weight_kg(1000, 500, 20) == pytest.approx(30.0)
    assert "hand_lift_max_kg" in RULES.unconfirmed()


# -- machine vacuum and by hand ----------------------------------------------


def test_a_stop_says_how_big_and_how_heavy():
    slabs = [stone(finish="Leather", thickness_mm=20)]
    best = best_of(slabs, STEPS)[0]
    assert best.objective == "with_lifting" and best.figures.pieces_placed == 3
    assert best.porous_surface and not best.check_vacuum_grips
    assert "Porous surface" in best.vacuum_reason
    for step, q in moved(best):
        assert q.how == "machine_vacuum"
        assert q.weight_kg == pytest.approx(q.length_mm * q.width_mm * 20 * 2.7e-6, abs=0.06)
        for words in ("STOP", "machine vacuum", f"{q.length_mm:g} x {q.width_mm:g} mm",
                      f"{q.weight_kg:.0f} kg", "100 mm away", "porous surface"):
            assert words in step.text
    text = "\n".join(plain(line) for _kind, line in work_lines(best.slabs[0], "en"))
    q = moved(best)[0][1]
    assert "machine vacuum" in text and f"{q.weight_kg:.0f} kg" in text and "porous" in text
    fa = "\n".join(plain(line) for _kind, line in work_lines(best.slabs[0], "fa"))
    assert "با وکیوم دستگاه" in fa and "کیلوگرم" in fa and "سطح متخلخل" in fa


def test_a_narrow_finished_piece_comes_off_by_hand():
    narrow = [piece("N1", 1000, 700, can_rotate=False), piece("N2", 260, 760, can_rotate=False),
              piece("N3", 1000, 500, can_rotate=False)]
    slabs = [stone(length=2290, finish="Polished", thickness_mm=20)]
    best = best_of(slabs, narrow)[0]
    hand = [q for _st, q in moved(best) if q.how == "by_hand"]
    assert [q.piece for q in hand] == ["N2#1"] and not hand[0].check_weight
    assert best.figures.pieces_lifted_by_hand == 1
    # Too heavy for two hands: another way, or reported. Never by hand.
    light = RULES.with_overrides({"hand_lift_max_kg": 5})
    for o in best_of(slabs, narrow, light):
        assert not [q for _st, q in moved(o) if q.how == "by_hand"]


def test_unknown_surface_one_plan_with_the_vacuum_and_one_without():
    options = best_of([stone(finish="Bush", thickness_mm=30)], STEPS)
    first, second = options[:2]
    assert first.check_vacuum_grips and "vacuum grips" in first.vacuum_reason
    assert any(q.how == "machine_vacuum" for _st, q in moved(first))
    assert second.two_stage and not second.check_vacuum_grips
    assert not any(q.how == "machine_vacuum" for _st, q in moved(second))
    assert first.figures.pieces_placed == second.figures.pieces_placed == 3


def test_a_part_that_is_too_narrow_or_comes_apart_is_not_moved():
    """Two halves whose cuts run into each other."""
    frame = (0.0, 0.0, 3000.0, 1500.0)
    rects = [(20, 20.4, 1400, 1200), (1423.5, 20, 1400, 700), (1423.5, 723.5, 900, 496.5)]
    args = (frame, rects, 3.5, 100.0)
    _cuts, steps, problems = derive_cuts_lifting(*args, part_size=(300.0, 3000.0))
    assert not problems and [s.action for s in steps].count("move_part") == 1
    part = next(s for s in steps if s.action == "move_part")
    assert part.stone is not None and part.stone != frame
    for size in (None, (1600.0, 3000.0), (300.0, 1000.0)):
        _cuts, _steps, problems = derive_cuts_lifting(*args, part_size=size)
        assert problems


# -- two stages --------------------------------------------------------------


def test_two_stage_when_the_vacuum_cannot_hold_the_stone():
    slabs = [stone(finish="Super Rock", thickness_mm=30)]
    options = best_of(slabs, STEPS)
    best = options[0]
    assert best.objective == "two_stage" and best.two_stage and not best.lifting
    (s,) = best.slabs
    assert best.figures.pieces_placed == 3 and best.figures.hand_cuts == len(s.hand_cuts)
    # The tallest needs none, and two of them can share a height.
    assert 1 <= len(s.hand_cuts) <= 2
    assert s.lifting_steps == [] and s.run_out_clashes == 0
    assert "finished by hand" in best.two_stage_reason
    assert any(not o.two_stage and not o.lifting for o in options)
    # At least 50 mm beside each side, inside the stone and in no offcut.
    for h in s.hand_cuts:
        assert h.side == "top" and h.extra_mm == 50
        y = h.start_mm[1]
        assert y + 50 <= 800
        for off in s.offcuts:
            assert (off.y_mm >= y + 50 - 1e-6 or off.y_mm + off.width_mm <= y + 1e-6
                    or off.x_mm >= h.end_mm[0] - 1e-6
                    or off.x_mm + off.length_mm <= h.start_mm[0] + 1e-6)


def test_facing_sides_each_keep_their_own_extra_stone():
    rects = [(0, 0, 1400, 900), (1503.5, 0, 1400, 900), (0, 903.5, 1000, 900)]
    rects.append((1100.0, 903.5, 1800, 900))
    _cuts, hand, tight = derive_two_stage((0, 0, 3010, 1900), rects, 3.5, 100.0, 50.0)
    assert not tight and {h.orient for h in hand} == {"v"}
    rects[3] = (1099.0, 903.5, 1800, 900)
    assert derive_two_stage((0, 0, 3010, 1900), rects, 3.5, 100.0, 50.0)[2]


def test_a_vein_locked_piece_is_never_finished_by_hand():
    at = [(piece(p.code, p.length_mm, p.width_mm, can_rotate=False, vein_locked=True,
                 slab_id="M-1", locked_x=x, locked_y=0.0), x)
          for p, x in zip(STEPS, (0.0, 1003.5, 2007.0))]
    slabs = [stone(finish="Rock", thickness_mm=30)]
    for o in best_of(slabs, [p for p, _x in at]):
        assert all(h.piece not in {q.key for q, _x in at} for s in o.slabs for h in s.hand_cuts)
        assert o.unplaced and all("vein-locked piece" in u.reason for u in o.unplaced)


def test_the_drawing_lists_the_hand_cuts_on_their_own():
    best = best_of([stone(finish="Rock", thickness_mm=30)], STEPS)[0]
    (s,) = best.slabs
    for language, title in (("en", "FINISH BY HAND"), ("fa", "تکمیل دستی")):
        lines = work_lines(s, language)
        at = next(n for n, (kind, line) in enumerate(lines) if kind == "stage" and title in line)
        assert all(kind != "hand" for kind, _line in lines[:at])
        text = "\n".join(plain(line) for _kind, line in lines[at:])
        for h in s.hand_cuts:
            assert f"H{h.number}" in text and f"{h.piece_length_mm:g} x {h.piece_width_mm:g}" in text
        doc = ezdxf.read(io.StringIO(slab_dxf_bytes(s, RULES, language=language).decode()))
        assert not doc.audit().errors
        assert len(doc.modelspace().query('LINE[layer=="HAND_CUTS"]')) >= len(s.hand_cuts)
        assert slab_png_bytes(s, RULES, language=language)[:4] == b"\x89PNG"


# -- moving the stone --------------------------------------------------------


@pytest.mark.parametrize("locked", [False, True])
def test_moving_the_stone_loses_the_position(locked):
    p = piece("V", 3300, 600, can_rotate=False, **(
        {"vein_locked": True, "slab_id": "M-1", "locked_x": 0.0, "locked_y": 0.0} if locked else {}))
    best = best_of([stone(length=3400, width=1000, finish="Polished")], [p])[0]
    (s,) = best.slabs
    assert s.stone_moves and s.match_vein is locked is best.match_vein
    said = " ".join(s.warnings)
    assert "hand vacuum" in said and "line up the cut again" in said
    assert ("match the vein with the neighbouring piece" in said) is locked
    en = "\n".join(plain(line) for _kind, line in work_lines(s, "en"))
    assert "hand vacuum" in en and "line up the cut again" in en
    assert ("match the vein" in en) is locked
    s.match_vein = not locked
    assert "match_vein" in {rule for rule, _m in errors(
        [stone(length=3400, width=1000, finish="Polished")], [p], best)}


# -- the checker finds every one of these on its own ---------------------------


def _spoil_lift(change):
    slabs = [stone(finish="Leather", thickness_mm=20)]
    best = best_of(slabs, STEPS)[0].model_copy(deep=True)
    change(best, best.slabs[0], best.slabs[0].lifting_steps[0])
    return errors(slabs, STEPS, best)


@pytest.mark.parametrize("name, change", [
    ("weight", lambda o, s, st: setattr(st.lifted[0], "weight_kg", 1.0)),
    ("no weight", lambda o, s, st: setattr(st.lifted[0], "weight_kg", None)),
    ("size", lambda o, s, st: setattr(st.lifted[0], "length_mm", 400.0)),
    ("by hand", lambda o, s, st: setattr(st.lifted[0], "how", "by_hand")),
    ("nothing said", lambda o, s, st: setattr(st, "lifted", [])),
    ("large", lambda o, s, st: setattr(st.lifted[0], "large_piece", True)),
    ("grips", lambda o, s, st: setattr(s, "check_vacuum_grips", True)),
    ("porous", lambda o, s, st: setattr(s, "porous_surface", False)),
    ("answer", lambda o, s, st: setattr(s, "vacuum_ok", "no")),
])
def test_checker_measures_every_stop_again(name, change):
    assert "vacuum" in {rule for rule, _m in _spoil_lift(change)}, name


def test_checker_refuses_the_vacuum_where_it_cannot_be_used():
    slabs = [stone(finish="Leather", thickness_mm=20)]
    best = best_of(slabs, STEPS)[0]
    for other, words in (
        ([stone(finish="Rock", thickness_mm=20)], "cannot hold this slab"),
        ([stone(finish="Leather", thickness_mm=20, vacuum_ok="no")], "cannot hold this slab"),
    ):
        assert any(words in m for _r, m in errors(other, STEPS, best))
    for rule in ({"vacuum_min_short_side_mm": 750}, {"vacuum_max_long_side_mm": 900}):
        assert any("the machine vacuum holds" in m for _r, m in errors(
            slabs, STEPS, best, RULES.with_overrides(rule)))


@pytest.mark.parametrize("name, change", [
    ("left out", lambda s: s.hand_cuts.pop()),
    ("wrong side", lambda s: setattr(s.hand_cuts[0], "side", "bottom")),
    ("wrong piece", lambda s: setattr(s.hand_cuts[0], "piece", "P1#1")),
    ("wrong size", lambda s: setattr(s.hand_cuts[0], "piece_width_mm", 1.0)),
    ("less extra", lambda s: setattr(s.hand_cuts[0], "extra_mm", 5.0)),
    ("not said", lambda s: setattr(s, "two_stage", False)),
])
def test_checker_measures_every_hand_cut_again(name, change):
    slabs = [stone(finish="Rock", thickness_mm=30)]
    best = best_of(slabs, STEPS)[0].model_copy(deep=True)
    change(best.slabs[0])
    assert {"hand_cuts", "cuts_cover_pieces"} & {r for r, _m in errors(slabs, STEPS, best)}, name


def test_checker_wants_the_whole_extra_stone():
    """Two finished sides 90 mm apart: 50 mm each does not fit."""
    slabs = [stone(finish="Rock", thickness_mm=30)]
    best = best_of(slabs, STEPS)[0]
    more = RULES.with_overrides({"hand_cut_extra_mm": 400})
    assert "hand_cuts" in {r for r, _m in errors(slabs, STEPS, best, more)}


def test_a_drawn_two_stage_plan_is_worked_out_again():
    spec = stone(finish="Rock", thickness_mm=30)
    placed = [(p, x, 0.0, p.length_mm, p.width_mm, 0)
              for p, x in zip(STEPS, (0.0, 1003.5, 2007.0))]
    assert build_slab_plan(spec, placed, RULES, POLICY_THROUGH, ways=Ways())[0] is None
    plan, problems = build_slab_plan(spec, placed, RULES, POLICY_THROUGH, ways=Ways(by_hand=True))
    assert not problems and plan.two_stage and len(plan.hand_cuts) == 2


def test_random_jobs_with_every_kind_of_stone_pass_the_checker():
    """Finishes, thicknesses and limits at random. Nothing is offered that
    the checker, which measures everything again, does not pass."""
    rng = random.Random(20261228)
    seen = set()
    for _ in range(60):
        rules = RULES.with_overrides({
            "vacuum_max_long_side_mm": rng.choice([1500, 2200, 3000]),
            "hand_lift_max_kg": rng.choice([20, 50]),
        })
        slabs = [stone(f"M-{n}", rng.randrange(2000, 3400, 10), rng.randrange(900, 1900, 10),
                       finish=rng.choice(["Polished", "Leather", "Rock", "Bush", ""]),
                       vacuum_ok=rng.choice([None, None, "yes", "no", "unknown"]),
                       thickness_mm=rng.choice([None, 20.0, 30.0])) for n in range(2)]
        pcs = [piece(f"R{n}", rng.randrange(300, 1500, 10), rng.randrange(80, 900, 10),
                     can_rotate=rng.random() < 0.5) for n in range(rng.randrange(4, 11))]
        for o in best_of(slabs, pcs, rules):
            seen |= {q.how for _st, q in moved(o)} | {st.action for st, _q in moved(o)}
            seen |= {"two_stage"} if o.two_stage else set()
    assert seen == {"machine_vacuum", "by_hand", "lift_piece", "move_part", "two_stage"}

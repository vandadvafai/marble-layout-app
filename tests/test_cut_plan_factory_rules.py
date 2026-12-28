"""The rules confirmed by the factory manager: lifting pieces, the longest
cut, stone moves, blades, the order of priorities, and what the factory
drawing says about them.

Every id, serial and size here is made up.
"""
from __future__ import annotations

import io
import re
import zipfile

import ezdxf
import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app
from placement_engine.cutting import checker
from placement_engine.cutting.plan_export import (
    TEXT_TAG, export_files, slab_dxf_bytes, slab_png_bytes, work_lines,
)
from placement_engine.cutting.drawing_text import (
    VALUES_FA, WORDS, Words, alone, plain, text_areas, visual,
)
from placement_engine.cutting.plan_models import PlanOption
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
    options = r.json()["options"]
    assert all(o["check"]["passed"] for o in options)
    best = min(options, key=lambda o: o["figures"]["pieces_not_placed"])
    assert best["unplaced"] == [] and best["figures"]["pieces_placed"] == 3
    # These three can only be cut by moving an unfinished part aside: with
    # the machine vacuum, and it is said what has to be checked first.
    if step:
        assert best["objective"] == "with_lifting" and options[0] == best
        assert best["figures"]["parts_moved_aside"] >= 1
        parts = [st for s in best["slabs"] for st in s["lifting_steps"]
                 if st["action"] == "move_part"]
        for st in parts:
            (moved,) = st["lifted"]
            assert moved["how"] == "machine_vacuum" and moved["piece"] is None
            assert 300 <= min(moved["length_mm"], moved["width_mm"])
            assert max(moved["length_mm"], moved["width_mm"]) <= 3000
            assert "machine vacuum" in st["text"]
        assert best["check_vacuum_grips"]            # no finish was sent
        slab_plan = PlanOption.model_validate(best).slabs[0]
        # Sent back without the mark, /check puts it on again.
        for s in best["slabs"]:
            s["check_vacuum_grips"] = False
        again = client.post(f"{URL}/check", json={
            **body, "plan": {**best, "check_vacuum_grips": False}}).json()
        assert again["check"]["passed"] and again["plan"]["check_vacuum_grips"]
        # The drawing says it too, in both languages.
        for language, loud, words in (
            ("en", "CHECK THAT THE VACUUM GRIPS", "MOVE PART ASIDE"),
            ("fa", "گیرایی وکیوم بررسی شود", "جابه‌جایی بخش بریده‌نشده"),
        ):
            dxf = slab_dxf_bytes(slab_plan, LIFT, language=language)
            assert any(loud in t for t in _texts(dxf, "DIMENSIONS"))
            assert any(words in t for t in _texts(dxf, "LIFTING"))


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
    """The texts on a layer: normal ones, and Persian drawn as outlines."""
    doc = ezdxf.read(io.StringIO(data.decode("utf-8")))
    on_layer = [e for e in doc.modelspace() if e.dxf.layer == layer]
    return [e.dxf.text for e in on_layer if e.dxftype() == "TEXT"] + [
        "".join(tag.value for tag in e.get_xdata(TEXT_TAG)) for e in on_layer if e.has_xdata(TEXT_TAG)]


def _plain_lines(plan, language):
    return [(kind, plain(text)) for kind, text in work_lines(plan, language)]


def test_the_drawing_numbers_every_cut_and_writes_out_every_stop():
    s, pcs = _steps_job()
    (plan,) = suggest_cut_plans([s], pcs, LIFT)[0].slabs
    dxf = slab_dxf_bytes(plan, LIFT, language="en")
    assert {str(c.order) for c in plan.cuts} <= set(_texts(dxf, "CUT_LINES"))
    lifting = _texts(dxf, "LIFTING")
    for st in plan.lifting_steps:
        assert f"STOP {st.stop}: LIFT {', '.join(k.removesuffix('#1') for k in st.pieces)}" in lifting        # the list
        assert f"STOP {st.stop}: LIFT after cut {st.after_cut}" in lifting      # on the piece
    labels = " ".join(_texts(dxf, "LABELS"))
    assert "Cut order is a suggestion" in labels and "Never cut past a STOP" in labels
    assert any(f"{plan.lifting_stops} STOP(S) FOR LIFTING" in t for t in _texts(dxf, "DIMENSIONS"))
    # In the list a stop comes right after its cut.
    lines = [text for _kind, text in _plain_lines(plan, "en")]
    first = plan.lifting_steps[0]
    at = next(i for i, text in enumerate(lines) if text.startswith("STOP 1"))
    assert lines[at - 1].startswith(f"{first.after_cut}. ")
    assert slab_png_bytes(plan, LIFT, dpi=50).startswith(b"\x89PNG")


def test_the_drawing_shows_both_parts_and_where_to_move_the_stone():
    s = slab("LONG-4", 3300.0, 1000.0)
    (plan,) = suggest_cut_plans([s], [piece("P", 1648, 600, i) for i in (1, 2)], RULES)[0].slabs
    dxf = slab_dxf_bytes(plan, RULES, language="en")
    (long,) = [c for c in plan.cuts if c.parts]
    moves = _texts(dxf, "STONE_MOVES")
    assert f"move stone here (cut {long.order})" in moves
    assert any("MOVE STONE HERE" in t for t in moves)
    listed = [text.strip() for kind, text in _plain_lines(plan, "en") if kind == "part"]
    assert [t.split(":")[0] for t in listed] == ["part 1", "part 2"]
    assert any("1 STONE MOVE(S)" in t for t in _texts(dxf, "DIMENSIONS"))
    assert slab_png_bytes(plan, RULES, dpi=50).startswith(b"\x89PNG")


# ---------------------------------------------------------------------------
# Persian drawings, and "#1" only where it says something
# ---------------------------------------------------------------------------


def test_persian_letters_are_joined_and_run_from_right_to_left():
    # b-r-sh: beginning, end (r does not reach on), alone - seen from the left.
    assert visual("برش", rtl=True) == "\ufeb5\ufeae\ufe91"
    # The Persian letters p, ch, zh, k, g, y have their joined forms.
    assert visual("گچ", rtl=True) == "\ufb7b\ufb94"
    assert visual("لا", rtl=True) == "\ufefb"                        # lam-alef
    assert "\u200c" not in visual("میلی‌متر", rtl=True)               # joins cut, not drawn
    assert visual("(برش)", rtl=True) == "(\ufeb5\ufeae\ufe91)"         # brackets still close


@pytest.mark.parametrize("value", ["1604", "1600 x 1400", "13.7%", "W-11", "Q*#7", "LF-62 #2",
                                   "DEMO-0006-01"])
def test_numbers_sizes_and_codes_stay_readable_inside_persian(value):
    seen = visual(Words("fa")("group", group=value), rtl=True)
    assert seen.startswith(value) and seen != value       # last in the sentence: far left
    assert visual(alone(value), rtl=True) == value


def test_every_word_exists_in_both_languages_and_in_the_font():
    from fontTools.ttLib import TTFont
    from matplotlib.font_manager import FontProperties, findfont
    font = TTFont(findfont(FontProperties(family="DejaVu Sans"))).getBestCmap()
    fields = lambda text: sorted(re.findall(r"{(\w+)}", text))
    for key, (en, fa) in WORDS.items():
        assert fields(en) == fields(fa), key
    for text in [fa for _en, fa in WORDS.values()] + list(VALUES_FA.values()):
        for ch in visual(text, rtl=True):
            assert ch == "\n" or ord(ch) in font, (text, hex(ord(ch)))
    with pytest.raises(ValueError):
        Words("de")


def test_drawings_are_persian_unless_english_is_asked_for():
    s, pcs = _steps_job()
    body = {
        "slabs": [{"slab_id": s.slab_id, "length_cm": 302, "width_cm": 80,
                   "status": "ok_to_cut", "material": "granite"}],
        "pieces": [{"code": p.code, "length_cm": 100, "width_cm": p.width_mm / 10,
                    "can_rotate": False} for p in pcs],
        "rules": {"pieces_can_be_moved_between_cuts": True}, "objective": "with_lifting",
    }

    def drawing(**extra):
        r = client.post(f"{URL}/dxf", json={**body, **extra})
        assert r.status_code == 200, r.text
        zf = zipfile.ZipFile(io.BytesIO(r.content))
        assert zf.read("slab_01_STEP-1.png").startswith(b"\x89PNG")
        return zf.read("slab_01_STEP-1.dxf")

    fa, en = drawing(), drawing(language="en")
    assert "پیش‌نویس" in _texts(fa, "DRAFT") and "DRAFT" in _texts(en, "DRAFT")
    assert any(t.startswith("توقف 1: قطعه") for t in _texts(fa, "LIFTING"))
    assert any(t.startswith("STOP 1: LIFT") for t in _texts(en, "LIFTING"))
    doc = ezdxf.read(io.StringIO(fa.decode("utf-8")))
    assert not doc.audit().errors
    # Persian needs no font on the other computer: no text entity has any.
    # Codes and cut numbers are normal texts.
    normal = [t.dxf.text for t in doc.modelspace().query("TEXT")]
    assert not any("\u0600" <= ch <= "\u06ff" for t in normal for ch in t)
    assert {"A", "B", "C", "1", "2"} <= set(normal)
    assert client.post(f"{URL}/dxf", json={**body, "language": "de"}).status_code == 422


def test_outlined_text_has_the_asked_height_and_place():
    areas = text_areas("H", 50.0, (100.0, 10.0), "right")
    xs = [x for ring, _ in areas for x, _ in ring]
    ys = [y for ring, _ in areas for _, y in ring]
    assert max(xs) == pytest.approx(100.0) and min(ys) == pytest.approx(10.0)
    assert max(ys) - min(ys) == pytest.approx(50.0, abs=0.5)
    assert sum(len(holes) for _, holes in text_areas("8", 50.0, (0, 0))) == 2


def test_the_number_after_a_code_is_only_shown_when_there_are_more():
    slabs = [slab("ONE-1"), slab("ONE-2", 1200.0, 700.0)]
    pcs = [piece("SOLO", 2900, 900), piece("PAIR", 1000, 600, 1), piece("PAIR", 1000, 600, 2),
           piece("GONE", 900, 500, 1), piece("GONE", 9000, 500, 2)]
    plan = suggest_cut_plans(slabs, pcs, RULES)[0]
    labels = []
    for language in ("fa", "en"):
        labels = [t for name, data in export_files(plan, RULES, include_png=False, language=language)
                  if name.endswith(".dxf") for t in _texts(data, "LABELS")]
        assert "SOLO" in labels and "SOLO #1" not in labels
        assert {"PAIR #1", "PAIR #2"} <= set(labels)
        assert "GONE #1" in labels          # its second piece was not placed: still two
    # The answer itself keeps the full name of every piece.
    assert all(p.instance >= 1 for sp in plan.slabs for p in sp.pieces)

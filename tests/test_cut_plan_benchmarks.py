"""STEP 2 F - the benchmarks as tests.

The real benchmark files (``tests/fixtures/benchmark_wall_plan.json`` and
``benchmark_floor_plan.json``) are used when they are there and skipped
when they are not. The stand-in jobs of the same size and kind are made
up (see ``tests/cut_plan_benchmarks.py``) and always run.
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from placement_engine.api.main import app

from tests.cut_plan_benchmarks import (
    FLOOR_FILE, WALL_FILE, figures_row, load_real, standin_floor,
    standin_wall, without_positions,
)

URL = "/api/v1/cut-plans"
client = TestClient(app)

# The factory's rules, written out: 100 mm run-out as a hard rule.
NO_LIFT = {"run_out_mm": {"value": 100, "kind": "never_break"},
           "pieces_can_be_moved_between_cuts": False}
LIFT = {**NO_LIFT, "pieces_can_be_moved_between_cuts": True}
SOFT = {"run_out_mm": {"value": 100, "kind": "prefer"}}


def _plan(body, rules=None):
    r = client.post(URL, json={**body, "rules": rules or {}})
    assert r.status_code == 200, r.text
    options = r.json()["options"]
    for o in options:
        assert o["check"]["passed"] is True, o["check"]["errors"]
        assert o["approved"] is False
    return options


def _check(bench, rules=None):
    body = {k: bench[k] for k in ("slabs", "pieces", "pattern") if k in bench}
    r = client.post(f"{URL}/check", json={**body, "plan": bench["plan"], "rules": rules or {}})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# Wall
# ---------------------------------------------------------------------------


def _stops_are_listed(option):
    """Every stop names a cut and pieces, the counts agree, and only a cut
    in a part that was moved aside is described as running through it."""
    f = option["figures"]
    assert f["lifting_stops"] == sum(s["lifting_stops"] for s in option["slabs"])
    assert option["lifting"] is (f["lifting_stops"] > 0)
    for s in option["slabs"]:
        orders = {c["order"] for c in s["cuts"]}
        for step in s["lifting_steps"]:
            assert step["after_cut"] in orders and step["makes_room_for"] and step["text"]
        if not any(step["action"] == "move_part" for step in s["lifting_steps"]):
            assert not any(c["through_part"] for c in s["cuts"])


def _things_are_moved_as_allowed(options, vacuum="unknown"):
    """Parts only with the machine vacuum, by hand only what is small."""
    for o in options:
        for s in o["slabs"]:
            assert s["vacuum_ok"] == vacuum
            for step in s["lifting_steps"]:
                for q in step["lifted"]:
                    a, b = sorted((q["length_mm"], q["width_mm"]))
                    if q["how"] == "machine_vacuum":
                        assert vacuum != "no" and 300 <= a and b <= 3000
                        assert q["large_piece"] is (b > 1550 or a > 1420)
                    else:
                        assert step["action"] == "lift_piece"
                        assert vacuum != "yes" or a < 300
                        assert a * b * 30 * 2.7e-6 <= 50 and q["check_weight"]


def _wall_checks(bench, n_pieces, n_slabs, lift=LIFT):
    body = without_positions(bench, keep_locked=False)
    assert all(p.get("can_rotate") is False for p in body["pieces"])     # no rotation
    assert all("x_mm" not in p for p in body["pieces"])                  # positions removed

    # Run-out 100 (hard), lifting on: everything placed, no clash.
    options = _plan(body, lift)
    if lift is LIFT:
        _things_are_moved_as_allowed(options)
    best = min(options, key=lambda o: o["figures"]["pieces_not_placed"])
    _stops_are_listed(best)
    row = figures_row("ours, with lifting", best)
    assert (row["pieces"], row["not_placed"]) == (n_pieces, 0), best["unplaced"]
    assert row["slabs"] <= n_slabs and row["clashes"] == 0 and row["need_approval"] == 0
    group_of = {s["slab_id"]: s.get("slab_group") for s in bench["slabs"]}
    want = {p["code"]: p.get("required_group") for p in bench["pieces"]}
    for s in best["slabs"]:
        for p in s["pieces"]:
            assert p["rotation_deg"] == 0
            if want[p["code"]] is not None:
                assert group_of[s["slab_id"]] == want[p["code"]]

    # Lifting off: no stop anywhere, no clash, and what does not fit is
    # reported. The same plan is still offered when lifting is on.
    fixed = _plan(body, NO_LIFT)[0]
    assert fixed["figures"]["lifting_stops"] == 0 and not fixed["lifting"]
    assert fixed["figures"]["run_out_clashes"] == 0
    assert any(not o["lifting"] for o in options)

    # Run-out 100 as "prefer": everything placed, the clashes reported.
    soft = _plan(body, SOFT)[0]
    row = figures_row("ours, run-out 100 prefer", soft)
    assert (row["pieces"], row["not_placed"]) == (n_pieces, 0), soft["unplaced"]
    listed = [w for w in soft["check"]["warnings"] if w["rule"] == "run_out_clear"]
    assert len(listed) == row["clashes"] == soft["figures"]["run_out_clashes"]
    return best, soft, fixed


def _wall_original_checks(bench, rules=None):
    # F2: the plan as drawn is readable by /check, with a short list.
    data = _check(bench, rules)
    check = data["check"]
    assert data["approved"] is False and data["cuts_were_derived"] is True
    assert len(check["summary"]) <= 8
    n_slabs = len(bench["plan"]["slabs"])
    # Never more than a line per kind of finding per slab.
    assert len(check["errors"]) + len(check["warnings"]) <= 6 * n_slabs
    return data


def test_standin_wall_all_60_pieces_on_18_slabs():
    bench = standin_wall()
    assert (len(bench["slabs"]), len(bench["pieces"])) == (18, 60)
    # These slabs are up to 3150 mm long, and on some a part of the full
    # length has to be moved aside: longer than the vacuum may hold.
    longer = {**LIFT, "vacuum_max_long_side_mm": 3300}
    best, soft, fixed = _wall_checks(bench, 60, 18, longer)
    assert figures_row("", best)["slabs"] == 18
    now = _plan(without_positions(bench, keep_locked=False), LIFT)
    _things_are_moved_as_allowed(now)
    assert 50 <= now[0]["figures"]["pieces_placed"] < 60
    assert all(u["reason"] for u in now[0]["unplaced"])
    assert figures_row("", soft)["clashes"] > 0          # 100 mm does not fit clear


def test_standin_wall_original_is_readable_by_check_with_a_short_list():
    bench = standin_wall()
    data = _wall_original_checks(bench, SOFT)
    check = data["check"]
    assert check["passed"] is True, check["errors"]
    # Drawn touching: 42 pieces had to move by the blade width.
    assert len(data["moved_pieces"]) == 42
    assert max(max(m["dx_mm"], m["dy_mm"]) for m in data["moved_pieces"]) == 3.5
    # The only finding: cuts that end next to a piece, once per slab.
    assert check["errors"] == []
    assert {w["rule"] for w in check["warnings"]} == {"run_out_clear"}
    assert len(check["warnings"]) == 18 and len(check["summary"]) == 1
    row = figures_row("original", data["plan"])
    assert (row["pieces"], row["slabs"], row["outside_usable"]) == (60, 18, 0)
    # Ours is no worse than the drawn plan on the same rules.
    ours = figures_row("ours", _plan(without_positions(bench, keep_locked=False), SOFT)[0])
    assert ours["slabs"] <= row["slabs"] and ours["clashes"] <= row["clashes"]


def test_real_wall_benchmark():
    bench = load_real(WALL_FILE)
    if bench is None:
        pytest.skip(f"{WALL_FILE.name} is not in the repo yet")
    best, _soft, fixed = _wall_checks(bench, 60, 18)
    assert best["figures"]["slabs_used"] == 18
    assert best["figures"]["parts_moved_aside"] == 0
    # Two pieces are too narrow for the vacuum and come off by hand.
    by_hand = [q for s in best["slabs"] for st in s["lifting_steps"]
               for q in st["lifted"] if q["how"] == "by_hand"]
    assert len(by_hand) == best["figures"]["pieces_lifted_by_hand"] == 2
    assert all(min(q["length_mm"], q["width_mm"]) < 300 for q in by_hand)
    # Lifting off: 51 to 53 of 60, by the user's own runs.
    assert 51 <= fixed["figures"]["pieces_placed"] < 60
    if "plan" in bench:
        _wall_original_checks(bench)
        data = _wall_original_checks(bench, LIFT)
        assert data["check"]["passed"] is True, data["check"]["errors"]


# ---------------------------------------------------------------------------
# Floor
# ---------------------------------------------------------------------------


def _floor_checks(bench, n_pieces, slabs_offered, rules=None):
    """Keep the vein-locked pieces, place the others again."""
    body = without_positions(bench)
    body["slabs"] = body["slabs"][:slabs_offered]
    best = _plan(body, rules)[0]
    locked = {p["code"]: p for p in bench["pieces"] if p.get("vein_locked")}
    for s in best["slabs"]:
        for p in s["pieces"]:
            if p["code"] not in locked:
                continue
            src = locked[p["code"]]
            dx, dy = p["moved_mm"] or (0.0, 0.0)
            assert s["slab_id"] == src["slab_id"]
            assert (round(p["x_mm"] - dx, 2), round(p["y_mm"] - dy, 2)) == (
                src["x_mm"], src["y_mm"])
            assert p["rotation_deg"] == src.get("rotation_deg", 0)
            assert abs(dx) <= 3.5 * 3 and abs(dy) <= 3.5 * 3   # the blade only
    return best


def test_standin_floor_all_27_pieces_on_8_slabs_and_the_honest_answer_for_7():
    bench = standin_floor()
    assert (len(bench["slabs"]), len(bench["pieces"])) == (8, 27)
    assert sum(1 for p in bench["pieces"] if p.get("vein_locked")) == 12

    best = _floor_checks(bench, 27, 8)
    row = figures_row("ours, 8 slabs offered", best)
    assert (row["pieces"], row["not_placed"]) == (27, 0)
    assert row["slabs"] <= 8

    # One slab fewer: in this made-up job it is possible...
    seven = figures_row("ours, 7 slabs offered", _floor_checks(bench, 27, 7))
    assert (seven["pieces"], seven["not_placed"], seven["slabs"]) == (27, 0, 7)
    # ... and six is not, and the engine says so instead of forcing it.
    six = _floor_checks(bench, 27, 6)
    assert len(six["unplaced"]) == 3
    assert all("no room left" in u["reason"].lower() or "larger" in u["reason"].lower()
               for u in six["unplaced"])


def test_standin_floor_original_is_readable_by_check():
    data = _check(standin_floor())
    assert data["check"]["passed"] is True, data["check"]["errors"]
    row = figures_row("original", data["plan"])
    assert (row["pieces"], row["slabs"]) == (27, 8)
    assert len(data["moved_pieces"]) == 17


def test_real_floor_benchmark():
    bench = load_real(FLOOR_FILE)
    if bench is None:
        pytest.skip(f"{FLOOR_FILE.name} is not in the repo yet")
    n = len(bench["slabs"])
    best = _floor_checks(bench, len(bench["pieces"]), n, LIFT)
    assert best["figures"]["pieces_placed"] == 27 and not best["unplaced"], best["unplaced"]
    assert best["figures"]["run_out_clashes"] == 0
    assert best["figures"]["slabs_used"] == 7 and best["match_vein"]
    # Nothing unfinished is moved: a narrow strip could not be.
    assert best["figures"]["parts_moved_aside"] == 0
    _stops_are_listed(best)
    # Every line over 3200 mm is split in parts with a stone move.
    f = best["figures"]
    cuts = [c for s in best["slabs"] for c in s["cuts"]]
    over = [c for c in cuts if c["machine_length_mm"] > 3200.01]
    assert len(over) == f["cuts_over_machine_limit"]
    assert all(c["parts"] and c["stone_moves"] >= 1 for c in over)
    assert f["stone_moves"] == sum(c["stone_moves"] for c in cuts)
    # The plan as drawn can be cut with lifting: two slabs used to come
    # back with wrongly described cuts.
    data = _check(bench, LIFT)
    assert data["check"]["passed"] is True, data["check"]["errors"]
    # One slab fewer is tried and reported, never asserted either way.
    fewer = _floor_checks(bench, len(bench["pieces"]), n - 1, LIFT)
    print(f"\nfloor with {n - 1} slabs: {len(fewer['unplaced'])} piece(s) not placed")


# ---------------------------------------------------------------------------
# The real files, with a stone the vacuum can hold and one it cannot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("vacuum", ["yes", "no"])
@pytest.mark.parametrize("path, locked", [(WALL_FILE, False), (FLOOR_FILE, True)])
def test_real_files_with_and_without_the_vacuum(path, locked, vacuum):
    bench = load_real(path)
    if bench is None:
        pytest.skip(f"{path.name} is not in the repo")
    body = without_positions(bench, keep_locked=locked)
    for s in body["slabs"]:
        s["vacuum_ok"] = vacuum
    options = _plan(body, LIFT)
    _things_are_moved_as_allowed(options, vacuum)
    best = options[0]
    f = best["figures"]
    assert f["run_out_clashes"] == 0
    assert f["slabs_used"] == (18 if path == WALL_FILE else 7)
    # A plan without any lifting or hand work is always there as well.
    assert any(not o["lifting"] and not o["two_stage"] for o in options)
    if vacuum == "yes":
        assert best["unplaced"] == [] and f["hand_cuts"] == 0
        by_hand = {q["piece"] for s in best["slabs"] for st in s["lifting_steps"]
                   for q in st["lifted"] if q["how"] == "by_hand"}
        assert f["parts_moved_aside"] == 0 and len(by_hand) == f["pieces_lifted_by_hand"]
    else:
        assert best["two_stage"] and f["hand_cuts"] <= (7 if path == WALL_FILE else 6)
        for s in best["slabs"]:
            assert not (s["hand_cuts"] and s["lifting_steps"])
            assert all(h["extra_mm"] == 50 for h in s["hand_cuts"])

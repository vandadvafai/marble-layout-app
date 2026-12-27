"""Regenerate the sample cut-plan jobs under ``examples/cut_plans``.

    python scripts/make_cut_plan_examples.py

Each job folder gets: ``request.json`` (what AVANDAD OS would send),
``response.json`` (what the engine answers) and, for the first option,
one DXF + one PNG per slab and ``cut_table.csv``. Every serial, id and
size is made up. The drawings say DRAFT: nobody has approved them.

``6_lifting_and_stone_move`` shows stops for lifting and a cut that is
too long for the machine. The job ``5_hand_drawn_plan_check``, is a plan drawn by hand
(pieces touching, no cuts) sent to ``/check``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from placement_engine.cutting import service  # noqa: E402
from placement_engine.cutting.plan_export import export_files  # noqa: E402
from placement_engine.cutting.plan_models import (  # noqa: E402
    CutPlanCheckRequest,
    CutPlanRequest,
)

OUT = ROOT / "examples" / "cut_plans"

JOBS: dict[str, dict] = {
    "1_simple": {
        "slabs": [{
            "slab_id": "os-slab-1001", "serial": "DEMO-0001-01",
            "length_cm": 300, "width_cm": 200, "thickness_cm": 2,
            "ownership": "company", "material": "marble", "finish": "polished",
            "status": "ok_to_cut",
        }],
        "pieces": [
            {"code": "ST-01", "quantity": 4, "length_cm": 100, "width_cm": 50},
            {"code": "RS-02", "quantity": 2, "length_cm": 120, "width_cm": 30},
        ],
    },
    "2_with_defects": {
        "slabs": [{
            "slab_id": "os-slab-2001", "serial": "DEMO-0002-07",
            "length_cm": 320, "width_cm": 180, "thickness_cm": 3,
            "ownership": "customer", "material": "granite", "finish": "honed",
            "status": "checked_ok",
            "defects": [
                # Blue: broken, never under a piece.
                {"id": "def-1", "type": "blue",
                 "x": 0.05, "y": 0.70, "length_cm": 40, "width_cm": 25},
                # Resin with a measured size: allowed, with a warning.
                {"id": "def-2", "type": "resin",
                 "x": 0.60, "y": 0.10, "length_cm": 30, "width_cm": 30},
                # A resin sticker: a point, damage size not known.
                {"id": "def-3", "type": "resin", "x": 0.30, "y": 0.85},
                # "ask": keep off it if possible, otherwise use it and
                # mark the piece as needing approval.
                {"id": "def-5", "type": "vein mark", "action": "ask",
                 "x": 0.45, "y": 0.50, "length_cm": 12, "width_cm": 12},
                # A broken corner, as a polygon (bottom right).
                {"id": "def-6", "type": "blue",
                 "polygon": [[0.90, 1.0], [1.0, 1.0], [1.0, 0.80]]},
                # No position at all: reported, never guessed.
                {"id": "def-4", "type": "blue"},
            ],
        }],
        "pieces": [
            {"code": "CT-10", "quantity": 2, "length_cm": 150, "width_cm": 60},
            {"code": "BS-11", "quantity": 2, "length_cm": 150, "width_cm": 8},
            {"code": "L-12", "quantity": 1, "length_cm": 120, "width_cm": 80,
             "outline": [[0, 0], [120, 0], [120, 40], [50, 40], [50, 80], [0, 80]]},
        ],
    },
    "3_piece_does_not_fit": {
        "slabs": [
            {"slab_id": "os-slab-3001", "serial": "DEMO-0003-02",
             "length_cm": 280, "width_cm": 160, "ownership": "company",
             "material": "quartzite", "status": "ok_to_cut"},
            {"slab_id": "os-slab-3002", "serial": "",
             "length_cm": 150, "width_cm": 90, "ownership": "company",
             "material": "quartzite", "status": "ok_to_cut"},
        ],
        "pieces": [
            {"code": "FL-20", "quantity": 3, "length_cm": 120, "width_cm": 60},
            {"code": "FL-21", "quantity": 1, "length_cm": 200, "width_cm": 100,
             "slab_id": "os-slab-3002"},
            {"code": "FL-22", "quantity": 1, "length_cm": 350, "width_cm": 60},
            {"code": "FL-23", "quantity": 1, "length_cm": 140, "width_cm": 80,
             "slab_id": "os-slab-3002", "can_rotate": False},
        ],
    },
    "4_vein_locked_and_stone_outline": {
        "pattern": "vein_matched",
        "slabs": [
            {"slab_id": "os-slab-4001", "serial": "DEMO-0004-01",
             "length_cm": 300, "width_cm": 200, "thickness_cm": 2,
             "ownership": "company", "material": "marble", "finish": "polished",
             "status": "cracked_ok", "slab_group": "vein-A", "plus_mark": True,
             # The real stone edge, in mm from the usable rectangle's
             # bottom-left corner: it reaches past the usable rectangle.
             "outline_mm": [[-25, -10], [1500, -18], [3045, -8], [3038, 1000],
                            [3050, 2012], [1500, 2020], [-15, 2010], [-30, 1000]],
             "defects": [
                 {"id": "def-41", "type": "blue",
                  "x": 0.02, "y": 0.02, "length_cm": 20, "width_cm": 15},
                 {"id": "def-42", "type": "resin", "x": 0.10, "y": 0.85},
             ]},
            {"slab_id": "os-slab-4002", "serial": "DEMO-0004-02",
             "length_cm": 300, "width_cm": 200, "ownership": "company",
             "material": "marble", "status": "ok_to_cut", "slab_group": "vein-A"},
            {"slab_id": "os-slab-4003", "serial": "DEMO-0004-03",
             "length_cm": 300, "width_cm": 200, "ownership": "company",
             "material": "marble", "status": "not_cleared", "slab_group": "vein-A"},
        ],
        "pieces": [
            # Vein-locked: these keep their slab, position and rotation.
            {"code": "V-01", "length_cm": 120, "width_cm": 80,
             "outline": [[0, 0], [120, 0], [120, 40], [50, 40], [50, 80], [0, 80]],
             "slab_id": "os-slab-4001", "vein_locked": True,
             "x_mm": 100, "y_mm": 100, "rotation_deg": 0},
            {"code": "V-02", "length_cm": 150, "width_cm": 50,
             "slab_id": "os-slab-4001", "vein_locked": True,
             "x_mm": 1400, "y_mm": 1500, "rotation_deg": 0},
            # The engine places the rest in the space that is left.
            {"code": "FL-41", "length_cm": 304, "width_cm": 45,
             "required_group": "vein-A", "can_rotate": False},
            {"code": "FL-42", "quantity": 3, "length_cm": 60, "width_cm": 40,
             "required_group": "vein-A"},
        ],
    },
    "6_lifting_and_stone_move": {
        "slabs": [
            {"slab_id": "os-slab-6001", "serial": "DEMO-0006-01",
             "length_cm": 302, "width_cm": 80, "ownership": "company",
             "material": "granite", "dense": True, "status": "ok_to_cut"},
            # 330 cm long: over the 3200 mm the saw cuts in one go.
            {"slab_id": "os-slab-6002", "serial": "DEMO-0006-02",
             "length_cm": 330, "width_cm": 100, "ownership": "company",
             "material": "granite", "dense": True, "status": "ok_to_cut"},
        ],
        "pieces": [
            # Three different heights that only fit side by side.
            {"code": "LF-61", "length_cm": 100, "width_cm": 50,
             "slab_id": "os-slab-6001", "can_rotate": False},
            {"code": "LF-62", "length_cm": 100, "width_cm": 62,
             "slab_id": "os-slab-6001", "can_rotate": False},
            {"code": "LF-63", "length_cm": 100, "width_cm": 74,
             "slab_id": "os-slab-6001", "can_rotate": False},
            {"code": "LG-64", "quantity": 2, "length_cm": 164.8, "width_cm": 60,
             "slab_id": "os-slab-6002"},
        ],
        "rules": {"pieces_can_be_moved_between_cuts": True},
    },
}


# A plan as a designer draws it: pieces touching, no blade gap, no cuts,
# no instance numbers. Sent to /check.
HAND_DRAWN = {
    "slabs": [
        {"slab_id": "os-slab-5001", "serial": "DEMO-0005-01",
         "length_cm": 300, "width_cm": 200, "ownership": "company",
         "material": "marble", "status": "ok_to_cut"},
        {"slab_id": "os-slab-5002", "serial": "DEMO-0005-02",
         "length_cm": 300, "width_cm": 200, "ownership": "company",
         "material": "marble", "status": "ok_to_cut", "size_confirmed": False},
    ],
    "pieces": [
        {"code": "W-51", "quantity": 6, "length_cm": 100, "width_cm": 50},
        {"code": "N-52", "quantity": 4, "length_cm": 140, "width_cm": 90},
    ],
    "plan": {"slabs": [
        {"slab_id": "os-slab-5001", "pieces": [
            {"code": "W-51", "x_mm": x * 1000, "y_mm": y * 500}
            for y in range(2) for x in range(3)]},
        {"slab_id": "os-slab-5002", "pieces": [
            {"code": "N-52", "x_mm": x * 1400, "y_mm": y * 900}
            for y in range(2) for x in range(2)]},
    ]},
}


def hand_drawn() -> None:
    name = "5_hand_drawn_plan_check"
    folder = OUT / name
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    response = service.check(CutPlanCheckRequest.model_validate(HAND_DRAWN))
    (folder / "request.json").write_text(
        json.dumps(HAND_DRAWN, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (folder / "response.json").write_text(
        json.dumps(response.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    assert response.check.passed and not response.approved, name
    for filename, content in export_files(response.plan, response.rules_used):
        (folder / filename).write_bytes(content)
    print(
        f"{name}: check passed = {response.check.passed}; "
        f"{len(response.moved_pieces)} piece(s) moved apart for the blade; "
        f"{len(response.check.warnings)} warning line(s)"
    )
    for line in response.check.summary:
        print(f"    {line}")


def main() -> None:
    for name, body in JOBS.items():
        folder = OUT / name
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.iterdir():
            old.unlink()
        request = CutPlanRequest.model_validate(body)
        response = service.plan(request)
        (folder / "request.json").write_text(
            json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (folder / "response.json").write_text(
            json.dumps(response.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8")
        # Export the first option, or the one that needs approval when
        # the job has one (to show the approval flags).
        option = next(
            (o for o in response.options if o.objective == "with_approval"),
            response.options[0],
        )
        assert all(o.check and o.check.passed for o in response.options), name
        assert not any(o.approved for o in response.options), name
        for filename, content in export_files(option, response.rules_used):
            (folder / filename).write_bytes(content)
        fig = option.figures
        print(
            f"{name}: {len(response.options)} option(s); first = {option.objective}: "
            f"{fig.pieces_placed} placed, {fig.pieces_not_placed} not placed, "
            f"waste {fig.waste_pct}%, {fig.cuts} cuts "
            f"({fig.shared_cuts} shared, {fig.cuts_stopping_inside} stop inside), "
            f"{fig.run_out_clashes} run-out clash(es), "
            f"{fig.pieces_outside_usable} outside the usable area, "
            f"{fig.pieces_needing_approval} need approval"
        )
        for u in option.unplaced:
            print(f"    not placed {u.code}#{u.instance}: {u.reason}")
    hand_drawn()


if __name__ == "__main__":
    main()

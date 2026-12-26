"""Regenerate the sample cut-plan jobs under ``examples/cut_plans``.

    python scripts/make_cut_plan_examples.py

Each job folder gets: ``request.json`` (what AVANDAD OS would send),
``response.json`` (what the engine answers) and, for the first option,
one DXF + one PNG per slab and ``cut_table.csv``. Every serial, id and
size is made up.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from placement_engine.cutting import service  # noqa: E402
from placement_engine.cutting.plan_export import export_files  # noqa: E402
from placement_engine.cutting.plan_models import CutPlanRequest  # noqa: E402

OUT = ROOT / "examples" / "cut_plans"

JOBS: dict[str, dict] = {
    "1_simple": {
        "slabs": [{
            "slab_id": "os-slab-1001", "serial": "DEMO-0001-01",
            "length_cm": 300, "width_cm": 200, "thickness_cm": 2,
            "ownership": "company", "material": "marble", "finish": "polished",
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
            "defects": [
                {"id": "def-1", "type": "crack", "action": "avoid",
                 "x": 0.05, "y": 0.70, "length_cm": 40, "width_cm": 25},
                {"id": "def-2", "type": "colour patch", "action": "show",
                 "x": 0.60, "y": 0.10, "length_cm": 30, "width_cm": 30},
                {"id": "def-3", "type": "chip", "action": "avoid"},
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
             "material": "quartzite"},
            {"slab_id": "os-slab-3002", "serial": "",
             "length_cm": 150, "width_cm": 90, "ownership": "company",
             "material": "quartzite"},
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
}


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
        option = response.options[0]
        assert option.check and option.check.passed, name
        for filename, content in export_files(option, response.rules_used):
            (folder / filename).write_bytes(content)
        fig = option.figures
        print(
            f"{name}: {len(response.options)} option(s); first = {option.objective}: "
            f"{fig.pieces_placed} placed, {fig.pieces_not_placed} not placed, "
            f"waste {fig.waste_pct}%, {fig.cuts} cuts "
            f"({fig.shared_cuts} shared, {fig.cuts_stopping_inside} stop inside)"
        )
        for u in option.unplaced:
            print(f"    not placed {u.code}#{u.instance}: {u.reason}")


if __name__ == "__main__":
    main()

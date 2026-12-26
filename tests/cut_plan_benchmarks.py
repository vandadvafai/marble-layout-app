"""Benchmark jobs for the cut-plan engine.

Two kinds:

* the REAL benchmarks, ``tests/fixtures/benchmark_wall_plan.json`` and
  ``benchmark_floor_plan.json``. They are read when the files exist and
  skipped otherwise;
* made-up STAND-INS of the same size and kind (a wall of 60 pieces on
  18 slabs in groups, a floor of 27 pieces on 8 slabs with vein-locked
  pieces), built here from fixed numbers. Every id is invented. They
  prove the mechanics; they say nothing about the real projects.

A benchmark is a dict in the engine's own request format::

    {"notes": [...], "slabs": [...], "pieces": [...], "pattern": "...",
     "plan": {"slabs": [{"slab_id": ..., "pieces": [{"code", "x_mm",
              "y_mm", "rotation_deg"}]}]}}

``plan`` is the plan as the designer drew it: pieces touching, no blade
gap, no cuts.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

FIXTURES = Path(__file__).parent / "fixtures"
WALL_FILE = FIXTURES / "benchmark_wall_plan.json"
FLOOR_FILE = FIXTURES / "benchmark_floor_plan.json"


def load_real(path: Path) -> Optional[dict[str, Any]]:
    """The real benchmark, or ``None`` when the file is not there."""
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = [k for k in ("slabs", "pieces") if k not in data]
    if missing:
        raise ValueError(
            f"{path.name}: expected the engine's request format (slabs, "
            f"pieces, optional plan and notes); missing {missing}. Read the "
            "notes in the file and adapt tests/cut_plan_benchmarks.py."
        )
    return data


# ---------------------------------------------------------------------------
# Stand-in wall: 60 pieces on 18 slabs, in 6 groups of 3 slabs
# ---------------------------------------------------------------------------

# Slack the drawn layout leaves along each side of a slab, in mm. Between
# 60 and 100: enough for a 60 mm blade run-out, not for 100 mm.
_WALL_SLACK = 80.0


def standin_wall() -> dict[str, Any]:
    slabs, pieces, drawn = [], [], []
    for i in range(18):
        sid = f"WALL-{i + 1:02d}"
        g = i // 3                      # six groups of three slabs
        group = f"G{g + 1}"
        length = 3000.0 + 50.0 * (g % 4)
        width = 1800.0 + 40.0 * (g % 3)
        slabs.append({
            "slab_id": sid, "serial": f"MADE-UP-W{i + 1:02d}",
            "length_cm": length / 10, "width_cm": width / 10,
            "status": "ok_to_cut", "slab_group": group, "material": "marble",
        })
        # Two rows, drawn touching. Twelve slabs carry 3 pieces, six carry 4.
        h1 = 800.0 + 20.0 * (g % 5)
        h2 = width - _WALL_SLACK - h1
        a1 = 1300.0 + 30.0 * (g % 4)
        rows = [[(a1, h1), (length - _WALL_SLACK - a1, h1)]]
        if i % 3 == 0:
            rows.append([(a1 + 100.0, h2), (length - _WALL_SLACK - a1 - 100.0, h2)])
        else:
            rows.append([(length - _WALL_SLACK - 100.0 * (i % 3), h2)])
        on_slab = []
        y = 0.0
        for r, row in enumerate(rows):
            x = 0.0
            for c, (pl, pw) in enumerate(row):
                code = f"WP-{i + 1:02d}{'AB'[r]}{c + 1}"
                pieces.append({
                    "code": code, "length_cm": pl / 10, "width_cm": pw / 10,
                    "required_group": group, "can_rotate": False,
                })
                on_slab.append({"code": code, "x_mm": x, "y_mm": y})
                x += pl
            y += row[0][1]
        drawn.append({"slab_id": sid, "pieces": on_slab})
    return {
        "notes": [
            "MADE-UP stand-in for the wall benchmark: 60 pieces, 18 slabs, "
            "6 groups, no rotation. Not a real project.",
        ],
        "slabs": slabs, "pieces": pieces, "pattern": "random",
        "plan": {"slabs": drawn},
    }


# ---------------------------------------------------------------------------
# Stand-in floor: 27 pieces on 8 slabs, 12 of them vein-locked
# ---------------------------------------------------------------------------


def standin_floor() -> dict[str, Any]:
    slabs = [{
        "slab_id": f"FLOOR-{i + 1}", "serial": f"MADE-UP-F{i + 1}",
        "length_cm": 300.0, "width_cm": 190.0, "status": "ok_to_cut",
        "material": "marble",
    } for i in range(8)]
    pieces, drawn = [], []
    # Three slabs carry four vein-locked pieces each, drawn touching.
    for i in range(3):
        sid = f"FLOOR-{i + 1}"
        on_slab = []
        for n, (x, y) in enumerate(((0, 0), (1400, 0), (0, 900), (1400, 900))):
            code = f"FL-{i + 1}{n + 1}"
            pieces.append({
                "code": code, "length_cm": 140.0, "width_cm": 90.0,
                "slab_id": sid, "vein_locked": True,
                "x_mm": float(x), "y_mm": float(y), "rotation_deg": 0,
            })
            on_slab.append({"code": code, "x_mm": float(x), "y_mm": float(y)})
        drawn.append({"slab_id": sid, "pieces": on_slab})
    # Fifteen free pieces; the designer spread them over the other five
    # slabs, three to a slab.
    free = [(1450.0, 900.0)] * 9 + [(1450.0, 880.0)] * 6
    for n, (pl, pw) in enumerate(free):
        code = f"FF-{n + 1:02d}"
        pieces.append({"code": code, "length_cm": pl / 10, "width_cm": pw / 10})
        slab_no, k = 4 + n // 3, n % 3
        x, y = ((0.0, 0.0), (1450.0, 0.0), (0.0, 900.0))[k]
        if k == 0:
            drawn.append({"slab_id": f"FLOOR-{slab_no}", "pieces": []})
        drawn[-1]["pieces"].append({"code": code, "x_mm": x, "y_mm": y})
    return {
        "notes": [
            "MADE-UP stand-in for the floor benchmark: 27 pieces, 8 slabs, "
            "12 vein-locked. Not a real project.",
        ],
        "slabs": slabs, "pieces": pieces, "pattern": "vein_matched",
        "plan": {"slabs": drawn},
    }


# ---------------------------------------------------------------------------
# Working with a benchmark
# ---------------------------------------------------------------------------


def without_positions(bench: dict[str, Any], keep_locked: bool = True) -> dict[str, Any]:
    """The planning request: the original positions removed. Vein-locked
    pieces keep theirs when ``keep_locked``."""
    pieces = []
    for p in bench["pieces"]:
        p = dict(p)
        if not (keep_locked and p.get("vein_locked")):
            for name in ("x_mm", "y_mm", "rotation_deg", "vein_locked"):
                p.pop(name, None)
        pieces.append(p)
    body = {"slabs": bench["slabs"], "pieces": pieces}
    if "pattern" in bench:
        body["pattern"] = bench["pattern"]
    return body


def figures_row(name: str, plan: dict[str, Any]) -> dict[str, Any]:
    """One row of the comparison table, from a plan as the API returns it."""
    slabs = [s for s in plan["slabs"] if s["pieces"]]
    area = sum(s["length_mm"] * s["width_mm"] for s in slabs) / 1e6
    used = sum(s["used_area_m2"] for s in slabs)
    return {
        "plan": name,
        "pieces": sum(len(s["pieces"]) for s in slabs),
        "not_placed": len(plan.get("unplaced", [])),
        "slabs": len(slabs),
        "used_pct": round(100.0 * used / area, 1) if area else 0.0,
        "clashes": sum(s["run_out_clashes"] for s in slabs),
        "outside_usable": sum(s["pieces_outside_usable"] for s in slabs),
        "need_approval": sum(
            1 for s in slabs for p in s["pieces"] if p["needs_approval"]
        ),
        "check_passed": (plan.get("check") or {}).get("passed"),
    }


def table(rows: list[dict[str, Any]]) -> str:
    cols = ["plan", "pieces", "not_placed", "slabs", "used_pct", "clashes",
            "outside_usable", "need_approval", "check_passed"]
    widths = [max(len(c), *(len(str(r[c])) for r in rows)) for c in cols]
    lines = ["  ".join(c.ljust(w) for c, w in zip(cols, widths))]
    for r in rows:
        lines.append("  ".join(str(r[c]).ljust(w) for c, w in zip(cols, widths)))
    return "\n".join(lines)

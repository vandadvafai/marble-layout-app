# Cut-plan engine contract (v1)

This is the agreement between **AVANDAD OS** and the **marble layout engine**
for cut plans. Plain language first, one full example at the end.

## What the engine does

The OS sends **slabs** and **pieces**. The engine answers with up to three
**suggested cut plans**. The designer picks one in the OS, may move pieces by
hand, and sends the result back to be **checked** and **exported**.

The engine **stores nothing**. Every call carries everything it needs: no
session, no files kept, no Excel, no "active inventory". Two calls at the same
time cannot affect each other. Floor projects only.

| Call | You send | You get |
|---|---|---|
| `POST /api/v1/cut-plans` | slabs, pieces, optional rule changes | up to 3 different, already-checked options |
| `POST /api/v1/cut-plans/check` | slabs, pieces, one plan (possibly edited by hand) | pass / fail with reasons, and the plan with its cuts |
| `POST /api/v1/cut-plans/dxf` | slabs, pieces, one plan (or just an objective) | a ZIP: one DXF per slab, `cut_table.csv`, one PNG per slab |

## Units — read this once

| | What the OS sends (input) | What the engine returns (output) |
|---|---|---|
| Lengths | **centimetres** (`length_cm`, `width_cm`, `thickness_cm`) | **millimetres** (`..._mm`) |
| Origin | defects: fractions 0-1 from the slab's **top-left** corner | **bottom-left** corner of the slab |
| Axes | `x` to the right along the length, `y` **down** | `x` to the right along the length, `y` **up** |

The conversion happens in exactly one file, `placement_engine/cutting/units.py`.

- A defect's `x`, `y` are the **top-left corner of the defect box**; `length_cm`
  runs to the right and `width_cm` runs downwards.
- A piece `outline` is a list of `[x, y]` points in cm from the piece's own
  top-left corner, `y` down, inside its `length_cm` x `width_cm` box.
- In the answer, a piece's `x_mm`, `y_mm` is its **bottom-left corner** and
  `length_mm` / `width_mm` are its size along x / y **as placed** (already
  swapped if `rotation_deg` is 90, which means turned anticlockwise).
- A cut's `start_mm` / `end_mm` are the **centre line of the blade**.

## Slabs

| Field | Meaning |
|---|---|
| `slab_id` | The OS record id. **The only identity.** Must be unique in a request. |
| `serial` | For labels only. May be empty or repeated. |
| `length_cm`, `width_cm`, `thickness_cm` | Size. Taken as the **usable** size (edge trim is 0). |
| `ownership` | `company` or `customer` — decides what happens to offcuts. |
| `material` | `marble`, `granite`, `quartzite` or `other` — decides the minimum piece width warning. |
| `finish` | Free text, passed through. |
| `defects` | `id`, `type`, `action` (`avoid` or `show`), `x`, `y`, `length_cm`, `width_cm`. |

No piece is ever placed over a defect marked **avoid**. A defect marked **show**
only adds a warning. A defect with no position or no size is **not guessed**: it
is ignored for planning and listed under `warnings`.

## Pieces

| Field | Meaning |
|---|---|
| `code` | Kept **exactly** as sent — never trimmed or reformatted. Identical pieces share a code. |
| `quantity` | How many. Each physical piece gets its own `instance` number (1, 2, 3 ...) in the answer. |
| `length_cm`, `width_cm` | Size of the piece (its bounding rectangle if it has an outline). |
| `outline` | Optional real shape. |
| `has_curved_edges` | Optional. Marks the piece for the waterjet. |
| `slab_id` | Optional. If given, the piece **stays on that slab** and is never moved silently. If left out, it may go on any slab in the request. |
| `can_rotate` | `false` forbids the 90-degree turn for this piece. |

Non-rectangular pieces are nested by their bounding rectangle and keep their real
outline. An inside corner is flagged `inside_corner` + `hand_finish` (the saw
stops 70 mm before the corner, the rest is cut by hand); a curved edge is flagged
`waterjet`. Neither blocks a plan. **The outline is not checked for
manufacturability** — the answer says so on the piece.

A piece that does not fit is **never dropped and never shrunk**. It comes back
under `unplaced` with a plain reason.

## Cutting rules

All factory numbers live in one validated model
(`placement_engine/cutting/rules.py`). Each rule has a `value`, a `unit`, a
`kind` (`never_break` = a plan that breaks it is rejected, `prefer` = warning
only) and a `status` (`confirmed` or `unconfirmed`). A request may change any
value under `rules`, either as a bare value (`"blade_width_mm": 3.25`) or as
`{"value": ..., "kind": ..., "status": ...}`. The answer always returns the
exact rules used (`rules_used`), the unconfirmed ones (`unconfirmed_rules`) and
the ones switched off (`rules_not_checked`). A value of `null` means **not
checked**.

| Rule | Default | Kind | Status |
|---|---|---|---|
| `edge_trim_mm` | 0 | never_break | confirmed |
| `blade_width_mm` | 3.5 (range 3.25-3.5) | never_break | confirmed |
| `run_out_mm` | 100 | never_break | unconfirmed |
| `pieces_can_be_moved_between_cuts` | false | never_break | unconfirmed |
| `allow_rotation_90` | true | never_break | unconfirmed |
| `min_piece_side_mm` | none | never_break | unconfirmed |
| `max_cut_length_mm` | none | never_break | unconfirmed |
| `inside_corner_stop_mm` | 70 | prefer | unconfirmed |
| `min_piece_width_by_material_mm` | granite 40, quartzite 70, marble/other none | prefer | unconfirmed |
| `long_piece_length_mm` / `long_piece_margin_mm` | 1000 / 50 (placeholder) | prefer | unconfirmed |
| `company_offcut_min_mm` | 1200 x 600 | never_break | confirmed |
| `customer_offcut_min_mm` | 200 | never_break | confirmed |
| `min_offcut_listed_mm` | 50 | prefer | unconfirmed |

How they are applied:

- **Blade.** Pieces that share one straight cut line are separated by the blade
  only. No gap is needed at the slab edge.
- **Run-out (the collision rule).** The blade may lift and stop inside the slab,
  but it runs on past the end of a cut. The strip one blade wide and
  `run_out_mm` long beyond **each end** of every cut that is not on the slab edge
  must not touch any piece. It may cross waste, another cut line or the slab
  edge. A cut that stops at an earlier cut line still collides with the piece on
  the other side, because pieces stay in place until the slab is finished. In
  practice: neighbours either line up exactly, or stand at least 100 mm clear.
- **Offcuts.** Company stone is `keep_as_stock` only if **both** sides are
  strictly over 1200 x 600, otherwise `sample`. Customer stone is
  `return_to_customer` only if the **short** side is strictly over 200,
  otherwise `discard`. Strips with a short side under 50 mm count as waste but
  are not listed.
- **Width warnings.** A piece narrower than its material's minimum gets a
  warning. So does a piece over 1000 mm long that is within 50 mm of that
  minimum (long narrow pieces break). Both are placeholders.

## What comes back

`options` holds 1 to 3 **different** plans. Each has an `objective`:

- `least_waste` — least stone lost (not a piece and not a reusable offcut);
- `largest_offcut` — the biggest single leftover rectangle;
- `fewest_cuts` — fewest cuts, then fewest cuts that stop inside the slab.

Duplicates are removed: if one plan is the best for several objectives, it is
returned once and the others are listed in `also_best_for`. The same request
always gives the same answer.

Each option carries:

- `figures` — pieces placed / not placed, slabs used, used area, waste %,
  largest offcut, number of cuts, **shared cuts** and **cuts that stop inside
  the slab**;
- `slabs` — for each slab used: `pieces` (position, size, rotation, flags,
  warnings), `cuts` in cutting order (start, end, length, `edge_to_edge`,
  `stops_inside_slab`, `shared`, which pieces it `serves`), `offcuts`
  (with their classification), `defects`, `used_area_m2`, `waste_pct`;
- `unplaced` — pieces that did not fit, each with a `reason`;
- `unused_slab_ids`;
- `check` — the independent checker's report. Only options with
  `"passed": true` are ever returned.

## The independent check

A separate checker (`placement_engine/cutting/checker.py`) shares no code with
the planner. It re-measures the finished plan and verifies that: every piece is
inside the usable slab; sizes are unchanged; nothing overlaps; neighbours are at
least a blade apart; no `avoid` defect is touched; pinned pieces are on their
slab; every piece is placed exactly once or reported; every piece side has a cut
along it; no cut goes through a piece; **the run-out strip of every cut is
clear**; cuts marked edge-to-edge really are; offcuts are real and correctly
classified; and the figures match the geometry.

**Hand-edited plans** go through the same checker: send the option back to
`/check` with the changed piece positions. Set `"recompute_cuts": true` (or
leave the cuts out) and the engine works the cuts, offcuts and figures out again
from the positions and returns them with the verdict.

## Exports

`/dxf` refuses (HTTP 409, naming the slab and the pieces) unless the plan
passes the check. Otherwise the ZIP contains, per slab, one DXF with the slab
drawn **once** with all its pieces — on the factory's existing layers
`SLAB_BOUNDARY`, `SLAB_USABLE_AREA`, `CUT_PIECES`, `DIMENSIONS`, `LABELS`, plus
`CUT_LINES`, `DEFECTS` and `OFFCUTS` for the new content — and a PNG preview.
`cut_table.csv` lists every piece (slab, code, instance, length, width, x, y,
rotation, shape, flags) for the operator who types rectangles in by hand.

## Errors

| Status | Meaning |
|---|---|
| 422 | The request is not valid: unknown field, unknown rule name, zero size, duplicate `slab_id` ... |
| 409 | `/dxf` only: the plan did not pass the check. `detail.message` names the slab and pieces. |

## One full example

A 300 x 200 cm company marble slab with one crack to avoid; two identical
100 x 50 cm pieces that may go anywhere, and one 120 x 30 cm piece pinned to
the slab that must not be turned. `max_options` is 1 here to keep the answer
short. More samples, with drawings: `examples/cut_plans/`.

### Request — `POST /api/v1/cut-plans`

```json
{
  "contract_version": "1",
  "slabs": [
    {
      "slab_id": "os-slab-1001",
      "serial": "DEMO-0001-01",
      "length_cm": 300,
      "width_cm": 200,
      "thickness_cm": 2,
      "ownership": "company",
      "material": "marble",
      "finish": "polished",
      "defects": [
        {
          "id": "def-1",
          "type": "crack",
          "action": "avoid",
          "x": 0.8,
          "y": 0.1,
          "length_cm": 20,
          "width_cm": 15
        }
      ]
    }
  ],
  "pieces": [
    {
      "code": "ST-01",
      "quantity": 2,
      "length_cm": 100,
      "width_cm": 50
    },
    {
      "code": "RS-02",
      "quantity": 1,
      "length_cm": 120,
      "width_cm": 30,
      "slab_id": "os-slab-1001",
      "can_rotate": false
    }
  ],
  "rules": {
    "run_out_mm": 100
  },
  "max_options": 1
}
```

### Response

Things to notice: the pinned piece `RS-02#1` is in the corner; the two `ST-01`
pieces are stacked exactly one blade (3.5 mm) apart and share cut 4; `ST-01#1`
starts 100 mm above `RS-02#1` because the two are not the same length, so the
blade needs its run-out; the big offcut is flagged `contains_defect` because the
crack lies in it.

```json
{
  "contract_version": "1",
  "engine_version": "0.1.38",
  "units": "mm, origin bottom-left of the slab, x along the slab length",
  "options": [
    {
      "objective": "least_waste",
      "also_best_for": [],
      "figures": {
        "pieces_placed": 3,
        "pieces_not_placed": 0,
        "slabs_used": 1,
        "used_area_m2": 1.36,
        "slab_area_m2": 6.0,
        "waste_pct": 77.33,
        "scrap_area_m2": 1.76,
        "largest_offcut_m2": 2.88,
        "cuts": 6,
        "shared_cuts": 2,
        "cuts_stopping_inside": 4,
        "total_cut_length_m": 9.9
      },
      "slabs": [
        {
          "slab_id": "os-slab-1001",
          "serial": "DEMO-0001-01",
          "length_mm": 3000.0,
          "width_mm": 2000.0,
          "ownership": "company",
          "material": "marble",
          "pieces": [
            {
              "code": "ST-01",
              "instance": 1,
              "x_mm": 0.0,
              "y_mm": 400.0,
              "length_mm": 1000.0,
              "width_mm": 500.0,
              "rotation_deg": 0,
              "outline_mm": null,
              "flags": [],
              "warnings": []
            },
            {
              "code": "ST-01",
              "instance": 2,
              "x_mm": 0.0,
              "y_mm": 903.5,
              "length_mm": 1000.0,
              "width_mm": 500.0,
              "rotation_deg": 0,
              "outline_mm": null,
              "flags": [],
              "warnings": []
            },
            {
              "code": "RS-02",
              "instance": 1,
              "x_mm": 0.0,
              "y_mm": 0.0,
              "length_mm": 1200.0,
              "width_mm": 300.0,
              "rotation_deg": 0,
              "outline_mm": null,
              "flags": [],
              "warnings": []
            }
          ],
          "cuts": [
            {
              "order": 1,
              "orientation": "horizontal",
              "start_mm": [0.0, 301.75],
              "end_mm": [3000.0, 301.75],
              "length_mm": 3000.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": true,
              "stops_inside_slab": false,
              "shared": false,
              "serves": [
                "RS-02#1"
              ]
            },
            {
              "order": 2,
              "orientation": "horizontal",
              "start_mm": [0.0, 398.25],
              "end_mm": [3000.0, 398.25],
              "length_mm": 3000.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": true,
              "stops_inside_slab": false,
              "shared": false,
              "serves": [
                "ST-01#1"
              ]
            },
            {
              "order": 3,
              "orientation": "vertical",
              "start_mm": [1001.75, 400.0],
              "end_mm": [1001.75, 2000.0],
              "length_mm": 1600.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": false,
              "stops_inside_slab": true,
              "shared": true,
              "serves": [
                "ST-01#1",
                "ST-01#2"
              ]
            },
            {
              "order": 4,
              "orientation": "horizontal",
              "start_mm": [0.0, 901.75],
              "end_mm": [1000.0, 901.75],
              "length_mm": 1000.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": false,
              "stops_inside_slab": true,
              "shared": true,
              "serves": [
                "ST-01#1",
                "ST-01#2"
              ]
            },
            {
              "order": 5,
              "orientation": "horizontal",
              "start_mm": [0.0, 1405.25],
              "end_mm": [1000.0, 1405.25],
              "length_mm": 1000.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": false,
              "stops_inside_slab": true,
              "shared": false,
              "serves": [
                "ST-01#2"
              ]
            },
            {
              "order": 6,
              "orientation": "vertical",
              "start_mm": [1201.75, 0.0],
              "end_mm": [1201.75, 300.0],
              "length_mm": 300.0,
              "blade_width_mm": 3.5,
              "edge_to_edge": false,
              "stops_inside_slab": true,
              "shared": false,
              "serves": [
                "RS-02#1"
              ]
            }
          ],
          "offcuts": [
            {
              "x_mm": 1200.0,
              "y_mm": 400.0,
              "length_mm": 1800.0,
              "width_mm": 1600.0,
              "area_m2": 2.88,
              "classification": "keep_as_stock",
              "contains_defect": true
            },
            {
              "x_mm": 0.0,
              "y_mm": 1407.0,
              "length_mm": 1000.0,
              "width_mm": 593.0,
              "area_m2": 0.593,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1203.5,
              "y_mm": 0.0,
              "length_mm": 1796.5,
              "width_mm": 300.0,
              "area_m2": 0.53895,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1203.5,
              "y_mm": 303.5,
              "length_mm": 1796.5,
              "width_mm": 93.0,
              "area_m2": 0.167074,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1003.5,
              "y_mm": 1407.0,
              "length_mm": 196.5,
              "width_mm": 593.0,
              "area_m2": 0.116525,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1003.5,
              "y_mm": 400.0,
              "length_mm": 196.5,
              "width_mm": 500.0,
              "area_m2": 0.09825,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1003.5,
              "y_mm": 903.5,
              "length_mm": 196.5,
              "width_mm": 500.0,
              "area_m2": 0.09825,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 0.0,
              "y_mm": 303.5,
              "length_mm": 1000.0,
              "width_mm": 93.0,
              "area_m2": 0.093,
              "classification": "sample",
              "contains_defect": false
            },
            {
              "x_mm": 1003.5,
              "y_mm": 303.5,
              "length_mm": 196.5,
              "width_mm": 93.0,
              "area_m2": 0.018274,
              "classification": "sample",
              "contains_defect": false
            }
          ],
          "defects": [
            {
              "id": "def-1",
              "type": "crack",
              "action": "avoid",
              "x_mm": 2400.0,
              "y_mm": 1650.0,
              "length_mm": 200.0,
              "width_mm": 150.0
            }
          ],
          "used_area_m2": 1.36,
          "waste_pct": 77.33,
          "shared_cuts": 2,
          "cuts_stopping_inside": 4,
          "warnings": []
        }
      ],
      "unplaced": [],
      "unused_slab_ids": [],
      "check": {
        "passed": true,
        "errors": [],
        "warnings": [],
        "checks_run": [
          "every_piece_once",
          "slab_assignment",
          "sizes_unchanged",
          "pieces_inside_slab",
          "no_overlap",
          "blade_gap",
          "avoid_defects",
          "cuts_cover_pieces",
          "cuts_clear_of_pieces",
          "run_out_clear",
          "edge_to_edge_claims",
          "offcuts",
          "figures"
        ],
        "not_checked": [
          "min_piece_side_mm",
          "max_cut_length_mm",
          "min_piece_width_by_material_mm.marble",
          "min_piece_width_by_material_mm.other",
          "manufacturability of non-rectangular outlines (inside corners, curves)"
        ]
      }
    }
  ],
  "rules_used": {
    "edge_trim_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "confirmed",
      "note": "Slab sizes sent by the OS are already the usable size.",
      "value": 0.0
    },
    "blade_width_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "confirmed",
      "note": "Pieces that share one straight cut line are separated by the blade only. Factory range 3.25-3.5 mm. No gap at the slab edge.",
      "value": 3.5
    },
    "run_out_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "The blade runs this far past the end of a cut. That strip, one blade wide, must not touch any piece. It may cross waste, a cut line or the slab edge.",
      "value": 100.0
    },
    "pieces_can_be_moved_between_cuts": {
      "unit": "yes/no",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "Pieces stay where they are until the whole slab is finished.",
      "value": false
    },
    "allow_rotation_90": {
      "unit": "yes/no",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "A piece can switch this off for itself with can_rotate: false.",
      "value": true
    },
    "min_piece_side_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "",
      "value": null
    },
    "max_cut_length_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "",
      "value": null
    },
    "inside_corner_stop_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "The saw stops this far before a 90-degree inside corner; the rest is cut by hand.",
      "value": 70.0
    },
    "min_piece_width_by_material_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "Narrower pieces get a warning. None = not set for that material.",
      "value": {
        "marble": null,
        "granite": 40.0,
        "quartzite": 70.0,
        "other": null
      }
    },
    "long_piece_length_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "Placeholder. Pieces longer than this get the narrow-piece check.",
      "value": 1000.0
    },
    "long_piece_margin_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "Placeholder. A long piece within this distance of its minimum width gets a warning, because long narrow pieces break.",
      "value": 50.0
    },
    "company_offcut_min_mm": {
      "unit": "mm x mm",
      "kind": "never_break",
      "status": "confirmed",
      "note": "Company stone is kept as stock only if BOTH sides are strictly over.",
      "value": [1200.0, 600.0]
    },
    "customer_offcut_min_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "confirmed",
      "note": "Customer stone is returned only if the SHORT side is strictly over.",
      "value": 200.0
    },
    "min_offcut_listed_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "Leftover strips with a short side below this are counted as waste but not listed one by one.",
      "value": 50.0
    }
  },
  "unconfirmed_rules": [
    "run_out_mm",
    "pieces_can_be_moved_between_cuts",
    "allow_rotation_90",
    "min_piece_side_mm",
    "max_cut_length_mm",
    "inside_corner_stop_mm",
    "min_piece_width_by_material_mm",
    "long_piece_length_mm",
    "long_piece_margin_mm",
    "min_offcut_listed_mm"
  ],
  "rules_not_checked": [
    "min_piece_side_mm",
    "max_cut_length_mm",
    "min_piece_width_by_material_mm.marble",
    "min_piece_width_by_material_mm.other"
  ],
  "warnings": [],
  "notes": [
    "Positions are the bottom-left corner of each piece, in mm from the slab's bottom-left corner; x runs along the slab length.",
    "Pieces with an outline are nested by their bounding rectangle. The outline is kept, but it was not checked for manufacturability.",
    "Cut start and end points are the centre line of the blade."
  ]
}
```

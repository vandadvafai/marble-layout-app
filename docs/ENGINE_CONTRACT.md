# Cut-plan engine contract (v2)

This is the agreement between **AVANDAD OS** and the **marble layout engine**
for cut plans. Plain language first, one full example at the end.

Version 2 adds: slab status, slab groups, patterns, the real stone outline,
going past the usable area with approval, blue / resin defects, vein-locked
pieces, real piece outlines, cut-whole pieces and the cutting tolerance. The
blade run-out is now a warning. **A slab sent without a status is not used**,
so a v1 request must add `status` to its slabs.

## What the engine does

The OS sends **slabs** and **pieces**. The engine answers with up to three
**suggested cut plans**. The designer picks one in the OS, may move pieces by
hand, and sends the result back to be **checked** and **exported**.

**Every result is a suggestion.** `approved` is always `false`, on the response
and on every option. The engine never marks a plan as approved, and if a plan
comes in marked approved the mark is removed. Approval happens in the OS.

The engine **stores nothing**. Every call carries everything it needs: no
session, no files kept, no Excel, no "active inventory". Two calls at the same
time cannot affect each other.

| Call | You send | You get |
|---|---|---|
| `POST /api/v1/cut-plans` | slabs, pieces, optional `pattern` and rule changes | up to 3 different, already-checked options |
| `POST /api/v1/cut-plans/check` | slabs, pieces, one plan (possibly edited by hand) | pass / fail with reasons and warnings, and the plan with its cuts |
| `POST /api/v1/cut-plans/dxf` | slabs, pieces, one plan (or just an objective) | a ZIP: one DXF per slab, `cut_table.csv`, one PNG per slab |

## Units — read this once

| | What the OS sends (input) | What the engine returns (output) |
|---|---|---|
| Lengths | **centimetres** (`length_cm`, `width_cm`, `thickness_cm`) | **millimetres** (`..._mm`) |
| Origin | defects: fractions 0-1 from the slab's **top-left** corner | **bottom-left** corner of the slab |
| Axes | `x` to the right along the length, `y` **down** | `x` to the right along the length, `y` **up** |

The conversion happens in exactly one file, `placement_engine/cutting/units.py`.

- A defect's `x`, `y` with a size are the **top-left corner of the defect box**;
  `length_cm` runs to the right and `width_cm` runs downwards. Without a size
  they are **the point the sticker marks**.
- A piece `outline` is a list of `[x, y]` points in cm from the piece's own
  top-left corner, `y` down, inside its `length_cm` x `width_cm` box. Curves are
  sent as short straight segments (set `has_curved_edges`).
- **Anything named `..._mm` in the input is already in engine units**: mm,
  origin bottom-left, `y` up. That is the slab's `outline_mm` and a vein-locked
  piece's `x_mm` / `y_mm`.
- In the answer, a piece's `x_mm`, `y_mm` is the **bottom-left corner** of its
  rectangle and `length_mm` / `width_mm` are its size along x / y **as placed**.
  `rotation_deg` is 0, 90, 180 or 270, anticlockwise (the engine itself only
  turns a piece by 90; 180 and 270 are for vein-locked pieces).
- A cut's `start_mm` / `end_mm` are the **centre line of the blade**.

## Slabs

| Field | Meaning |
|---|---|
| `slab_id` | The OS record id. **The only identity.** Must be unique in a request. |
| `serial` | For labels only. May be empty or repeated. |
| `length_cm`, `width_cm`, `thickness_cm` | Size of the **usable rectangle** (edge trim is 0). |
| `status` | `ok_to_cut`, `checked_ok`, `cracked_ok` or `not_cleared`. **A slab that is `not_cleared`, or has no status, is never used.** `cracked_ok` is used with a warning. |
| `slab_group` | Vein direction / pattern family, any text. See `required_group` on pieces. |
| `outline_mm` | Optional. The **real stone edge**: `[x, y]` points in mm from the usable rectangle's bottom-left corner, `y` up. The stone usually reaches past the usable rectangle, so values can be negative. |
| `plus_mark` | `true` adds a note to the slab. Nothing else. |
| `ownership` | `company` or `customer` — decides what happens to offcuts. |
| `material` | `marble`, `granite`, `quartzite` or `other` — decides the minimum piece width warning. |
| `finish` | Free text, passed through. |
| `defects` | `id`, `type`, optional `action`, `x`, `y`, optional `length_cm`, `width_cm`. |

### Defects

| `type` | Meaning | What the engine does |
|---|---|---|
| `blue` | Broken, cannot be fixed. | **No piece is ever placed over it.** (`action: show` is ignored, with a warning.) |
| `resin` | Black or white sticker: can be repaired. | A piece may lie over it; the slab and the check report carry a **warning**. Send `action: avoid` to keep pieces off it. |
| anything else | — | Follows `action`: `avoid` (the default) or `show`. |

A sticker marks a **point**. If the size of the damage is not sent, the engine
**says so and asks for it — it never guesses**: only the point itself is used
(no piece over a blue point; a warning for a piece over a resin point) and the
defect comes back with `size_known: false`. A defect with no position at all is
ignored for planning and listed under `warnings`.

Damaged areas come from the defects and from the stone outline, nothing else.

## Pieces

| Field | Meaning |
|---|---|
| `code` | Kept **exactly as given** — never trimmed or reformatted. Identical pieces share a code. |
| `quantity` | How many. Each physical piece gets its own `instance` number (1, 2, 3 ...) per code. |
| `length_cm`, `width_cm` | Size of the piece's rectangle. |
| `outline` | Optional real outline (notches, slanted edges, curves). |
| `has_curved_edges` | `true` if the outline has a curve. |
| `cut_whole` | `true`: reserve and saw out the **full rectangle**; the outline is shaped later. `false` (default): the piece is kept to its **real outline** and cut from the DXF. |
| `slab_id` | Optional. The piece **stays on that slab** — it is never moved silently. |
| `required_group` | Optional. The piece may only come from a slab whose `slab_group` is the same. Without it, any cleared slab will do. |
| `can_rotate` | `false` forbids the 90-degree turn for this piece. |
| `vein_locked` | `true`: the piece **keeps its slab, position and rotation**. Needs `slab_id`, `x_mm`, `y_mm` (bottom-left corner of its rectangle as placed), optionally `rotation_deg`, and a quantity of 1. |

- **Overlaps are measured on the real outline**, not the bounding rectangle: two
  L-shapes may sit inside each other's missing corner, as long as their
  outlines stay one blade apart. A `cut_whole` piece takes its whole rectangle.
- Flags on a placed piece say what it needs: `needs_dxf` (it has an outline and
  cannot be typed in as a rectangle), `hand_finish` (a 90-degree inside corner:
  the saw stops 70 mm short), `waterjet` (a curved edge), plus `inside_corner`,
  `cut_whole`, `vein_locked`, `outside_usable`, `needs_approval`.
- A piece kept to its outline has **no straight cuts in the cut list**; it is
  still in the way of everybody else's cuts. The run-out along its own edges
  and its manufacturability are **not checked**, and the answer says so.
- A piece the engine places itself is nested by its rectangle even when it has
  an outline. Only vein-locked pieces are placed outline-into-outline.
- A vein-locked piece that breaks a hard rule (off the stone, over a blue
  defect, overlapping another locked piece) is **reported as not placed with the
  reason. It is never moved.**

## Pattern

`pattern` is a setting of the whole job. Default `random`.

| `pattern` | Meaning |
|---|---|
| `random` | A piece without a `slab_id` may go on any cleared slab (of its group). |
| `fixed` | Every piece stays on the slab it names. A piece that names no slab is reported, not given one. |
| `vein_matched` | Pieces with `vein_locked: true` keep slab, position and rotation; the engine places the others in the space that is left. |
| `bookmatch` | **Not supported yet** — the call answers 422 with that message. |

Vein-locked pieces and slab pins are honoured under every pattern.

## Cutting rules

All rule numbers live in one model, `CuttingRules`. Each rule carries a value,
a unit, a kind (`never_break` = breaking it rejects a plan, `prefer` = breaking
it only warns) and a status (`confirmed` / `unconfirmed`). Any rule can be
overridden per request under `rules`, either as a bare value or as
`{"value": ..., "kind": ..., "status": ...}`. The answer returns the exact
rules used, lists the unconfirmed ones, and lists the rules that are "not set"
and therefore **not checked**.

| Rule | Default | Kind | Status |
|---|---|---|---|
| `edge_trim_mm` | 0 | never_break | confirmed |
| `blade_width_mm` | 3.5 | never_break | confirmed |
| `run_out_mm` | 100 | **prefer (warning)** | unconfirmed |
| `pieces_can_be_moved_between_cuts` | false | never_break | unconfirmed |
| `allow_rotation_90` | true | never_break | unconfirmed |
| `cutting_tolerance_mm` | 3 | prefer | unconfirmed |
| `max_outside_usable_mm` | not set | never_break | unconfirmed |
| `outside_usable_no_approval_mm` | 10 | prefer | unconfirmed |
| `min_piece_side_mm` | not set | never_break | unconfirmed |
| `max_cut_length_mm` | not set | never_break | unconfirmed |
| `inside_corner_stop_mm` | 70 | prefer | unconfirmed |
| `min_piece_width_by_material_mm` | granite 40, quartzite 70, others not set | prefer | unconfirmed |
| `long_piece_length_mm` / `long_piece_margin_mm` | 1000 / 50 (placeholder) | prefer | unconfirmed |
| `company_offcut_min_mm` | 1200 x 600 | never_break | confirmed |
| `customer_offcut_min_mm` | 200 | never_break | confirmed |
| `min_offcut_listed_mm` | 50 | prefer | unconfirmed |

- **No joint and no extra gap between pieces.** Two pieces that share a cut are
  exactly one blade (3.5 mm) apart.
- **The run-out rule.** The blade runs 100 mm past the end of a cut that stops
  inside the slab. The strip one blade wide and 100 mm long beyond each such end
  should not touch a piece (it may cross waste, a cut line or the slab edge).
  A cut that stops at an earlier cut line still clashes with the piece on the
  other side. **For now a clash is a warning**: each one is reported with its
  slab and pieces under `check.warnings` (rule `run_out_clear`) and counted in
  `run_out_clashes` on the slab and on the option. To make it a hard rule again
  send `"rules": {"run_out_mm": {"value": 100, "kind": "never_break"}}`.
- **The cutting tolerance** (3 mm, from the drawing) is used only when sizes are
  **compared**: a piece up to 3 mm longer than the usable rectangle still fits,
  and a hand-edited piece up to 3 mm off its requested size passes with a
  warning. The engine never makes a piece smaller.
- Offcuts: company stone is `keep_as_stock` only if **both** sides are strictly
  over 1200 x 600, otherwise `sample`. Customer stone is `return_to_customer`
  only if its **short** side is strictly over 200, otherwise `discard`.

## Going past the usable area

- **No piece may ever leave the stone outline.** That is an error everywhere.
- **Without an outline, suggestions stay inside the usable rectangle.**
- With an outline, a suggestion **may** go past the usable rectangle, but only
  when that **places a piece that would not fit otherwise or saves a slab**.
  Such a plan is returned as an extra option with objective
  `outside_usable_area` and a plain `outside_usable_reason`. The first option
  always stays fully inside, if such a plan exists.
- Every piece outside carries `outside_usable_mm` (the distance) and, when it
  needs it, `needs_approval: true`. **Up to 10 mm needs no approval** as long as
  the piece stays on the stone (`outside_usable_no_approval_mm`).
- `max_outside_usable_mm` caps how far a piece may go. It is not set by default,
  so only the stone limits it.
- In a **hand-edited plan** a piece past the usable rectangle is a **warning with
  the distance in mm**, not an error. Without an outline the warning says the
  engine cannot tell whether the piece is on the stone, and the piece needs
  approval.

## What comes back

`options` holds up to three plans. Each has an `objective`:

| Objective | Order of preference (fewest pieces left out always comes first) |
|---|---|
| `least_waste` | fewest slabs, then fewest run-out clashes, then least scrap |
| `outside_usable_area` | only present when going outside places more pieces or saves a slab |
| `largest_offcut` | no run-out clashes first, then the biggest single leftover |
| `fewest_cuts` | no run-out clashes first, then the fewest cuts |

So the first option uses the fewest slabs, and the others show what a
clash-free plan costs. Identical plans are merged (`also_best_for`). The same
input always gives the same output.

Per option: `approved` (always false), `stays_inside_usable`, `figures`, the
`slabs`, the pieces that were `unplaced` (each with a plain `reason` — a piece
is **never dropped and never made smaller**), `unused_slab_ids`, and the
`check` report.

`figures`: `pieces_placed`, `pieces_not_placed`, `slabs_used`, `used_area_m2`,
`usable_area_m2`, **`usable_area_used_pct`**, `waste_pct`, `scrap_area_m2`,
`largest_offcut_m2`, `cuts`, **`shared_cuts`**, **`cuts_stopping_inside`**,
`total_cut_length_m`, **`run_out_clashes`**, **`pieces_outside_usable`**,
`pieces_needing_approval`.

Per slab: `status`, `slab_group`, `plus_mark`, `stone_outline_mm`, the placed
`pieces`, the ordered `cuts` (start, end, `edge_to_edge`, `stops_inside_slab`,
`shared`, which pieces each cut `serves`), the `offcuts` with their
classification, the `defects`, `run_out_clashes`, `pieces_outside_usable`, and
`warnings`.

## The independent check

A separate checker (`placement_engine/cutting/checker.py`) re-measures every
plan from scratch. It shares no code with the planner. Every option passes it
before it is returned or exported, and the designer's hand-edited plans go
through the same checker (`/check`; send `recompute_cuts: true` after moving
pieces so cuts, offcuts and figures are worked out again).

| Rule in the report | Fails when |
|---|---|
| `every_piece_once` | a piece is missing, doubled, or left out without a reason |
| `slab_status` | a slab that is not cleared is cut (warning for `cracked_ok`) |
| `slab_assignment`, `slab_group`, `pattern` | a piece is on the wrong slab, on a slab of the wrong group, or given a slab under `fixed` |
| `vein_locked` | a locked piece has moved or turned |
| `sizes_unchanged` | a piece changed size, shape or turned where it may not (warning inside the cutting tolerance) |
| `on_stone` | a piece leaves the stone outline |
| `outside_usable` | **warning** with the distance; error if not marked as needing approval, or past `max_outside_usable_mm` |
| `no_overlap`, `blade_gap` | outlines overlap, or are closer than the blade |
| `avoid_defects` | a piece lies over a blue / avoid defect (warning for resin) |
| `cuts_cover_pieces`, `cuts_clear_of_pieces` | a sawn side has no cut, or a cut goes through a piece |
| `run_out_clear` | the collision rule — **warning by default**, counted per slab |
| `edge_to_edge_claims`, `offcuts`, `figures` | a claim does not match the geometry |
| `approved` | a plan claims to be approved |

`not_checked` lists what was not verified: rules that are not set,
manufacturability of outlines, run-out along DXF-cut edges, and whether pieces
are on the stone for slabs sent without an outline.

## Exports

`/dxf` returns a ZIP and **refuses (409)** unless the plan passes the check,
naming the slabs and pieces in the way.

- `slab_NN_<slab_id>.dxf` — one per slab, drawn once with all its pieces, in mm.
  Layers: `SLAB_BOUNDARY`, `SLAB_USABLE_AREA`, `CUT_PIECES`, `DIMENSIONS`,
  `LABELS` (the existing names) plus `CUT_LINES`, `DEFECTS`, `OFFCUTS` and
  `STONE_OUTLINE`.
- `cut_table.csv` — one row per piece, for the operator to type in: `slab_id`,
  `serial`, `code`, `instance`, `length_mm`, `width_mm`, `x_mm`, `y_mm`,
  `rotation_deg`, `shape`, `flags`, `outside_usable_mm`, `needs_approval`,
  `vein_locked`.
- `slab_NN_<slab_id>.png` — preview per slab: stone outline, pieces with code
  and size, cut lines, defects, offcuts, waste %, run-out clashes. Pieces that
  need approval are drawn in orange.

## Errors

- **422** — the request cannot be used: unknown field, duplicate `slab_id`, a
  bad rule, a vein-locked piece without a position, or `pattern: bookmatch`
  ("not supported yet").
- **409** (`/dxf` only) — the plan did not pass the check; nothing is exported.
- A piece that does not fit is **not** an error: it comes back under `unplaced`.

## One full example

A 300 x 200 cm company marble slab, cleared for cutting, with one blue defect;
two identical 100 x 50 cm pieces that may go on any slab of group `vein-A`, and
one 120 x 30 cm piece pinned to the slab that must not be turned. `max_options`
is 1 here to keep the answer short.

More samples, with drawings, are in `examples/cut_plans/`: `1_simple`,
`2_with_defects` (blue, resin and a sticker with no size), `3_piece_does_not_fit`
and `4_vein_locked_and_stone_outline` (locked pieces, a stone outline, a slab
that is not cleared, and an option that goes past the usable area and needs
approval). Regenerate them with `python scripts/make_cut_plan_examples.py`.

### Request — `POST /api/v1/cut-plans`

```json
{
  "contract_version": "2",
  "pattern": "random",
  "slabs": [
    {
      "slab_id": "os-slab-1001",
      "serial": "DEMO-0001-01",
      "length_cm": 300,
      "width_cm": 200,
      "thickness_cm": 2,
      "status": "ok_to_cut",
      "slab_group": "vein-A",
      "ownership": "company",
      "material": "marble",
      "finish": "polished",
      "defects": [
        {
          "id": "def-1",
          "type": "blue",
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
      "width_cm": 50,
      "required_group": "vein-A"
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
  "max_options": 1
}
```

### Response

Things to notice: `approved` is `false` on the response and on the option; the
pinned piece `RS-02#1` is in the corner; the two `ST-01` pieces are stacked
exactly one blade (3.5 mm) apart and share cut 4; `ST-01#1` starts 100 mm above
`RS-02#1` because the two are not the same length, so the blade has its run-out
and `run_out_clashes` is 0; the big offcut is flagged `contains_defect` because
the blue defect lies in it.

```json
{
  "contract_version": "2",
  "engine_version": "0.1.39",
  "units": "mm, origin bottom-left of the slab, x along the slab length",
  "approved": false,
  "pattern": "random",
  "options": [
    {
      "objective": "least_waste",
      "also_best_for": [
        "largest_offcut"
      ],
      "approved": false,
      "stays_inside_usable": true,
      "outside_usable_reason": "",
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
        "total_cut_length_m": 9.9,
        "run_out_clashes": 0,
        "usable_area_m2": 6.0,
        "usable_area_used_pct": 22.67,
        "pieces_outside_usable": 0,
        "pieces_needing_approval": 0
      },
      "slabs": [
        {
          "slab_id": "os-slab-1001",
          "serial": "DEMO-0001-01",
          "length_mm": 3000.0,
          "width_mm": 2000.0,
          "ownership": "company",
          "material": "marble",
          "status": "ok_to_cut",
          "slab_group": "vein-A",
          "plus_mark": false,
          "stone_outline_mm": null,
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
              "cut_whole": false,
              "vein_locked": false,
              "outside_usable_mm": 0.0,
              "needs_approval": false,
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
              "cut_whole": false,
              "vein_locked": false,
              "outside_usable_mm": 0.0,
              "needs_approval": false,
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
              "cut_whole": false,
              "vein_locked": false,
              "outside_usable_mm": 0.0,
              "needs_approval": false,
              "flags": [],
              "warnings": []
            }
          ],
          "cuts": [
            {
              "order": 1,
              "orientation": "horizontal",
              "start_mm": [
                0.0,
                301.75
              ],
              "end_mm": [
                3000.0,
                301.75
              ],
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
              "start_mm": [
                0.0,
                398.25
              ],
              "end_mm": [
                3000.0,
                398.25
              ],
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
              "start_mm": [
                1001.75,
                400.0
              ],
              "end_mm": [
                1001.75,
                2000.0
              ],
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
              "start_mm": [
                0.0,
                901.75
              ],
              "end_mm": [
                1000.0,
                901.75
              ],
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
              "start_mm": [
                0.0,
                1405.25
              ],
              "end_mm": [
                1000.0,
                1405.25
              ],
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
              "start_mm": [
                1201.75,
                0.0
              ],
              "end_mm": [
                1201.75,
                300.0
              ],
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
              "type": "blue",
              "action": "avoid",
              "x_mm": 2400.0,
              "y_mm": 1650.0,
              "length_mm": 200.0,
              "width_mm": 150.0,
              "size_known": true
            }
          ],
          "used_area_m2": 1.36,
          "usable_area_m2": 6.0,
          "waste_pct": 77.33,
          "shared_cuts": 2,
          "cuts_stopping_inside": 4,
          "run_out_clashes": 0,
          "pieces_outside_usable": 0,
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
          "slab_status",
          "slab_assignment",
          "slab_group",
          "pattern",
          "vein_locked",
          "sizes_unchanged",
          "on_stone",
          "outside_usable",
          "no_overlap",
          "blade_gap",
          "avoid_defects",
          "cuts_cover_pieces",
          "cuts_clear_of_pieces",
          "run_out_clear",
          "edge_to_edge_claims",
          "offcuts",
          "figures",
          "approved"
        ],
        "not_checked": [
          "min_piece_side_mm",
          "max_cut_length_mm",
          "min_piece_width_by_material_mm.marble",
          "min_piece_width_by_material_mm.other",
          "max_outside_usable_mm",
          "manufacturability of non-rectangular outlines (inside corners, curves)",
          "blade run-out along the edges of pieces that are cut from a DXF outline",
          "whether a piece is on the stone, for slabs sent without a stone outline"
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
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "The blade runs this far past the end of a cut. That strip, one blade wide, should not touch any piece. It may cross waste, a cut line or the slab edge. A WARNING (clashes are counted per slab) until it is confirmed at the machine; set kind to never_break to make it a hard rule again.",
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
      "value": [
        1200.0,
        600.0
      ]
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
    },
    "cutting_tolerance_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "From the approved floor drawing. Used only when COMPARING sizes and positions (does this piece match what was asked, is it inside the usable area, is it on the stone). Never used to shrink a piece.",
      "value": 3.0
    },
    "max_outside_usable_mm": {
      "unit": "mm",
      "kind": "never_break",
      "status": "unconfirmed",
      "note": "How far a piece may reach past the usable rectangle. Not set = limited only by the stone outline. A piece never leaves the stone outline, whatever this says.",
      "value": null
    },
    "outside_usable_no_approval_mm": {
      "unit": "mm",
      "kind": "prefer",
      "status": "unconfirmed",
      "note": "A piece that reaches past the usable rectangle by no more than this needs no approval, provided the stone outline is known and the piece stays on the stone.",
      "value": 10.0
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
    "min_offcut_listed_mm",
    "cutting_tolerance_mm",
    "max_outside_usable_mm",
    "outside_usable_no_approval_mm"
  ],
  "rules_not_checked": [
    "min_piece_side_mm",
    "max_cut_length_mm",
    "min_piece_width_by_material_mm.marble",
    "min_piece_width_by_material_mm.other",
    "max_outside_usable_mm"
  ],
  "warnings": [],
  "notes": [
    "Every option is a suggestion: approved is always false. The engine never approves a plan.",
    "Positions are the bottom-left corner of each piece, in mm from the slab's bottom-left corner; x runs along the slab length.",
    "Neighbouring pieces are separated by the blade only: no joint and no extra gap.",
    "A piece with an outline is kept to that outline and cut from the DXF, unless cut_whole is true: then its full rectangle is sawn out and the outline is shaped later. Outlines are not checked for manufacturability.",
    "Blade run-out clashes are warnings (counted per slab) while the run_out_mm rule is of kind 'prefer'; set its kind to 'never_break' to make them errors.",
    "Cut start and end points are the centre line of the blade."
  ]
}
```

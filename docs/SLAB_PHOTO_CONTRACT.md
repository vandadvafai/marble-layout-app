# Slab-photo contract (v1)

This is the agreement between **AVANDAD OS** and the **marble layout engine**
for the photo step. Plain language first, one full example at the end. It sits
next to the cut-plan contract (`ENGINE_CONTRACT.md`) and follows the same
rules: the engine suggests, a person approves, nothing is stored.

## What the photo step does

The OS sends **one slab photo and its stock data**. The engine answers with a
**suggested usable rectangle**: exactly the stock size, placed on the stone,
away from damage. The designer approves it or moves it in the OS.

**The result is always a suggestion.** `approved` is always `false`. The
engine never marks a rectangle as approved.

The engine **stores nothing**. The photo is read from the request, analysed
and forgotten. No file is written. Two calls at the same time cannot affect
each other, and the same photo always gives the same answer.

| Call | You send | You get |
|---|---|---|
| `POST /api/v1/slab-photos/analyse` | one photo, stock length and width, optional note, scale and policy | scale, stone outline, stickers, what was read from the note, the usable rectangle, a status with its reason, warnings, the file's SHA-256 |

If the inspection gives a new size, call the same endpoint again with that
size.

## Units — read this once

Everything that comes back is in **millimetres, measured from the photo's
top-left corner: x to the right, y DOWN** (the way a picture is drawn).

This is **not** the cut-plan convention (bottom-left, y up). To put the
rectangle on a slab in a cut-plan request, measure from the rectangle's own
corner.

| You send | Unit |
|---|---|
| `stock_length_cm`, `stock_width_cm` | centimetres |
| `mm_per_px` | millimetres per pixel of the photo |
| `corner_zone_mm`, `edge_band_mm`, `touch_tolerance_mm` | millimetres |

## The request

`multipart/form-data` (it carries a file):

| Field | Required | Meaning |
|---|---|---|
| `image` | yes | The photo (JPEG, PNG, TIFF, BMP or WebP), 80 MB at most. |
| `stock_length_cm` | yes | Stock length. |
| `stock_width_cm` | yes | Stock width. |
| `note` | no | The note in Farsi. |
| `mm_per_px` | no | Scale of the photo. Wins over the file's DPI tag. |
| `defect_policy` | no | `avoid` (default) or `allow_and_flag`. |
| `corner_zone_mm` | no | Default 500. |
| `edge_band_mm` | no | Default 150. |
| `touch_tolerance_mm` | no | Default 10. |

## Scale

1. `mm_per_px` if it was sent (`mm_per_px_source: "given"`).
2. Otherwise the file's own DPI tag (`"dpi_tag"`). 96 DPI = 0.264583 mm/px.
3. If neither exists: `mm_per_px_source: "unknown"`, `reason: "scale
   unknown"`, `status: null`, and **no outline, no stickers and no rectangle**
   are returned. The scale is never guessed.

A DPI tag is a whole number written by the scanner, so it can be 1 to 2 % off
the real scale. When a stone looks a few centimetres smaller than its stock
size on every photo of a batch, send `mm_per_px` instead.

## Stone outline

`stone_outline_mm` is the edge of the stone as a polygon, clockwise from the
top left. It works the same way on light and on dark stone: nothing is assumed
about the stone's colour. The table, its rails and its yellow rollers are not
stone. `stone_outline_confidence` (0 to 1) says how clearly stone and table
differ along the edge; below 0.25 a warning asks you to check the outline.

The stone is taken to have four straight sides. Each side is put on its **sawn
edge**: the one straight line along which the photo shows a sharp edge nearly all
the way. A rail under the stone is therefore not counted as stone. A notch that a
**dark vein** cuts into the outline is filled when it has the texture of stone;
where the smooth table, a rail or a roller shows through (a **broken corner**, a
torn edge) the gap stays. A stone that is as dark and as smooth as the table can
still lose a notch: that leads to an inspection. Filled areas more than 100 mm
deep are named in a warning.

`stone_corners_mm` are the four corners of the box around the stone. A corner
that has broken off is still where the stone's corner was.

A warning is returned when the stone reaches an edge of the photo (part of it
may be outside the picture).

## Stickers

| Colour | Meaning | Status |
|---|---|---|
| blue | broken, cannot be fixed | found and used |
| black, white | broken, fixable with resin | **not supported yet** (no samples); listed in `sticker_colours_not_supported` and in a warning on every answer |

Stickers are looked for on the photo at full size (0.264583 mm per pixel; only
finer photos are reduced): a disc of about 7 to 28 mm, on the stone or within
15 mm of its edge.

Each blue sticker comes back with its position, `colour`, `confidence` (0 to
1) and a `kind`:

| `kind` | When | What it means for the rectangle |
|---|---|---|
| `edge_corner` | within `corner_zone_mm` (500) of a stone corner in both directions **and** within `edge_band_mm` (150) of the stone edge | Severe crack: that part breaks off. The rectangle must stay out. |
| `inner_corner` | in the same corner zone, more than `edge_band_mm` from the edge | Avoided if possible. If it is inside the rectangle, the customer must approve. |
| `other` | anywhere else | Usable. See the policy below. |

**Damaged corner area** (`damaged_corners_mm`): for each stone corner, the
shape joining the corner and its edge corner stickers. The rectangle avoids
the whole area, not only the stickers. With a single sticker the shape is the
line from the corner to the sticker.

`touch_tolerance_mm` (10) is how far the rectangle may reach past the stone
edge, into a damaged corner or over a sticker before that counts.

### Policy for the other stickers

| `defect_policy` | Other stickers |
|---|---|
| `avoid` (default) | Kept out where possible. One that cannot be kept out stays inside the best position, with a warning. |
| `allow_and_flag` | Allowed. Each one inside the rectangle has `show_customer_before_use: true` and the warning says "show customer before use". |

## The note

Read from the Farsi text, returned under `note`:

| Field | Values |
|---|---|
| `sides` | `top`, `bottom`, `left`, `right` |
| `corners` | e.g. `top_right` |
| `in_middle` | `true` when the note says "middle" |
| `problems` | `broken`, `crack`, `chipped`, `damage`, `hole`, `vein`, `uneven_thickness` |
| `severity` | `severe`, `minor` (the worst one named), or `null` |
| `repairable` | `true`, `false`, or `null` when the note does not say |
| `size_not_reduced` | `true` when the note says the damage was not taken off the size. Also when it says so for one damage and "reduced" for another |
| `size_reduced` | `true` when the note says the size was reduced |
| `size_before_reduction_cm`, `usable_size_cm` | sizes written in the note, as `[a, b]`, or `null` |
| `thickness`, `thickness_unit` | the number written after "thickness", and `cm` / `mm` if a unit was written |
| `thickness_at` | uneven thickness: the number for each place, e.g. `{"top_left": 17}`. These places are not damage |
| `unread_text` | words that were not understood; also returned as a warning |

The stickers decide where the rectangle goes; the note is only a hint. A side or
corner named in the note moves the rectangle **half** of the free way from that
side, and only when no corner sticker lies on that side or the opposite one. If
both sides are damaged, the rectangle is centred.

**"Size not reduced"** does not shrink the rectangle. The warning
`designer must decide the size` is added. If the note says both "size reduced"
and "size not reduced 183*255", the second is the size **before** the reduction:
the stock size is already the reduced one, so there is no warning.

## The usable rectangle

- Exactly the stock size. **Never shrunk, never rotated.** The stock length
  runs along the longer direction of the stone (`length_along`).
- Order of priority: inside the stone; clear of the damaged corners; fewest
  inner corner stickers; fewest other stickers (policy `avoid`); then centred
  on the stone, so between two damaged corners it sits in the middle.

## Status

Every answer with a rectangle has one `status` and a `reason`:

| `status` | Meaning |
|---|---|
| `ready_for_designer` | Clear of all corner stickers. |
| `needs_customer_approval` | The rectangle includes an inner corner sticker. The reason lists which ones; each has `show_customer_before_use: true`. |
| `needs_inspection` | The stock size does not fit clear of the damaged corners, or the stone in the photo is smaller than the stock size. The best position at stock size is returned, plus `smaller_sizes_hint`. |

`smaller_sizes_hint` holds up to two sizes that would fit: `shorter_length`
(same width) and `shorter_width` (same length), in whole centimetres. **A
hint only.** The final size is measured by a person at the inspection; the
engine never shrinks the rectangle itself.

`status` is `null` only when there is no rectangle: scale unknown, or the
stone could not be found in the photo.

## Warnings

Plain sentences, for example:

- `scale unknown: ...`
- `stone is smaller than the stock size`
- `stock size does not fit clear of corner damage`
- `designer must decide the size`
- `note text that was not understood: ...`
- `N blue sticker(s) could not be kept out of the rectangle at stock size: ...`
- `N blue sticker(s) inside the rectangle: show customer before use (...)`
- `the stone reaches the bottom edge of the photo: part of it may be outside the picture`
- `the photo is too coarse to find stickers reliably (...)`
- `black and white stickers (fixable with resin) are not supported yet: ...`

## Errors

| Code | When |
|---|---|
| 422 | The image cannot be read, a size is not above 0, `defect_policy` is not one of the two, a setting is out of range, or a required field is missing. |
| 413 | The image is larger than 80 MB. |

## Photos that are the same file

A read-only command lists photos with identical content under different names:

```
python -m placement_engine.slab_photo.duplicates <folder>
```

Nothing is changed, moved or deleted.

## Checking against real photos

Real photos, stock files, serials and customer names are **never** in the
repository. To run the photo step over a folder:

```
python scripts/run_slab_photo_benchmark.py --photos <folder> \
    --benchmark <photo_benchmark.json> --out <folder outside the repository>
```

It prints the photos that are the same file, the overlap with the designer's
rectangles, the blue stickers found, and the slabs that need approval or an
inspection, and writes one overlay picture per slab. A slab whose photo is known
to be the wrong one is marked `"photo_reliable": false` in the benchmark file,
or named with `--not-reliable 15 16`: it is reported as "photo not reliable" and
left out of every count. The tests that need real
photos read `SLAB_PHOTO_DIR` and `SLAB_PHOTO_BENCHMARK` from the environment
and are skipped without them.

## One full example

A made-up photo: a stone of about 1900 x 1400 mm with its top-right corner
broken off, three blue stickers, stock size 140 x 110 cm.

### Request — `POST /api/v1/slab-photos/analyse`

```
image             = <the photo>
stock_length_cm   = 140
stock_width_cm    = 110
mm_per_px         = 1.0
note              = ترک گوشه بالا چپ، غیر قابل ترمیم
```

### Response

```json
{
  "contract_version": "1",
  "engine_version": "0.1.44",
  "units": "mm, origin top-left of the photo, x right, y down",
  "approved": false,
  "sha256": "18447d4d3dc1f47e05f326b1b77062f0cbeebc5c24709f0ad23d8ff0991b084b",
  "image_width_px": 2600,
  "image_height_px": 1800,
  "mm_per_px": 1.0,
  "mm_per_px_source": "given",
  "stock_length_mm": 1400.0,
  "stock_width_mm": 1100.0,
  "defect_policy": "avoid",
  "stone_outline_mm": [[354.2, 206.9], [1801.6, 206.9], [2180.8, 627.2], "..."],
  "stone_outline_confidence": 1.0,
  "stone_corners_mm": {
    "top_left": [352.1, 206.9], "top_right": [2247.9, 206.9],
    "bottom_right": [2247.9, 1597.9], "bottom_left": [352.1, 1597.9]
  },
  "stickers": [
    {"id": "blue-1", "x_mm": 500.5, "y_mm": 280.5, "colour": "blue",
     "confidence": 1.0, "diameter_mm": 11.1, "kind": "edge_corner",
     "corner": "top_left", "edge_distance_mm": 73.6,
     "inside_rectangle": false, "show_customer_before_use": false},
    {"id": "blue-2", "x_mm": 2150.5, "y_mm": 900.5, "colour": "blue",
     "confidence": 1.0, "diameter_mm": 11.1, "kind": "other",
     "corner": null, "edge_distance_mm": 93.3,
     "inside_rectangle": false, "show_customer_before_use": false},
    {"id": "blue-3", "x_mm": 1300.5, "y_mm": 1540.5, "colour": "blue",
     "confidence": 1.0, "diameter_mm": 11.1, "kind": "other",
     "corner": null, "edge_distance_mm": 57.4,
     "inside_rectangle": false, "show_customer_before_use": false}
  ],
  "sticker_colours_supported": ["blue"],
  "sticker_colours_not_supported": ["black", "white"],
  "damaged_corners_mm": {"top_left": [[352.1, 206.9], [500.5, 280.5]]},
  "note": {
    "text": "ترک گوشه بالا چپ، غیر قابل ترمیم",
    "sides": [], "corners": ["top_left"], "problems": ["crack"],
    "severity": null, "in_middle": false, "repairable": false,
    "size_not_reduced": false, "size_reduced": false,
    "size_before_reduction_cm": null, "usable_size_cm": null,
    "thickness": null, "thickness_unit": null, "thickness_at": {}, "unread_text": ""
  },
  "usable_rectangle": {
    "x_mm": 482.1, "y_mm": 360.9, "size_x_mm": 1400.0, "size_y_mm": 1100.0,
    "length_mm": 1400.0, "width_mm": 1100.0, "length_along": "x",
    "rotated": false, "inside_stone": true, "clear_of_damaged_corners": true
  },
  "status": "ready_for_designer",
  "reason": "Clear of all corner stickers.",
  "smaller_sizes_hint": [],
  "warnings": [
    "black and white stickers (fixable with resin) are not supported yet: only blue stickers are looked for"
  ],
  "settings_used": {
    "corner_zone_mm": 500.0, "edge_band_mm": 150.0, "touch_tolerance_mm": 10.0,
    "grid_mm": 2.0, "min_hint_share": 0.5
  }
}
```

What to notice:

- The sticker by the top-left corner is an **edge corner sticker**: the
  rectangle stays out of it. The other two are ordinary stickers and were kept
  out as well, because the policy is `avoid`.
- The note names the top-left corner too. A sticker already marks it, so the
  note changes nothing.
- With stock size 190 x 135 cm the same photo answers `needs_inspection`
  ("stone is smaller than the stock size"), still shows a 1900 x 1350 mm
  rectangle, and offers the hint `shorter_length: 1330 x 1350 mm`.

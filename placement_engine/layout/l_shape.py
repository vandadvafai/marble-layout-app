"""Deterministic 6+4 L-shaped layout, sized from the standardized
usable inventory median.

This is the canonical demo/test layout. Its dimensions are ALWAYS
derived from the uploaded standardized usable slab size (Excel − 40 mm
per side, via the calibration pipeline) — never from the bundled demo
inventory, raw Excel dimensions, or a hard-coded tile. Give it the
usable median ``(tile_w_mm, tile_h_mm)`` and it builds an L-shaped floor
whose uniform grid yields exactly:

* Left section  — 3 columns × 2 rows  → 6 pieces (full working-slab size)
* Right section — 2 columns, recessed → 4 pieces (2 full + 2 shorter)

The right section is ``RIGHT_HEIGHT_FRACTION × tile_h`` tall, so its top
edge sits below the left section's top: that step is the upper-right
recess that gives the outline its L shape. Every generated piece is
≤ the working slab, so each fits at least one usable slab wherever the
median is ≤ the largest usable slab (always true, since the median is a
middle value of the real distribution).

No placement geometry, fit rules, scaling, or the 20 mm trim are
touched — this only *constructs* a target + reuses the existing
``generate_tile_layout``.
"""

from __future__ import annotations

from placement_engine.layout.grid import generate_tile_layout, LayoutResult
from placement_engine.target_area.dxf_target import TargetGeometry

# Right section height as a fraction of the working-slab height. 1.5
# means the right columns tile into one full row + one half row (2 full
# + 2 half = 4 pieces) and leave a half-tile-tall recess above them.
RIGHT_HEIGHT_FRACTION: float = 1.5

LEFT_COLS = 3
RIGHT_COLS = 2
ROWS = 2


def l_shape_6_4_geometry(
    tile_w_mm: float,
    tile_h_mm: float,
    *,
    target_id: str = "l_shape_6_4",
    name: str = "L-shape floor (6 + 4)",
) -> TargetGeometry:
    """Build the L-shaped floor boundary for a given working-slab tile."""
    tw = float(tile_w_mm)
    th = float(tile_h_mm)
    if tw <= 0 or th <= 0:
        raise ValueError(f"tile dimensions must be positive; got {tw}×{th}")
    total_w = (LEFT_COLS + RIGHT_COLS) * tw   # 5 columns wide
    left_h = ROWS * th                        # left section full height
    right_h = RIGHT_HEIGHT_FRACTION * th      # right section (recessed top)
    left_w = LEFT_COLS * tw
    # Boundary walked counter-clockwise from the origin. The step from
    # (total_w, right_h) back to (left_w, right_h) then up to (left_w,
    # left_h) is the upper-right recess.
    boundary = [
        (0.0, 0.0),
        (total_w, 0.0),
        (total_w, right_h),
        (left_w, right_h),
        (left_w, left_h),
        (0.0, left_h),
    ]
    return TargetGeometry(
        target_id=target_id, name=name, boundary=boundary, holes=[],
    )


def generate_l_shape_6_4(
    tile_w_mm: float, tile_h_mm: float,
) -> LayoutResult:
    """Generate the 6+4 L-shaped layout at the given working-slab size.

    The working slab is the usable-inventory median; the caller supplies
    it. Uses the existing low-level tiler so no placement/fit logic
    changes.
    """
    geom = l_shape_6_4_geometry(tile_w_mm, tile_h_mm)
    return generate_tile_layout(
        geom, tile_width_mm=float(tile_w_mm), tile_height_mm=float(tile_h_mm),
    )

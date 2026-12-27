"""Suggest the usable rectangle on a stone.

Everything here is plain geometry in millimetres, measured from the
photo's top-left corner (x to the right, y down). No picture is needed.

The rectangle is exactly the stock size, not rotated. Order of priority:

1. inside the stone;
2. clear of the damaged corners;
3. fewest inner corner stickers;
4. fewest other stickers (only when the policy is "avoid");
5. centred on the stone, moved only as far as the points above need -
   so between two damaged corners it sits in the middle. The stickers
   decide. The note is only a hint: a side it names (and not its
   opposite) moves the rectangle part of the way from the middle, and
   only when no corner sticker says anything about that direction.

Stickers (blue):

* edge corner sticker - within ``corner_zone_mm`` of a stone corner in
  both directions AND within ``edge_band_mm`` of the stone edge. Severe
  crack: that part breaks off. The damaged corner area is the shape
  joining the stone corner and its edge corner stickers, and the
  rectangle must stay out of it;
* inner corner sticker - in the same corner zone, further than
  ``edge_band_mm`` from the edge. Avoided if possible; if included the
  customer must approve;
* any other sticker - usable.

``touch_tolerance_mm`` is how far the rectangle may reach into a damaged
corner, past a sticker or past the stone edge before that counts. It is
only used when no position without it exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Sequence

import cv2
import numpy as np
from shapely.geometry import MultiPoint, Point, Polygon, box

from placement_engine.slab_photo.settings import PhotoSettings

EDGE_CORNER = "edge_corner"
INNER_CORNER = "inner_corner"
OTHER = "other"

READY = "ready_for_designer"
NEEDS_CUSTOMER = "needs_customer_approval"
NEEDS_INSPECTION = "needs_inspection"

CORNERS = ("top_left", "top_right", "bottom_right", "bottom_left")

_SHIFT = 4      # fixed-point bits for drawing on the grid


@dataclass
class Sticker:
    id: str
    x: float
    y: float
    colour: str = "blue"
    confidence: float = 1.0
    kind: str = OTHER                    # edge_corner / inner_corner / other
    corner: Optional[str] = None         # which stone corner it belongs to
    edge_distance_mm: float = 0.0
    inside_rectangle: bool = False
    show_customer: bool = False


@dataclass
class SizeHint:
    kind: str                            # shorter_length / shorter_width
    length_mm: float
    width_mm: float
    x: float
    y: float


@dataclass
class Placement:
    x: float                             # top-left corner of the rectangle
    y: float
    size_x: float                        # its size along the photo's x and y
    size_y: float
    length_along: str                    # "x" or "y": where the stock length runs
    status: str
    reason: str
    inside_stone: bool
    clear_of_damaged_corners: bool
    stickers: list[Sticker]
    damaged_corners: dict[str, list[tuple[float, float]]]
    stone_corners: dict[str, tuple[float, float]]
    hints: list[SizeHint] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def stone_corners(stone: Polygon) -> dict[str, tuple[float, float]]:
    """The four corners of the stone: the corners of the box around it.
    (A corner that has broken off is still where the stone's corner was.)"""
    x0, y0, x1, y1 = stone.bounds
    return {
        "top_left": (x0, y0), "top_right": (x1, y0),
        "bottom_right": (x1, y1), "bottom_left": (x0, y1),
    }


def classify_stickers(
    stone: Polygon, stickers: Sequence[Sticker], settings: PhotoSettings,
) -> list[Sticker]:
    corners = stone_corners(stone)
    zone, band = settings.corner_zone_mm, settings.edge_band_mm
    out = []
    for s in stickers:
        s.edge_distance_mm = round(stone.exterior.distance(Point(s.x, s.y)), 1)
        s.kind, s.corner = OTHER, None
        best = None
        for name, (cx, cy) in corners.items():
            dx, dy = abs(s.x - cx), abs(s.y - cy)
            if dx <= zone and dy <= zone and (best is None or dx + dy < best[0]):
                best = (dx + dy, name)
        if best is not None:
            s.corner = best[1]
            s.kind = EDGE_CORNER if s.edge_distance_mm <= band else INNER_CORNER
        out.append(s)
    return out


def damaged_corner_areas(
    stone: Polygon, stickers: Sequence[Sticker],
) -> dict[str, list[tuple[float, float]]]:
    """For each stone corner with edge corner stickers: the shape joining
    the corner and those stickers (their convex hull)."""
    corners = stone_corners(stone)
    areas: dict[str, list[tuple[float, float]]] = {}
    for name, corner in corners.items():
        marks = [(s.x, s.y) for s in stickers if s.kind == EDGE_CORNER and s.corner == name]
        if not marks:
            continue
        hull = MultiPoint([corner] + marks).convex_hull
        if hull.geom_type == "Polygon":
            areas[name] = [(round(x, 1), round(y, 1)) for x, y in hull.exterior.coords[:-1]]
        else:   # one sticker (or all in line): a line from the corner
            areas[name] = [(round(x, 1), round(y, 1)) for x, y in hull.coords]
    return areas


# ---------------------------------------------------------------------------
# The search
# ---------------------------------------------------------------------------


class _Grid:
    """The stone, the damaged corners and the stickers on a fine grid, so
    every position of the rectangle can be judged at once."""

    def __init__(self, stone: Polygon, areas, stickers: Sequence[Sticker],
                 size_x: float, size_y: float, settings: PhotoSettings) -> None:
        self.g = g = settings.grid_mm
        x0, y0, x1, y1 = stone.bounds
        # Room around the stone, so a rectangle larger than the stone can
        # still be laid over it.
        pad_x = max(0.0, size_x - (x1 - x0)) + 10 * g
        pad_y = max(0.0, size_y - (y1 - y0)) + 10 * g
        self.ox, self.oy = x0 - pad_x, y0 - pad_y
        self.nx = int(np.ceil((x1 - x0 + 2 * pad_x) / g)) + 1
        self.ny = int(np.ceil((y1 - y0 + 2 * pad_y) / g)) + 1

        # Cell (i, j) is the square from (ox + i g, oy + j g) to one step
        # further. Shapes are drawn on the corner points of the cells. A
        # cell is stone only when all four of its corners are on the
        # stone; it is damaged as soon as one corner is in a damaged area.
        on_stone = np.zeros((self.ny + 1, self.nx + 1), np.uint8)
        cv2.fillPoly(on_stone, [self._lattice(stone.exterior.coords)], 1, shift=_SHIFT)
        for ring in stone.interiors:
            cv2.fillPoly(on_stone, [self._lattice(ring.coords)], 0, shift=_SHIFT)
        stone_mask = (on_stone[:-1, :-1] & on_stone[1:, :-1]
                      & on_stone[:-1, 1:] & on_stone[1:, 1:])
        in_damage = np.zeros((self.ny + 1, self.nx + 1), np.uint8)
        for pts in areas.values():
            lattice = self._lattice(pts)
            if len(pts) >= 3:
                cv2.fillPoly(in_damage, [lattice], 1, shift=_SHIFT)
            cv2.polylines(in_damage, [lattice], len(pts) >= 3, 1, thickness=1, shift=_SHIFT)
        damaged = (in_damage[:-1, :-1] | in_damage[1:, :-1]
                   | in_damage[:-1, 1:] | in_damage[1:, 1:])
        self.outside = self._integral(1 - stone_mask)
        self.damaged = self._integral(damaged)
        self.points = {}
        for kind in (EDGE_CORNER, INNER_CORNER, OTHER):
            layer = np.zeros((self.ny, self.nx), np.uint8)
            for s in stickers:
                if s.kind == kind:
                    cx, cy = self._cell(s.x, s.y)
                    if 0 <= cx < self.nx and 0 <= cy < self.ny:
                        layer[cy, cx] += 1
            self.points[kind] = self._integral(layer)

    def _cell(self, x: float, y: float) -> tuple[int, int]:
        return int(np.floor((x - self.ox) / self.g)), int(np.floor((y - self.oy) / self.g))

    def _lattice(self, coords) -> np.ndarray:
        """Polygon points in steps of the grid, as fixed-point numbers."""
        k = (1 << _SHIFT) / self.g
        return np.array(
            [(round((x - self.ox) * k), round((y - self.oy) * k)) for x, y in coords],
            np.int32,
        ).reshape(-1, 1, 2)

    @staticmethod
    def _integral(layer: np.ndarray) -> np.ndarray:
        return cv2.integral(layer.astype(np.float64))

    def sums(self, integral: np.ndarray, w: int, h: int, inset: int) -> np.ndarray:
        """Sum of a layer under a ``w`` x ``h`` cell rectangle (shrunk by
        ``inset`` cells on every side), for every position of its
        top-left cell."""
        w2, h2 = max(1, w - 2 * inset), max(1, h - 2 * inset)
        ny, nx = self.ny - h + 1, self.nx - w + 1
        if ny <= 0 or nx <= 0:
            return np.zeros((0, 0))
        a = integral[inset:inset + ny, inset:inset + nx]
        b = integral[inset:inset + ny, inset + w2:inset + w2 + nx]
        c = integral[inset + h2:inset + h2 + ny, inset:inset + nx]
        d = integral[inset + h2:inset + h2 + ny, inset + w2:inset + w2 + nx]
        return d - b - c + a


# How far the note's hint moves the rectangle: 0 = stays in the middle,
# 1 = as far from the named side as it can go.
NOTE_HINT_SHARE = 0.5


def _hinted_sides(sides: set[str], stickers: Sequence[Sticker]) -> set[str]:
    """The sides of the note that may still move the rectangle: those of a
    direction without any corner sticker, and not named on both sides."""
    marked: set[str] = set()
    for s in stickers:
        if s.corner and s.kind in (EDGE_CORNER, INNER_CORNER):
            marked.update(s.corner.split("_"))
    out: set[str] = set()
    for pair in ({"left", "right"}, {"top", "bottom"}):
        if not marked & pair and len(sides & pair) == 1:
            out |= sides & pair
    return out


def _search(grid: _Grid, size_x: float, size_y: float, settings: PhotoSettings,
            avoid_other: bool, sides: set[str], strict: bool = False):
    """Best top-left position for a ``size_x`` x ``size_y`` rectangle and
    what it costs there. ``strict`` leaves the touch tolerance out."""
    g = grid.g
    w, h = max(1, int(round(size_x / g))), max(1, int(round(size_y / g)))
    tol = 0 if strict else int(round(settings.touch_tolerance_mm / g))
    tol = min(tol, (min(w, h) - 1) // 2)

    def layer(integral, inset):
        return grid.sums(integral, w, h, inset)

    keys = [
        layer(grid.outside, tol),                 # 1. inside the stone
        layer(grid.damaged, tol)                  # 2. clear of damaged corners
        + layer(grid.points[EDGE_CORNER], tol),
        layer(grid.points[INNER_CORNER], tol),    # 3. inner corner stickers
    ]
    if avoid_other:
        keys.append(layer(grid.points[OTHER], tol))   # 4. other stickers
    # The same again without the tolerance: used only to choose among
    # positions that are equal so far.
    keys += [
        layer(grid.outside, 0),
        layer(grid.damaged, 0) + layer(grid.points[EDGE_CORNER], 0),
        layer(grid.points[INNER_CORNER], 0),
    ]
    if avoid_other:
        keys.append(layer(grid.points[OTHER], 0))
    if keys[0].size == 0:
        return None
    best = np.ones(keys[0].shape, bool)
    cost = []
    for key in keys:
        low = key[best].min()
        cost.append(float(low))
        best &= key <= low + 1e-9
    ys, xs = np.nonzero(best)
    # 5. Centred; a side hinted at by the note moves it part of the way.
    def target(values, low_side, high_side):
        lo, hi = values.min(), values.max()
        shift = (low_side in sides) - (high_side in sides)
        return (lo + hi) / 2.0 + shift * NOTE_HINT_SHARE * (hi - lo) / 2.0
    tx, ty = target(xs, "left", "right"), target(ys, "top", "bottom")
    pick = int(np.argmin((xs - tx) ** 2 + (ys - ty) ** 2))
    x, y = grid.ox + xs[pick] * g, grid.oy + ys[pick] * g
    return x, y, cost


def _largest_clear(grid: _Grid, size_x: float, size_y: float, shrink_x: bool,
                   settings: PhotoSettings, sides: set[str]):
    """The largest rectangle, made shorter along one direction only, that
    fits inside the stone clear of the damaged corners."""
    g = grid.g
    full = size_x if shrink_x else size_y
    lo = max(g, settings.min_hint_share * full)

    def fits(value: float):
        sx, sy = (value, size_y) if shrink_x else (size_x, value)
        found = _search(grid, sx, sy, settings, False, sides, strict=True)
        if found is None or found[2][0] > 0 or found[2][1] > 0:
            return None
        return found

    if fits(lo) is None:
        return None
    hi = full
    while hi - lo > g:
        mid = (lo + hi) / 2.0
        if fits(mid) is not None:
            lo = mid
        else:
            hi = mid
    value = np.floor(lo / 10.0) * 10.0          # whole centimetres, rounded down
    found = fits(value)
    if found is None:
        return None
    return value, found[0], found[1]


def suggest_rectangle(
    stone: Polygon,
    stickers: Sequence[Sticker],
    length_mm: float,
    width_mm: float,
    policy: str = "avoid",
    note_sides: Sequence[str] = (),
    settings: Optional[PhotoSettings] = None,
) -> Placement:
    """The suggested usable rectangle for a stone and its stickers."""
    settings = settings or PhotoSettings()
    if policy not in ("avoid", "allow_and_flag"):
        raise ValueError("defect_policy must be 'avoid' or 'allow_and_flag'.")
    if not stone.is_valid:
        stone = stone.buffer(0)
    if stone.geom_type != "Polygon":      # keep the largest piece
        stone = max(stone.geoms, key=lambda p: p.area)
    x0, y0, x1, y1 = stone.bounds
    # The stock length runs along the longer direction of the stone.
    length_along = "x" if (x1 - x0) >= (y1 - y0) else "y"
    size_x, size_y = (length_mm, width_mm) if length_along == "x" else (width_mm, length_mm)

    stickers = classify_stickers(stone, list(stickers), settings)
    areas = damaged_corner_areas(stone, stickers)
    sides = _hinted_sides(set(note_sides), stickers)

    grid = _Grid(stone, areas, stickers, size_x, size_y, settings)
    x, y, cost = _search(grid, size_x, size_y, settings, policy == "avoid", sides)
    inside_stone = cost[0] == 0
    clear = cost[1] == 0

    tol = settings.touch_tolerance_mm
    inner = box(x + tol, y + tol, x + size_x - tol, y + size_y - tol)
    for s in stickers:
        s.inside_rectangle = inner.contains(Point(s.x, s.y))
        s.show_customer = False
    inner_in = [s for s in stickers if s.inside_rectangle and s.kind == INNER_CORNER]
    other_in = [s for s in stickers if s.inside_rectangle and s.kind == OTHER]
    edge_in = [s for s in stickers if s.inside_rectangle and s.kind == EDGE_CORNER]

    warnings: list[str] = []
    hints: list[SizeHint] = []
    if not inside_stone or not clear:
        status = NEEDS_INSPECTION
        if not inside_stone:
            reason = (
                "The stone in the photo is smaller than the stock size "
                f"({length_mm:g} x {width_mm:g} mm): the stone measures about "
                f"{(x1 - x0) if length_along == 'x' else (y1 - y0):.0f} x "
                f"{(y1 - y0) if length_along == 'x' else (x1 - x0):.0f} mm at its "
                "widest, and the stock size does not fit inside its edge."
            )
            warnings.append("stone is smaller than the stock size")
        else:
            names = ", ".join(sorted(areas)).replace("_", " ")
            reason = (
                "stock size does not fit clear of corner damage "
                f"({names}). The rectangle shown is the best position at stock "
                "size; the final size is measured by a person at the inspection."
            )
            warnings.append("stock size does not fit clear of corner damage")
        for kind, shrink_x in (
            ("shorter_length", length_along == "x"), ("shorter_width", length_along != "x"),
        ):
            found = _largest_clear(grid, size_x, size_y, shrink_x, settings, sides)
            if found is None:
                continue
            value, hx, hy = found
            sx, sy = (value, size_y) if shrink_x else (size_x, value)
            hints.append(SizeHint(
                kind=kind,
                length_mm=sx if length_along == "x" else sy,
                width_mm=sy if length_along == "x" else sx,
                x=round(hx, 1), y=round(hy, 1),
            ))
        if not hints:
            warnings.append(
                "no smaller size (down to "
                f"{settings.min_hint_share:.0%} of the stock size) fits clear either"
            )
    elif inner_in:
        status = NEEDS_CUSTOMER
        reason = (
            f"The rectangle includes {len(inner_in)} inner corner sticker(s) "
            f"({', '.join(s.id for s in inner_in)}) that cannot be avoided at "
            "stock size: the customer must approve."
        )
    else:
        status = READY
        reason = "Clear of all corner stickers."
    for s in inner_in:
        s.show_customer = True
    if other_in:
        ids = ", ".join(s.id for s in other_in)
        if policy == "avoid":
            warnings.append(
                f"{len(other_in)} blue sticker(s) could not be kept out of the "
                f"rectangle at stock size: {ids}"
            )
        else:
            for s in other_in:
                s.show_customer = True
            warnings.append(
                f"{len(other_in)} blue sticker(s) inside the rectangle: show "
                f"customer before use ({ids})"
            )
    if edge_in:
        warnings.append(
            f"{len(edge_in)} edge corner sticker(s) are inside the rectangle "
            f"shown: {', '.join(s.id for s in edge_in)}"
        )
    return Placement(
        x=round(x, 1), y=round(y, 1), size_x=size_x, size_y=size_y,
        length_along=length_along, status=status, reason=reason,
        inside_stone=inside_stone, clear_of_damaged_corners=clear,
        stickers=stickers, damaged_corners=areas,
        stone_corners=stone_corners(stone), hints=hints, warnings=warnings,
    )


def overlap_with(placement_xywh: tuple[float, float, float, float],
                 other_xywh: tuple[float, float, float, float]) -> dict[str, float]:
    """How a suggested rectangle compares with another one (the
    designer's): the share of the other that is covered, and how far ours
    lies to the right (+) / left (-) and down (+) / up (-) of it."""
    ax, ay, aw, ah = placement_xywh
    bx, by, bw, bh = other_xywh
    a, b = box(ax, ay, ax + aw, ay + ah), box(bx, by, bx + bw, by + bh)
    return {
        "overlap_pct": round(100.0 * a.intersection(b).area / b.area, 1) if b.area else 0.0,
        "dx_mm": round((ax + aw / 2) - (bx + bw / 2), 1),
        "dy_mm": round((ay + ah / 2) - (by + bh / 2), 1),
    }

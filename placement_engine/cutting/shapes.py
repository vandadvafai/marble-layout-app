"""Geometry for things that are not plain rectangles: real piece
outlines (curves, slanted edges, notches) and the real edge of the stone.

Used by the planner and the exporters. The independent checker does NOT
import this module; it measures the same things with its own code.

All coordinates are mm, origin bottom-left, ``x`` along the slab length.
"""

from __future__ import annotations

import math
from typing import Iterable, Optional, Sequence

from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry

from placement_engine.cutting.plan_types import DefectSpec, PieceSpec

Rect = tuple[float, float, float, float]    # x, y, w, h
Bounds = tuple[float, float, float, float]  # x0, y0, x1, y1

EPS = 1e-6
# A real outline is covered by at most this many horizontal strips when
# it has to be treated as a set of rectangles.
_MAX_STRIPS = 40


def footprint(p: PieceSpec, rot: int) -> tuple[float, float]:
    """Size of the piece's bounding rectangle as placed."""
    if rot in (90, 270):
        return p.width_mm, p.length_mm
    return p.length_mm, p.width_mm


def turn_point(px: float, py: float, length: float, width: float, rot: int) -> tuple[float, float]:
    """A point of the piece's own frame after turning the piece ``rot``
    degrees anticlockwise, measured from the bottom-left corner of the
    turned bounding rectangle."""
    if rot == 90:
        return width - py, px
    if rot == 180:
        return length - px, width - py
    if rot == 270:
        return py, length - px
    return px, py


def placed_outline(
    p: PieceSpec, x: float, y: float, rot: int,
) -> Optional[list[tuple[float, float]]]:
    """The piece's real outline in slab coordinates, or ``None`` for a
    plain rectangle."""
    if p.outline is None:
        return None
    out = []
    for px, py in p.outline:
        tx, ty = turn_point(px, py, p.length_mm, p.width_mm, rot)
        out.append((round(x + tx, 3), round(y + ty, 3)))
    return out


def polygon_of(points: Sequence[Sequence[float]]) -> Optional[Polygon]:
    """A valid polygon from a point list, or ``None`` if there is none."""
    if len(points) < 3:
        return None
    poly = Polygon([(float(a), float(b)) for a, b in points])
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.area <= EPS:
        return None
    if poly.geom_type != "Polygon":
        # A self-touching outline: keep the biggest part.
        poly = max(poly.geoms, key=lambda g: g.area)
    return poly


def reserved_shape(
    p: PieceSpec, x: float, y: float, w: float, h: float, rot: int,
) -> Polygon:
    """The stone a placed piece takes: its real outline, or its full
    rectangle for a plain rectangle and for a cut-whole piece."""
    if p.outline is not None and not p.cut_whole:
        poly = polygon_of(placed_outline(p, x, y, rot) or [])
        if poly is not None:
            return poly
    return box(x, y, x + w, y + h)


def _polygons(geom: BaseGeometry) -> Iterable[Polygon]:
    if geom.is_empty:
        return
    if geom.geom_type == "Polygon":
        yield geom
    elif hasattr(geom, "geoms"):
        for g in geom.geoms:
            yield from _polygons(g)


def cover_rects(geom: BaseGeometry, max_strips: int = _MAX_STRIPS) -> list[Rect]:
    """Rectangles that together cover ``geom``.

    Exact for shapes with only horizontal and vertical edges (notches,
    L-shapes). For slanted or curved edges the cover is slightly larger
    than the shape — never smaller — so it is safe to treat as "taken".
    """
    polys = list(_polygons(geom))
    if not polys:
        return []
    levels = sorted({
        round(c[1], 3)
        for poly in polys
        for ring in [poly.exterior, *poly.interiors]
        for c in ring.coords
    })
    if len(levels) - 1 > max_strips:
        step = (len(levels) - 1) / max_strips
        levels = sorted({levels[min(len(levels) - 1, round(i * step))]
                         for i in range(max_strips + 1)})
    minx, _, maxx, _ = geom.bounds
    rects: list[Rect] = []
    for y0, y1 in zip(levels, levels[1:]):
        if y1 - y0 <= EPS:
            continue
        part = geom.intersection(box(minx - 1.0, y0, maxx + 1.0, y1))
        for poly in _polygons(part):
            if poly.area <= EPS:
                continue
            bx0, by0, bx1, by1 = poly.bounds
            rects.append((bx0, by0, bx1 - bx0, by1 - by0))
    # Join strips stacked on top of each other with the same x extent.
    rects.sort(key=lambda r: (round(r[0], 3), round(r[2], 3), r[1]))
    merged: list[Rect] = []
    for r in rects:
        if merged:
            m = merged[-1]
            if (abs(m[0] - r[0]) < 1e-3 and abs(m[2] - r[2]) < 1e-3
                    and abs(m[1] + m[3] - r[1]) < 1e-3):
                merged[-1] = (m[0], m[1], m[2], m[3] + r[3])
                continue
        merged.append(r)
    return merged


def outside_distance(bounds: Bounds, usable: Bounds) -> float:
    """How far a bounding box reaches past the usable rectangle (0 when
    it is inside)."""
    return max(
        usable[0] - bounds[0], bounds[2] - usable[2],
        usable[1] - bounds[1], bounds[3] - usable[3], 0.0,
    )


def off_stone_distance(shape: BaseGeometry, stone: Polygon) -> float:
    """How far a shape reaches past the stone outline (0 when it is on
    the stone)."""
    extra = shape.difference(stone)
    if extra.is_empty or extra.area <= 1e-4:
        return 0.0
    worst = 0.0
    for poly in _polygons(extra):
        for c in poly.exterior.coords:
            worst = max(worst, Point(c).distance(stone))
    return worst


def extended_bounds(
    stone: Polygon, usable: Bounds, max_outside: Optional[float],
) -> Bounds:
    """The usable rectangle pushed outwards, side by side, as far as the
    stone (and ``max_outside``) allows while staying a rectangle on the
    stone. Two push orders are tried; the larger rectangle wins."""
    stone_tol = stone.buffer(0.01)
    sx0, sy0, sx1, sy1 = stone.bounds

    def strip(cur: Bounds, side: str, d: float):
        x0, y0, x1, y1 = cur
        if side == "left":
            return box(x0 - d, y0, x0, y1)
        if side == "right":
            return box(x1, y0, x1 + d, y1)
        if side == "bottom":
            return box(x0, y0 - d, x1, y0)
        return box(x0, y1, x1, y1 + d)

    def push(cur: Bounds, side: str) -> Bounds:
        x0, y0, x1, y1 = cur
        limit = {
            "left": x0 - sx0, "right": sx1 - x1,
            "bottom": y0 - sy0, "top": sy1 - y1,
        }[side]
        if max_outside is not None:
            limit = min(limit, max_outside)
        if limit <= 0.1:
            return cur
        if stone_tol.contains(strip(cur, side, limit)):
            d = limit
        else:
            lo, hi = 0.0, limit
            for _ in range(24):
                mid = (lo + hi) / 2.0
                if stone_tol.contains(strip(cur, side, mid)):
                    lo = mid
                else:
                    hi = mid
            d = lo
        d = math.floor(d * 10.0) / 10.0
        if d <= 0.0:
            return cur
        if side == "left":
            return (x0 - d, y0, x1, y1)
        if side == "right":
            return (x0, y0, x1 + d, y1)
        if side == "bottom":
            return (x0, y0 - d, x1, y1)
        return (x0, y0, x1, y1 + d)

    best = usable
    best_area = (usable[2] - usable[0]) * (usable[3] - usable[1])
    for order in (("left", "right", "bottom", "top"),
                  ("bottom", "top", "left", "right")):
        cur = usable
        for side in order:
            cur = push(cur, side)
        area = (cur[2] - cur[0]) * (cur[3] - cur[1])
        if area > best_area + 1e-6:
            best, best_area = cur, area
    return best


def defect_shape(d: DefectSpec) -> BaseGeometry:
    """The damaged area: its polygon, its box, or - for a sticker whose
    damage size is not known - the marked point."""
    if not d.size_known:
        return Point(d.x, d.y)
    if d.polygon:
        poly = polygon_of(d.polygon)
        if poly is not None:
            return poly
    return box(d.x, d.y, d.x + d.w, d.y + d.h)


def shape_hits_defect(shape: BaseGeometry, d: DefectSpec) -> bool:
    """True when a placed piece lies over the defect (more than a
    hairline)."""
    area = defect_shape(d)
    if area.geom_type == "Point":
        return shape.buffer(-0.01).contains(area)
    return shape.intersects(area) and shape.intersection(area).area > 1e-3

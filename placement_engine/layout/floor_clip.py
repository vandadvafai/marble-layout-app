"""Clip a layout piece to the actual floor boundary.

A generated tile (or an editor-rebuilt rectangle) can extend past the
real floor outline — the strip that falls OUTSIDE the boundary is not
stone the fabricator has to cut, so it must not count toward the piece's
required slab size. Every fit decision (inventory matching, assignment
feasibility, factory export) must use the piece intersected with the
floor:

    required_piece = piece_polygon ∩ (boundary − holes)

This module is the single source of that intersection. It lives next to
the layout package (not the API) so the matcher, the exporter and any
future consumer share one implementation, and it depends only on
``TargetGeometry`` + shapely (already a project dependency).
"""

from __future__ import annotations

from shapely.geometry import (
    GeometryCollection,
    MultiPolygon,
    Polygon as ShPolygon,
)

from placement_engine.target_area.dxf_target import TargetGeometry

Point = tuple[float, float]

# Area removed (mm²) below which a clip is treated as a no-op — guards
# against Shapely returning a numerically-different-but-identical shape.
_CLIP_EPS_AREA = 1.0


def _floor_shape(target: TargetGeometry) -> ShPolygon:
    """The usable floor as a shapely polygon: boundary minus holes."""
    floor = ShPolygon(target.boundary, holes=target.holes or [])
    if not floor.is_valid:
        floor = floor.buffer(0)
    return floor


def _largest_polygon(geom) -> ShPolygon | None:
    """Pick the largest polygonal component of an intersection result.

    An intersection can come back as a Polygon, a MultiPolygon (a hole
    split the piece into pieces), or a GeometryCollection (with stray
    lines/points from edge-touching). We want the biggest real area.
    """
    if geom.is_empty:
        return None
    if isinstance(geom, ShPolygon):
        return geom if geom.area > 0 else None
    if isinstance(geom, (MultiPolygon, GeometryCollection)):
        polys = [g for g in geom.geoms if isinstance(g, ShPolygon) and g.area > 0]
        if not polys:
            return None
        return max(polys, key=lambda g: g.area)
    return None


def _bbox_dims(coords: list[Point]) -> tuple[float, float]:
    xs = [p[0] for p in coords]
    ys = [p[1] for p in coords]
    return max(xs) - min(xs), max(ys) - min(ys)


def clip_piece_to_floor(
    polygon: list[Point], target: TargetGeometry,
) -> tuple[list[Point] | None, bool]:
    """Intersect ``polygon`` with the floor (boundary − holes).

    Returns ``(clipped_ring, was_clipped)``:
      * ``clipped_ring`` — exterior ring (closed) of the largest
        in-floor component, or ``None`` when the piece lies entirely
        outside the floor (a degenerate layout).
      * ``was_clipped`` — True when the intersection is meaningfully
        smaller than the input (part of the piece was outside the
        floor), so callers can flag "clipped to floor boundary".
    """
    if not polygon or len(polygon) < 3:
        return None, False
    piece = ShPolygon(polygon)
    if not piece.is_valid:
        piece = piece.buffer(0)
    if piece.is_empty or piece.area <= 0:
        return None, False

    inter = piece.intersection(_floor_shape(target))
    largest = _largest_polygon(inter)
    if largest is None:
        return None, True

    ring = [(float(x), float(y)) for x, y in largest.exterior.coords]
    # "Clipped" means real stone was removed — measured by area, so an
    # L-shaped clip whose bounding box is unchanged still reads as
    # clipped. (The required DIMENSIONS still come from the clipped
    # bbox; this flag is purely informational.)
    was_clipped = (piece.area - inter.area) > _CLIP_EPS_AREA
    return ring, was_clipped


def clipped_required_dims(
    polygon: list[Point], target: TargetGeometry,
) -> tuple[float, float, bool]:
    """Required slab (width, height) for a piece after floor-clipping.

    The required stone is the clipped in-floor geometry; its bounding
    box is the smallest rectangle a slab must cover. Falls back to the
    raw polygon bbox when the piece is fully outside the floor (it won't
    fit anything, but we never raise). Returns ``(w, h, was_clipped)``.
    """
    ring, was_clipped = clip_piece_to_floor(polygon, target)
    if ring is None:
        w, h = _bbox_dims(polygon) if polygon and len(polygon) >= 2 else (0.0, 0.0)
        return w, h, was_clipped
    w, h = _bbox_dims(ring)
    return w, h, was_clipped

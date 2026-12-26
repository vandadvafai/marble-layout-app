"""Make room for the blade in a plan that was drawn by hand.

Designers draw pieces touching: no blade gap. Two pieces drawn 0 to one
blade apart share one cut, so they are moved apart until the gap is
exactly the blade width - if there is room. Every move is reported.

Pieces are handled as sets of rectangles (a plain piece is one
rectangle; a piece kept to its real outline is the rectangles that cover
it), first along the slab length, then along the slab width.

Used by the check endpoint and for vein-locked pieces. The independent
checker does NOT import this module: it only sees the result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

Rect = tuple[float, float, float, float]    # x, y, w, h
Bounds = tuple[float, float, float, float]  # x0, y0, x1, y1

# Drawing noise: pieces that overlap by less than this count as touching.
_TOUCH = 0.05
_TOL = 1e-6


@dataclass
class SpreadResult:
    # piece key -> (dx, dy) in mm, only for pieces that moved
    moves: dict[str, tuple[float, float]] = field(default_factory=dict)
    # one entry per group of pieces that could not be moved apart
    no_room: list[dict] = field(default_factory=list)


def _axis(rect: Rect, along_x: bool) -> tuple[float, float, float, float]:
    """``(lo, hi)`` along the axis and ``(lo, hi)`` across it."""
    x, y, w, h = rect
    return (x, x + w, y, y + h) if along_x else (y, y + h, x, x + w)


def _spread_axis(
    rects: Sequence[Sequence[Rect]], along_x: bool, blade: float,
    lo_bound: float, hi_bound: float,
) -> tuple[list[float], list[tuple[list[int], float]]]:
    """Shift per piece along one axis, and the groups with no room as
    ``(piece indexes, room needed)``."""
    n = len(rects)
    reach = blade * max(n, 1)
    need: dict[tuple[int, int], float] = {}
    for i in range(n):
        for j in range(i + 1, n):
            for a in rects[i]:
                a0, a1, p0, p1 = _axis(a, along_x)
                for b in rects[j]:
                    b0, b1, q0, q1 = _axis(b, along_x)
                    if min(p1, q1) - max(p0, q0) <= 0.01:
                        continue
                    if a1 <= b0 + _TOUCH:
                        key, c = (i, j), blade - (b0 - a1)
                    elif b1 <= a0 + _TOUCH:
                        key, c = (j, i), blade - (a0 - b1)
                    else:
                        continue  # a real overlap: reported by the check
                    if c > -reach and c > need.get(key, -1e18):
                        need[key] = c
    if not any(c > 1e-3 for c in need.values()):
        return [0.0] * n, []

    shift = [0.0] * n
    settled = False
    for _ in range(n + 2):
        changed = False
        for (i, j), c in need.items():
            if shift[i] + c > shift[j] + 1e-9:
                shift[j] = shift[i] + c
                changed = True
        if not changed:
            settled = True
            break
    if not settled:
        # Pieces locked around each other: no way to open every gap.
        tight = sorted({k for (i, j), c in need.items() if c > 1e-3 for k in (i, j)})
        return [0.0] * n, [(tight, blade)]

    # Pieces that push each other move as one group.
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for (i, j), c in need.items():
        if shift[j] > 1e-9 and abs(shift[j] - (shift[i] + c)) < 1e-6:
            parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    def extent(i: int) -> tuple[float, float]:
        los, his = zip(*[(_axis(r, along_x)[0], _axis(r, along_x)[1]) for r in rects[i]])
        return min(los), max(his)

    no_room: list[tuple[list[int], float]] = []
    for members in groups.values():
        grown = max(shift[i] for i in members)
        if grown <= 1e-9:
            continue
        over = 0.0
        for i in members:
            lo, hi = extent(i)
            over = max(over, hi + shift[i] - max(hi_bound, hi))
        if over > _TOL:
            # Out of room at the far end: slide the whole group back.
            fits = True
            for i in members:
                lo, _hi = extent(i)
                if lo + shift[i] - over < min(lo_bound, lo) - _TOL:
                    fits = False
            if fits:
                for (i, j), c in need.items():
                    if j in members and i not in members:
                        if shift[j] - over - shift[i] < c - 1e-6:
                            fits = False
            if not fits:
                for i in members:
                    shift[i] = 0.0
                no_room.append((sorted(members), grown))
                continue
            for i in members:
                shift[i] -= over
    return shift, no_room


def spread_for_blade(
    items: Sequence[tuple[str, Sequence[Rect]]], blade: float, bounds: Bounds,
) -> SpreadResult:
    """Move pieces that were drawn closer than the blade apart.

    ``items`` is ``(piece key, rectangles)`` per piece; ``bounds`` is the
    area the pieces may use. A piece is never pushed further out of the
    bounds than it was drawn.
    """
    result = SpreadResult()
    if len(items) < 2 or blade <= 0:
        return result
    keys = [k for k, _ in items]
    rects = [list(r) for _, r in items]
    dx, no_x = _spread_axis(rects, True, blade, bounds[0], bounds[2])
    moved = [
        [(x + dx[i], y, w, h) for x, y, w, h in rects[i]] for i in range(len(rects))
    ]
    dy, no_y = _spread_axis(moved, False, blade, bounds[1], bounds[3])
    for i, key in enumerate(keys):
        if abs(dx[i]) > 1e-6 or abs(dy[i]) > 1e-6:
            result.moves[key] = (round(dx[i], 3), round(dy[i], 3))
    for axis, groups in (("length", no_x), ("width", no_y)):
        for members, grown in groups:
            result.no_room.append({
                "along": axis,
                "pieces": [keys[i] for i in members],
                "needed_mm": round(grown, 2),
            })
    return result

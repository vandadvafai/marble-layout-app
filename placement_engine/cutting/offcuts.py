"""Leftover rectangles on a slab and what happens to each.

The leftovers are worked out from the finished geometry: the usable
slab area minus the pieces, the blade bands of the cuts and the strips
where the blade runs on past the end of a cut. Nothing here reads the
planner's internal state.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from placement_engine.cutting.rules import CuttingRules

EPS = 1e-6
Rect = tuple[float, float, float, float]

KEEP_AS_STOCK = "keep_as_stock"
RETURN_TO_CUSTOMER = "return_to_customer"
SAMPLE = "sample"
DISCARD = "discard"
REUSABLE = (KEEP_AS_STOCK, RETURN_TO_CUSTOMER)


def classify_offcut(
    length_mm: float, width_mm: float, ownership: str, rules: CuttingRules,
) -> str:
    """Company stone: kept as stock only if BOTH sides are strictly over
    the company minimum, otherwise it is a sample. Customer stone:
    returned only if the SHORT side is strictly over the customer
    minimum, otherwise discarded."""
    long_side = max(length_mm, width_mm)
    short_side = min(length_mm, width_mm)
    if ownership == "customer":
        if short_side > rules.customer_offcut_min_mm.value:
            return RETURN_TO_CUSTOMER
        return DISCARD
    min_long, min_short = rules.company_offcut_min_mm.value
    if long_side > min_long and short_side > min_short:
        return KEEP_AS_STOCK
    return SAMPLE


def _overlaps(a: Rect, b: Rect) -> bool:
    return (
        a[0] < b[0] + b[2] - EPS and b[0] < a[0] + a[2] - EPS
        and a[1] < b[1] + b[3] - EPS and b[1] < a[1] + a[3] - EPS
    )


def _subtract(r: Rect, o: Rect) -> list[Rect]:
    """``r`` minus ``o`` as up to four rectangles. Of the two ways to
    split, keep the one that leaves the bigger single rectangle."""
    rx, ry, rw, rh = r
    rx2, ry2 = rx + rw, ry + rh
    ox, oy = max(o[0], rx), max(o[1], ry)
    ox2, oy2 = min(o[0] + o[2], rx2), min(o[1] + o[3], ry2)

    # A: left / right keep the full height.
    a: list[Rect] = []
    if ox - rx > EPS:
        a.append((rx, ry, ox - rx, rh))
    if rx2 - ox2 > EPS:
        a.append((ox2, ry, rx2 - ox2, rh))
    if oy - ry > EPS:
        a.append((ox, ry, ox2 - ox, oy - ry))
    if ry2 - oy2 > EPS:
        a.append((ox, oy2, ox2 - ox, ry2 - oy2))

    # B: bottom / top keep the full width.
    b: list[Rect] = []
    if oy - ry > EPS:
        b.append((rx, ry, rw, oy - ry))
    if ry2 - oy2 > EPS:
        b.append((rx, oy2, rw, ry2 - oy2))
    if ox - rx > EPS:
        b.append((rx, oy, ox - rx, oy2 - oy))
    if rx2 - ox2 > EPS:
        b.append((ox2, oy, rx2 - ox2, oy2 - oy))

    best_a = max((w * h for _, _, w, h in a), default=0.0)
    best_b = max((w * h for _, _, w, h in b), default=0.0)
    return a if best_a >= best_b else b


def _merge(rects: list[Rect]) -> list[Rect]:
    """Join rectangles that share a full side."""
    changed = True
    while changed:
        changed = False
        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                a, b = rects[i], rects[j]
                merged = None
                if abs(a[0] - b[0]) < EPS and abs(a[2] - b[2]) < EPS:
                    if abs(a[1] + a[3] - b[1]) < EPS:
                        merged = (a[0], a[1], a[2], a[3] + b[3])
                    elif abs(b[1] + b[3] - a[1]) < EPS:
                        merged = (a[0], b[1], a[2], a[3] + b[3])
                elif abs(a[1] - b[1]) < EPS and abs(a[3] - b[3]) < EPS:
                    if abs(a[0] + a[2] - b[0]) < EPS:
                        merged = (a[0], a[1], a[2] + b[2], a[3])
                    elif abs(b[0] + b[2] - a[0]) < EPS:
                        merged = (b[0], a[1], a[2] + b[2], a[3])
                if merged is not None:
                    rects[i] = merged
                    del rects[j]
                    changed = True
                    break
            if changed:
                break
    return rects


def leftover_rectangles(
    usable: Rect, obstacles: Iterable[Rect], min_side: float,
) -> list[Rect]:
    """Rectangles of the usable area not touched by any obstacle, largest
    first. Strips with a short side under ``min_side`` are left out."""
    rects: list[Rect] = [usable]
    for o in obstacles:
        nxt: list[Rect] = []
        for r in rects:
            if _overlaps(r, o):
                nxt.extend(_subtract(r, o))
            else:
                nxt.append(r)
        rects = nxt
    rects = _merge(rects)
    rects = [r for r in rects if min(r[2], r[3]) >= min_side - EPS]
    rects.sort(key=lambda r: (-round(r[2] * r[3], 3), r[1], r[0]))
    return rects


def touches_any(rect: Rect, others: Sequence[Rect]) -> bool:
    return any(_overlaps(rect, o) for o in others)

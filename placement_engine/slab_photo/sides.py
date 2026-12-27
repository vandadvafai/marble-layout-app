"""Straighten the stone's edge where a dark vein was mistaken for table.

A slab is sawn: it has four straight sides. A dark vein that runs out at
the edge looks like the dark table, so the outline found from colour has a
notch there. A corner that has really broken off also leaves a gap. The
two are told apart like this:

1. one straight line is fitted to each side. Notches only ever cut INTO
   the stone, so the line follows the parts that agree with each other and
   ignores the rest;
2. every gap between the lines and the outline is looked at where it meets
   the line. If the stone's edge can still be seen right on the line, all
   along the gap, the gap is a vein and is filled. If not, the table (rails,
   rollers, floor) shows through: that part of the stone is gone and the
   gap stays.

When in doubt the gap stays: that leads to an inspection, never to a
rectangle over missing stone.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

SIDES = ("top", "right", "bottom", "left")

# How far a point of the edge may lie from its side's line.
FIT_MM = 5.0
# A side leans by this much at the most (tangent; stones are not always
# rectangles).
MAX_LEAN = 0.30
# At least this share of a side must lie on its line.
MIN_SUPPORT = 0.20
# Gaps shallower than this do not matter (the touch tolerance is 10 mm).
SHALLOW_MM = 6.0
# Filled gaps wider and deeper than this are reported.
REPORT_MM = 15.0
# Where the stone's edge is looked for: this far on both sides of the line.
SEARCH_MM = 18.0
# A sharp change of colour must lie this close to the line, and the strips
# on both sides of it (from, to) must differ as well.
ON_LINE_MM = 6.0
STRIP_MM = (5.0, 15.0)
# How strong the change must be (Lab), and along how much of the gap.
EDGE_CONTRAST = 12.0
EDGE_SHARE = 0.75


@dataclass
class Straightened:
    mask: np.ndarray
    # Sides where a notch of some size was filled, and sides / corners with a gap that
    # was left because the table shows through.
    filled: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)


def _profile(mask: np.ndarray, side: str) -> tuple[np.ndarray, np.ndarray]:
    """For each position along a side, how far in the stone begins:
    ``(along, across)`` with ``across`` in picture coordinates."""
    m = mask > 0
    if side in ("left", "right"):
        m = m.T
    along = np.nonzero(m.any(axis=0))[0]
    if side in ("top", "left"):
        across = m.argmax(axis=0)[along]
    else:
        across = (m.shape[0] - 1 - m[::-1].argmax(axis=0))[along]
    return along.astype(np.float64), across.astype(np.float64)


def _fit(along: np.ndarray, across: np.ndarray, inward: int, tol: float):
    """The line ``across = a * along + b`` of one side, or ``None``.
    ``inward`` is +1 when the stone lies at larger ``across``."""
    n = len(along)
    if n < 40:
        return None
    # The outermost few percent belong to the neighbouring sides.
    lo, hi = np.quantile(along, [0.02, 0.98])
    keep = (along >= lo) & (along <= hi)
    s, t = along[keep], across[keep]
    pick = np.unique(np.linspace(0, len(s) - 1, 90).round().astype(int))
    i, j = np.triu_indices(len(pick), 1)
    i, j = pick[i], pick[j]
    far = s[j] - s[i] > 0.08 * (hi - lo)
    i, j = i[far], j[far]
    a = (t[j] - t[i]) / (s[j] - s[i])
    ok = np.abs(a) <= MAX_LEAN
    a, b = a[ok], (t[i] - a * s[i])[ok]
    if not len(a):
        return None
    thin = slice(None, None, max(1, len(s) // 400))
    support = (np.abs(t[None, thin] - a[:, None] * s[None, thin] - b[:, None]) <= tol).mean(axis=1)
    top = support.max()
    if top < MIN_SUPPORT:
        return None
    # Among the lines with nearly as much support, the outermost one: the
    # inner side of a long vein can be straight too, the stone's edge is
    # further out.
    good = np.nonzero(support >= max(MIN_SUPPORT, 0.6 * top))[0]
    mid = (lo + hi) / 2.0
    depth = inward * (a[good] * mid + b[good])
    outer = good[depth <= depth.min() + 2 * tol]
    best = outer[np.argmax(support[outer])]
    a0, b0 = a[best], b[best]
    for _ in range(3):
        near = np.abs(t - a0 * s - b0) <= tol
        if near.sum() < 10:
            break
        a0, b0 = np.polyfit(s[near], t[near], 1)
    return float(a0), float(b0)


def _cross(row, col) -> tuple[float, float]:
    """Where ``y = a x + b`` (top/bottom) meets ``x = c y + d`` (left/right)."""
    a, b = row
    c, d = col
    x = (c * b + d) / (1.0 - a * c)
    return x, a * x + b


def _edge_visible(lab: np.ndarray, mouth: np.ndarray, inward: np.ndarray,
                  mm_per_px: float) -> float:
    """Share of the ``mouth`` (points on the line, x y) where the stone's
    edge can be seen: a sharp change of colour right on the line, with
    something else on each side of it."""
    h, w = lab.shape[:2]
    reach = max(6, int(round(SEARCH_MM / mm_per_px)))
    steps = np.arange(-reach, reach + 1)
    pts = mouth[:, None, :] + steps[None, :, None] * inward[None, None, :]
    x = np.clip(pts[..., 0].round().astype(int), 0, w - 1)
    y = np.clip(pts[..., 1].round().astype(int), 0, h - 1)
    colours = lab[y, x]
    # Change between points three pixels apart.
    change = np.linalg.norm(colours[:, 3:] - colours[:, :-3], axis=2)
    on_line = np.abs(steps[:-3] + 1.5) <= max(1.5, ON_LINE_MM / mm_per_px)
    sharp = change[:, on_line].max(axis=1) >= EDGE_CONTRAST
    far = steps * mm_per_px
    inside = (far >= STRIP_MM[0]) & (far <= STRIP_MM[1])
    outside = (far <= -STRIP_MM[0]) & (far >= -STRIP_MM[1])
    if not inside.any():                       # a very coarse photo
        inside, outside = steps == 1, steps == -1
    differs = np.linalg.norm(
        colours[:, inside].mean(axis=1) - colours[:, outside].mean(axis=1), axis=1,
    ) >= EDGE_CONTRAST
    return float((sharp & differs).mean())


def straighten(mask: np.ndarray, lab: np.ndarray, mm_per_px: float) -> Straightened:
    """``mask`` (non-zero = stone) with the notches of dark veins filled.
    ``lab`` is the picture in Lab colours, the same size; ``mm_per_px``
    its scale."""
    out = Straightened(mask.copy())
    tol = max(1.5, FIT_MM / mm_per_px)
    lines = {}
    for side in SIDES:
        line = _fit(*_profile(mask, side), 1 if side in ("top", "left") else -1, tol)
        if line is None:
            return out                 # not a slab with four sides: leave it alone
        lines[side] = line
    corners = [
        _cross(lines["top"], lines["left"]), _cross(lines["top"], lines["right"]),
        _cross(lines["bottom"], lines["right"]), _cross(lines["bottom"], lines["left"]),
    ]
    quad = np.zeros_like(mask)
    cv2.fillPoly(quad, [np.round(np.array(corners)).astype(np.int32)], 255)
    gaps = cv2.subtract(quad, mask)

    pts = np.array(corners)
    middle = pts.mean(axis=0)
    ends = {"top": (0, 1), "right": (1, 2), "bottom": (2, 3), "left": (3, 0)}
    # The mouth of a gap is read a little inside the line, where the
    # outline itself no longer wobbles.
    shallow = SHALLOW_MM / mm_per_px
    n, labels, stats, _ = cv2.connectedComponentsWithStats(gaps, 4)
    mouths: dict[int, list[tuple[str, float, int]]] = {}
    for side, (i, j) in ends.items():
        p, q = pts[i], pts[j]
        length = float(np.hypot(*(q - p)))
        if length < 10:
            return out
        along = (q - p) / length
        inward = np.array([-along[1], along[0]])
        if np.dot(middle - p, inward) < 0:
            inward = -inward
        line = p + np.arange(0, length, 1.0)[:, None] * along
        probe = (line + shallow * inward).round().astype(int)
        px = np.clip(probe[:, 0], 0, mask.shape[1] - 1)
        py = np.clip(probe[:, 1], 0, mask.shape[0] - 1)
        ids = labels[py, px]
        for k in np.unique(ids[ids > 0]):
            mouth = line[ids == k]
            mouths.setdefault(int(k), []).append(
                (side, _edge_visible(lab, mouth, inward, mm_per_px), len(mouth)))
    filled, kept = set(), set()
    for k in range(1, n):
        seen = mouths.get(k)
        if not seen:                   # a shallow wobble along the line
            out.mask[labels == k] = 255
            continue
        # A gap round a corner opens on two sides: both must show an edge.
        if all(share >= EDGE_SHARE for _, share, _ in seen):
            gap = np.pad((labels == k).astype(np.uint8), 1)
            out.mask[labels == k] = 255
            if 2 * cv2.distanceTransform(gap, cv2.DIST_L2, 5).max() * mm_per_px >= REPORT_MM:
                filled.update(side for side, _, _ in seen)
        else:
            kept.update(side for side, _, _ in seen)
    out.filled = [s for s in SIDES if s in filled]
    out.kept = [s for s in SIDES if s in kept]
    return out

"""Put the stone's outline on its sawn edges.

A slab is sawn: it has four straight sides. The outline found from colour
goes wrong in two ways: a dark vein that runs out at the edge looks like
the dark table (a notch), and a light rail under the stone looks like stone
(a strip too much). A corner that has really broken off must stay a gap.

1. one straight line is fitted to each side of the outline;
2. the line is moved to where the photo shows one sharp edge all along it.
   Only the sawn edge does that: rails are interrupted by rollers, veins
   are not straight. What lies outside the four lines is not stone;
3. a gap inside the lines is a vein when the sawn edge can be seen along it
   and it is not smooth like the table. It is filled. Any other gap stays;
4. where the sawn edge cannot be seen on the line, smooth table between the
   line and the first edge further in is taken off: a broken corner with
   the table behind it.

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
# Gaps narrower than this are filled without a look at what is in them.
SMALL_MM = 15.0
# Filled gaps wider and deeper than this are reported.
REPORT_MM = 100.0
# The sawn edge is looked for this far outside and inside the first line:
# a light rail under the stone can pass for stone, so the true edge may lie
# further in.
LOOK_OUT_MM, LOOK_IN_MM = 20.0, 60.0
# The two ends of a side are moved by nearly the same distance.
MAX_TURN_MM = 45.0
# Lines this close together are one and the same edge.
SAME_LINE_MM = 5.0
# A sharp change of colour (Lab) is an edge ...
EDGE_CONTRAST = 12.0
# ... and a line with an edge along this share of it is the sawn edge.
LINE_SHARE = 0.70
# How far from the line an edge still counts as lying on it.
ON_LINE_MM = 3.0
# A gap is stone when at least this share of it has texture. Grey values
# change by 2 or 3 over GRAIN_MM on the table, by about 20 on dark stone.
ROUGH, ROUGH_SHARE, ROUGH_MM, GRAIN_MM = 8.0, 0.60, 14.0, 2.0
# A stretch this long without the sawn edge on it is looked at as a break.
BREAK_MM = 30.0
# ... and two of them this close together are one.
BRIDGE_MM = 200.0
# How far in a break is looked for behind it, and how much room the border
# of what shows through the break gets.
BEHIND_MM, HALO_MM = 400.0, 9.0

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


def _across(lab: np.ndarray, line: np.ndarray, inward: np.ndarray, steps: np.ndarray):
    """Is there a sharp change of colour, for each point of the line and
    each step across it? ``(points, steps)``, 0 or 1."""
    h, w = lab.shape[:2]
    pts = line[:, None, :] + steps[None, :, None] * inward[None, None, :]
    x = np.clip(pts[..., 0].round().astype(int), 0, w - 1)
    y = np.clip(pts[..., 1].round().astype(int), 0, h - 1)
    colours = lab[y, x]
    sharp = np.zeros(colours.shape[:2], np.uint8)
    sharp[:, 2:-2] = np.linalg.norm(colours[:, 4:] - colours[:, :-4], axis=2) >= EDGE_CONTRAST
    return cv2.dilate(sharp, np.ones((1, 3), np.uint8))


def _to_sawn_edge(lab, p, q, inward, mm_per_px):
    """The line from ``p`` to ``q`` moved (each end by itself) to where the
    most of it lies on a sharp edge. ``(p, q, share)``."""
    length = float(np.hypot(*(q - p)))
    u = np.linspace(0.03, 0.97, 400)
    line = p + u[:, None] * (q - p)
    steps = np.arange(-int(LOOK_OUT_MM / mm_per_px), int(LOOK_IN_MM / mm_per_px) + 1)
    sharp = _across(lab, line, inward, steps)
    n, rows = len(steps), np.arange(len(u))[:, None]
    ends = np.arange(n)
    turn = int(MAX_TURN_MM / mm_per_px)
    shares = np.full((n, n), -1.0, np.float32)
    for a in ends:                              # shift at p; all shifts at q
        near = ends[max(0, a - turn):a + turn + 1]
        idx = (a * (1 - u)[:, None] + near[None] * u[:, None]).round().astype(int)
        # Between equals, the one least turned from the first line.
        shares[a, near] = sharp[rows, idx].mean(axis=0) - 1e-4 * np.abs(near - a)
    # A grainy stone has small edges everywhere, so lines further in can
    # score as well: the sawn edge is the outermost of the good ones.
    middle = (ends[:, None] + ends[None]) / 2.0
    good = shares >= shares.max() - 0.03
    good &= middle <= middle[good].min() + SAME_LINE_MM / mm_per_px
    at = np.unravel_index(np.where(good, shares, -1.0).argmax(), shares.shape)
    best = float(shares[at])
    if length < 10 or best < LINE_SHARE:
        return p, q, best
    return p + steps[at[0]] * inward, q + steps[at[1]] * inward, best


def _rough(bgr: np.ndarray, mm_per_px: float, shape) -> np.ndarray:
    """Where the picture has texture, at the size ``shape``. The middle
    value of the changes nearby is taken, so one sharp rim (a roller, a
    rail) does not make the smooth table around it look like stone."""
    grey = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    step = max(1, int(round(GRAIN_MM / mm_per_px)))
    padded = cv2.copyMakeBorder(grey, step, step, step, step, cv2.BORDER_REPLICATE)
    change = np.maximum(
        cv2.absdiff(padded[2 * step:, step:-step], padded[:-2 * step, step:-step]),
        cv2.absdiff(padded[step:-step, 2 * step:], padded[step:-step, :-2 * step]))
    n = max(3, 2 * int(ROUGH_MM / mm_per_px / 2) + 1)
    middle = cv2.medianBlur(change, n)
    return cv2.resize(middle, (shape[1], shape[0]), interpolation=cv2.INTER_AREA) > ROUGH


def straighten(mask: np.ndarray, bgr: np.ndarray, mm_per_px: float,
               yellow: np.ndarray) -> Straightened:
    """``mask`` (non-zero = stone) put on the sawn edges. ``bgr`` is the
    picture, of any size, and ``yellow`` its rollers (non-zero);
    ``mm_per_px`` is the scale of the MASK."""
    out = Straightened(mask.copy())
    tol = max(1.5, FIT_MM / mm_per_px)
    lines = {}
    for side in SIDES:
        line = _fit(*_profile(mask, side), 1 if side in ("top", "left") else -1, tol)
        if line is None:
            return out                 # not a slab with four sides: leave it alone
        lines[side] = line
    pts = np.array([
        _cross(lines["top"], lines["left"]), _cross(lines["top"], lines["right"]),
        _cross(lines["bottom"], lines["right"]), _cross(lines["bottom"], lines["left"]),
    ])
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    k = bgr.shape[1] / mask.shape[1]             # mask pixels -> picture pixels
    fine = mm_per_px / k
    middle = pts.mean(axis=0)
    ends = {"top": (0, 1), "right": (1, 2), "bottom": (2, 3), "left": (3, 0)}
    moved, inwards, sure = {}, {}, set()
    for side, (i, j) in ends.items():
        p, q = pts[i], pts[j]
        length = float(np.hypot(*(q - p)))
        if length < 10:
            return out
        along = (q - p) / length
        inward = np.array([-along[1], along[0]])
        if np.dot(middle - p, inward) < 0:
            inward = -inward
        a, b, share = _to_sawn_edge(lab, (p + 0.5) * k - 0.5, (q + 0.5) * k - 0.5, inward, fine)
        moved[side], inwards[side] = (a, b), inward
        if share >= LINE_SHARE:
            sure.add(side)

    def meet(one: str, two: str) -> np.ndarray:
        (p, q), (r, s) = moved[one], moved[two]
        d, e = q - p, s - r
        t = np.linalg.solve(np.array([d, -e]).T, r - p)[0]
        return p + t * d
    pts = np.array([meet("top", "left"), meet("top", "right"),
                    meet("bottom", "right"), meet("bottom", "left")])
    quad = np.zeros_like(mask)
    small = (pts + 0.5) / k - 0.5
    cv2.fillPoly(quad, [np.round(small).astype(np.int32)], 255)
    # Outside a sawn edge there is no stone.
    ys, xs = np.nonzero(mask)
    for side in sure:
        p = (moved[side][0] + 0.5) / k - 0.5
        beyond = ((xs - p[0]) * inwards[side][0] + (ys - p[1]) * inwards[side][1]) < -0.7
        out.mask[ys[beyond], xs[beyond]] = 0
    rough = _rough(bgr, fine, mask.shape)
    roller = cv2.resize(yellow, (mask.shape[1], mask.shape[0]), interpolation=cv2.INTER_AREA) > 127

    # Along each side: where is the sawn edge seen on the line?
    reach = max(3, int(np.ceil(ON_LINE_MM / fine)))
    deep = int(LOOK_IN_MM / fine)
    where = {}
    table = np.zeros_like(mask)
    broken = np.zeros_like(mask)          # everything behind such a stretch
    mouth = np.zeros_like(mask)           # and what lies right at the line
    for side, (i, j) in ends.items():
        p, q = pts[i], pts[j]
        length = float(np.hypot(*(q - p)))
        along = (q - p) / length
        line = p + np.arange(0, length, 1.0)[:, None] * along
        sharp = _across(lab, line, inwards[side], np.arange(-reach - 2, deep + 3))
        seen = sharp[:, 2:2 * reach + 3].any(axis=1)
        where[side] = line
        # 4. Long stretches without the edge: how deep is the first one?
        size = max(3, int(BREAK_MM / fine))
        missing = np.convolve(np.pad(~seen, size, "edge"), np.ones(size) / size, "same")[size:-size] > 0.6
        # A break goes on where a rail happens to lie on the line for a
        # while, and up to the corner it is next to.
        runs = np.flatnonzero(np.diff(np.concatenate([[0], missing.astype(np.int8), [0]])))
        bridge, last = int(BRIDGE_MM / fine), -1
        for a, b in zip(runs[::2], runs[1::2]):
            if b - a < size:
                missing[a:b] = False
                continue
            if last < 0:
                last = 0 if a <= bridge / 2 else a
            if a - last <= bridge:
                missing[last:a] = True
            last = b
        if last >= 0 and len(missing) - last <= bridge / 2:
            missing[last:] = True
        rest = sharp[:, 2 * reach + 3:]
        depth = np.where(rest.any(axis=1), rest.argmax(axis=1), 0) + reach
        n, labels = cv2.connectedComponents(missing.astype(np.uint8)[None])
        for m in range(1, n):
            at = np.nonzero(labels[0] == m)[0]
            if len(at) < size:
                continue
            far = line[at] + BEHIND_MM / fine * inwards[side]
            ring = np.vstack([line[at], far[::-1]])
            cv2.fillPoly(broken, [np.round((ring + 0.5) / k - 0.5).astype(np.int32)], 255)
            lip = line[at] + 1.5 * HALO_MM / fine * inwards[side]
            ring = np.vstack([line[at], lip[::-1]])
            cv2.fillPoly(mouth, [np.round((ring + 0.5) / k - 0.5).astype(np.int32)], 255)
            if side not in sure:
                continue
            inner = line[at] + depth[at][:, None] * inwards[side]
            ring = np.vstack([line[at], inner[::-1]])
            cv2.fillPoly(table, [np.round((ring + 0.5) / k - 0.5).astype(np.int32)], 255)
    lost = (table > 0) & ~rough & (quad > 0)
    lost = cv2.morphologyEx(lost.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    out.mask[lost > 0] = 0

    # 3. The gaps between the outline and the lines. A broken corner and a
    # vein are often one gap, so it is judged piece by piece: behind a
    # stretch without the sawn edge, what is smooth stays a gap (with the
    # borders of what shows there); the rest must be stone by its look.
    gaps = cv2.subtract(quad, out.mask)
    halo = max(1, int(round(HALO_MM / mm_per_px)))
    behind = (broken > 0) & (gaps > 0)
    # The table reaches the line; a smooth patch further in is stone.
    _, parts = cv2.connectedComponents((behind & (~rough | roller)).astype(np.uint8), connectivity=4)
    shows = np.isin(parts, np.unique(parts[(mouth > 0) & (parts > 0)]))
    stay = cv2.dilate((shows & (parts > 0)).astype(np.uint8), np.ones((2 * halo + 1, 2 * halo + 1), np.uint8))
    stay = ((stay > 0) & behind) | (lost > 0)
    rest = np.where((gaps > 0) & ~stay, 255, 0).astype(np.uint8)
    n, labels, _, _ = cv2.connectedComponentsWithStats(rest, 4)
    filled, kept = set(), set()

    def near_sides(own: np.ndarray) -> list[str]:
        found = []
        for side in SIDES:
            probe = where[side] + SHALLOW_MM / fine * inwards[side]
            probe = ((probe + 0.5) / k - 0.5).round().astype(int)
            if own[np.clip(probe[:, 1], 0, mask.shape[0] - 1),
                   np.clip(probe[:, 0], 0, mask.shape[1] - 1)].any():
                found.append(side)
        return found
    for g in range(1, n):
        own = labels == g
        size = 2 * cv2.distanceTransform(
            np.pad(own.astype(np.uint8), 1), cv2.DIST_L2, 5).max() * mm_per_px
        good = size < SMALL_MM or float(rough[own].mean()) >= ROUGH_SHARE
        if good and (own & behind).any():
            # Next to a break: stone hangs on to the stone more than it
            # borders on the table (a wheel, the end of a rail).
            rim = (cv2.dilate(own.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & ~own
            good = np.count_nonzero(rim & (out.mask > 0)) > np.count_nonzero(rim & stay)
        if good:
            out.mask[own] = 255
            if size >= REPORT_MM:
                filled.update(near_sides(own))
        else:
            stay |= own
    # Slivers of a break are not worth a notch; a real one stays.
    stay = cv2.morphologyEx(stay.astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    out.mask[(quad > 0) & (gaps > 0)] = 255
    out.mask[stay] = 0
    kept.update(near_sides(stay))
    out.filled = [s for s in SIDES if s in filled]
    out.kept = [s for s in SIDES if s in kept]
    return out

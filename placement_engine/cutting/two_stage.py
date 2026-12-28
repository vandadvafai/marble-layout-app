"""Two-stage plans: the saw first, then cutting to size by hand.

For stone the vacuum cannot hold, no piece can be lifted out of the
blade's way. The saw then only makes the lines it can run without
reaching a piece within the run-out: long shared lines that cut full
strips. Every side it cannot reach is cut by hand afterwards.

Every side finished by hand needs extra stone beside it (``extra``), which
is waste. Two such sides facing each other each need their own. A piece
in ``saw_only`` (a vein-locked one) is never finished by hand: the strip it
lies in would have to be moved by hand first, and its position is lost.

This module only works out lines for pieces that are already placed, and
moves pieces a few millimetres apart where a hand cut needs the room. The
independent checker does NOT import it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Optional, Sequence

from placement_engine.cutting.cuts import (
    EPS,
    CutLimits,
    CutSeg,
    Frame,
    Rect,
    _blocks,
    _serves,
    band_key,
    piece_sides,
)

_SAME = 0.01


@dataclass
class HandSeg:
    """One side of one piece, cut to size by hand. ``strip`` is the extra
    stone beyond it."""

    piece: int
    side: str                    # left, right, bottom, top
    orient: str
    at: float                    # the finished edge of the piece
    start: float
    end: float
    strip: Rect


@dataclass
class Tight:
    """A side finished by hand that has less extra stone than it needs.
    ``low`` and ``high`` are the two pieces (``None`` = something that cannot
    move; both ``None`` = no way out)."""

    orient: str
    low: Optional[int]
    high: Optional[int]
    missing: float


@dataclass
class _Need:
    piece: int
    orient: str
    lo: float        # low edge of the blade band
    s0: float
    s1: float
    name: str        # left, right, bottom, top
    after: bool      # the band lies past the piece (right / top)

    def strip(self, extra: float, blade: float) -> tuple[float, float]:
        return (self.lo, self.lo + extra) if self.after else (
            self.lo + blade - extra, self.lo + blade)


def _needs(rects: Sequence[Rect], frame: Frame, blade: float) -> list[_Need]:
    out = []
    for i, r in enumerate(rects):
        for orient, lo, s0, s1 in piece_sides(r, frame, blade):
            a, b = (frame[0], frame[2]) if orient == "h" else (frame[1], frame[3])
            after = lo >= (r[1] if orient == "h" else r[0])
            name = {("h", True): "top", ("h", False): "bottom",
                    ("v", True): "right", ("v", False): "left"}[(orient, after)]
            out.append(_Need(i, orient, lo, max(s0, a), min(s1, b), name, after))
    return out


def _saw_lines(
    needs: Sequence[_Need], by_hand: set[int], rects: Sequence[Rect],
    standing: Sequence[Rect], frame: Frame, blade: float, run_out: float,
    limits: Optional[CutLimits], longest: Optional[float],
) -> list[tuple[CutSeg, list[int]]]:
    """The lines the saw can make without a clash, each with the sides
    that asked for it. Sides it cannot reach are added to ``by_hand``."""
    groups: dict[tuple, dict] = {}
    for n, side in enumerate(needs):
        if n in by_hand:
            continue
        a, b = (frame[0], frame[2]) if side.orient == "h" else (frame[1], frame[3])
        f0, f1, edge0, edge1, blocked = a, b, True, True, False
        for r in standing:
            ext = _blocks(side.orient, side.lo, blade, r)
            if ext is None:
                continue
            if ext[1] <= side.s0 + EPS:
                if ext[1] >= f0:
                    f0, edge0 = ext[1], False
            elif ext[0] >= side.s1 - EPS:
                if ext[0] <= f1:
                    f1, edge1 = ext[0], False
            else:
                blocked = True
        if (blocked or not edge0 and side.s0 - f0 < run_out - EPS
                or not edge1 and f1 - side.s1 < run_out - EPS
                or longest is not None and side.s1 - side.s0 > longest + EPS):
            by_hand.add(n)
            continue
        g = groups.setdefault(
            (band_key(side.orient, side.lo), round(f0, 3), round(f1, 3)),
            {"lo": side.lo, "a": a, "b": b, "e0": edge0, "e1": edge1, "n": []},
        )
        g["n"].append(n)
    out = []
    for key in sorted(groups):
        g = groups[key]
        orient = key[0][0]
        m0 = min(needs[n].s0 for n in g["n"])
        m1 = max(needs[n].s1 for n in g["n"])
        start = g["a"] if g["e0"] else m0
        end = g["b"] if g["e1"] else m1
        if longest is not None and end - start > longest + EPS:
            start, end = m0, m1
            if end - start > longest + EPS:
                by_hand.update(g["n"])
                continue
        if limits is not None:
            start, end = limits.fit(orient, g["lo"] + blade / 2.0, start, end, m0, m1)
        out.append((CutSeg(
            orient=orient, band_lo=g["lo"], start=start, end=end, blade=blade,
            serves=_serves(orient, g["lo"], start, end, blade, rects),
            start_on_edge=start <= g["a"] + EPS, end_on_edge=end >= g["b"] - EPS,
        ), g["n"]))
    return out


def _open_stretches(side: _Need, lines) -> list[tuple[float, float]]:
    """What no saw line covers of this side."""
    at, out = side.s0, []
    for a, b in sorted(
        (c.start, c.end) for c, _ in lines
        if c.orient == side.orient and abs(c.band_lo - side.lo) <= _SAME
    ):
        if a > at + _SAME:
            out.append((at, min(a, side.s1)))
        at = max(at, b)
        if at >= side.s1 - _SAME:
            break
    if at < side.s1 - _SAME:
        out.append((at, side.s1))
    return [(a, b) for a, b in out if b - a > _SAME]


def derive_two_stage(
    frame: Frame, rects: Sequence[Rect], blade: float, run_out: float, extra: float,
    blockers: Sequence[Rect] = (), limits: Optional[CutLimits] = None,
    max_cut_length: Optional[float] = None, saw_only: Collection[int] = (),
) -> tuple[list[CutSeg], list[HandSeg], list[Tight]]:
    """``(saw cuts, hand cuts, places that are too tight)``. The plan can
    be made when nothing is too tight."""
    needs = _needs(rects, frame, blade)
    standing = list(rects) + list(blockers)
    by_hand: set[int] = set()
    while True:
        lines = _saw_lines(needs, by_hand, rects, standing, frame, blade, run_out,
                           limits, max_cut_length)
        stretches = [
            (n, a, b) for n, side in enumerate(needs)
            for a, b in _open_stretches(side, lines)
        ]
        drop: Optional[list[int]] = None
        # Two lines partly inside each other: one hand cut instead.
        for i, (c, mine) in enumerate(lines):
            for d, other in lines[i + 1:]:
                if (c.orient == d.orient and _SAME < abs(c.band_lo - d.band_lo) < blade - _SAME
                        and min(c.end, d.end) - max(c.start, d.start) > _SAME):
                    drop = min((mine, other), key=lambda g: (
                        sum(needs[n].s1 - needs[n].s0 for n in g), g))
        # A saw line through the extra stone of a hand cut.
        for n, a, b in stretches:
            side = needs[n]
            lo, hi = side.strip(extra, blade)
            for c, mine in lines:
                if (drop is None and c.orient == side.orient
                        and min(c.end, b) - max(c.start, a) > _SAME
                        and min(c.band_lo + blade, hi) - max(c.band_lo, lo) > _SAME):
                    drop = mine
        if drop is None:
            break
        by_hand.update(drop)

    tight = [Tight(needs[n].orient, None, None, 0.0)
             for n, _, _ in stretches if needs[n].piece in saw_only]
    hand: list[HandSeg] = []
    strips: list[Rect] = []
    for n, a, b in stretches:
        side = needs[n]
        lo, hi = side.strip(extra, blade)
        f0, f1 = (frame[1], frame[3]) if side.orient == "h" else (frame[0], frame[2])
        if lo < f0 - _SAME or hi > f1 + _SAME:
            missing = max(f0 - lo, hi - f1)
            tight.append(Tight(side.orient, *((side.piece, None) if side.after
                                              else (None, side.piece)), missing))
        for j, r in enumerate(standing):
            if j == side.piece:
                continue
            r0, r1, s0, s1 = (
                (r[1], r[1] + r[3], r[0], r[0] + r[2]) if side.orient == "h"
                else (r[0], r[0] + r[2], r[1], r[1] + r[3])
            )
            if min(s1, b) - max(s0, a) <= _SAME or min(r1, hi) - max(r0, lo) <= 1e-3:
                continue
            who = j if j < len(rects) else None
            tight.append(
                Tight(side.orient, side.piece, who, hi - r0) if side.after
                else Tight(side.orient, who, side.piece, r1 - lo))
        strip = (a, lo, b - a, extra) if side.orient == "h" else (lo, a, extra, b - a)
        for m, q in enumerate(strips):
            # Facing sides: the extra stone of one is not that of the other.
            k = 1 if side.orient == "h" else 0
            if (hand[m].orient == side.orient and hand[m].piece != side.piece
                    and min(q[0] + q[2], strip[0] + strip[2]) - max(q[0], strip[0]) > _SAME
                    and min(q[1] + q[3], strip[1] + strip[3]) - max(q[1], strip[1]) > _SAME):
                first, last = (
                    (hand[m].piece, side.piece) if q[k] <= strip[k] else (side.piece, hand[m].piece))
                low, high = min(q[k], strip[k]), max(q[k], strip[k])
                tight.append(Tight(side.orient, first, last, low + extra - high))
        strips.append(strip)
        hand.append(HandSeg(side.piece, side.name, side.orient,
                            side.lo if side.after else side.lo + blade, a, b, strip))
    cuts = sorted((c for c, _ in lines), key=lambda c: (
        0 if c.edge_to_edge else 1, -round(c.length, 3), c.orient, c.band_lo, c.start))
    return cuts, hand, tight


def make_room(
    frame: Frame, rects: Sequence[Rect], fixed: Collection[int], blade: float,
    run_out: float, extra: float, blockers: Sequence[Rect] = (),
    limits: Optional[CutLimits] = None, max_cut_length: Optional[float] = None,
    saw_only: Collection[int] = (), room: Optional[Frame] = None,
) -> list[list[Rect]]:
    """Move pieces apart where a hand cut needs more than the blade width.
    Returns the layouts that can then be cut in two stages; the caller
    checks that every piece still lies where it may. ``fixed`` pieces never
    move, and nothing is moved out of ``room``."""
    out: list[list[Rect]] = []
    for whole_side in (False, True):
        now = [tuple(r) for r in rects]
        for _ in range(4 * len(now) + 4):
            _, _, tight = derive_two_stage(
                frame, now, blade, run_out, extra, blockers, limits, max_cut_length, saw_only)
            if not tight:
                if now not in out:
                    out.append(now)
                break
            t = min(tight, key=lambda t: (t.high is None, t.orient, -t.missing))
            moved = None
            if t.high is not None:
                moved = _shift(now, t.high, t.orient, t.missing, fixed, extra, whole_side)
            if moved is None and t.low is not None:
                moved = _shift(now, t.low, t.orient, -t.missing, fixed, extra, whole_side)
            if moved is None or room is not None and any(
                new != old and (
                    new[0] < room[0] - EPS or new[1] < room[1] - EPS
                    or new[0] + new[2] > room[2] + EPS or new[1] + new[3] > room[3] + EPS)
                for new, old in zip(moved, now)
            ):
                break
            now = moved
    return out


def _shift(
    rects: Sequence[Rect], who: int, orient: str, by: float,
    fixed: Collection[int], extra: float, whole_side: bool,
) -> Optional[list[Rect]]:
    """Move one piece, and what stands right behind it, by ``by`` mm. With
    ``whole_side`` everything beyond its near edge moves along."""
    ax = 1 if orient == "h" else 0            # a horizontal cut parts up / down
    size, cross, csize = ax + 2, 1 - ax, 3 - ax

    def near(r: Rect) -> float:               # the edge that faces the gap
        return r[ax] if by > 0 else -(r[ax] + r[size])

    def far(r: Rect) -> float:
        return r[ax] + r[size] if by > 0 else -r[ax]

    moving = {who}
    if whole_side:
        moving |= {j for j, r in enumerate(rects) if near(r) >= near(rects[who]) - 0.5}
    grown = True
    while grown:
        grown = False
        for j, r in enumerate(rects):
            if j in moving:
                continue
            for m in moving:
                q = rects[m]
                gap = near(r) - far(q)
                if (gap > -EPS and gap < extra + abs(by) - EPS
                        and min(r[cross] + r[csize], q[cross] + q[csize])
                        - max(r[cross], q[cross]) > EPS):
                    moving.add(j)
                    grown = True
                    break
    if moving & set(fixed):
        return None
    out = []
    for j, r in enumerate(rects):
        r = list(r)
        if j in moving:
            r[ax] += by
        out.append(tuple(r))
    return out

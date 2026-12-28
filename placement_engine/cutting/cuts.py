"""Work out the saw cuts for a set of placed rectangles on one slab.

Geometry (mm, origin bottom-left, x along the slab length):

* Every side of a piece that is not on the physical slab edge needs a
  cut. The blade removes a band one blade wide just OUTSIDE that side.
* Sides that lie on the same band are served by the same cut ("shared
  cut") when nothing stands between them.
* A cut may stop inside the slab, but the blade runs on for
  ``run_out`` mm past its end. A piece standing on the band closer than
  that is a CLASH — this is the collision rule. While the rule is a
  warning the cuts are still worked out and the clashes are counted;
  when it is a hard rule the layout is refused.
* "The slab edge" is the edge of the cutting frame: the slab rectangle,
  or the bounding box of the real stone outline when one is known.
* Pieces kept to their real outline are cut from the DXF, not with
  straight saw cuts. They need no cuts here but are still in the way of
  everybody else's (``blockers``).

Two ways of choosing how far each cut runs:

* ``"through"`` — run every cut to the slab edge wherever the band is
  clear. Most full-length cuts, fewest stops inside the slab.
* ``"stepped"`` — longest cuts first; later cuts stop at the first
  earlier cut they meet (classic rip-then-crosscut). Keeps large
  offcuts in one piece, at the price of more stops inside the slab.

When the operator may lift pieces (``derive_cuts_lifting``) every piece
stays where it is until the plan says STOP: then a piece that is already
cut free is lifted out of the blade's way. The number of stops is kept as
small as possible; a layout that can be cut without any has none.

A cut is no longer than it has to be when running it to the slab edge
would take it over the machine's normal length (``CutLimits``).

This module is used by the planner, and by the check endpoint only when
a hand-edited plan arrives without cuts. The independent checker does
NOT import it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

from shapely.geometry import box as _box
from shapely.ops import unary_union

EPS = 1e-6
_KEY_DECIMALS = 3

Rect = tuple[float, float, float, float]  # x, y, w, h
Frame = tuple[float, float, float, float]  # x0, y0, x1, y1

CLEAR = 0     # nothing in the way
CLASH = 1     # a piece stands inside the blade run-out
TOO_CLOSE = 2  # a piece stands right on the cut: closer than the blade

POLICY_THROUGH = "through"
POLICY_STEPPED = "stepped"
POLICIES = (POLICY_THROUGH, POLICY_STEPPED)


@dataclass
class CutSeg:
    orient: str        # "h" (runs along x) or "v" (runs along y)
    band_lo: float     # low edge of the blade band (y for "h", x for "v")
    start: float       # along-axis start
    end: float         # along-axis end
    blade: float
    serves: list[int] = field(default_factory=list)  # indexes into rects
    # True = this end is on the edge of the stone being cut (the slab
    # edge, or the edge of a part that was separated and moved away), so
    # the blade has nothing to run into beyond it.
    start_on_edge: bool = False
    end_on_edge: bool = False
    # Only after a part of the slab was moved aside: the cut runs right
    # through the part it lies in.
    through_part: bool = False
    # The part of the slab this cut lies in (None = the whole slab).
    part: Optional[Frame] = None
    # Rectangles (indexes) that are no longer in this cut's way: lifted
    # out before it, or lying in a part that was moved aside.
    gone: frozenset[int] = frozenset()
    # Whether each end is on the edge of the SLAB (None = same as above).
    slab_ends: Optional[tuple[bool, bool]] = None

    @property
    def length(self) -> float:
        return self.end - self.start

    @property
    def edge_to_edge(self) -> bool:
        return self.start_on_edge and self.end_on_edge

    @property
    def slab_edge_to_edge(self) -> bool:
        """The line runs from slab edge to slab edge."""
        if self.slab_ends is None:
            return self.edge_to_edge
        return self.slab_ends[0] and self.slab_ends[1]

    @property
    def shared(self) -> bool:
        return len(set(self.serves)) >= 2

    @property
    def centre(self) -> float:
        return self.band_lo + self.blade / 2.0

    def kerf_rect(self) -> Rect:
        if self.orient == "h":
            return (self.start, self.band_lo, self.end - self.start, self.blade)
        return (self.band_lo, self.start, self.blade, self.end - self.start)

    def run_out_rects(self, run_out: float) -> list[Rect]:
        """The strips the blade sweeps beyond each end that is not on the
        slab edge."""
        out: list[Rect] = []
        if run_out <= 0:
            return out
        if not self.start_on_edge:
            if self.orient == "h":
                out.append((self.start - run_out, self.band_lo, run_out, self.blade))
            else:
                out.append((self.band_lo, self.start - run_out, self.blade, run_out))
        if not self.end_on_edge:
            if self.orient == "h":
                out.append((self.end, self.band_lo, run_out, self.blade))
            else:
                out.append((self.band_lo, self.end, self.blade, run_out))
        if self.part is None:
            return out
        # Everything outside this part has been moved away.
        px0, py0, px1, py1 = self.part
        clipped: list[Rect] = []
        for x, y, w, h in out:
            x0, y0 = max(x, px0), max(y, py0)
            x1, y1 = min(x + w, px1), min(y + h, py1)
            if x1 - x0 > EPS and y1 - y0 > EPS:
                clipped.append((x0, y0, x1 - x0, y1 - y0))
        return clipped


@dataclass
class CutLimits:
    """How long one cut may be. ``measure`` gives the length of a line on
    the real stone: ``(orient, centre, start, end) -> mm``."""

    normal: float
    maximum: float
    measure: Callable[[str, float, float, float], float] = (
        lambda _o, _c, start, end: end - start
    )

    def moves(self, length: float) -> int:
        """Stone moves needed for a line of this length."""
        return max(math.ceil((length - 1e-3) / self.maximum) - 1, 0)

    def fit(self, orient: str, centre: float, start: float, end: float,
            m0: float, m1: float) -> tuple[float, float]:
        """The line runs ``start..end`` but only ``m0..m1`` is needed. Keep
        all of it if it is of normal length; otherwise leave off what only
        cuts waste, as little as possible."""
        best = None
        for s, e in ((start, end), (start, m1), (m0, end), (m0, m1)):
            length = self.measure(orient, centre, s, e)
            key = (
                self.moves(length), length > self.normal + 1e-3,
                -round(e - s, 3),
            )
            if best is None or key < best[0]:
                best = (key, s, e)
        return best[1], best[2]


@dataclass
class LiftStep:
    """The operator stops the blade after ``after`` cuts."""

    after: int
    action: str                      # "lift_piece" or "move_part"
    pieces: list[int]                # indexes into rects
    along: Optional[int] = None      # move_part: index of the separating cut
    stone: Optional[Frame] = None    # move_part: the stone that is moved


LIFT_PIECE = "lift_piece"
MOVE_PART = "move_part"


def _serves(
    orient: str, lo: float, start: float, end: float, blade: float,
    rects: Sequence[Rect], among: Optional[Sequence[int]] = None,
) -> list[int]:
    """Pieces with a side lying against the line, for part of its length."""
    out = []
    for i in (range(len(rects)) if among is None else among):
        x, y, w, h = rects[i]
        p0, p1, s0, s1 = (y, y + h, x, x + w) if orient == "h" else (x, x + w, y, y + h)
        against = abs(p1 - lo) <= 0.01 or abs(p0 - lo - blade) <= 0.01
        if against and min(s1, end) - max(s0, start) > 0.01:
            out.append(i)
    return out


def piece_sides(
    rect: Rect, frame: Frame, blade: float,
) -> list[tuple[str, float, float, float]]:
    """The cut bands a piece needs: ``(orient, band_lo, span_lo, span_hi)``.
    A side on the edge of the cutting frame needs no cut."""
    x, y, w, h = rect
    fx0, fy0, fx1, fy1 = frame
    out: list[tuple[str, float, float, float]] = []
    if x > fx0 + EPS:
        out.append(("v", x - blade, y, y + h))
    if x + w < fx1 - EPS:
        out.append(("v", x + w, y, y + h))
    if y > fy0 + EPS:
        out.append(("h", y - blade, x, x + w))
    if y + h < fy1 - EPS:
        out.append(("h", y + h, x, x + w))
    return out


def band_key(orient: str, band_lo: float) -> tuple[str, float]:
    return (orient, round(band_lo, _KEY_DECIMALS))


def _blocks(orient: str, band_lo: float, blade: float, rect: Rect) -> Optional[tuple[float, float]]:
    """If ``rect`` stands on the band, return its extent along the band."""
    x, y, w, h = rect
    if orient == "v":
        if x < band_lo + blade - EPS and x + w > band_lo + EPS:
            return (y, y + h)
        return None
    if y < band_lo + blade - EPS and y + h > band_lo + EPS:
        return (x, x + w)
    return None


def side_state(
    side: tuple[str, float, float, float], other: Rect, blade: float, run_out: float,
) -> int:
    """What ``other`` does to the cut along ``side``: ``CLEAR``,
    ``CLASH`` (inside the run-out) or ``TOO_CLOSE`` (on the cut itself)."""
    orient, band_lo, s0, s1 = side
    ext = _blocks(orient, band_lo, blade, other)
    if ext is None:
        return CLEAR
    lo, hi = ext
    if hi <= s0 + EPS:
        return CLEAR if s0 - hi >= run_out - EPS else CLASH
    if lo >= s1 - EPS:
        return CLEAR if lo - s1 >= run_out - EPS else CLASH
    return TOO_CLOSE


def placement_state(
    new: Rect,
    new_sides: Sequence[tuple[str, float, float, float]],
    existing: Sequence[Rect],
    existing_sides: Sequence[Sequence[tuple[str, float, float, float]]],
    blade: float,
    run_out: float,
    blockers: Sequence[Rect] = (),
) -> int:
    """Fast check used while planning: the worst thing that happens when
    ``new`` joins ``existing`` — to its own cuts or to a neighbour's.
    ``blockers`` are rectangles that need no cuts but are in the way."""
    worst = CLEAR
    for other, sides in zip(existing, existing_sides):
        for side in new_sides:
            worst = max(worst, side_state(side, other, blade, run_out))
        for side in sides:
            worst = max(worst, side_state(side, new, blade, run_out))
        if worst == TOO_CLOSE:
            return worst
    for other in blockers:
        for side in new_sides:
            worst = max(worst, side_state(side, other, blade, run_out))
        if worst == TOO_CLOSE:
            return worst
    return worst


def derive_cuts(
    frame: Frame,
    rects: Sequence[Rect],
    blade: float,
    run_out: float,
    policy: str = POLICY_THROUGH,
    max_cut_length: Optional[float] = None,
    run_out_hard: bool = True,
    blockers: Sequence[Rect] = (),
    allow_partial: bool = False,
    limits: Optional[CutLimits] = None,
) -> tuple[list[CutSeg], list[str]]:
    """Return ``(cuts, problems)`` for the placed rectangles.

    ``problems`` is empty when the layout can be cut. Cuts come back in
    cutting order: edge-to-edge cuts first (longest first), then the
    rest. With ``run_out_hard=False`` a cut whose run-out reaches a piece
    is still returned (the caller counts the clash); a neighbour closer
    than the blade is a problem either way.

    With ``allow_partial`` the cuts that can be made are returned next to
    the problems (for checking a plan drawn by hand); otherwise any
    problem means no cuts at all.
    """
    problems: list[str] = []
    fx0, fy0, fx1, fy1 = frame
    standing = list(rects) + list(blockers)

    # 1. Collect the needed spans per band.
    bands: dict[tuple[str, float], list[tuple[float, float, int]]] = {}
    band_lo_of: dict[tuple[str, float], float] = {}
    for i, rect in enumerate(rects):
        for orient, lo, s0, s1 in piece_sides(rect, frame, blade):
            key = band_key(orient, lo)
            bands.setdefault(key, []).append((s0, s1, i))
            band_lo_of.setdefault(key, lo)

    # 2. Per band: find what stands on it, then cluster the spans that
    #    share one clear stretch.
    clusters: list[dict] = []
    for key in sorted(bands):
        orient = key[0]
        lo = band_lo_of[key]
        along_min, along_max = (fx0, fx1) if orient == "h" else (fy0, fy1)
        in_the_way = sorted(
            ext for ext in (_blocks(orient, lo, blade, r) for r in standing)
            if ext is not None
        )
        grouped: dict[tuple[float, float], dict] = {}
        for s0, s1, i in sorted(bands[key]):
            f0, f1 = along_min, along_max
            edge0, edge1 = True, True
            bad = False
            for b0, b1 in in_the_way:
                if b1 <= s0 + EPS:
                    if b1 >= f0:
                        f0, edge0 = b1, False
                elif b0 >= s1 - EPS:
                    if b0 <= f1:
                        f1, edge1 = b0, False
                else:
                    bad = True
            if bad:
                problems.append(
                    f"piece #{i} has a neighbour closer than the blade width "
                    f"({blade:g} mm) along one side"
                )
                continue
            if run_out_hard and not edge0 and s0 - f0 < run_out - EPS:
                problems.append(
                    f"the cut along piece #{i} would run into another piece: "
                    f"only {s0 - f0:.1f} mm of run-out, {run_out:g} mm needed"
                )
                continue
            if run_out_hard and not edge1 and f1 - s1 < run_out - EPS:
                problems.append(
                    f"the cut along piece #{i} would run into another piece: "
                    f"only {f1 - s1:.1f} mm of run-out, {run_out:g} mm needed"
                )
                continue
            if max_cut_length is not None and s1 - s0 > max_cut_length + EPS:
                problems.append(
                    f"piece #{i} needs a {s1 - s0:.0f} mm cut, longer than the "
                    f"maximum cut length {max_cut_length:g} mm"
                )
                continue
            g = grouped.setdefault((round(f0, 3), round(f1, 3)), {
                "orient": orient, "lo": lo, "f0": f0, "f1": f1,
                "edge0": edge0, "edge1": edge1,
                "along_min": along_min, "along_max": along_max,
                "groups": [],
            })
            groups = g["groups"]
            if groups and (
                max_cut_length is None
                or max(s1, groups[-1]["m1"]) - groups[-1]["m0"] <= max_cut_length + EPS
            ):
                groups[-1]["m1"] = max(groups[-1]["m1"], s1)
                groups[-1]["serves"].append(i)
            else:
                groups.append({"m0": s0, "m1": s1, "serves": [i]})
        for g in grouped.values():
            for grp in g["groups"]:
                clusters.append({
                    **{k: v for k, v in g.items() if k != "groups"}, **grp,
                    # A stretch split up by the maximum cut length keeps
                    # each cut to its own pieces.
                    "split": len(g["groups"]) > 1,
                })

    if problems and not allow_partial:
        return [], problems

    # 3. Decide how far each cut runs.
    cuts: list[CutSeg] = []
    if policy == POLICY_STEPPED:
        ordered = sorted(
            clusters,
            key=lambda c: (-(c["m1"] - c["m0"]), c["orient"], c["lo"], c["m0"]),
        )
    else:
        ordered = sorted(clusters, key=lambda c: (c["orient"], c["lo"], c["m0"]))

    for c in ordered:
        orient, lo = c["orient"], c["lo"]
        m0, m1 = c["m0"], c["m1"]
        start = c["along_min"] if c["edge0"] and not c["split"] else m0
        end = c["along_max"] if c["edge1"] and not c["split"] else m1
        if policy == POLICY_STEPPED and not c["split"]:
            lo_stop, hi_stop = _nearest_crossings(cuts, orient, lo, blade, m0, m1)
            if lo_stop is not None and (c["edge0"] or lo_stop - run_out >= c["f0"] - EPS):
                start = lo_stop
            if hi_stop is not None and (c["edge1"] or hi_stop + run_out <= c["f1"] + EPS):
                end = hi_stop
        if max_cut_length is not None and end - start > max_cut_length + EPS:
            end = m1
            if end - start > max_cut_length + EPS:
                start = m0
        # A piece may overshoot the frame by the cutting tolerance; the
        # blade does not follow it off the stone.
        start = max(start, c["along_min"])
        end = min(end, c["along_max"])
        if limits is not None:
            start, end = limits.fit(
                orient, lo + blade / 2.0, start, end, max(m0, start), min(m1, end),
            )
        cuts.append(CutSeg(
            orient=orient, band_lo=lo, start=start, end=end, blade=blade,
            serves=_serves(orient, lo, start, end, blade, rects),
            start_on_edge=start <= c["along_min"] + EPS,
            end_on_edge=end >= c["along_max"] - EPS,
        ))

    # 4. Cutting order: full-length cuts first, longest first.
    decided = {id(c): n for n, c in enumerate(cuts)}
    cuts.sort(key=lambda c: (
        0 if c.edge_to_edge else 1,
        -round(c.length, 3) if c.edge_to_edge or policy != POLICY_STEPPED else 0,
        decided[id(c)] if policy == POLICY_STEPPED else 0,
        c.orient, c.band_lo, c.start,
    ))
    return cuts, problems


# ---------------------------------------------------------------------------
# With lifting
# ---------------------------------------------------------------------------

# How many ways of moving parts aside are tried for one slab.
_MAX_SEARCH = 60
# Stone that hangs on by less than twice this is loose.
_NECK = 0.05


@dataclass
class _Side:
    """One side of one piece that needs a cut."""

    piece: int
    orient: str
    lo: float
    s0: float
    s1: float
    # What stands inside the run-out past its two ends.
    near: list[int] = field(default_factory=list)
    near_blockers: list[int] = field(default_factory=list)


class _Lifting:
    """Finds the order of cuts with the fewest stops for one layout.

    Everything that can be cut is cut; then the blade stops, the pieces
    that are in the way and already cut free are lifted out, and so on.
    More room never makes a cut impossible, so doing as much as possible
    before each stop gives the fewest stops.

    Sometimes no piece in the way is free yet: two halves of a slab whose
    cuts run into each other. Only then a separated PART of the slab, with
    pieces still to be cut in it, is moved aside: with the machine vacuum,
    so it has to be one piece of stone within ``part_size`` (its smallest
    and its longest side). ``None`` = no part is ever moved.
    """

    def __init__(self, frame: Frame, rects: Sequence[Rect], blade: float,
                 run_out: float, blockers: Sequence[Rect],
                 limits: Optional[CutLimits],
                 liftable: Optional[Callable[[int], bool]] = None,
                 part_size: Optional[tuple[float, float]] = None) -> None:
        self.liftable = liftable or (lambda _i: True)
        self.part_size = part_size
        self.frame, self.rects, self.blade = frame, rects, blade
        self.run_out, self.blockers, self.limits = run_out, blockers, limits
        self.sides: list[_Side] = []
        self.too_close: list[int] = []
        self.nodes = 0
        for i, rect in enumerate(rects):
            for orient, lo, s0, s1 in piece_sides(rect, frame, blade):
                a, b = (frame[0], frame[2]) if orient == "h" else (frame[1], frame[3])
                raw = (orient, lo, s0, s1)
                side = _Side(i, orient, lo, max(s0, a), min(s1, b))
                states = [side_state(raw, r, blade, run_out) for r in rects]
                blk = [side_state(raw, r, blade, run_out) for r in blockers]
                states[i] = CLEAR
                if TOO_CLOSE in states or TOO_CLOSE in blk:
                    self.too_close.append(i)
                    continue
                side.near = [j for j, st in enumerate(states) if st == CLASH]
                side.near_blockers = [j for j, st in enumerate(blk) if st == CLASH]
                self.sides.append(side)

    @staticmethod
    def _home(r: Rect, parts: Sequence[Frame]) -> int:
        cx, cy = r[0] + r[2] / 2.0, r[1] + r[3] / 2.0
        for n, p in enumerate(parts):
            if p[0] - EPS <= cx <= p[2] + EPS and p[1] - EPS <= cy <= p[3] + EPS:
                return n
        return -1

    # A state is (parts, home of each piece, home of each blocker).
    def _homes(self, parts):
        return (
            tuple(parts), tuple(self._home(r, parts) for r in self.rects),
            tuple(self._home(r, parts) for r in self.blockers),
        )

    def _blocked_by(self, side: _Side, where, lifted) -> tuple[list[int], bool]:
        _, home, bhome = where
        mine = home[side.piece]
        return (
            [j for j in side.near if j not in lifted and home[j] == mine],
            any(bhome[j] == mine for j in side.near_blockers),
        )

    def solve(self):
        """``(cost, side phases, stops, places)`` or the furthest it got
        (cost ``None``). ``stops[k]`` comes after phase ``k``; ``places[k]``
        is the state during phase ``k``."""
        start = self._homes([self.frame])
        return self._search({}, [], [start], set(), 0, 0)

    def _search(self, phase, stops, places, lifted, long_moves, parts_moved):
        self.nodes += 1
        phase, stops, places, lifted = dict(phase), list(stops), list(places), set(lifted)
        while True:
            k = len(stops)
            where = places[-1]
            waiting = []
            for n, side in enumerate(self.sides):
                if n in phase:
                    continue
                pieces, solid = self._blocked_by(side, where, lifted)
                if pieces or solid:
                    waiting.append((n, pieces, solid))
                else:
                    phase[n] = k
            if not waiting:
                if parts_moved and not self._parts_ok(phase, stops, places):
                    return None, phase, stops, places
                joined = sum(1 for stop in stops if stop.get("joined"))
                cost = (long_moves, len(stops) - joined, parts_moved)
                return cost, phase, stops, places
            unfinished = {self.sides[n].piece for n, _, _ in waiting} | set(self.too_close)
            lift = sorted({
                j for _, pieces, solid in waiting
                if not solid and not (set(pieces) & unfinished)
                and all(self.liftable(j) for j in pieces) for j in pieces
            })
            if not lift:
                break
            stops.append({"action": LIFT_PIECE, "pieces": lift})
            places.append(where)
            lifted.update(lift)
        # Nothing in the way is cut free yet: move a part aside.
        stuck = (None, phase, stops, places)
        best = None
        if self.part_size is not None and self.nodes < _MAX_SEARCH:
            for choice in self._separations(where, waiting):
                part_no, orient, lo, halves, moves = choice
                parts = list(where[0])
                parts[part_no:part_no + 1] = halves
                after = self._homes(parts)
                inside = [
                    [j for j, h in enumerate(after[1]) if h == part_no + s and j not in lifted]
                    for s in (0, 1)
                ]
                for small in sorted((0, 1), key=lambda s: (
                    len(inside[s]), sum(self.rects[j][2] * self.rects[j][3] for j in inside[s]), s,
                )):
                    if self.nodes >= _MAX_SEARCH:
                        break
                    half = halves[small]
                    if (min(half[2] - half[0], half[3] - half[1]) < self.part_size[0] - EPS
                            or part_no + small in after[2]):
                        continue
                    # What is already loose in it is lifted out first.
                    loose = [j for j in inside[small] if j not in unfinished]
                    held = [j for j in inside[small] if j in unfinished]
                    if not held or not all(self.liftable(j) for j in loose):
                        continue
                    first = [{"action": LIFT_PIECE, "pieces": loose}] if loose else []
                    got = self._search(
                        phase,
                        stops + first + [{
                            "action": MOVE_PART, "pieces": held, "joined": bool(first),
                            "band": (orient, lo), "part": where[0][part_no], "half": half,
                        }],
                        places + [where] * len(first) + [after],
                        lifted | set(loose), long_moves + moves, parts_moved + 1,
                    )
                    if got[0] is not None and (best is None or got[0] < best[0]):
                        best = got
        return best or stuck

    def _parts_ok(self, phase, stops, places) -> bool:
        _cuts, steps = self.lines(phase, stops, places)
        for step in steps:
            if step.action != MOVE_PART:
                continue
            if step.stone is None:
                return False
            w, h = step.stone[2] - step.stone[0], step.stone[3] - step.stone[1]
            if min(w, h) < self.part_size[0] - EPS or max(w, h) > self.part_size[1] + EPS:
                return False
        return True

    def _stone(self, half: Frame, cuts, lifted, pieces) -> Optional[Frame]:
        """The stone around ``pieces`` after these cuts, or ``None`` when
        they do not all hang together in one piece."""
        gone = [_box(x, y, x + w, y + h) for x, y, w, h in (
            *(c.kerf_rect() for c in cuts), *(self.rects[j] for j in lifted))]
        rest = _box(*half).difference(unary_union(gone)).buffer(-_NECK, join_style=2)
        for lump in getattr(rest, "geoms", [rest]):
            hits = [lump.intersects(_box(x + 1, y + 1, x + w - 1, y + h - 1))
                    for x, y, w, h in (self.rects[j] for j in pieces)]
            if any(hits):
                if not all(hits):
                    return None
                a, b, c, d = lump.bounds
                return (a - _NECK, b - _NECK, c + _NECK, d + _NECK)
        return None

    def _separations(self, where, waiting):
        """Lines that run clear through a part and part a waiting cut from
        what is in its way; the most useful first."""
        parts, home, bhome = where
        found = {}
        for n, side in enumerate(self.sides):
            no = home[side.piece]
            if no < 0:
                continue
            part = parts[no]
            key = (no, side.orient, round(side.lo, _KEY_DECIMALS))
            if key in found:
                continue
            lo, hi = side.lo, side.lo + self.blade
            p_lo, p_hi = (part[1], part[3]) if side.orient == "h" else (part[0], part[2])
            if lo <= p_lo + EPS or hi >= p_hi - EPS:
                continue
            inside = [self.rects[j] for j, h in enumerate(home) if h == no]
            inside += [self.blockers[j] for j, h in enumerate(bhome) if h == no]
            if any(_blocks(side.orient, lo, self.blade, r) is not None for r in inside):
                continue
            if side.orient == "h":
                halves = [(part[0], part[1], part[2], lo), (part[0], hi, part[2], part[3])]
                a, b = part[0], part[2]
            else:
                halves = [(part[0], part[1], lo, part[3]), (hi, part[1], part[2], part[3])]
                a, b = part[1], part[3]

            def low(r: Rect) -> bool:
                return (r[1] if side.orient == "h" else r[0]) < lo

            helps = 0
            for m, pieces, _solid in waiting:
                mine = self.sides[m].piece
                if home[mine] != no:
                    continue
                me = low(self.rects[mine])
                helps += sum(low(self.rects[j]) != me for j in pieces)
                helps += sum(
                    bhome[j] == no and low(self.blockers[j]) != me
                    for j in self.sides[m].near_blockers
                )
            if not helps:
                found[key] = None
                continue
            moves = 0
            if self.limits is not None:
                moves = self.limits.moves(self.limits.measure(
                    side.orient, lo + self.blade / 2.0, a, b,
                ))
            found[key] = ((moves, -helps, key), (no, side.orient, lo, halves, moves))
        return [c for _, c in sorted((v for v in found.values() if v), key=lambda v: v[0])]

    # -- from phases to lines ------------------------------------------------

    def _forced(self, stops, places) -> dict[int, list[tuple[str, float, Frame, int]]]:
        """Separating lines run right through their part. Each is made in
        the first phase in which its part exists."""
        out: dict[int, list] = {}
        for k, stop in enumerate(stops):
            if stop["action"] != MOVE_PART:
                continue
            first = next(n for n in range(k + 1) if stop["part"] in places[n][0])
            out.setdefault(first, []).append((*stop["band"], stop["part"], k))
        return out

    def lines(self, phase, stops, places) -> tuple[list[CutSeg], list[LiftStep]]:
        phase = dict(phase)
        # A side cut early may just as well wait for a later cut on the
        # same line, unless its piece has to be free before that.
        lifted_at = {
            j: k for k, stop in enumerate(stops) if stop["action"] == LIFT_PIECE
            for j in stop["pieces"]
        }
        forced = self._forced(stops, places)
        fixed_bands = {
            (band_key(o, lo), part) for items in forced.values() for o, lo, part, _ in items
        }
        by_band: dict[tuple, list[int]] = {}
        for n in phase:
            side = self.sides[n]
            by_band.setdefault(band_key(side.orient, side.lo), []).append(n)
        for key, members in by_band.items():
            if any(b == key for b, _ in fixed_bands):
                continue
            wanted = sorted({phase[n] for n in members}, reverse=True)
            for n in members:
                last = lifted_at.get(self.sides[n].piece, len(stops))
                phase[n] = next((w for w in wanted if w <= last), phase[n])

        cuts: list[CutSeg] = []
        steps: list[LiftStep] = []
        made: list[tuple[tuple, float, float]] = []      # (band key, from, to)
        line_of: dict[int, CutSeg] = {}
        lifted: set[int] = set()
        for k in range(len(stops) + 1):
            parts, home, _bhome = places[k]
            batch: list[CutSeg] = []

            def add(orient, lo, start, end, part) -> CutSeg:
                p0, p1 = (part[0], part[2]) if orient == "h" else (part[1], part[3])
                f0, f1 = (
                    (self.frame[0], self.frame[2]) if orient == "h"
                    else (self.frame[1], self.frame[3])
                )
                no = parts.index(part)
                on0, on1 = start <= p0 + EPS, end >= p1 - EPS
                own_part = part != self.frame
                cut = CutSeg(
                    orient=orient, band_lo=lo, start=start, end=end, blade=self.blade,
                    serves=_serves(orient, lo, start, end, self.blade, self.rects,
                                   [j for j, h in enumerate(home) if h == no]),
                    start_on_edge=on0, end_on_edge=on1,
                    through_part=own_part and on0 and on1,
                    part=part if own_part else None,
                    slab_ends=(start <= f0 + EPS, end >= f1 - EPS),
                    gone=frozenset(lifted) | {j for j, h in enumerate(home) if h != no},
                )
                batch.append(cut)
                made.append((band_key(orient, lo), start, end))
                return cut

            for orient, lo, part, stop_no in forced.get(k, ()):
                a, b = (part[0], part[2]) if orient == "h" else (part[1], part[3])
                line_of[stop_no] = add(orient, lo, a, b, part)
            groups: dict[tuple, list[_Side]] = {}
            for n, ph in phase.items():
                if ph == k:
                    side = self.sides[n]
                    groups.setdefault(
                        (home[side.piece], *band_key(side.orient, side.lo)), [],
                    ).append(side)
            for key in sorted(groups):
                self._band_lines(groups[key], places[k], key[0], made, add)
            batch.sort(key=lambda c: (
                0 if c.edge_to_edge else 1, -round(c.length, 3), c.orient, c.band_lo, c.start,
            ))
            cuts.extend(batch)
            if k < len(stops):
                stop = stops[k]
                if stop["action"] == LIFT_PIECE:
                    lifted.update(stop["pieces"])
                steps.append(LiftStep(
                    after=len(cuts), action=stop["action"], pieces=list(stop["pieces"]),
                    stone=(
                        self._stone(stop["half"], cuts, lifted, stop["pieces"])
                        if stop["action"] == MOVE_PART else None
                    ),
                    along=(
                        next(n for n, c in enumerate(cuts) if c is line_of[k])
                        if stop["action"] == MOVE_PART else None
                    ),
                ))
        return cuts, steps

    def _band_lines(self, sides, where, no, made, add) -> None:
        """The lines of one phase on one band of one part."""
        parts, home, bhome = where
        part = parts[no]
        orient, lo = sides[0].orient, sides[0].lo
        key = band_key(orient, lo)
        p0, p1 = (part[0], part[2]) if orient == "h" else (part[1], part[3])
        # A lifted piece leaves a hole: a line is not run on across it.
        inside = [self.rects[j] for j, h in enumerate(home) if h == no]
        inside += [self.blockers[j] for j, h in enumerate(bhome) if h == no]
        walls = [e for e in (_blocks(orient, lo, self.blade, r) for r in inside) if e]
        stretches: dict[tuple[float, float], list[float]] = {}
        for side in sides:
            f0 = max([p0] + [b for _, b in walls if b <= side.s0 + EPS])
            f1 = min([p1] + [a for a, _ in walls if a >= side.s1 - EPS])
            span = stretches.setdefault((round(f0, 3), round(f1, 3)), [side.s0, side.s1, f0, f1])
            span[0], span[1] = min(span[0], side.s0), max(span[1], side.s1)
        for m0, m1, f0, f1 in stretches.values():
            start = p0 if f0 <= p0 + EPS else m0
            end = p1 if f1 >= p1 - EPS else m1
            # What an earlier cut on this line already did.
            again = True
            while again:
                again = False
                for other, a, b in made:
                    if other != key:
                        continue
                    if a <= m0 + EPS and b > m0 + EPS:
                        m0 = start = b
                        again = True
                    if b >= m1 - EPS and a < m1 - EPS:
                        m1 = end = a
                        again = True
            if m1 - m0 <= 1e-3:
                continue
            if self.limits is not None:
                start, end = self.limits.fit(
                    orient, lo + self.blade / 2.0, start, end, m0, m1,
                )
            add(orient, lo, start, end, part)


def derive_cuts_lifting(
    frame: Frame,
    rects: Sequence[Rect],
    blade: float,
    run_out: float,
    policy: str = POLICY_THROUGH,
    max_cut_length: Optional[float] = None,
    run_out_hard: bool = True,
    blockers: Sequence[Rect] = (),
    allow_partial: bool = False,
    limits: Optional[CutLimits] = None,
    liftable: Optional[Callable[[int], bool]] = None,
    part_size: Optional[tuple[float, float]] = None,
) -> tuple[list[CutSeg], list[LiftStep], list[str]]:
    """Cuts for an operator who may stop the blade and lift a piece.

    A layout that can be cut without a stop gets none. Otherwise the cuts
    come back in order with the fewest stops, and the steps say what is
    lifted after which cut. Same meaning of ``problems``, ``run_out_hard``
    and ``allow_partial`` as :func:`derive_cuts`. ``liftable`` tells
    whether a finished piece (its index in ``rects``) may be lifted;
    ``part_size`` is the smallest and longest side of an unfinished part
    that may be moved aside (``None`` = never).
    """
    plain, problems = derive_cuts(
        frame, rects, blade, run_out, policy, max_cut_length, True, blockers,
        False, limits,
    )
    if not problems:
        return plain, [], []
    job = _Lifting(frame, rects, blade, run_out, blockers, limits, liftable, part_size)
    problems = [
        f"piece #{i} has a neighbour closer than the blade width "
        f"({blade:g} mm) along one side" for i in job.too_close
    ]
    if max_cut_length is not None:
        problems += [
            f"piece #{side.piece} needs a {side.s1 - side.s0:.0f} mm cut, longer "
            f"than the maximum cut length {max_cut_length:g} mm"
            for side in job.sides if side.s1 - side.s0 > max_cut_length + EPS
        ]
    if problems and not allow_partial:
        return [], [], problems
    cost, phase, stops, places = job.solve()
    if cost is None:
        left = [n for n in range(len(job.sides)) if n not in phase]
        if run_out_hard:
            problems += [
                f"the cut along piece #{job.sides[n].piece} would run into another "
                f"piece, also with lifting: {run_out:g} mm of run-out needed"
                for n in left
            ]
            if not allow_partial:
                return [], [], problems
        else:
            phase.update({n: len(stops) for n in left})
    cuts, steps = job.lines(phase, stops, places)
    return cuts, steps, problems


def _nearest_crossings(
    made: Sequence[CutSeg], orient: str, lo: float, blade: float,
    m0: float, m1: float,
) -> tuple[Optional[float], Optional[float]]:
    """Where would a cut on this band first meet an earlier, crossing cut
    on each side of the stretch ``m0..m1`` it must cover?"""
    lo_stop: Optional[float] = None
    hi_stop: Optional[float] = None
    for c in made:
        if c.orient == orient:
            continue
        # The earlier cut must run right across this band.
        if c.start > lo + EPS or c.end < lo + blade - EPS:
            continue
        near_hi = c.band_lo + c.blade   # edge facing a span that lies above it
        near_lo = c.band_lo             # edge facing a span that lies below it
        if near_hi <= m0 + EPS:
            if lo_stop is None or near_hi > lo_stop:
                lo_stop = near_hi
        elif near_lo >= m1 - EPS:
            if hi_stop is None or near_lo < hi_stop:
                hi_stop = near_lo
    return lo_stop, hi_stop

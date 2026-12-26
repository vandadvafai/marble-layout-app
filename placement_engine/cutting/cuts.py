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

This module is used by the planner, and by the check endpoint only when
a hand-edited plan arrives without cuts. The independent checker does
NOT import it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Sequence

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
    # Only when pieces may be moved between cuts: the cut runs right
    # through the part it lies in.
    through_part: bool = False
    # The part of the slab this cut lies in (None = the whole slab).
    part: Optional[Frame] = None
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
        cuts.append(CutSeg(
            orient=orient, band_lo=lo, start=start, end=end, blade=blade,
            serves=sorted(set(c["serves"])),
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


def derive_cuts_movable(
    frame: Frame,
    rects: Sequence[Rect],
    blade: float,
    run_out: float,
    max_cut_length: Optional[float] = None,
    run_out_hard: bool = True,
    blockers: Sequence[Rect] = (),
    allow_partial: bool = False,
) -> tuple[list[CutSeg], list[str]]:
    """Cuts for a factory that MOVES pieces between cuts.

    Wherever a cut can run right through the part in hand without
    touching a piece, it does: the two parts are then moved apart and
    each is cut on its own, so that cut has no run-out to worry about.
    Only where no such cut exists (pieces locked around each other) do
    cuts stop inside the part, and there the run-out rule applies to the
    pieces of that part alone.

    Cuts come back in cutting order: a through cut first, then everything
    in the first part it made, then everything in the second.
    """
    cuts: list[CutSeg] = []
    problems: list[str] = []
    fx0, fy0, fx1, fy1 = frame

    def slab_ends(orient: str, start: float, end: float) -> tuple[bool, bool]:
        lo, hi = (fx0, fx1) if orient == "h" else (fy0, fy1)
        return start <= lo + EPS, end >= hi - EPS

    def in_part(r: Rect, part: Frame) -> bool:
        cx, cy = r[0] + r[2] / 2.0, r[1] + r[3] / 2.0
        return (part[0] - EPS <= cx <= part[2] + EPS
                and part[1] - EPS <= cy <= part[3] + EPS)

    def solve(part: Frame, idxs: list[int], blks: list[Rect]) -> None:
        if not idxs:
            return
        px0, py0, px1, py1 = part
        standing = [rects[i] for i in idxs] + blks
        best = None
        for i in idxs:
            for orient, lo, _s0, _s1 in piece_sides(rects[i], part, blade):
                length = (px1 - px0) if orient == "h" else (py1 - py0)
                if max_cut_length is not None and length > max_cut_length + EPS:
                    continue
                if any(_blocks(orient, lo, blade, r) is not None for r in standing):
                    continue
                key = (-round(length, 3), orient, round(lo, 3))
                if best is None or key < best[0]:
                    best = (key, orient, lo)
        if best is None:
            # Nothing runs right through: these cuts stop inside the part.
            sub, probs = derive_cuts(
                part, [rects[i] for i in idxs], blade, run_out, POLICY_THROUGH,
                max_cut_length, run_out_hard, blks, allow_partial,
            )
            problems.extend(
                re.sub(r"piece #(\d+)", lambda m: f"piece #{idxs[int(m.group(1))]}", msg)
                for msg in probs
            )
            for c in sub:
                c.serves = [idxs[k] for k in c.serves]
                c.part = part
                c.slab_ends = slab_ends(c.orient, c.start, c.end)
                cuts.append(c)
            return
        _, orient, lo = best
        start, end = (px0, px1) if orient == "h" else (py0, py1)
        serves = sorted({
            i for i in idxs
            for o, l, _a, _b in piece_sides(rects[i], part, blade)
            if o == orient and abs(l - lo) < 1e-3
        })
        cuts.append(CutSeg(
            orient=orient, band_lo=lo, start=start, end=end, blade=blade,
            serves=serves, start_on_edge=True, end_on_edge=True,
            through_part=True, part=part,
            slab_ends=slab_ends(orient, start, end),
        ))
        if orient == "h":
            halves = [(px0, py0, px1, lo), (px0, lo + blade, px1, py1)]
        else:
            halves = [(px0, py0, lo, py1), (lo + blade, py0, px1, py1)]
        for half in halves:
            solve(
                half,
                [i for i in idxs if in_part(rects[i], half)],
                [r for r in blks if in_part(r, half)],
            )

    solve(frame, list(range(len(rects))), list(blockers))
    if problems and not allow_partial:
        return [], problems
    return cuts, problems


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

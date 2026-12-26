"""Work out the saw cuts for a set of placed rectangles on one slab.

Geometry (mm, origin bottom-left, x along the slab length):

* Every side of a piece that is not on the physical slab edge needs a
  cut. The blade removes a band one blade wide just OUTSIDE that side.
* Sides that lie on the same band are served by the same cut ("shared
  cut") when nothing stands between them.
* A cut may stop inside the slab, but the blade runs on for
  ``run_out`` mm past its end. A piece standing on the band closer than
  that makes the layout impossible to cut — this is the collision rule.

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

from dataclasses import dataclass, field
from typing import Optional, Sequence

EPS = 1e-6
_KEY_DECIMALS = 3

Rect = tuple[float, float, float, float]  # x, y, w, h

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
    start_on_edge: bool = False
    end_on_edge: bool = False

    @property
    def length(self) -> float:
        return self.end - self.start

    @property
    def edge_to_edge(self) -> bool:
        return self.start_on_edge and self.end_on_edge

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
        return out


def piece_sides(
    rect: Rect, slab_length: float, slab_width: float, blade: float,
) -> list[tuple[str, float, float, float]]:
    """The cut bands a piece needs: ``(orient, band_lo, span_lo, span_hi)``.
    A side on the physical slab edge needs no cut."""
    x, y, w, h = rect
    out: list[tuple[str, float, float, float]] = []
    if x > EPS:
        out.append(("v", x - blade, y, y + h))
    if x + w < slab_length - EPS:
        out.append(("v", x + w, y, y + h))
    if y > EPS:
        out.append(("h", y - blade, x, x + w))
    if y + h < slab_width - EPS:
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


def side_clear(
    side: tuple[str, float, float, float], other: Rect, blade: float, run_out: float,
) -> bool:
    """True when ``other`` does not stop the cut along ``side``."""
    orient, band_lo, s0, s1 = side
    ext = _blocks(orient, band_lo, blade, other)
    if ext is None:
        return True
    lo, hi = ext
    if hi <= s0 + EPS:
        return s0 - hi >= run_out - EPS
    if lo >= s1 - EPS:
        return lo - s1 >= run_out - EPS
    return False  # stands right on the needed cut: gap smaller than the blade


def placement_clear(
    new: Rect,
    new_sides: Sequence[tuple[str, float, float, float]],
    existing: Sequence[Rect],
    existing_sides: Sequence[Sequence[tuple[str, float, float, float]]],
    blade: float,
    run_out: float,
) -> bool:
    """Fast check used while planning: can ``new`` join ``existing``
    without any cut (its own or a neighbour's) running into a piece?"""
    for other, sides in zip(existing, existing_sides):
        for side in new_sides:
            if not side_clear(side, other, blade, run_out):
                return False
        for side in sides:
            if not side_clear(side, new, blade, run_out):
                return False
    return True


def derive_cuts(
    slab_length: float,
    slab_width: float,
    rects: Sequence[Rect],
    blade: float,
    run_out: float,
    policy: str = POLICY_THROUGH,
    max_cut_length: Optional[float] = None,
) -> tuple[list[CutSeg], list[str]]:
    """Return ``(cuts, problems)`` for the placed rectangles.

    ``problems`` is empty when the layout can be cut. Cuts come back in
    cutting order: edge-to-edge cuts first (longest first), then the
    rest.
    """
    problems: list[str] = []

    # 1. Collect the needed spans per band.
    bands: dict[tuple[str, float], list[tuple[float, float, int]]] = {}
    band_lo_of: dict[tuple[str, float], float] = {}
    for i, rect in enumerate(rects):
        for orient, lo, s0, s1 in piece_sides(rect, slab_length, slab_width, blade):
            key = band_key(orient, lo)
            bands.setdefault(key, []).append((s0, s1, i))
            band_lo_of.setdefault(key, lo)

    # 2. Per band: find what stands on it, then cluster the spans that
    #    share one clear stretch.
    clusters: list[dict] = []
    for key in sorted(bands):
        orient = key[0]
        lo = band_lo_of[key]
        along_max = slab_length if orient == "h" else slab_width
        blockers = sorted(
            ext for ext in (_blocks(orient, lo, blade, r) for r in rects)
            if ext is not None
        )
        grouped: dict[tuple[float, float], dict] = {}
        for s0, s1, i in sorted(bands[key]):
            f0, f1 = 0.0, along_max
            edge0, edge1 = True, True
            bad = False
            for b0, b1 in blockers:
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
            if not edge0 and s0 - f0 < run_out - EPS:
                problems.append(
                    f"the cut along piece #{i} would run into another piece: "
                    f"only {s0 - f0:.1f} mm of run-out, {run_out:g} mm needed"
                )
                continue
            if not edge1 and f1 - s1 < run_out - EPS:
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
                "edge0": edge0, "edge1": edge1, "along_max": along_max,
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

    if problems:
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
        start = 0.0 if c["edge0"] and not c["split"] else m0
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
        cuts.append(CutSeg(
            orient=orient, band_lo=lo, start=start, end=end, blade=blade,
            serves=sorted(set(c["serves"])),
            start_on_edge=start <= EPS,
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
    return cuts, []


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

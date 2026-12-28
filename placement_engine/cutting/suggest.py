"""Cut-plan suggestions: several ways to cut a list of pieces from slabs.

Built on the same rectangular-split idea as ``build_cutting_plan`` (place
a piece in the corner of a free rectangle, split what is left), extended
with:

* the blade between neighbouring pieces (and nothing else: no joint, no
  extra gap), an edge trim and 90-degree rotation;
* both ways of splitting the leftover rectangle, a third way that keeps
  every largest free rectangle ("maxrects"), and several piece orders;
* slab pinning, slab groups (vein direction / pattern), slab status;
* vein-locked pieces, which keep their slab, position and rotation — the
  engine only fills the space that is left around them;
* defects (blue = never, resin = allowed with a warning) and the real
  stone outline;
* the blade run-out rule. While it is a warning, plans are built both
  ways — keeping the run-out clear, and packing tight and counting the
  clashes. As a hard rule only the first kind is built;
* the free allowance: up to ``outside_usable_free_mm`` past the usable
  rectangle on each side needs no approval;
* things that need approval - going further than that on stone that is
  really there, or lying over a defect marked "ask" - which are only
  offered when they save a slab or place one more piece;
* an operator who may stop the blade and lift a piece
  (``pieces_can_be_moved_between_cuts``): a plan with lifting is offered
  next to the best one without, when it places more pieces or saves a
  slab.

* stops: finished pieces are lifted out of the blade's way, with the
  machine vacuum or, when small, by hand; an unfinished part may be moved
  aside with the machine vacuum only (sizes: see the ``vacuum_...`` rules);
* two-stage plans: the saw cuts full strips without lifting or clashes,
  then the pieces are cut to size by hand (``two_stage``). Offered when
  that places more pieces or saves a slab.

What counts, in this order: all pieces placed, fewest slabs, fewest
moves of the stone, fewest hand cuts, fewest stops, and then lifting
smaller pieces.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Optional, Sequence

from shapely.geometry import LineString, box
from shapely.prepared import prep

from placement_engine.cutting import checker
from placement_engine.cutting.cuts import (
    MOVE_PART,
    CLASH,
    EPS,
    POLICIES,
    POLICY_THROUGH,
    TOO_CLOSE,
    CutLimits,
    CutSeg,
    LiftStep,
    band_key,
    derive_cuts,
    derive_cuts_lifting,
    piece_sides,
    placement_state,
)
from placement_engine.cutting.offcuts import (
    REUSABLE,
    classify_offcut,
    leftover_rectangles,
    touches_any,
)
from placement_engine.cutting.plan_models import (
    Cut,
    CutPart,
    DefectOut,
    HandCut,
    LiftedPiece,
    LiftingStep,
    OffcutOut,
    OptionFigures,
    PlacedPiece,
    PlanOption,
    SlabPlan,
    UnplacedPiece,
)
from placement_engine.cutting.plan_types import PieceSpec, SlabSpec, piece_key
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.two_stage import HandSeg, derive_two_stage, make_room
from placement_engine.cutting.spread import spread_for_blade
from placement_engine.cutting.shapes import (
    Bounds,
    cover_rects,
    defect_shape,
    shape_hits_defect,
    extended_bounds,
    footprint,
    off_stone_distance,
    outside_distance,
    placed_outline,
    polygon_of,
    reserved_shape,
)

Rect = tuple[float, float, float, float]
Spacing = tuple[float, float]      # between neighbours, along x and along y

OBJECTIVES = ("least_waste", "largest_offcut", "fewest_cuts")
OBJECTIVE_APPROVAL = "with_approval"
OBJECTIVE_LIFTING = "with_lifting"
OBJECTIVE_TWO_STAGE = "two_stage"
CHECK_GRIP = "check that the vacuum grips"
LARGE_PIECE = "large piece, check the vacuum"
POROUS = "porous surface"
CHECK_WEIGHT = "weight not known, check it before lifting by hand"
LINE_UP = "line up the cut again"
MATCH_VEIN = "match the vein with the neighbouring piece"
PATTERNS_SUPPORTED = ("random", "fixed", "vein_matched")

# Free rectangles thinner than this are numerical dust, not stone.
_MIN_FREE_MM = 1.0
# How many ranked candidates to try per objective before giving up.
_MAX_CHECK_TRIES = 6
# Plans whose slabs are laid out again to save stops, and how many piece
# orders are tried for each of those slabs.
_IMPROVE_PLANS = 3
_IMPROVE_ORDERS = 24

FLAG_INSIDE_CORNER = "inside_corner"
FLAG_HAND_FINISH = "hand_finish"
FLAG_WATERJET = "waterjet"
FLAG_NEEDS_DXF = "needs_dxf"
FLAG_CUT_WHOLE = "cut_whole"
FLAG_VEIN_LOCKED = "vein_locked"
FLAG_OUTSIDE = "outside_usable"
FLAG_NEEDS_APPROVAL = "needs_approval"

_ORDERS = {
    "area": lambda p: (-(p.length_mm * p.width_mm), -max(p.length_mm, p.width_mm)),
    "long_side": lambda p: (-max(p.length_mm, p.width_mm), -min(p.length_mm, p.width_mm)),
    "short_side": lambda p: (-min(p.length_mm, p.width_mm), -max(p.length_mm, p.width_mm)),
}
_SPLITS = ("auto", "h", "v", "maxrects")


class PatternNotSupported(ValueError):
    """The requested pattern is known but not built yet."""


@dataclass(frozen=True)
class Ways:
    """What may be used when the blade would run into a piece."""

    lift: bool = False       # stop, and lift with the machine vacuum or by hand
    parts: bool = True       # also move an unfinished part aside
    unsure: bool = True      # the vacuum also where nobody knows if it grips
    by_hand: bool = False    # two-stage: finish by hand what the saw cannot reach


# ---------------------------------------------------------------------------
# Slab geometry (the same for every variant)
# ---------------------------------------------------------------------------


class _SlabGeo:
    """What a slab offers.

    Three work areas, each a rectangle:

    * zone 0 - the usable rectangle;
    * zone 1 - the usable rectangle plus the free allowance on each side
      (on the stone when the outline is known). No approval needed;
    * zone 2 - as far out as the real stone goes (only with an outline).
      Anything past the free allowance needs approval.

    Plus the cutting frame the saw runs across, and the defects.
    """

    def __init__(self, spec: SlabSpec, rules: CuttingRules,
                 ways: Optional[Ways] = None) -> None:
        ways = ways or Ways(lift=rules.may_move)
        self.vacuum = rules.vacuum_for(spec.vacuum_ok, spec.finish)
        self.lift = ways.lift
        self.machine = ways.lift and (
            self.vacuum == "yes" or ways.unsure and self.vacuum == "unknown")
        self.porous = rules.is_porous(spec.finish)
        # The sizes of an unfinished part that may be moved aside.
        self.part_size = (
            rules.vacuum_min_short_side_mm.value, rules.vacuum_max_long_side_mm.value,
        ) if self.machine and ways.parts else None
        self.by_hand = ways.by_hand and rules.may_finish_by_hand
        # A clash can be solved in some way, so it does not rule out a
        # position: the cut list decides.
        self.flexible = self.lift or self.by_hand
        trim = rules.trim
        free = rules.free_outside
        self.spec = spec
        self._stone_lines: dict[tuple, Optional[tuple[float, float]]] = {}
        self.usable: Bounds = (
            trim, trim, spec.length_mm - trim, spec.width_mm - trim,
        )
        self.stone = polygon_of(spec.outline) if spec.outline else None
        self.free_zone: Bounds = self.usable
        self.extended: Bounds = self.usable
        self.frame: Bounds = (0.0, 0.0, spec.length_mm, spec.width_mm)
        self.air: tuple[list[Rect], list[Rect], list[Rect]] = ([], [], [])
        if self.usable_ok:
            if self.stone is not None:
                if free > 0:
                    self.free_zone = extended_bounds(self.stone, self.usable, free)
                self.extended = extended_bounds(
                    self.stone, self.usable, rules.max_outside_usable_mm.value,
                )
                sb = self.stone.bounds
                boxes = (sb, self.free_zone, self.extended)
                self.frame = (
                    min(b[0] for b in boxes), min(b[1] for b in boxes),
                    max(b[2] for b in boxes), max(b[3] for b in boxes),
                )
                self.air = (
                    self._air(self.usable), self._air(self.free_zone),
                    self._air(self.extended),
                )
            elif free > 0:
                u = self.usable
                self.free_zone = (u[0] - free, u[1] - free, u[2] + free, u[3] + free)
                self.extended = self.free_zone
        self.zones: tuple[Bounds, Bounds, Bounds] = (
            self.usable, self.free_zone, self.extended,
        )
        self.ask = [d for d in spec.defects if d.action == "ask"]
        # What a piece must keep off: [ask treated as avoid, ask allowed].
        self.blocked = [self._blocked(True), self._blocked(False)]
        self.ask_areas = [(defect_shape(d), d) for d in self.ask]

    def _blocked(self, ask_too: bool) -> dict:
        kinds = ("avoid", "ask") if ask_too else ("avoid",)
        defects = [d for d in self.spec.defects if d.action in kinds]
        polys = []
        strips: list[Rect] = []
        for d in defects:
            if d.size_known and d.polygon:
                poly = defect_shape(d)
                polys.append((prep(poly), poly))
                strips.extend(cover_rects(poly))
        rects = [
            (d.x, d.y, d.w, d.h) for d in defects if d.size_known and not d.polygon
        ]
        return {
            "rects": rects,
            "points": [(d.x, d.y) for d in defects if not d.size_known],
            "polys": polys,
            # Where to try a position "just past the defect".
            "steps": rects + strips,
        }

    @property
    def usable_ok(self) -> bool:
        return self.usable[2] > self.usable[0] and self.usable[3] > self.usable[1]

    def how(self, w: float, h: float, rules: CuttingRules) -> Optional[str]:
        """How a finished piece of this size is lifted; ``None`` = not."""
        if self.machine and rules.vacuum_fits(w, h):
            return "machine_vacuum"
        if self.lift and rules.by_hand_ok(w, h, self.spec.thickness_mm, self.vacuum):
            return "by_hand"
        return None

    def liftable(self, rects: Sequence[Rect], rules: CuttingRules):
        """Whether a finished piece may be lifted, by its index."""
        return lambda i: self.how(rects[i][2], rects[i][3], rules) is not None

    @property
    def has_free_room(self) -> bool:
        return self.free_zone != self.usable

    @property
    def has_approval_room(self) -> bool:
        """The stone goes further than the free allowance somewhere."""
        f, e = self.free_zone, self.extended
        return (e[0] < f[0] - 0.1 or e[1] < f[1] - 0.1
                or e[2] > f[2] + 0.1 or e[3] > f[3] + 0.1)

    def _air(self, work: Bounds) -> list[Rect]:
        """Parts of the work rectangle where there is no stone."""
        area = box(*work)
        if self.stone.buffer(0.01).contains(area):
            return []
        return cover_rects(area.difference(self.stone))

    def length_on_stone(self, orient: str, centre: float, start: float, end: float) -> float:
        """How long the saw cuts: from stone edge to stone edge when the
        outline is known."""
        if self.stone is None:
            return max(end - start, 0.0)
        key = (orient, round(centre, 4))
        if key not in self._stone_lines:
            x0, y0, x1, y1 = self.stone.bounds
            line = (
                LineString([(x0 - 1.0, centre), (x1 + 1.0, centre)]) if orient == "h"
                else LineString([(centre, y0 - 1.0), (centre, y1 + 1.0)])
            )
            hit = self.stone.intersection(line)
            self._stone_lines[key] = None if hit.is_empty else (
                (hit.bounds[0], hit.bounds[2]) if orient == "h" else (hit.bounds[1], hit.bounds[3]))
        span = self._stone_lines[key]
        if span is None:
            return 0.0
        return max(min(end, span[1]) - max(start, span[0]), 0.0)

    def limits(self, rules: CuttingRules) -> CutLimits:
        return CutLimits(rules.cut_normal, rules.cut_max, self.length_on_stone)

    def usable_area_mm2(self) -> float:
        if not self.usable_ok:
            return 0.0
        return (self.usable[2] - self.usable[0]) * (self.usable[3] - self.usable[1])


# ---------------------------------------------------------------------------
# Planner state
# ---------------------------------------------------------------------------


def _inflate(r: Rect, by: Spacing) -> Rect:
    return (r[0] - by[0], r[1] - by[1], r[2] + 2 * by[0], r[3] + 2 * by[1])


def _mr_subtract(free: list[Rect], o: Rect) -> list[Rect]:
    """Take ``o`` out of a list of largest free rectangles."""
    ox, oy, ow, oh = o
    ox2, oy2 = ox + ow, oy + oh
    out: list[Rect] = []
    changed = False
    for r in free:
        rx, ry, rw, rh = r
        rx2, ry2 = rx + rw, ry + rh
        if (ox >= rx2 - EPS or ox2 <= rx + EPS
                or oy >= ry2 - EPS or oy2 <= ry + EPS):
            out.append(r)
            continue
        changed = True
        if ox - rx >= _MIN_FREE_MM:
            out.append((rx, ry, ox - rx, rh))
        if rx2 - ox2 >= _MIN_FREE_MM:
            out.append((ox2, ry, rx2 - ox2, rh))
        if oy - ry >= _MIN_FREE_MM:
            out.append((rx, ry, rw, oy - ry))
        if ry2 - oy2 >= _MIN_FREE_MM:
            out.append((rx, oy2, rw, ry2 - oy2))
    if not changed:
        return out
    # Drop rectangles that lie inside another one.
    uniq = sorted(
        {tuple(round(v, 6) for v in r) for r in out},
        key=lambda r: (-(r[2] * r[3]), r[1], r[0]),
    )
    keep: list[Rect] = []
    for r in uniq:
        if any(
            k[0] <= r[0] + EPS and k[1] <= r[1] + EPS
            and k[0] + k[2] >= r[0] + r[2] - EPS
            and k[1] + k[3] >= r[1] + r[3] - EPS
            for k in keep
        ):
            continue
        keep.append(r)
    return keep


class _SlabState:
    __slots__ = (
        "idx", "spec", "geo", "zone", "allow_ask", "blocked", "work",
        "maxrects", "free", "placed", "rects", "sides", "lines", "blockers",
        "obstacles",
    )

    def __init__(self, idx: int, geo: _SlabGeo, zone: int, maxrects: bool,
                 allow_ask: bool = False) -> None:
        self.idx = idx
        self.geo = geo
        self.spec = geo.spec
        self.zone = zone
        self.allow_ask = allow_ask
        self.blocked = geo.blocked[1 if allow_ask else 0]
        self.work: Bounds = geo.zones[zone]
        self.maxrects = maxrects
        self.free: list[Rect] = []
        # (piece index, x, y, w, h, rotation)
        self.placed: list[tuple[int, float, float, float, float, int]] = []
        self.rects: list[Rect] = []       # pieces sawn out along a rectangle
        self.sides: list[list[tuple[str, float, float, float]]] = []
        self.lines: set[tuple[str, float]] = set()
        self.blockers: list[Rect] = []    # pieces kept to their real outline
        self.obstacles: list[Rect] = list(geo.air[zone])

    @property
    def work_w(self) -> float:
        return self.work[2] - self.work[0]

    @property
    def work_h(self) -> float:
        return self.work[3] - self.work[1]

    def record(self, pi: int, p: PieceSpec, x: float, y: float, w: float,
               h: float, rot: int, blade: float) -> list[Rect]:
        """Note a placed piece. Returns the rectangles it takes."""
        self.placed.append((pi, x, y, w, h, rot))
        if p.needs_straight_cuts:
            rect = (x, y, w, h)
            sides = piece_sides(rect, self.geo.frame, blade)
            self.rects.append(rect)
            self.sides.append(sides)
            for o, lo, _, _ in sides:
                self.lines.add(band_key(o, lo))
            return [rect]
        cover = cover_rects(reserved_shape(p, x, y, w, h, rot))
        self.blockers.extend(cover)
        return cover

    def add_fixed(self, pi: int, p: PieceSpec, x: float, y: float, w: float,
                  h: float, rot: int, blade: float, spacing: Spacing) -> None:
        """A vein-locked piece: it is where it is; the free space is
        whatever is left around it."""
        for r in self.record(pi, p, x, y, w, h, rot, blade):
            self.obstacles.append(_inflate(r, spacing))

    def seal(self) -> None:
        """Work out the free space once the fixed things are known."""
        wx0, wy0, wx1, wy1 = self.work
        if wx1 - wx0 <= 0 or wy1 - wy0 <= 0:
            self.free = []
            return
        work: Rect = (wx0, wy0, wx1 - wx0, wy1 - wy0)
        if not self.obstacles:
            self.free = [work]
        elif self.maxrects:
            free = [work]
            for o in self.obstacles:
                free = _mr_subtract(free, o)
            self.free = free
        else:
            self.free = leftover_rectangles(work, self.obstacles, _MIN_FREE_MM)

    def commit(self, fi: int, pi: int, p: PieceSpec, x: float, y: float,
               pw: float, ph: float, rot: int, split: str, blade: float,
               spacing: Spacing) -> None:
        if self.maxrects:
            self.free = _mr_subtract(self.free, _inflate((x, y, pw, ph), spacing))
        else:
            fx, fy, fw, fh = self.free.pop(fi)
            # The footprint runs from the free rectangle's corner to the
            # far corner of the piece (an offset strip is lost with it).
            foot_w = (x - fx) + pw
            foot_h = (y - fy) + ph
            sx, sy = spacing
            right_w = fw - foot_w - sx
            top_h = fh - foot_h - sy
            opt_h = [
                (fx + foot_w + sx, fy, right_w, foot_h),
                (fx, fy + foot_h + sy, fw, top_h),
            ]
            opt_v = [
                (fx + foot_w + sx, fy, right_w, fh),
                (fx, fy + foot_h + sy, foot_w, top_h),
            ]
            if split == "h":
                chosen = opt_h
            elif split == "v":
                chosen = opt_v
            else:
                big_h = max((w * h for _, _, w, h in opt_h if w > 0 and h > 0), default=0.0)
                big_v = max((w * h for _, _, w, h in opt_v if w > 0 and h > 0), default=0.0)
                chosen = opt_h if big_h >= big_v else opt_v
            self.free.extend(
                r for r in chosen if r[2] >= _MIN_FREE_MM and r[3] >= _MIN_FREE_MM
            )
        self.record(pi, p, x, y, pw, ph, rot, blade)


def _orientations(p: PieceSpec, rules: CuttingRules) -> list[tuple[float, float, int]]:
    out = [(p.length_mm, p.width_mm, 0)]
    if (rules.allow_rotation_90.value and p.can_rotate
            and abs(p.length_mm - p.width_mm) > EPS):
        out.append((p.width_mm, p.length_mm, 90))
    return out


def _outside_class(
    rect: Rect, geo: _SlabGeo, rules: CuttingRules,
    bounds: Optional[Bounds] = None,
) -> tuple[float, int]:
    """``(distance past the usable rectangle, class)``. Class 0 = inside
    (within the cutting tolerance), 1 = outside but inside the free
    allowance (no approval), 2 = further out (needs approval)."""
    out = outside_distance(
        bounds or (rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3]),
        geo.usable,
    )
    if out <= rules.tolerance + EPS:
        return out, 0
    if out <= rules.free_outside + EPS:
        return out, 1
    return out, 2


def _best_candidate(
    states: Sequence[_SlabState],
    p: PieceSpec,
    orients: Sequence[tuple[float, float, int]],
    rules: CuttingRules,
    spacing: Spacing,
    offsets: bool,
    fresh: bool,
    keep_clear: bool,
    large_first: bool = False,
    approval: bool = False,
    align: str = "",
):
    """Best placement that breaks no hard rule, or ``None``.

    When a new slab has to be opened (``fresh``), a slab with a confirmed
    size comes before one without, and then the smallest one that takes
    the piece is opened first, or the largest with ``large_first``. In a
    variant that may use things needing approval (``approval``), slabs
    whose stone has room to spare are opened first: that is where a slab
    can be saved.

    ``offsets=False`` tries only the corner of each free rectangle.
    ``offsets=True`` also tries positions pushed clear of a neighbour by
    the blade run-out, or pushed past a defect that must be avoided.
    ``keep_clear`` refuses any placement whose cuts would run into a
    piece; without it such a placement is taken only when no clear one of
    the same kind exists. When pieces are moved between cuts the run-out
    is not judged here at all: the cut list decides.
    ``align`` ("h", "v" or "hv") also tries positions in line with
    horizontal / vertical cuts that are already there, and prefers them: pieces that share a line need fewer stops.
    """
    blade = rules.blade
    run_out = rules.run_out
    tol = rules.tolerance
    needs_cuts = p.needs_straight_cuts
    cands = []
    for st in states:
        geo = st.geo
        may_move = geo.flexible
        ux0, uy0, ux1, uy1 = geo.usable
        wx0, wy0, wx1, wy1 = st.work
        slab_area = st.spec.length_mm * st.spec.width_mm
        opening = (
            (0 if approval and geo.has_approval_room else 1,
             0 if st.spec.size_confirmed else 1,
             -slab_area if large_first else slab_area)
            if fresh else (0, 0, 0.0)
        )
        steps = st.blocked["steps"]
        points = st.blocked["points"]
        ask_areas = geo.ask_areas if st.allow_ask else ()
        for fi, (fx, fy, fw, fh) in enumerate(st.free):
            # On the edge of the usable rectangle a piece may overshoot by
            # the cutting tolerance: sizes are compared with it, the piece
            # is never made smaller. (Not on top of the free allowance.)
            slack_x = tol if st.zone == 0 and abs(fx + fw - wx1) <= 1e-3 else 0.0
            slack_y = tol if st.zone == 0 and abs(fy + fh - wy1) <= 1e-3 else 0.0
            for pw, ph, rot in orients:
                if pw > fw + slack_x + EPS or ph > fh + slack_y + EPS:
                    continue
                base_x = {fx, max(fx, ux0)}
                base_y = {fy, max(fy, uy0)}
                # Starting on the usable edge may push the far end past
                # the stone; flush with the far end keeps it on.
                if max(base_x) + pw > fx + fw + EPS and fw >= pw:
                    base_x.add(fx + fw - pw)
                if max(base_y) + ph > fy + fh + EPS and fh >= ph:
                    base_y.add(fy + fh - ph)
                # A piece longer than the usable rectangle overhangs the
                # same on both sides.
                if pw > ux1 - ux0 + EPS:
                    mid = ux0 - (pw - (ux1 - ux0)) / 2.0
                    if fx - EPS <= mid and mid + pw <= fx + fw + EPS:
                        base_x.add(mid)
                if ph > uy1 - uy0 + EPS:
                    mid = uy0 - (ph - (uy1 - uy0)) / 2.0
                    if fy - EPS <= mid and mid + ph <= fy + fh + EPS:
                        base_y.add(mid)
                xs, ys = set(base_x), set(base_y)
                if align:
                    for o, lo in st.lines:
                        if o not in align:
                            continue
                        at, near, size, room = (
                            (xs, fx, pw, fw) if o == "v" else (ys, fy, ph, fh)
                        )
                        for v in (lo + blade, lo - size):
                            if near - EPS <= v and v + size <= near + room + EPS:
                                at.add(v)
                if offsets:
                    if keep_clear and not may_move and run_out > max(spacing):
                        if fx > wx0 + EPS:
                            xs.add(fx - spacing[0] + run_out)
                        if fy > wy0 + EPS:
                            ys.add(fy - spacing[1] + run_out)
                    for dx, dy, dw, dh in steps:
                        if fx < dx + dw < fx + fw:
                            xs.add(dx + dw)
                        if fy < dy + dh < fy + fh:
                            ys.add(dy + dh)
                    for dx, dy in points:
                        if fx < dx < fx + fw:
                            xs.add(dx)
                        if fy < dy < fy + fh:
                            ys.add(dy)
                for x in sorted(xs):
                    for y in sorted(ys):
                        n_off = (0 if x in base_x else 1) + (0 if y in base_y else 1)
                        if offsets and n_off == 0 and not align:
                            continue  # already tried without offsets
                        if (x + pw > fx + fw + slack_x + EPS
                                or y + ph > fy + fh + slack_y + EPS):
                            continue
                        rect = (x, y, pw, ph)
                        out_mm, out_class = _outside_class(rect, geo, rules)
                        if ask_areas and out_class < 2:
                            me = box(x, y, x + pw, y + ph)
                            if any(shape_hits_defect(me, d) for _, d in ask_areas):
                                out_class = 2
                        sides = (
                            piece_sides(rect, geo.frame, blade) if needs_cuts else []
                        )
                        on_lines = sum(
                            1 for o, lo, _, _ in sides if band_key(o, lo) in st.lines
                            and (not align or o in align)
                        )
                        aligned = (4 - len(sides)) + on_lines if needs_cuts else 0
                        key = (
                            opening,
                            # 0 inside the usable rectangle, 1 inside the
                            # free allowance, 2 needs approval: only when
                            # that is what makes the piece fit here.
                            out_class,
                            n_off - (10 * on_lines if align else 0),
                            # ... and then by as little as possible.
                            round(out_mm, 1) if out_class else 0.0,
                            -aligned,
                            # Stone has a direction: do not turn a piece
                            # unless turning is what makes it line up or fit.
                            rot,
                            round(min(fw - (x - fx) - pw, fh - (y - fy) - ph), 3),
                            round(fw * fh, 3),
                            st.idx, y, x,
                        )
                        cands.append((key, st, fi, x, y, pw, ph, rot))
    cands.sort(key=lambda c: c[0])
    fallback = None
    for cand in cands:
        key, st, fi, x, y, pw, ph, rot = cand
        if fallback is not None and key[:3] != fallback[0][:3]:
            break
        rect = (x, y, pw, ph)
        geo = st.geo
        blocked = st.blocked
        if blocked["rects"] and touches_any(rect, blocked["rects"]):
            continue
        if any(
            x + EPS < dx < x + pw - EPS and y + EPS < dy < y + ph - EPS
            for dx, dy in blocked["points"]
        ):
            continue
        if blocked["polys"]:
            me = box(x, y, x + pw, y + ph)
            if any(
                fast.intersects(me) and poly.intersection(me).area > 1e-3
                for fast, poly in blocked["polys"]
            ):
                continue
        sides = piece_sides(rect, geo.frame, blade) if needs_cuts else []
        state = placement_state(
            rect, sides, st.rects, st.sides, blade, run_out, st.blockers,
        )
        if state == TOO_CLOSE:
            continue
        if state == CLASH and not geo.flexible:
            if keep_clear:
                continue
            if fallback is None:
                fallback = cand
            continue
        return cand[1:]
    return fallback[1:] if fallback is not None else None


def _fits_empty(
    st: _SlabState, p: PieceSpec, orients, rules: CuttingRules, spacing: Spacing,
) -> bool:
    empty = _SlabState(0, st.geo, st.zone, st.maxrects, st.allow_ask)
    empty.seal()
    return (
        _best_candidate([empty], p, orients, rules, spacing, False, False, False) is not None
        or _best_candidate([empty], p, orients, rules, spacing, True, False, False) is not None
    )


def _reason(
    p: PieceSpec, targets: Sequence[_SlabState], orients, rules: CuttingRules,
    spacing: Spacing, pieces: Sequence[PieceSpec], keep_clear: bool,
) -> str:
    size = f"{p.length_mm:g} x {p.width_mm:g} mm"
    pinned = p.slab_id is not None
    zone = max(st.zone for st in targets)
    free = rules.free_outside
    tol = rules.tolerance if zone == 0 else 0.0
    area = (
        "usable area", f"usable area with the {free:g} mm allowance", "stone",
    )[zone]
    # Said when even the free allowance would not have been enough.
    even_so = ""
    if zone == 0 and free > 0 and not any(
        pw <= st.geo.free_zone[2] - st.geo.free_zone[0] + EPS
        and ph <= st.geo.free_zone[3] - st.geo.free_zone[1] + EPS
        for st in targets for pw, ph, _ in orients
    ):
        even_so = (
            f" The {free:g} mm allowed past it on each side without approval "
            "is not enough either."
        )
    among = (
        f"every slab of group {p.required_group!r}"
        if p.required_group is not None else "every slab in the request"
    )

    def fits_dims(st: _SlabState) -> bool:
        return any(
            pw <= st.work_w + tol + EPS and ph <= st.work_h + tol + EPS
            for pw, ph, _ in orients
        )

    big_enough = [st for st in targets if fits_dims(st)]
    if not big_enough:
        extra = ""
        if len(orients) == 1 and any(
            p.width_mm <= st.work_w + tol + EPS and p.length_mm <= st.work_h + tol + EPS
            for st in targets
        ):
            extra = " It would fit turned 90 degrees, but rotation is not allowed for it."
        if pinned:
            st = targets[0]
            return (
                f"The piece ({size}) is larger than slab {st.spec.slab_id!r}, "
                f"whose {area} is {st.work_w:g} x {st.work_h:g} mm.{even_so}{extra}"
            )
        biggest = max(targets, key=lambda st: (st.work_w * st.work_h, -st.idx))
        return (
            f"The piece ({size}) is larger than {among} "
            f"(the largest {area} is {biggest.work_w:g} x {biggest.work_h:g} mm, "
            f"slab {biggest.spec.slab_id!r}).{even_so}{extra}"
        )

    takes_it_empty = [
        st for st in big_enough
        if _fits_empty(st, p, orients, rules, spacing)
    ]
    if not takes_it_empty:
        where = (
            f"slab {targets[0].spec.slab_id!r}" if pinned
            else "any slab that is big enough"
        )
        return (
            f"The piece ({size}) cannot be placed on {where} without "
            "touching a defect that must be avoided or leaving the stone."
        )

    clear = (
        f" while keeping the blade and its {rules.run_out:g} mm run-out "
        "clear of every piece"
        if keep_clear and rules.run_out > 0 and not all(st.geo.flexible for st in targets)
        else ""
    )
    if pinned:
        st = targets[0]
        others = ", ".join(
            piece_key(pieces[pi].code, pieces[pi].instance)
            for pi, *_ in st.placed
        ) or "none"
        return (
            f"There is no room left for the piece ({size}) on slab "
            f"{st.spec.slab_id!r} next to the pieces already planned there "
            f"({others}){clear}."
        )
    where = (
        f"any slab of group {p.required_group!r}"
        if p.required_group is not None else "any slab in the request"
    )
    return f"There is no room left for the piece ({size}) on {where}{clear}."


def _run_variant(
    geos: Sequence[_SlabGeo],
    pieces: Sequence[PieceSpec],
    floating: Sequence[int],
    fixed: Sequence[tuple[int, int, float, float, float, float, int]],
    rules: CuttingRules,
    spacing: Spacing,
    order: "str | Sequence[int]",
    split: str,
    keep_clear: bool,
    zone: int,
    allow_ask: bool = False,
    large_first: bool = False,
    align: str = "",
    all_or_nothing: bool = False,
):
    """One way of placing the pieces. ``zone`` says how far out a piece
    may go (0 usable rectangle, 1 plus the free allowance, 2 as far as
    the stone goes); ``allow_ask`` lets a piece lie over a defect marked
    "ask". Zone 2 and ``allow_ask`` are the things that need approval."""
    blade = rules.blade
    maxrects = split == "maxrects"
    approval = zone == 2 or allow_ask
    states = [
        _SlabState(i, g, zone, maxrects, allow_ask) for i, g in enumerate(geos)
    ]
    for pi, si, x, y, w, h, rot in fixed:
        states[si].add_fixed(pi, pieces[pi], x, y, w, h, rot, blade, spacing)
    for st in states:
        st.seal()
    by_id = {st.spec.slab_id: st for st in states}
    usable_states = [st for st in states if st.spec.cleared]
    if isinstance(order, str):
        order_key = _ORDERS[order]
        ordered = sorted(
            floating,
            key=lambda pi: (
                0 if pieces[pi].slab_id is not None
                else (1 if pieces[pi].required_group is not None else 2),
                order_key(pieces[pi]),
                pieces[pi].code, pieces[pi].instance,
            ),
        )
    else:
        ordered = list(order)       # exactly this order
    unplaced: list[tuple[int, str]] = []
    for pi in ordered:
        p = pieces[pi]
        if p.slab_id is not None:
            targets = [by_id[p.slab_id]]
        elif p.required_group is not None:
            targets = [
                st for st in usable_states
                if st.spec.slab_group == p.required_group
            ]
        else:
            targets = usable_states
        orients = _orientations(p, rules)
        used = [st for st in targets if st.placed]
        fresh = [st for st in targets if not st.placed]
        found = None
        for group, offsets, is_fresh in (
            *(((used, True, False),) if align else ()),
            (used, False, False), (used, True, False),
            (fresh, False, True), (fresh, True, True),
        ):
            if not group:
                continue
            found = _best_candidate(
                group, p, orients, rules, spacing, offsets, is_fresh, keep_clear,
                large_first, approval, align if offsets else "",
            )
            if found is not None:
                break
        if found is None and all_or_nothing:
            unplaced.append((pi, ""))
            break
        if found is None:
            unplaced.append((pi, _reason(
                p, targets, orients, rules, spacing, pieces, keep_clear,
            )))
            continue
        st, fi, x, y, pw, ph, rot = found
        st.commit(fi, pi, p, x, y, pw, ph, rot, split, blade, spacing)
    return states, unplaced


# ---------------------------------------------------------------------------
# Piece notes (flags + warnings)
# ---------------------------------------------------------------------------


def polygon_area(points: Sequence[tuple[float, float]]) -> float:
    n = len(points)
    return abs(sum(
        points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1]
        for i in range(n)
    )) / 2.0


def outline_flags(p: PieceSpec, rules: CuttingRules) -> tuple[list[str], list[str]]:
    """Flags and warnings for a piece that is not a plain rectangle:
    which pieces need a DXF, which need finishing by hand and which need
    the waterjet."""
    flags: list[str] = []
    warnings: list[str] = []
    if p.outline is None and not p.has_curved_edges:
        return flags, warnings
    pts = list(p.outline or ())
    n = len(pts)
    curved = p.has_curved_edges
    inside_90 = 0
    inside_other = 0
    slanted = 0
    if n >= 3:
        signed = sum(
            pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
            for i in range(n)
        )
        gentle_run = 0
        gentle_edges: set[int] = set()
        for i in range(n):
            ax, ay = pts[i - 1]
            bx, by = pts[i]
            cx, cy = pts[(i + 1) % n]
            v1 = (bx - ax, by - ay)
            v2 = (cx - bx, cy - by)
            l1 = math.hypot(*v1)
            l2 = math.hypot(*v2)
            if l1 < EPS or l2 < EPS:
                continue
            cross = v1[0] * v2[1] - v1[1] * v2[0]
            dot = v1[0] * v2[0] + v1[1] * v2[1]
            turn = abs(math.degrees(math.atan2(cross, dot)))
            # Many small turns in a row = a curve drawn as short segments.
            if 1.0 < turn < 45.0:
                gentle_run += 1
                gentle_edges.update({i - 1, i})
                if gentle_run >= 3:
                    curved = True
            else:
                gentle_run = 0
            if cross * signed < -EPS and turn > 1.0:
                if abs(turn - 90.0) <= 1.0:
                    inside_90 += 1
                else:
                    inside_other += 1
        for i in range(n):
            ax, ay = pts[i]
            bx, by = pts[(i + 1) % n]
            if abs(ax - bx) > 0.5 and abs(ay - by) > 0.5:
                slanted += 1
    if p.outline is not None:
        flags.append(FLAG_NEEDS_DXF)
    if inside_90 or inside_other:
        flags.append(FLAG_INSIDE_CORNER)
    if inside_90:
        flags.append(FLAG_HAND_FINISH)
        warnings.append(
            f"{inside_90} inside corner(s) at 90 degrees: the saw stops "
            f"{rules.inside_corner_stop_mm.value:g} mm before the corner and "
            "the rest is cut by hand."
        )
    if inside_other and not curved:
        warnings.append(
            f"{inside_other} inside corner(s) that are not 90 degrees: no "
            "factory rule covers these yet."
        )
    if curved:
        flags.append(FLAG_WATERJET)
        warnings.append("Curved edge: needs the waterjet.")
    elif slanted:
        warnings.append(
            f"{slanted} slanted edge(s): cut from the DXF, they cannot be "
            "typed in as a rectangle."
        )
    if p.outline is not None:
        if p.cut_whole:
            flags.append(FLAG_CUT_WHOLE)
            warnings.append(
                f"Cut whole: the full {p.length_mm:g} x {p.width_mm:g} mm "
                "rectangle is reserved and sawn out; the outline is shaped "
                "later."
            )
        else:
            warnings.append(
                "Kept to its real outline and cut from the DXF: it is not in "
                "the straight-cut list, and the blade run-out along its own "
                "edges was NOT checked."
            )
        warnings.append("The outline was NOT checked for manufacturability.")
    return flags, warnings


def material_warnings(p: PieceSpec, slab: SlabSpec, rules: CuttingRules) -> list[str]:
    out: list[str] = []
    narrow = min(p.length_mm, p.width_mm)
    longest = max(p.length_mm, p.width_mm)
    min_side = rules.min_piece_side_mm.value
    if min_side is not None and narrow < min_side - EPS:
        out.append(
            f"Narrowest side {narrow:g} mm is under the minimum piece side "
            f"{min_side:g} mm."
        )
    flat = rules.min_piece_width_by_material_mm.value.get(slab.material)
    if flat is not None and narrow < flat - EPS:
        out.append(
            f"Width {narrow:g} mm is under the minimum {flat:g} mm for "
            f"{slab.material}."
        )
        return out
    names = {
        "marble": ("marble",),
        "quartzite": ("quartzite",),
        "granite": ("granite_dense",) if slab.dense else ("granite_light",),
    }.get(slab.material)
    table = rules.min_piece_width_by_length_mm.value
    unknown = names is None
    if unknown:
        names = tuple(table)
    if unknown:
        what = "a stone that is not named (strictest rule)"
    elif slab.material == "granite":
        what = (
            "dense granite" if slab.dense else
            "light granite" + ("" if slab.dense is False else
                               " (not marked dense: stricter rule)")
        )
    else:
        what = slab.material
    margin = rules.long_piece_margin_mm.value or 0.0
    minimum = 0.0
    breaks = False
    for name in names:
        steps = table.get(name) or []
        if not steps:
            continue
        step = next((w for upto, w in steps if longest <= upto + EPS), None)
        if step is None:
            breaks = breaks or narrow <= steps[-1][1] + margin + EPS
        else:
            minimum = max(minimum, step)
    if breaks:
        out.append(
            f"Long narrow piece ({longest:g} x {narrow:g} mm, {what}): "
            "likely to break. It may break while it is cut or lifted."
        )
    elif narrow < minimum - EPS:
        out.append(
            f"Width {narrow:g} mm is under the minimum {minimum:g} mm for "
            f"{what} at a length of {longest:g} mm: it may break."
        )
    return out


def piece_model(
    p: PieceSpec, geo: _SlabGeo, x: float, y: float, w: float, h: float,
    rot: int, rules: CuttingRules,
    moved: Optional[tuple[float, float]] = None,
) -> PlacedPiece:
    """One placed piece with its flags, warnings, how far it reaches
    past the usable rectangle and whether it needs approval."""
    flags, warnings = outline_flags(p, rules)
    warnings = warnings + material_warnings(p, geo.spec, rules)
    shape = reserved_shape(p, x, y, w, h, rot)
    out, cls = _outside_class((x, y, w, h), geo, rules, shape.bounds)
    out = round(out, 1)
    tol = rules.tolerance
    free = rules.free_outside
    if cls == 0 and out > 0.05:
        warnings.append(
            f"Reaches {out:g} mm past the usable area, within the {tol:g} mm "
            "cutting tolerance."
        )
    elif cls == 1:
        flags.append(FLAG_OUTSIDE)
        warnings.append(
            f"Reaches {out:g} mm past the usable area, within the {free:g} mm "
            "allowance, so no approval is needed."
            + (" It stays on the stone." if geo.stone is not None else
               " The stone outline was not sent: the stone is taken to "
               "reach that far.")
        )
    elif cls == 2:
        flags.append(FLAG_OUTSIDE)
        warnings.append(
            f"Reaches {out:g} mm past the usable area: needs approval."
            + ("" if geo.stone is not None else
               " The stone outline is not known, so the engine cannot tell "
               "whether the piece is on the stone.")
        )
    asked = [d for _, d in geo.ask_areas if shape_hits_defect(shape, d)]
    for d in asked:
        warnings.append(
            f"Lies over defect {d.defect_id!r} "
            f"({d.type.strip() or 'marked ask'}), which could not be kept "
            "clear: needs approval."
            + ("" if d.size_known else
               " The size of the damage is not known - please measure it.")
        )
    # Only a vein-locked piece can lie over a blue sticker: the designer
    # put it there, so it stays and a person decides.
    over = [
        d for d in geo.spec.defects
        if p.vein_locked and _designer_may_cover(d) and shape_hits_defect(shape, d)
    ]
    for d in over:
        warnings.append(
            f"The designer placed this vein-locked piece over defect {d.defect_id!r} "
            f"({d.type.strip()}). It was kept there: needs approval."
            + ("" if d.size_known else
               " The size of the damage is not known - please measure it.")
        )
    needs = cls == 2 or bool(asked) or bool(over)
    if needs:
        flags.append(FLAG_NEEDS_APPROVAL)
    if p.vein_locked:
        flags.append(FLAG_VEIN_LOCKED)
    if moved is not None and (abs(moved[0]) > 1e-6 or abs(moved[1]) > 1e-6):
        warnings.append(
            f"Moved {_move_words(moved)} from where it was drawn, to make "
            f"room for the {rules.blade:g} mm blade next to a touching piece."
        )
    else:
        moved = None
    return PlacedPiece(
        code=p.code, instance=p.instance,
        x_mm=round(x, 3), y_mm=round(y, 3),
        length_mm=round(w, 3), width_mm=round(h, 3),
        rotation_deg=rot,
        outline_mm=placed_outline(p, x, y, rot),
        cut_whole=p.cut_whole,
        vein_locked=p.vein_locked,
        outside_usable_mm=out if out > 0.05 else 0.0,
        needs_approval=needs,
        moved_mm=(round(moved[0], 3), round(moved[1], 3)) if moved else None,
        flags=flags, warnings=warnings,
    )


def _move_words(moved: tuple[float, float]) -> str:
    dx, dy = moved
    parts = []
    if abs(dx) > 1e-6:
        parts.append(f"{abs(dx):g} mm {'right' if dx > 0 else 'left'}")
    if abs(dy) > 1e-6:
        parts.append(f"{abs(dy):g} mm {'up' if dy > 0 else 'down'}")
    return " and ".join(parts)


# ---------------------------------------------------------------------------
# Turning a layout into a full slab plan
# ---------------------------------------------------------------------------


def _long_line_parts(
    c: CutSeg, geo: _SlabGeo, rects: Sequence[Rect], limits: CutLimits,
) -> list[tuple[float, float]]:
    """Where to stop, move the stone and go on, on a line that is longer
    than the machine can cut. Between two pieces if possible, so that a
    small step in the line does not land on the edge of a piece."""
    length = geo.length_on_stone(c.orient, c.centre, c.start, c.end)
    n = limits.moves(length) + 1
    if n == 1:
        return []

    def on_stone(a: float, b: float) -> float:
        return geo.length_on_stone(c.orient, c.centre, a, b)

    points = [c.start]
    for k in range(1, n):
        ideal = c.start + (c.end - c.start) * k / n
        joints = []
        for i in c.serves:
            x, y, w, h = rects[i]
            for edge, side in ((x, -1), (x + w, 1)) if c.orient == "h" else ((y, -1), (y + h, 1)):
                at = edge + side * c.blade / 2.0
                free = all(
                    not (lo + EPS < at < hi - EPS)
                    for j in c.serves
                    for lo, hi in [(
                        (rects[j][0], rects[j][0] + rects[j][2]) if c.orient == "h"
                        else (rects[j][1], rects[j][1] + rects[j][3])
                    )]
                )
                if (free and points[-1] < at < c.end
                        and on_stone(points[-1], at) <= limits.normal
                        and on_stone(at, c.end) <= limits.normal * (n - k)):
                    joints.append(at)
        points.append(min(joints, key=lambda at: (abs(at - ideal), at)) if joints else ideal)
    points.append(c.end)
    return list(zip(points, points[1:]))


def cut_models(
    cuts: Sequence[CutSeg], labels: Sequence[str], rects: Sequence[Rect],
    geo: _SlabGeo, limits: CutLimits,
) -> list[Cut]:
    out: list[Cut] = []
    for n, c in enumerate(cuts, start=1):
        centre = round(c.centre, 3)

        def point(along: float) -> tuple[float, float]:
            return (round(along, 3), centre) if c.orient == "h" else (centre, round(along, 3))

        machine = geo.length_on_stone(c.orient, c.centre, c.start, c.end)
        parts = [
            CutPart(
                start_mm=point(a), end_mm=point(b),
                length_mm=round(geo.length_on_stone(c.orient, c.centre, a, b), 3),
            )
            for a, b in _long_line_parts(c, geo, rects, limits)
        ]
        out.append(Cut(
            order=n,
            orientation="horizontal" if c.orient == "h" else "vertical",
            start_mm=point(c.start), end_mm=point(c.end),
            length_mm=round(c.length, 3),
            blade_width_mm=c.blade,
            edge_to_edge=c.slab_edge_to_edge,
            through_part=c.through_part,
            stops_inside_slab=not (c.slab_edge_to_edge or c.through_part),
            shared=c.shared,
            serves=[labels[i] for i in c.serves],
            machine_length_mm=round(machine, 3),
            near_machine_limit=not parts and machine > limits.normal + 0.01,
            parts=parts,
            stone_moves=max(len(parts) - 1, 0),
        ))
    return out


def lifting_models(
    steps: Sequence[LiftStep], cuts: Sequence[CutSeg], rects: Sequence[Rect],
    labels: Sequence[str], rules: CuttingRules, geo: _SlabGeo,
) -> list[LiftingStep]:
    """The stops, in words: what is moved, how, its size and its weight,
    and the cuts it makes room for."""
    out: list[LiftingStep] = []
    # Two steps after the same cut are one stop.
    stops = sorted({step.after for step in steps})

    def moved(piece: Optional[str], w: float, h: float, how: str) -> LiftedPiece:
        kg = rules.weight_kg(w, h, geo.spec.thickness_mm)
        return LiftedPiece(
            piece=piece, how=how, length_mm=round(w, 3), width_mm=round(h, 3),
            weight_kg=None if kg is None else round(kg, 1),
            large_piece=how == "machine_vacuum" and rules.is_large(w, h),
            check_weight=how == "by_hand" and kg is None,
        )

    for step in steps:
        aside = step.action == MOVE_PART
        until = next((a for a in stops if a > step.after), len(cuts))
        names = [labels[i] for i in step.pieces]
        room: list[int] = []
        for m in range(step.after, len(cuts)):
            c = cuts[m]
            # What this step took out of the cut's way.
            freed = set(c.gone) if aside else set(step.pieces)
            bare = CutSeg(
                c.orient, c.band_lo, c.start, c.end, c.blade,
                start_on_edge=not aside and c.start_on_edge,
                end_on_edge=not aside and c.end_on_edge,
            )
            if any(touches_any(strip, [rects[i] for i in freed])
                   for strip in bare.run_out_rects(rules.run_out)):
                room.append(m + 1)
        if aside:
            room = [m for m in room if m <= until] or room
            x0, y0, x1, y1 = step.stone
            lifted = [moved(None, x1 - x0, y1 - y0, "machine_vacuum")]
        else:
            lifted = [
                moved(labels[i], rects[i][2], rects[i][3],
                      geo.how(rects[i][2], rects[i][3], rules) or "by_hand")
                for i in step.pieces
            ]
        text = [f"After cut {step.after}: STOP."]
        for how, words in (("machine_vacuum", "With the machine vacuum"), ("by_hand", "By hand")):
            these = [q for q in lifted if q.how == how]
            if not these:
                continue
            what = ", ".join(_moved_words(q, geo.porous) for q in these)
            if aside:
                text.append(
                    f"{words} move the unfinished part with {', '.join(names)} aside, {what}, "
                    f"separated by cut {step.along + 1}. It is cut there: line up the saw first.")
            else:
                text.append(f"{words} lift {what}, already cut free.")
        text.append(f"Move it {rules.run_out:g} mm away" + (
            f", then continue with cut {step.after + 1}." if step.after < len(cuts) else "."))
        out.append(LiftingStep(
            stop=stops.index(step.after) + 1, after_cut=step.after, action=step.action,
            pieces=names, lifted=lifted, makes_room_for=room, text=" ".join(text),
            along_cut=step.along + 1 if aside else None,
            part_mm=tuple(round(v, 3) for v in step.stone) if aside else None,
        ))
    return out


def _moved_words(q: LiftedPiece, porous: bool) -> str:
    facts = [
        f"{q.length_mm:g} x {q.width_mm:g} mm",
        "weight not known" if q.weight_kg is None else f"{q.weight_kg:.0f} kg",
    ]
    if q.large_piece:
        facts.append(LARGE_PIECE)
    if q.how == "machine_vacuum" and porous:
        facts.append(POROUS)
    if q.check_weight:
        facts[1] = CHECK_WEIGHT
    text = ", ".join(facts)
    return f"{q.piece} ({text})" if q.piece else text


def hand_models(
    hand: Sequence[HandSeg], rects: Sequence[Rect], labels: Sequence[str], extra: float,
) -> list[HandCut]:
    out: list[HandCut] = []
    for n, h in enumerate(sorted(
        hand, key=lambda h: (labels[h.piece], h.side, h.start),
    ), start=1):
        at = round(h.at, 3)

        def point(along: float) -> tuple[float, float]:
            return (round(along, 3), at) if h.orient == "h" else (at, round(along, 3))

        out.append(HandCut(
            number=n, orientation="horizontal" if h.orient == "h" else "vertical",
            start_mm=point(h.start), end_mm=point(h.end),
            length_mm=round(h.end - h.start, 3), extra_mm=extra,
            piece=labels[h.piece], side=h.side,
            piece_length_mm=round(rects[h.piece][2], 3),
            piece_width_mm=round(rects[h.piece][3], 3),
        ))
    return out


def count_clashes(
    cuts: Sequence[CutSeg], shapes: Sequence, run_out: float,
    rect_no: Sequence[Optional[int]] = (),
) -> int:
    """Cut ends whose run-out strip touches a piece that is still there.
    ``rect_no`` gives the index each shape has in the cuts' own list."""
    numbers = list(rect_no) or [None] * len(shapes)
    n = 0
    for c in cuts:
        for sx, sy, sw, sh in c.run_out_rects(run_out):
            strip = box(sx, sy, sx + sw, sy + sh)
            if any(
                s.intersects(strip) and s.intersection(strip).area > 1e-3
                for s, i in zip(shapes, numbers) if i is None or i not in c.gone
            ):
                n += 1
    return n


def offcut_models(
    geo: _SlabGeo, taken: Sequence[Rect], cuts: Sequence[CutSeg],
    rules: CuttingRules, extra: Sequence[Rect] = (),
) -> list[OffcutOut]:
    spec = geo.spec
    if not geo.usable_ok:
        return []
    ux0, uy0, ux1, uy1 = geo.usable
    usable = (ux0, uy0, ux1 - ux0, uy1 - uy0)
    # The extra stone of a side finished by hand is waste, not an offcut.
    obstacles: list[Rect] = [*taken, *extra]
    obstacles.extend(c.kerf_rect() for c in cuts)
    for c in cuts:
        obstacles.extend(c.run_out_rects(rules.run_out))
    obstacles.extend(geo.air[0])
    defects = [(d.x, d.y, d.w, d.h) for d in spec.defects if d.size_known]
    points = [(d.x, d.y) for d in spec.defects if not d.size_known]
    out: list[OffcutOut] = []
    for x, y, w, h in leftover_rectangles(
        usable, obstacles, rules.min_offcut_listed_mm.value,
    ):
        out.append(OffcutOut(
            x_mm=round(x, 3), y_mm=round(y, 3),
            length_mm=round(w, 3), width_mm=round(h, 3),
            area_m2=round(w * h / 1e6, 6),
            classification=classify_offcut(w, h, spec.ownership, rules),
            contains_defect=(
                touches_any((x, y, w, h), defects)
                or any(x < dx < x + w and y < dy < y + h for dx, dy in points)
            ),
        ))
    return out


def build_slab_plan(
    spec: SlabSpec,
    placed: Sequence[tuple[PieceSpec, float, float, float, float, int]],
    rules: CuttingRules,
    policy: str,
    geo: Optional[_SlabGeo] = None,
    moves: Optional[dict[str, tuple[float, float]]] = None,
    allow_partial: bool = False,
    ways: Optional[Ways] = None,
) -> tuple[Optional[SlabPlan], list[str]]:
    """Full plan for one slab from ``(piece, x, y, w, h, rotation)``
    placements. Returns ``(None, problems)`` if the layout cannot be cut.

    ``moves`` says how far a piece was moved from where it was drawn.
    With ``allow_partial`` (a plan drawn by hand) the cuts that can be
    made are returned next to the problems.
    """
    geo = geo or _SlabGeo(spec, rules, ways)
    moves = moves or {}
    shapes = []
    rects: list[Rect] = []
    rect_labels: list[str] = []
    locked: set[int] = set()
    rect_no: list[Optional[int]] = []
    blockers: list[Rect] = []
    for p, x, y, w, h, rot in placed:
        shape = reserved_shape(p, x, y, w, h, rot)
        shapes.append(shape)
        rect_no.append(len(rects) if p.needs_straight_cuts else None)
        if p.needs_straight_cuts:
            if p.vein_locked:
                locked.add(len(rects))
            rects.append((x, y, w, h))
            rect_labels.append(p.key)
        else:
            blockers.extend(cover_rects(shape))
    max_len = (
        rules.max_cut_length_mm.value
        if rules.max_cut_length_mm.kind == "never_break" else None
    )
    limits = geo.limits(rules)
    steps: list[LiftStep] = []
    hand: list[HandSeg] = []
    args = (geo.frame, rects, rules.blade, rules.run_out)
    if geo.lift:
        cuts, steps, problems = derive_cuts_lifting(
            *args, policy, max_len, rules.run_out_is_hard, blockers,
            allow_partial and not geo.by_hand, limits, geo.liftable(rects, rules),
            geo.part_size,
        )
    else:
        cuts, problems = derive_cuts(
            *args, policy, max_len, rules.run_out_is_hard, blockers,
            allow_partial and not geo.by_hand, limits,
        )
    if problems and geo.by_hand:
        cuts, hand, tight = derive_two_stage(
            *args, rules.hand_gap, blockers, limits, max_len, locked)
        steps = []
        if not tight:
            problems = []
        elif allow_partial:
            problems = [_too_tight(t, rules.hand_gap) for t in tight]
    two_stage = bool(hand)
    problems = [_name_pieces(msg, rect_labels) for msg in problems]
    if problems and not allow_partial:
        return None, problems

    pieces_out: list[PlacedPiece] = []
    used_mm2 = 0.0
    for p, x, y, w, h, rot in placed:
        used_mm2 += polygon_area(p.outline) if p.outline else p.length_mm * p.width_mm
        pieces_out.append(piece_model(p, geo, x, y, w, h, rot, rules, moves.get(p.key)))
    clashes = count_clashes(cuts, shapes, rules.run_out, rect_no)
    cuts_out = cut_models(cuts, rect_labels, rects, geo, limits)
    lifting = lifting_models(steps, cuts, rects, rect_labels, rules, geo)
    hand_out = hand_models(hand, rects, rect_labels, rules.hand_gap)

    slab_area = spec.length_mm * spec.width_mm
    slab_warnings: list[str] = []
    if spec.status == "cracked_ok":
        slab_warnings.append(
            "The slab is cracked but released for cutting (status "
            "'cracked_ok'): check where the crack runs."
        )
    if not spec.size_confirmed:
        slab_warnings.append(
            "The size of this slab is not confirmed: measure it before "
            "cutting. The plan for this slab needs approval."
        )
    if spec.plus_mark:
        slab_warnings.append("The slab carries a plus mark (note only).")
    for (p, *_), shape in zip(placed, shapes):
        for d in spec.defects:
            if d.action != "show" or not shape_hits_defect(shape, d):
                continue
            what = d.type.strip() or "marked 'show'"
            extra = (
                "" if d.size_known else
                " The size of the damage is not known - please measure it."
            )
            slab_warnings.append(
                f"Piece {p.key} lies over defect {d.defect_id!r} ({what}): "
                f"allowed, to be repaired or accepted.{extra}"
            )
    if clashes:
        slab_warnings.append(
            f"{clashes} cut end(s) on this slab run into a piece within the "
            f"{rules.run_out:g} mm blade run-out."
            + (" (Only a warning in this request.)"
               if not rules.run_out_is_hard else "")
        )
    slab_warnings.extend(step.text for step in lifting)
    by_vacuum = any(q.how == "machine_vacuum" for step in lifting for q in step.lifted)
    check_grips = by_vacuum and geo.vacuum == "unknown"
    if check_grips:
        slab_warnings.append(
            f"{CHECK_GRIP[0].upper()}{CHECK_GRIP[1:]}: it is not known whether it "
            "can hold this surface."
        )
    if two_stage:
        slab_warnings.append(
            f"Two stages: the saw makes the {len(cuts_out)} numbered cut(s), then "
            f"{len(hand_out)} side(s) are finished by hand. At least "
            f"{rules.hand_gap:g} mm of extra stone is left on each of those sides."
        )
    match_vein = any(p.vein_locked for p, *_ in placed) and any(c.stone_moves for c in cuts_out)
    for c in cuts_out:
        if c.stone_moves:
            slab_warnings.append(
                f"Cut {c.order} is {c.machine_length_mm:.0f} mm long, over the "
                f"machine's {rules.cut_max:g} mm: cut it in {len(c.parts)} parts "
                f"and move the stone {c.stone_moves} time(s) with the hand vacuum. Its "
                f"position is lost: {LINE_UP}"
                + (f", and {MATCH_VEIN}." if match_vein else ".")
            )
        elif c.near_machine_limit:
            slab_warnings.append(
                f"Cut {c.order} is {c.machine_length_mm:.0f} mm long: near the "
                f"machine limit ({rules.cut_max:g} mm)."
            )
    if moves:
        n = sum(1 for pp in pieces_out if pp.moved_mm)
        if n:
            far = max(max(abs(pp.moved_mm[0]), abs(pp.moved_mm[1]))
                      for pp in pieces_out if pp.moved_mm)
            slab_warnings.append(
                f"{n} piece(s) were drawn touching (closer than the blade). "
                "They share a cut, so they were moved apart by the blade "
                f"width; the furthest by {far:g} mm."
            )
    outside_count = sum(1 for pp in pieces_out if FLAG_OUTSIDE in pp.flags)
    return SlabPlan(
        slab_id=spec.slab_id, serial=spec.serial,
        length_mm=spec.length_mm, width_mm=spec.width_mm,
        ownership=spec.ownership, material=spec.material, dense=spec.dense,
        status=spec.status, slab_group=spec.slab_group,
        plus_mark=spec.plus_mark,
        size_confirmed=spec.size_confirmed,
        needs_approval=not spec.size_confirmed,
        stone_outline_mm=(
            [(round(a, 3), round(b, 3)) for a, b in spec.outline]
            if spec.outline else None
        ),
        pieces=pieces_out, cuts=cuts_out,
        two_stage=two_stage, hand_cuts=hand_out,
        lifting_steps=lifting, lifting_stops=len({step.after_cut for step in lifting}),
        vacuum_ok=geo.vacuum, thickness_mm=spec.thickness_mm,
        check_vacuum_grips=check_grips, porous_surface=by_vacuum and geo.porous,
        match_vein=match_vein,
        stone_moves=sum(c.stone_moves for c in cuts_out),
        offcuts=offcut_models(geo, rects + blockers, cuts, rules, [h.strip for h in hand]),
        defects=[
            DefectOut(
                id=d.defect_id, type=d.type, action=d.action,
                x_mm=round(d.x, 3), y_mm=round(d.y, 3),
                length_mm=round(d.w, 3), width_mm=round(d.h, 3),
                size_known=d.size_known,
                polygon_mm=(
                    [(round(a, 3), round(b, 3)) for a, b in d.polygon]
                    if d.polygon else None
                ),
            )
            for d in spec.defects
        ],
        used_area_m2=round(used_mm2 / 1e6, 6),
        usable_area_m2=round(geo.usable_area_mm2() / 1e6, 6),
        waste_pct=round(100.0 * (1.0 - used_mm2 / slab_area), 2) if slab_area else 0.0,
        shared_cuts=sum(1 for c in cuts if c.shared),
        cuts_stopping_inside=sum(
            1 for c in cuts if not (c.slab_edge_to_edge or c.through_part)
        ),
        run_out_clashes=clashes,
        pieces_outside_usable=outside_count,
        warnings=slab_warnings,
    ), problems


def _too_tight(t, extra: float) -> str:
    who = " and ".join(f"piece #{i}" for i in (t.low, t.high) if i is not None)
    return (
        f"{who or 'a vein-locked piece'} would run into another piece and cannot be "
        f"finished by hand: {extra:g} mm of extra stone is needed beside it"
    )


def _name_pieces(message: str, labels: Sequence[str]) -> str:
    for i in sorted(range(len(labels)), reverse=True):
        message = message.replace(f"piece #{i}", f"piece {labels[i]}")
    return message


def option_figures(slabs: Sequence[SlabPlan], unplaced_count: int) -> OptionFigures:
    slab_area = sum(s.length_mm * s.width_mm for s in slabs) / 1e6
    usable = sum(s.usable_area_m2 for s in slabs)
    used = sum(s.used_area_m2 for s in slabs)
    reusable = sum(
        o.area_m2 for s in slabs for o in s.offcuts if o.classification in REUSABLE
    )
    lifts = [q for s in slabs for step in s.lifting_steps for q in step.lifted]
    return OptionFigures(
        pieces_placed=sum(len(s.pieces) for s in slabs),
        pieces_not_placed=unplaced_count,
        slabs_used=len(slabs),
        used_area_m2=round(used, 4),
        slab_area_m2=round(slab_area, 4),
        waste_pct=round(100.0 * (1.0 - used / slab_area), 2) if slab_area else 0.0,
        scrap_area_m2=round(max(slab_area - used - reusable, 0.0), 4),
        largest_offcut_m2=round(
            max((o.area_m2 for s in slabs for o in s.offcuts), default=0.0), 4,
        ),
        cuts=sum(len(s.cuts) for s in slabs),
        shared_cuts=sum(s.shared_cuts for s in slabs),
        cuts_stopping_inside=sum(s.cuts_stopping_inside for s in slabs),
        total_cut_length_m=round(
            sum(c.length_mm for s in slabs for c in s.cuts) / 1000.0, 3,
        ),
        run_out_clashes=sum(s.run_out_clashes for s in slabs),
        usable_area_m2=round(usable, 4),
        usable_area_used_pct=round(100.0 * used / usable, 2) if usable else 0.0,
        pieces_outside_usable=sum(s.pieces_outside_usable for s in slabs),
        pieces_needing_approval=sum(
            1 for s in slabs for p in s.pieces if p.needs_approval
        ),
        slabs_needing_approval=sum(1 for s in slabs if s.needs_approval),
        lifting_stops=sum(s.lifting_stops for s in slabs),
        largest_lift_m2=round(max(
            (q.length_mm * q.width_mm / 1e6 for q in lifts), default=0.0), 4),
        heaviest_lift_kg=max(
            (q.weight_kg for q in lifts if q.weight_kg is not None), default=None),
        pieces_lifted_by_hand=sum(q.how == "by_hand" for q in lifts),
        parts_moved_aside=sum(
            step.action == "move_part" for s in slabs for step in s.lifting_steps),
        hand_cuts=sum(len(s.hand_cuts) for s in slabs),
        stone_moves=sum(s.stone_moves for s in slabs),
        cuts_near_machine_limit=sum(
            1 for s in slabs for c in s.cuts if c.near_machine_limit
        ),
        cuts_over_machine_limit=sum(1 for s in slabs for c in s.cuts if c.parts),
    )


# ---------------------------------------------------------------------------
# Before planning: pieces that can never be planned, and locked pieces
# ---------------------------------------------------------------------------


def _prescreen(
    slabs: Sequence[SlabSpec], pieces: Sequence[PieceSpec], rules: CuttingRules,
    pattern: str,
) -> tuple[list[int], list[tuple[int, str]]]:
    """Pieces that can never be planned, whatever the layout."""
    slab_by_id = {s.slab_id: s for s in slabs}
    cleared = [s for s in slabs if s.cleared]
    plannable: list[int] = []
    rejected: list[tuple[int, str]] = []
    min_side = rules.min_piece_side_mm
    max_cut = rules.max_cut_length_mm
    for i, p in enumerate(pieces):
        pinned = slab_by_id.get(p.slab_id) if p.slab_id is not None else None
        if p.slab_id is not None and pinned is None:
            reason = (
                f"The piece asks for slab {p.slab_id!r}, which is not in this "
                "request. It was not moved to another slab."
            )
        elif pinned is not None and not pinned.cleared:
            reason = (
                f"The piece asks for slab {p.slab_id!r}, which is not cleared "
                f"for cutting (status {pinned.status or 'missing'!r}). It was "
                "not moved to another slab."
            )
        elif (pinned is not None and p.required_group is not None
                and pinned.slab_group != p.required_group):
            reason = (
                f"The piece needs a slab of group {p.required_group!r}, but "
                f"slab {p.slab_id!r} is group {pinned.slab_group!r}. It was "
                "not moved to another slab."
            )
        elif p.slab_id is None and pattern == "fixed":
            reason = (
                "The pattern is 'fixed': every piece must name its slab, and "
                "this one names none. It was not given a slab."
            )
        elif p.slab_id is None and not cleared:
            reason = "No slab in the request is cleared for cutting."
        elif (p.slab_id is None and p.required_group is not None
                and not any(s.slab_group == p.required_group for s in cleared)):
            reason = (
                f"No cleared slab in the request belongs to group "
                f"{p.required_group!r}."
            )
        elif (min_side.value is not None and min_side.kind == "never_break"
                and min(p.length_mm, p.width_mm) < min_side.value - EPS):
            reason = (
                f"Its narrowest side ({min(p.length_mm, p.width_mm):g} mm) is "
                f"under the minimum piece side of {min_side.value:g} mm."
            )
        elif (max_cut.value is not None and max_cut.kind == "never_break"
                and max(p.length_mm, p.width_mm) > max_cut.value + EPS):
            reason = (
                f"Its longest side ({max(p.length_mm, p.width_mm):g} mm) is "
                f"over the maximum cut length of {max_cut.value:g} mm."
            )
        else:
            plannable.append(i)
            continue
        rejected.append((i, reason))
    return plannable, rejected


def _no_way_out(geo: _SlabGeo, rules: CuttingRules) -> str:
    """Why a clash between vein-locked pieces cannot be solved."""
    if not geo.lift:
        return ""
    if geo.vacuum == "no":
        why = (f"finish {geo.spec.finish!r}" if geo.spec.finish and rules.vacuum_for(
            None, geo.spec.finish) == "no" else "vacuum_ok is no")
        return (
            f" The machine vacuum cannot hold this slab ({why}), no finished piece in "
            "the way is light enough to lift by hand, and a vein-locked piece is never "
            "finished by hand."
        )
    return " Lifting pieces or moving a part aside does not solve it."


def _designer_may_cover(d) -> bool:
    """A blue sticker. Not a polygon: that is the shape of stone that has
    broken off, and there is nothing there to cut."""
    return d.action == "avoid" and d.type.strip().lower() == "blue" and not d.polygon


def _lock_pieces(
    geos: Sequence[_SlabGeo], pieces: Sequence[PieceSpec],
    plannable: Sequence[int], rules: CuttingRules,
):
    """Put the vein-locked pieces where they are.

    Locked pieces that were drawn touching share a cut: they are moved
    apart by the blade width where there is room, and every such move is
    reported. Apart from that a locked piece is never moved: one that
    breaks a hard rule is reported instead. One that lies over a blue
    sticker stays there and needs approval.
    """
    idx_by_id = {g.spec.slab_id: i for i, g in enumerate(geos)}
    blade = rules.blade
    tol = rules.tolerance
    hard = rules.run_out_is_hard
    max_out = rules.max_outside_usable_mm
    never = "A vein-locked piece is never moved, so it is reported instead."
    fixed: list[tuple[int, int, float, float, float, float, int]] = []
    rejected: list[tuple[int, str]] = []
    floating: list[int] = []
    moves: dict[str, tuple[float, float]] = {}
    by_slab: dict[int, list[int]] = {}
    for pi in plannable:
        if pieces[pi].vein_locked:
            by_slab.setdefault(idx_by_id[pieces[pi].slab_id], []).append(pi)
        else:
            floating.append(pi)

    for si, members in by_slab.items():
        geo = geos[si]
        sid = geo.spec.slab_id
        drawn: dict[int, tuple[float, float, float, float, int]] = {}
        items = []
        for pi in members:
            p = pieces[pi]
            rot = p.locked_rotation
            w, h = footprint(p, rot)
            x, y = float(p.locked_x), float(p.locked_y)
            drawn[pi] = (x, y, w, h, rot)
            items.append((p.key, (
                [(x, y, w, h)] if p.needs_straight_cuts
                else cover_rects(reserved_shape(p, x, y, w, h, rot))
            )))
        spread = spread_for_blade(
            items, blade,
            geo.stone.bounds if geo.stone is not None else geo.free_zone,
        )
        cramped = {k for group in spread.no_room for k in group["pieces"]}

        on_slab: list[tuple[int, object]] = []
        probe = _SlabState(si, geo, 0, True)
        probe_rects: list[Rect] = []
        probe_blockers: list[Rect] = []
        for pi in members:
            p = pieces[pi]
            x, y, w, h, rot = drawn[pi]
            dx, dy = spread.moves.get(p.key, (0.0, 0.0))
            x, y = x + dx, y + dy
            shape = reserved_shape(p, x, y, w, h, rot)
            reason = None
            out = outside_distance(shape.bounds, geo.usable)
            if geo.stone is not None:
                off = off_stone_distance(shape, geo.stone)
                if off > tol + 1e-3:
                    reason = (
                        f"Its locked position reaches {off:.1f} mm past the stone "
                        f"outline of slab {sid!r}."
                    )
            if (reason is None and max_out.value is not None
                    and max_out.kind == "never_break" and out > max_out.value + tol):
                reason = (
                    f"Its locked position reaches {out:.1f} mm past the usable "
                    f"area of slab {sid!r}; the most allowed is {max_out.value:g} mm."
                )
            if reason is None:
                for d in geo.spec.defects:
                    if (d.action == "avoid" and not _designer_may_cover(d)
                            and shape_hits_defect(shape, d)):
                        reason = (
                            f"Its locked position lies over defect {d.defect_id!r} "
                            f"({d.type.strip() or 'marked avoid'}) on slab {sid!r}."
                        )
                        break
            if reason is None:
                for qi, other in on_slab:
                    gap = shape.distance(other)
                    if gap < blade - 0.01:
                        q = pieces[qi]
                        reason = (
                            f"Its locked position {'overlaps' if gap <= 0 else 'is only ' + format(gap, '.2f') + ' mm from'} "
                            f"locked piece {q.key} on slab {sid!r}"
                            + ("" if gap <= 0 else f"; the blade needs {blade:g} mm")
                            + "."
                            + (" There is no room to move them apart by the blade width."
                               if p.key in cramped and gap <= blade else "")
                        )
                        break
            if reason is None and hard:
                rect = (x, y, w, h)
                cover = [rect] if p.needs_straight_cuts else cover_rects(shape)
                if geo.flexible:
                    # Vein-locked pieces are never finished by hand, so the
                    # saw has to do all their sides, lifting or not.
                    all_rects = probe_rects + ([rect] if p.needs_straight_cuts else [])
                    all_blockers = probe_blockers + ([] if p.needs_straight_cuts else cover)
                    if geo.lift:
                        _cuts, _steps, problems = derive_cuts_lifting(
                            geo.frame, all_rects, blade, rules.run_out,
                            blockers=all_blockers, liftable=geo.liftable(all_rects, rules),
                            part_size=geo.part_size,
                        )
                    else:
                        _cuts, problems = derive_cuts(
                            geo.frame, all_rects, blade, rules.run_out, blockers=all_blockers,
                        )
                    clash = bool(problems)
                elif p.needs_straight_cuts:
                    clash = placement_state(
                        rect, piece_sides(rect, geo.frame, blade), probe.rects,
                        probe.sides, blade, rules.run_out, probe.blockers,
                    ) >= CLASH
                else:
                    clash = max(
                        (placement_state(r, [], probe.rects, probe.sides, blade, rules.run_out)
                         for r in cover),
                        default=0,
                    ) >= CLASH
                if clash:
                    reason = (
                        f"With the other locked pieces on slab {sid!r} a cut "
                        f"would run into a piece within the {rules.run_out:g} mm "
                        "blade run-out, which is a hard rule in this request."
                        + _no_way_out(geo, rules)
                    )
                else:
                    probe.record(pi, p, x, y, w, h, rot, blade)
                    (probe_rects if p.needs_straight_cuts else probe_blockers).extend(cover)
            if reason is not None:
                rejected.append((pi, f"{reason} {never}"))
                continue
            fixed.append((pi, si, x, y, w, h, rot))
            on_slab.append((pi, shape))
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                moves[p.key] = (dx, dy)
    return fixed, rejected, floating, moves


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def suggest_cut_plans(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    rules: Optional[CuttingRules] = None,
    *,
    max_options: int = 3,
    piece_spacing_mm: Optional[float] = None,
    pattern: str = "random",
) -> list[PlanOption]:
    """Return up to three different, checked cut-plan options.

    ``piece_spacing_mm`` is only for the legacy upload flow, which keeps
    its own fixed spacing between pieces; it is never smaller than the
    blade. New callers leave it out: neighbouring pieces are then
    separated by the blade alone.
    """
    if pattern not in PATTERNS_SUPPORTED:
        raise PatternNotSupported(f"Pattern {pattern!r} is not supported yet.")
    rules = rules or CuttingRules()
    spacing = max(rules.blade, piece_spacing_mm or 0.0)

    def run(ways: Ways, how_many: int = 3, beat=None) -> list[PlanOption]:
        return _suggest(slabs, pieces, rules, how_many, spacing, pattern, ways, beat)

    vacuum = {rules.vacuum_for(s.vacuum_ok, s.finish) for s in slabs if s.cleared}
    plain = run(Ways(), max_options)
    base = plain[0]

    def rank(o: PlanOption) -> tuple[int, int]:
        return o.figures.pieces_not_placed, o.figures.slabs_used

    def order(o: PlanOption) -> tuple:
        return (o.needs_approval, *rank(o), *_effort(o.figures))

    hopeless = len(_prescreen(slabs, pieces, rules, pattern)[1])
    fewest = _fewest_slabs(slabs, pieces, rules)

    def can_gain(o: PlanOption) -> bool:
        return o.figures.pieces_not_placed > hopeless or o.figures.slabs_used > fewest

    def better(options: Sequence[PlanOption], than: PlanOption) -> Optional[PlanOption]:
        """The best one, if it places more pieces or saves a slab."""
        return min((o for o in options if rank(o) < rank(than)), key=order, default=None)

    def gains(o: PlanOption, over: PlanOption) -> str:
        more = over.figures.pieces_not_placed - o.figures.pieces_not_placed
        fewer = over.figures.slabs_used - o.figures.slabs_used
        return " and ".join(
            ([f"places {more} more piece(s)"] if more > 0 else [])
            + ([f"saves {fewer} slab(s)"] if fewer > 0 else [])
        )

    def offer(o: PlanOption, over: PlanOption) -> PlanOption:
        f = o.figures
        update: dict = {
            "objective": OBJECTIVE_TWO_STAGE if o.two_stage else OBJECTIVE_LIFTING,
            "also_best_for": [n for n in dict.fromkeys((o.objective, *o.also_best_for))
                              if n != OBJECTIVE_APPROVAL],
        }
        if o.lifting:
            hand = f.pieces_lifted_by_hand
            update["lifting_reason"] = (
                f"With lifting {gains(o, over)}: the operator stops the blade "
                f"{f.lifting_stops} time(s)"
                + (f"; {hand} piece(s) come off by hand." if hand else ".")
            )
        if o.two_stage:
            update["two_stage_reason"] = (
                f"In two stages {gains(o, over)}: after the saw, {f.hand_cuts} side(s) "
                "are finished by hand."
            )
        return o.model_copy(update=update)

    if not can_gain(base):
        return plain
    def best_lifting(unsure: bool) -> Optional[PlanOption]:
        """Finished pieces first. An unfinished part is moved aside, and
        sides are finished by hand, only when that gains something more."""
        best = None
        machine = vacuum & ({"yes", "unknown"} if unsure else {"yes"})
        for ways in (
            Ways(lift=True, parts=False, unsure=unsure),
            Ways(lift=True, unsure=unsure),
            Ways(lift=True, by_hand=True, parts=False, unsure=unsure),
        ):
            if best is not None and not can_gain(best):
                break
            if ways.parts and not machine:
                continue                         # the same as without parts
            if ways.by_hand and not rules.may_finish_by_hand:
                continue
            if not machine and not ways.by_hand and rules.may_finish_by_hand:
                continue                         # part of the last search
            best = better([o for o in run(ways, beat=rank(best or base)) if o.lifting or o.two_stage],
                          best or base) or best
        return best

    lifted = best_lifting(True) if rules.may_move else None
    # Nobody knows whether the vacuum grips: also the best plan without it.
    without = None
    if lifted is not None and lifted.check_vacuum_grips:
        without = best_lifting(False)
    elif not rules.may_move and "no" in vacuum and rules.may_finish_by_hand:
        without = better([o for o in run(Ways(by_hand=True), beat=rank(base)) if o.two_stage], base)

    options = list(plain)
    for o in (without, lifted):
        if o is not None:
            asks = o.figures.pieces_needing_approval > base.figures.pieces_needing_approval
            options.insert(int(asks), offer(o, base))
    return options[:max(1, min(max_options, 3))]


def _effort(f: OptionFigures) -> tuple:
    """What the work costs, in the factory's order: stone moves, hand
    cuts, stops. After that fewer unfinished parts to move, and smaller
    pieces to lift."""
    return (f.stone_moves, f.hand_cuts, f.lifting_stops, f.parts_moved_aside,
            f.largest_lift_m2)


def _fewest_slabs(
    slabs: Sequence[SlabSpec], pieces: Sequence[PieceSpec], rules: CuttingRules,
) -> int:
    """No plan with all these pieces can use fewer slabs than this."""
    room: dict[Optional[str], list[float]] = {}
    for s in slabs:
        if s.cleared:
            g = _SlabGeo(s, rules)
            x0, y0, x1, y1 = g.extended
            room.setdefault(s.slab_group, []).append(
                max(x1 - x0 + 2 * rules.tolerance, 0.0) * max(y1 - y0 + 2 * rules.tolerance, 0.0))

    def needed(area: float, sizes: Sequence[float]) -> int:
        n = 0
        for size in sorted(sizes, reverse=True):
            if area <= 1.0:
                break
            area -= size
            n += 1
        return n

    def area(ps) -> float:
        return sum(polygon_area(p.outline) if p.outline and not p.cut_whole
                   else p.length_mm * p.width_mm for p in ps)

    groups = {p.required_group for p in pieces} - {None}
    return max(
        needed(area(pieces), [a for sizes in room.values() for a in sizes]),
        sum(needed(area(p for p in pieces if p.required_group == g), room.get(g, ()))
            for g in groups),
        len({p.slab_id for p in pieces if p.slab_id is not None}),
    )


def _suggest(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    rules: CuttingRules,
    max_options: int,
    gap: float,
    pattern: str,
    ways: Ways,
    beat: Optional[tuple[int, int]] = None,
) -> list[PlanOption]:
    """The options for one way of working. ``gap`` is the space between
    two neighbours that the saw parts. ``beat``: only plans that leave out
    fewer pieces, or as many on fewer slabs, are of any use; the search for
    others stops early, and the result may be empty."""
    geos = [_SlabGeo(s, rules, ways) for s in slabs]
    # Two sides finished by hand that face each other each need their own
    # extra stone. In a strip that is so along the strip, not across it.
    wide = 2 * rules.hand_gap
    spacings: tuple[Spacing, ...] = ((gap, gap),)
    if ways.by_hand:
        spacings += ((wide, gap), (gap, wide))
    plannable, rejected = _prescreen(slabs, pieces, rules, pattern)
    fixed, locked_out, floating, moves = _lock_pieces(
        geos, pieces, plannable, rules,
    )
    rejected = rejected + locked_out

    # Keep the blade run-out clear, or pack tight and count the clashes.
    # (Where pieces are lifted or finished by hand the cut list decides.)
    clear_modes: tuple[bool, ...] = (
        (True,) if rules.run_out <= 0 or rules.run_out_is_hard else (True, False)
    )

    # How far out a piece may go, and whether it may lie over a defect
    # marked "ask": (zone, allow_ask). The last one is what needs approval.
    cleared = [g for g in geos if g.spec.cleared]
    modes: list[tuple[int, bool]] = [(0, False)]
    if any(g.has_free_room for g in cleared):
        modes.append((1, False))
    if any(g.has_approval_room or g.ask for g in cleared):
        modes.append((2, True))
    policies = POLICIES

    # Which slab to open next: the smallest that fits, or the largest.
    # (The same thing when every usable slab has the same size.)
    areas = {round(g.spec.length_mm * g.spec.width_mm, 3) for g in geos if g.spec.cleared}
    slab_prefs = (False, True) if len(areas) > 1 else (False,)

    slab_cache: dict[tuple, tuple[Optional[SlabPlan], list[str]]] = {}
    candidates: list[dict] = []
    seen_layouts: set[tuple] = set()
    n = 0

    max_len = (
        rules.max_cut_length_mm.value
        if rules.max_cut_length_mm.kind == "never_break" else None
    )
    roomy: dict[tuple, list] = {}
    # The best (pieces left out, slabs) so far, without and with approval.
    reached: dict[bool, tuple[int, int]] = {}

    def useless(left_out: int, used: int, asks: bool) -> bool:
        """Cutting a layout can only leave out more pieces, never fewer."""
        now = (left_out + len(rejected), used)
        return beat is not None and (now >= beat or now > reached.get(asks, now))

    def slab_plan(si: int, layout, policy: str) -> Optional[SlabPlan]:
        key = (si, layout, policy)
        if key not in slab_cache:
            slab_cache[key] = build_slab_plan(
                geos[si].spec,
                [(pieces[pi], x, y, w, h, rot) for pi, x, y, w, h, rot in layout],
                rules, policy, geos[si], moves,
            )
        return slab_cache[key][0]

    def cut_it(si: int, layout, policy: str, zone: int, allow_ask: bool, apart: bool = True):
        """``(layout, plan)``. Pieces may be moved apart a little to leave
        the extra stone for finishing by hand (``apart``). No plan = ``None``."""
        plan = slab_plan(si, layout, policy)
        if plan is not None or not geos[si].by_hand or not apart:
            return layout, plan
        key = (si, layout, zone, allow_ask)
        if key not in roomy:
            roomy[key] = _with_room_for_hand_cuts(
                geos[si], pieces, layout, rules, max_len, zone, allow_ask)
        # Which policy is asked for makes no difference to a two-stage slab.
        found = [(new, slab_plan(si, new, POLICY_THROUGH)) for new in roomy[key]]
        found = [(new, plan) for new, plan in found if plan is not None]
        return min(found, key=lambda f: effort(f[1]), default=(layout, None))

    def add_candidate(layouts, plans, all_unplaced, unused, **extra) -> dict:
        nonlocal n
        cand = {
            "n": n, "plans": plans, "unplaced": all_unplaced,
            "figures": option_figures(plans, len(all_unplaced)),
            "unused": unused, "layouts": layouts, **extra,
            "sig": (layouts, tuple(
                (c.orientation, c.start_mm, c.end_mm)
                for s in plans for c in s.cuts
            )),
        }
        candidates.append(cand)
        n += 1
        return cand

    def try_variant(zone, allow_ask, keep_clear, large_first, order, split, spacing) -> None:
        states, unplaced = _run_variant(
            geos, pieces, floating, fixed, rules, spacing, order,
            split, keep_clear, zone, allow_ask, large_first,
        )
        layout_sig = tuple(
            (st.idx, tuple(sorted(st.placed))) for st in states if st.placed
        )
        if layout_sig in seen_layouts:
            return
        seen_layouts.add(layout_sig)
        used, asks = len(layout_sig), zone == 2 or allow_ask
        for policy in policies:
            plans: list[SlabPlan] = []
            layouts = []
            dropped: list[tuple[int, str]] = []
            for st in states:
                if not st.placed:
                    continue
                if useless(len(unplaced) + len(dropped), used, asks):
                    break
                layout = tuple(sorted(st.placed))
                layout, plan = cut_it(st.idx, layout, policy, zone, allow_ask)
                if plan is None and st.geo.flexible:
                    # The same pieces may still fit in another way.
                    layout, plan, out = fit_most(
                        st.idx, layout, zone, allow_ask,
                        not useless(len(unplaced) + len(dropped) + 1, used, asks))
                    dropped += [(pi, _left_out(st.geo, rules)) for pi in out]
                if plan is None:
                    break
                plans.append(plan)
                layouts.append((st.idx, layout))
            else:
                add_candidate(
                    tuple(layouts), plans, sorted(rejected + unplaced + dropped),
                    [st.spec.slab_id for st in states if not st.placed],
                    zone=zone, allow_ask=allow_ask,
                )
                rank = (len(rejected) + len(unplaced) + len(dropped), used)
                reached[asks] = min(rank, reached.get(asks, rank))

    def effort(plan: SlabPlan) -> tuple:
        return _effort(option_figures([plan], 0))

    better_slabs: dict[tuple, tuple] = {}

    def lay_out_again(si: int, layout, plan: Optional[SlabPlan], zone: int, allow_ask: bool):
        """The same pieces on the same slab, placed so that the operator
        has fewer stone moves and stops. Never further outside."""
        key = (si, frozenset(row[0] for row in layout), zone, allow_ask)
        if key in better_slabs:
            return better_slabs[key]
        geo = geos[si]
        held = [(pi, 0, x, y, w, h, rot) for pi, s2, x, y, w, h, rot in fixed if s2 == si]
        locked = {row[0] for row in held}
        loose = sorted(row[0] for row in layout if row[0] not in locked)
        best = (layout, plan)

        def score(p: Optional[SlabPlan]) -> tuple:
            if p is None:
                return (math.inf,)
            needing = sum(1 for q in p.pieces if q.needs_approval)
            return (needing, *effort(p), p.pieces_outside_usable, p.run_out_clashes)

        if loose:
            orders: list = [*_ORDERS, *_some_orders(loose, pieces)]
            tried = set()
            for spacing, clear, align, order, split in itertools.product(
                spacings, clear_modes, ("hv", "h", "v", ""), orders, _SPLITS,
            ):
                if align and split != "maxrects":
                    continue                # needs every free rectangle
                now = score(best[1])
                if not any(now[:5]):
                    break
                # With one side by hand and nothing else, only a layout
                # that needs none is better: pieces are not moved apart for more.
                one_left = now[:3] == (0, 0, 1)
                states, left = _run_variant(
                    [geo], pieces, loose, held, rules, spacing, order, split,
                    clear, zone, allow_ask, align=align, all_or_nothing=True,
                )
                new = tuple(sorted(states[0].placed))
                if left or new in tried:
                    continue
                tried.add(new)
                for policy in policies:
                    at, got = cut_it(si, new, policy, zone, allow_ask, not one_left)
                    if got is not None and score(got) < score(best[1]):
                        best = (at, got)
        better_slabs[key] = best
        return best

    def fit_most(si: int, layout, zone: int, allow_ask: bool, may_drop: bool):
        """A slab that cannot be cut as laid out: all its pieces if they
        fit in another way, otherwise without the smallest free piece
        that makes it possible. ``(layout, plan, pieces left out)``."""
        new, plan = lay_out_again(si, layout, None, zone, allow_ask)
        if plan is not None or not may_drop:
            return new, plan, []
        locked = {row[0] for row in fixed if row[1] == si}
        loose = sorted(
            (row for row in layout if row[0] not in locked and len(layout) > 1),
            key=lambda row: (row[3] * row[4], row[0]),
        )
        for row in loose:
            rest = tuple(r for r in layout if r is not row)
            new, plan = lay_out_again(si, rest, None, zone, allow_ask)
            if plan is not None:
                return new, plan, [row[0]]
        return layout, None, []

    def improve(cand: dict) -> None:
        layouts, plans, changed = [], [], False
        for (si, layout), plan in zip(cand["layouts"], cand["plans"]):
            if any(effort(plan)):
                new_layout, new_plan = lay_out_again(
                    si, layout, plan, cand["zone"], cand["allow_ask"],
                )
                if effort(new_plan) < effort(plan):
                    layout, plan, changed = new_layout, new_plan, True
            layouts.append((si, layout))
            plans.append(plan)
        if changed:
            add_candidate(tuple(layouts), plans, cand["unplaced"], cand["unused"],
                          zone=cand["zone"], allow_ask=cand["allow_ask"])

    for zone, allow_ask in modes:
        for keep_clear in clear_modes:
            for large_first in slab_prefs:
                for order in _ORDERS:
                    for split, spacing in itertools.product(_SPLITS, spacings):
                        try_variant(
                            zone, allow_ask, keep_clear, large_first, order, split, spacing)

    if beat is not None and not candidates:
        return []

    # Fewest pieces left out always comes first, then (for the first two
    # of these) fewest slabs, then the least work (_effort). After that:
    #  * least_waste     - fewest pieces past the
    #                      usable rectangle, then fewest run-out clashes,
    #                      then least scrap;
    #  * largest_offcut  - no clashes first, then the biggest leftover;
    #  * fewest_cuts     - no clashes first, then the fewest cuts.
    keys = {
        "least_waste": lambda c: (
            c["figures"].pieces_not_placed, c["figures"].slabs_used,
            *_effort(c["figures"]), c["figures"].pieces_outside_usable, c["figures"].run_out_clashes,
            c["figures"].scrap_area_m2, c["figures"].cuts_stopping_inside,
            c["figures"].cuts, -c["figures"].shared_cuts, c["n"],
        ),
        "largest_offcut": lambda c: (
            c["figures"].pieces_not_placed,
            *_effort(c["figures"]), c["figures"].pieces_outside_usable,
            c["figures"].run_out_clashes, -c["figures"].largest_offcut_m2,
            c["figures"].scrap_area_m2, c["figures"].cuts_stopping_inside, c["n"],
        ),
        "fewest_cuts": lambda c: (
            c["figures"].pieces_not_placed,
            *_effort(c["figures"]), c["figures"].pieces_outside_usable,
            c["figures"].run_out_clashes, c["figures"].cuts,
            c["figures"].cuts_stopping_inside, -c["figures"].shared_cuts,
            c["figures"].scrap_area_m2, c["n"],
        ),
    }

    # Lay out the slabs of the best plans again, to save stone moves and
    # stops. Plans that need approval and plans that do not, separately.
    for asks in (False, True):
        group = [c for c in candidates if (c["zone"] == 2 or c["allow_ask"]) == asks]
        for cand in sorted(group, key=keys["least_waste"])[:_IMPROVE_PLANS]:
            improve(cand)

    checked: dict[int, PlanOption] = {}

    def first_passing(pool: Sequence[dict], objective: str) -> Optional[dict]:
        for cand in sorted(pool, key=keys[objective])[:_MAX_CHECK_TRIES]:
            if cand["n"] not in checked:
                figures = cand["figures"]
                option = PlanOption(
                    objective=objective,
                    figures=figures,
                    slabs=cand["plans"],
                    unplaced=[
                        _unplaced_model(pieces[pi], reason)
                        for pi, reason in cand["unplaced"]
                    ],
                    unused_slab_ids=cand["unused"],
                    stays_inside_usable=figures.pieces_outside_usable == 0,
                    needs_approval=(
                        figures.pieces_needing_approval > 0
                        or figures.slabs_needing_approval > 0
                    ),
                    approved=False,
                    **option_marks(cand["plans"]),
                )
                option.check = checker.check_plan(
                    slabs, pieces, rules, option, pattern=pattern,
                )
                checked[cand["n"]] = option
            if checked[cand["n"]].check.passed:
                return cand
        return None

    # Options in which no piece needs approval come first; one of them is
    # always offered if such a plan exists.
    # (A locked piece that needs approval where it is needs it in every
    # plan, so it does not count here.)
    unavoidable = min(
        (c["figures"].pieces_needing_approval for c in candidates), default=0,
    ) if fixed else 0
    no_approval = [
        c for c in candidates
        if c["figures"].pieces_needing_approval <= unavoidable
    ]
    pool = no_approval or candidates
    options: list[PlanOption] = []
    by_sig: dict[tuple, PlanOption] = {}
    for objective in OBJECTIVES:
        cand = first_passing(pool, objective)
        if cand is None:
            continue
        if cand["sig"] in by_sig:
            first = by_sig[cand["sig"]]
            if objective != first.objective and objective not in first.also_best_for:
                first.also_best_for.append(objective)
        else:
            option = checked[cand["n"]].model_copy(update={"objective": objective})
            by_sig[cand["sig"]] = option
            options.append(option)

    # What needs approval (going further out than the free allowance, or
    # lying over a defect marked "ask") is offered only when it places a
    # piece that would not fit otherwise, or saves a slab.
    if no_approval and options:
        best = options[0].figures
        asking = [
            c for c in candidates
            if c["figures"].pieces_needing_approval > unavoidable and (
                c["figures"].pieces_not_placed, c["figures"].slabs_used,
            ) < (best.pieces_not_placed, best.slabs_used)
        ]
        cand = first_passing(asking, "least_waste")
        if cand is not None and cand["sig"] not in by_sig:
            fig = cand["figures"]
            gains = []
            if fig.pieces_not_placed < best.pieces_not_placed:
                gains.append(
                    f"places {best.pieces_not_placed - fig.pieces_not_placed} "
                    "more piece(s)"
                )
            if fig.slabs_used < best.slabs_used:
                gains.append(f"saves {best.slabs_used - fig.slabs_used} slab(s)")
            option = checked[cand["n"]].model_copy(update={
                "objective": OBJECTIVE_APPROVAL,
                "approval_reason": (
                    f"Accepting what needs approval {' and '.join(gains)}: "
                    f"{fig.pieces_needing_approval} piece(s) need approval "
                    f"({fig.pieces_outside_usable} reach past the usable area)."
                ),
            })
            by_sig[cand["sig"]] = option
            options.insert(1, option)

    options = options[:max(1, min(max_options, 3))]

    if not options:
        # Nothing passed the independent check: report every piece rather
        # than hand out an unverified plan.
        failed = next(iter(checked.values()), None)
        why = (
            failed.check.errors[0].message
            if failed is not None and failed.check and failed.check.errors
            else "no layout could be built"
        )
        option = PlanOption(
            objective="least_waste",
            figures=option_figures([], len(pieces)),
            unplaced=[
                _unplaced_model(p, (
                    "No cut plan passed the independent check, so none is "
                    f"offered ({why})."
                ))
                for p in pieces
            ],
            unused_slab_ids=[s.slab_id for s in slabs],
        )
        option.check = checker.check_plan(slabs, pieces, rules, option, pattern=pattern)
        options.append(option)
    return options


def option_marks(slabs: Sequence[SlabPlan]) -> dict:
    """What a plan has to say about lifting, hand work and stone moves."""
    lifts = [(s.slab_id, q) for s in slabs for step in s.lifting_steps for q in step.lifted]
    where = {
        CHECK_GRIP: [s.slab_id for s in slabs if s.check_vacuum_grips],
        POROUS: [s.slab_id for s in slabs if s.porous_surface],
        LARGE_PIECE: [sid for sid, q in lifts if q.large_piece],
        CHECK_WEIGHT: [sid for sid, q in lifts if q.check_weight],
    }
    return {
        "lifting": any(s.lifting_steps for s in slabs),
        "two_stage": any(s.hand_cuts for s in slabs),
        "check_vacuum_grips": bool(where[CHECK_GRIP]),
        "porous_surface": bool(where[POROUS]),
        "large_piece": bool(where[LARGE_PIECE]),
        "check_weight": bool(where[CHECK_WEIGHT]),
        "vacuum_reason": " ".join(
            f"{text[0].upper()}{text[1:]} (slab {', '.join(dict.fromkeys(ids))})."
            for text, ids in where.items() if ids),
        "match_vein": any(s.match_vein for s in slabs),
    }


def _left_out(geo: _SlabGeo, rules: CuttingRules) -> str:
    how = (
        "neither lifting nor finishing by hand" if geo.lift and geo.by_hand
        else "lifting does not" if geo.lift
        else f"finishing by hand, with {rules.hand_gap:g} mm of extra stone, does not"
    )
    verb = " makes" if geo.lift and geo.by_hand else " make"
    return (
        f"On slab {geo.spec.slab_id!r} the blade would run into a piece next to it, and "
        f"{how}{verb} room for it."
        + (" The machine vacuum cannot hold this slab."
           if geo.vacuum == "no" else "")
    )


def _with_room_for_hand_cuts(
    geo: _SlabGeo, pieces: Sequence[PieceSpec], layout, rules: CuttingRules,
    max_len: Optional[float], zone: int, allow_ask: bool,
) -> list[tuple]:
    """The same layout with pieces moved apart where a side has to be
    finished by hand. Only layouts in which every piece still lies where
    it may: in the work area, on the stone and clear of defects."""
    sawn = [row for row in layout if pieces[row[0]].needs_straight_cuts]
    others = [row for row in layout if not pieces[row[0]].needs_straight_cuts]
    blockers = [
        c for pi, x, y, w, h, rot in others
        for c in cover_rects(reserved_shape(pieces[pi], x, y, w, h, rot))
    ]
    locked = {n for n, row in enumerate(sawn) if pieces[row[0]].vein_locked}
    slack = rules.tolerance if zone == 0 else 0.0
    x0, y0, x1, y1 = geo.zones[zone]
    blocked = geo.blocked[1 if allow_ask else 0]

    def fine(r: Rect) -> bool:
        x, y, w, h = r
        me = box(x, y, x + w, y + h)
        return (
            x >= x0 - EPS and y >= y0 - EPS
            and x + w <= x1 + slack + EPS and y + h <= y1 + slack + EPS
            and not touches_any(r, geo.air[zone]) and not touches_any(r, blocked["rects"])
            and not any(x + EPS < a < x + w - EPS and y + EPS < b < y + h - EPS
                        for a, b in blocked["points"])
            and not any(poly.intersection(me).area > 1e-3 for _, poly in blocked["polys"])
        )

    rects = [tuple(row[1:5]) for row in sawn]
    out = []
    for moved in make_room(
        geo.frame, rects, locked, rules.blade, rules.run_out, rules.hand_gap, blockers,
        None, max_len, locked, (x0, y0, x1 + slack, y1 + slack),
    ):
        if all(new == old or fine(new) for new, old in zip(moved, rects)):
            out.append(tuple(sorted(others + [
                (row[0], *(round(v, 6) for v in new[:2]), row[3], row[4], row[5])
                for row, new in zip(sawn, moved)
            ])))
    return out


def _some_orders(members: Sequence[int], pieces: Sequence[PieceSpec]) -> list[tuple[int, ...]]:
    """Up to ``_IMPROVE_ORDERS`` really different orders of some pieces,
    spread over all of them. Swapping two equal pieces is not different.
    Always the same ones for the same pieces."""
    by_size: dict[tuple, list[int]] = {}
    for pi in members:
        p = pieces[pi]
        by_size.setdefault((p.length_mm, p.width_mm, p.can_rotate), []).append(pi)
    sizes = list(by_size)
    left = [len(by_size[k]) for k in sizes]
    total = math.factorial(len(members))
    for count in left:
        total //= math.factorial(count)

    def nth(n: int) -> tuple[int, ...]:
        """The n-th different order."""
        stock = {k: list(v) for k, v in by_size.items()}
        out: list[int] = []
        ways, room = total, len(members)
        while room:
            for k in sizes:
                here = ways * len(stock[k]) // room     # orders starting with k
                if n < here:
                    out.append(stock[k].pop(0))
                    ways = here
                    break
                n -= here
            room -= 1
        return tuple(out)

    many = min(total, _IMPROVE_ORDERS)
    return [nth(k * total // many) for k in range(many)]


def _unplaced_model(p: PieceSpec, reason: str) -> UnplacedPiece:
    return UnplacedPiece(
        code=p.code, instance=p.instance,
        length_mm=p.length_mm, width_mm=p.width_mm,
        slab_id=p.slab_id, reason=reason,
    )

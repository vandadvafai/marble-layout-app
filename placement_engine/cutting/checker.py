"""Independent check of a cut plan.

This module deliberately shares NO logic with the planner: it does not
import ``cuts``, ``offcuts``, ``shapes`` or ``suggest``. It only looks at
the finished plan (piece positions, cut lines, offcuts) and the job
(slabs, pieces, rules) and re-measures everything from scratch.

Used for every option before it is returned or exported, and for plans
the designer has edited by hand.

Checks:

* every piece is placed exactly once or reported as not placed;
* a slab is only used when it is cleared for cutting; a slab whose size
  is not confirmed is marked as needing approval;
* a piece pinned to a slab is on that slab, a piece that needs a slab
  group is on a slab of that group, a vein-locked piece has not moved;
* piece sizes are unchanged (compared with the cutting tolerance; only a
  permitted 90-degree turn);
* no piece leaves the real stone outline (when one is known);
* a piece past the usable rectangle is a WARNING with the distance in
  mm; within the free allowance it needs no approval, further out it
  must be marked as needing approval;
* no two pieces overlap — measured on their real outlines — and
  neighbours are at least one blade apart;
* no piece lies over a defect that must be avoided (blue, or marked
  "avoid"); a piece over a repairable defect (resin) is a warning; a
  piece over a defect marked "ask", or a vein-locked piece the designer
  placed over a blue sticker, must be marked as needing approval.
  Defects are boxes, polygons or points;
* every side of a sawn piece that is not on the slab edge has a cut
  along it, and no cut goes through a piece;
* THE COLLISION RULE — the strip one blade wide and ``run_out`` long
  beyond each end of every cut touches no piece. Warning or error
  according to the rule's kind; the clashes are counted per slab. When
  the factory moves pieces between cuts, the cuts are walked in order:
  a cut that runs right through the part it lies in separates that
  part, and has no run-out to check;
* cuts marked edge-to-edge really run from edge to edge;
* offcuts are real leftover stone and are classified correctly;
* the reported figures match the geometry, and nothing is "approved".
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

from shapely.geometry import Point, Polygon
from shapely.geometry import box as _shapely_box

from placement_engine.cutting.plan_models import (
    CheckIssue,
    CheckReport,
    Cut,
    PlacedPiece,
    PlanOption,
    SlabPlan,
)
from placement_engine.cutting.plan_types import PieceSpec, SlabSpec, piece_key
from placement_engine.cutting.rules import CuttingRules

TOL = 0.01  # mm

CHECKS = (
    "every_piece_once",
    "slab_status",
    "slab_size",
    "slab_assignment",
    "slab_group",
    "pattern",
    "vein_locked",
    "sizes_unchanged",
    "on_stone",
    "outside_usable",
    "needs_approval",
    "no_overlap",
    "blade_gap",
    "avoid_defects",
    "cuts_cover_pieces",
    "cuts_clear_of_pieces",
    "run_out_clear",
    "edge_to_edge_claims",
    "offcuts",
    "figures",
    "approved",
)

Box = tuple[float, float, float, float]  # x1, y1, x2, y2


def _box(x: float, y: float, w: float, h: float) -> Box:
    return (x, y, x + w, y + h)


def _area_overlap(a: Box, b: Box) -> bool:
    """True when the two boxes share more than a hairline."""
    return (
        min(a[2], b[2]) - max(a[0], b[0]) > TOL
        and min(a[3], b[3]) - max(a[1], b[1]) > TOL
    )


def _shoelace(points: Sequence[Sequence[float]]) -> float:
    n = len(points)
    total = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _poly(points: Optional[Sequence[Sequence[float]]]) -> Optional[Polygon]:
    if not points or len(points) < 3:
        return None
    poly = Polygon([(float(a), float(b)) for a, b in points])
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.area <= 1e-6:
        return None
    if poly.geom_type != "Polygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    return poly


def _parts(geom) -> Iterable[Polygon]:
    if geom.is_empty:
        return
    if geom.geom_type == "Polygon":
        yield geom
    elif hasattr(geom, "geoms"):
        for g in geom.geoms:
            yield from _parts(g)


def _past_stone(geom, stone: Polygon) -> float:
    """How far ``geom`` reaches past the stone outline, in mm."""
    extra = geom.difference(stone)
    if extra.is_empty or extra.area <= 1e-4:
        return 0.0
    worst = 0.0
    for part in _parts(extra):
        for c in part.exterior.coords:
            worst = max(worst, Point(c).distance(stone))
    return worst


class _Shape:
    """The stone one placed piece takes, as the checker measures it: the
    real outline, or the full rectangle for a plain rectangle and for a
    piece that is cut whole."""

    def __init__(self, label: str, rect: Box, poly: Optional[Polygon],
                 sawn: bool) -> None:
        self.label = label
        self.poly = poly
        self.box: Box = tuple(poly.bounds) if poly is not None else rect
        self.sawn = sawn  # cut out with straight saw cuts along its rectangle
        self._shrunk = None
        self._geom = None

    @property
    def geom(self):
        if self._geom is None:
            self._geom = self.poly if self.poly is not None else _shapely_box(*self.box)
        return self._geom

    @property
    def shrunk(self):
        if self._shrunk is None:
            self._shrunk = self.geom.buffer(-TOL, join_style=2)
        return self._shrunk

    def hits_box(self, other: Box) -> bool:
        if not _area_overlap(self.box, other):
            return False
        if self.poly is None:
            return True
        return self.shrunk.intersects(_shapely_box(*other))

    def hits(self, other: "_Shape") -> bool:
        if not _area_overlap(self.box, other.box):
            return False
        if self.poly is None and other.poly is None:
            return True
        if self.poly is not None:
            return self.shrunk.intersects(other.geom)
        return other.shrunk.intersects(self.geom)

    def hits_geom(self, other) -> bool:
        """Lies over a polygon by more than a hairline."""
        if not self.shrunk.intersects(other):
            return False
        return self.geom.intersection(other).area > 1e-3

    def covers_point(self, x: float, y: float) -> bool:
        if self.poly is None:
            return (self.box[0] + TOL < x < self.box[2] - TOL
                    and self.box[1] + TOL < y < self.box[3] - TOL)
        return self.shrunk.contains(Point(x, y))

    def gap_to(self, other: "_Shape") -> float:
        return self.geom.distance(other.geom)


class _Report:
    def __init__(self) -> None:
        self.errors: list[CheckIssue] = []
        self.warnings: list[CheckIssue] = []

    def error(self, rule: str, message: str, slab_id: Optional[str] = None,
              pieces: Sequence[str] = ()) -> None:
        self.errors.append(CheckIssue(
            rule=rule, slab_id=slab_id, pieces=list(pieces), message=message,
        ))

    def warn(self, rule: str, message: str, slab_id: Optional[str] = None,
             pieces: Sequence[str] = ()) -> None:
        self.warnings.append(CheckIssue(
            rule=rule, slab_id=slab_id, pieces=list(pieces), message=message,
        ))

    def by_kind(self, kind: str, *args, **kwargs) -> None:
        (self.error if kind == "never_break" else self.warn)(*args, **kwargs)


# ---------------------------------------------------------------------------
# Cut geometry, measured from the plan alone
# ---------------------------------------------------------------------------


class _CutGeom:
    """A cut as the checker sees it: a blade band and where it starts and
    ends along its direction. ``frame`` is where the stone ends: the slab
    rectangle, or the bounding box of the real stone outline."""

    def __init__(self, cut: Cut, frame: Box) -> None:
        self.cut = cut
        (x1, y1), (x2, y2) = cut.start_mm, cut.end_mm
        self.valid = True
        half = cut.blade_width_mm / 2.0
        if abs(y1 - y2) <= TOL and abs(x1 - x2) > TOL:
            self.horizontal = True
            self.a0, self.a1 = min(x1, x2), max(x1, x2)
            self.band_lo, self.band_hi = y1 - half, y1 + half
            self.along_min, self.along_max = frame[0], frame[2]
        elif abs(x1 - x2) <= TOL and abs(y1 - y2) > TOL:
            self.horizontal = False
            self.a0, self.a1 = min(y1, y2), max(y1, y2)
            self.band_lo, self.band_hi = x1 - half, x1 + half
            self.along_min, self.along_max = frame[1], frame[3]
        else:
            self.valid = False
            self.horizontal = True
            self.a0 = self.a1 = self.band_lo = self.band_hi = 0.0
            self.along_min, self.along_max = frame[0], frame[2]
        self.starts_on_edge = self.a0 <= self.along_min + TOL
        self.ends_on_edge = self.a1 >= self.along_max - TOL
        # Until the cuts are walked (pieces moved between cuts), the only
        # stone a cut can end on the edge of is the slab itself.
        self.free_start = self.starts_on_edge
        self.free_end = self.ends_on_edge
        self.part: Optional[Box] = None
        self.through = False

    @property
    def edge_to_edge(self) -> bool:
        """The line runs from slab edge to slab edge."""
        return self.starts_on_edge and self.ends_on_edge

    @property
    def stops_inside(self) -> bool:
        return not (self.edge_to_edge or self.through)

    def _in_part(self, strip: Box) -> Optional[Box]:
        if self.part is None:
            return strip
        x0, y0 = max(strip[0], self.part[0]), max(strip[1], self.part[1])
        x1, y1 = min(strip[2], self.part[2]), min(strip[3], self.part[3])
        if x1 - x0 <= TOL or y1 - y0 <= TOL:
            return None
        return (x0, y0, x1, y1)

    def band_box(self, a0: float, a1: float) -> Box:
        if self.horizontal:
            return (a0, self.band_lo, a1, self.band_hi)
        return (self.band_lo, a0, self.band_hi, a1)

    def kerf(self) -> Box:
        return self.band_box(self.a0, self.a1)

    def run_out_strips(self, run_out: float) -> list[tuple[str, Box, float]]:
        """``(which end, strip, end position)`` for each end that is not
        on the edge of the stone being cut. Stone that earlier cuts
        separated and moved away is not in the way."""
        out: list[tuple[str, Box, float]] = []
        if run_out <= 0:
            return out
        if not self.free_start:
            strip = self._in_part(self.band_box(self.a0 - run_out, self.a0))
            if strip is not None:
                out.append(("start", strip, self.a0))
        if not self.free_end:
            strip = self._in_part(self.band_box(self.a1, self.a1 + run_out))
            if strip is not None:
                out.append(("end", strip, self.a1))
        return out


def walk_cuts(cuts: Sequence[_CutGeom], frame: Box) -> None:
    """For a factory that moves pieces between cuts: go through the cuts
    in cutting order and work out which part of the slab each one lies
    in. A cut that runs right through its part splits it in two; the two
    halves are moved apart, so later cuts only meet the stone of their
    own part. A cut that stopped inside its part finishes the split later,
    once another cut has freed the stone it stopped in."""
    parts: list[Box] = [frame]
    waiting: list[_CutGeom] = []   # cuts that stopped inside their part

    def spans(g: _CutGeom, part: Box) -> bool:
        lo, hi = (part[0], part[2]) if g.horizontal else (part[1], part[3])
        blo, bhi = (part[1], part[3]) if g.horizontal else (part[0], part[2])
        return (g.a0 <= lo + TOL and g.a1 >= hi - TOL
                and g.band_lo >= blo - TOL and g.band_hi <= bhi + TOL)

    def split(g: _CutGeom, part: Box) -> None:
        parts.remove(part)
        if g.horizontal:
            halves = [(part[0], part[1], part[2], g.band_lo),
                      (part[0], g.band_hi, part[2], part[3])]
        else:
            halves = [(part[0], part[1], g.band_lo, part[3]),
                      (g.band_hi, part[1], part[2], part[3])]
        halves = [h for h in halves if h[2] - h[0] > TOL and h[3] - h[1] > TOL]
        parts.extend(halves)
        # An earlier cut that stopped short may now reach right across.
        for half in halves:
            for old in list(waiting):
                if half in parts and spans(old, half):
                    waiting.remove(old)
                    split(old, half)
                    break

    for g in sorted((c for c in cuts if c.valid), key=lambda c: c.cut.order):
        kerf = g.kerf()
        home = next((
            part for part in parts
            if kerf[0] >= part[0] - TOL and kerf[1] >= part[1] - TOL
            and kerf[2] <= part[2] + TOL and kerf[3] <= part[3] + TOL
        ), None)
        if home is None:
            mx, my = (kerf[0] + kerf[2]) / 2.0, (kerf[1] + kerf[3]) / 2.0
            home = next((
                part for part in parts
                if part[0] - TOL <= mx <= part[2] + TOL
                and part[1] - TOL <= my <= part[3] + TOL
            ), None)
        if home is None:
            continue
        g.part = home
        lo, hi = (home[0], home[2]) if g.horizontal else (home[1], home[3])
        g.free_start = g.a0 <= lo + TOL
        g.free_end = g.a1 >= hi - TOL
        if g.free_start and g.free_end:
            g.through = True
            split(g, home)
        else:
            waiting.append(g)


# ---------------------------------------------------------------------------
# The collision rule
# ---------------------------------------------------------------------------


def check_run_out(
    slab_id: str,
    shapes: Sequence[_Shape],
    cuts: Sequence[_CutGeom],
    rules: CuttingRules,
    report: _Report,
) -> int:
    """THE COLLISION RULE, on its own. Returns the number of clashes.

    The blade runs ``run_out`` mm past the end of a cut. That strip, one
    blade wide, may cross waste, another cut line or the slab edge, but
    must not touch any piece. A cut that stops at an earlier cut line is
    no exception: the piece on the other side is still in the way.

    When the factory moves pieces between cuts
    (``pieces_can_be_moved_between_cuts``) the caller has walked the cuts
    first (:func:`walk_cuts`): a cut that runs right through its part has
    no run-out, and stone that was separated and moved away is not in the
    way.

    A clash is an error when the rule's kind is ``never_break`` and a
    warning otherwise. Either way each one is reported with its slab and
    pieces, and counted.
    """
    run_out = rules.run_out_mm.value
    hard = rules.run_out_mm.kind == "never_break"
    clashes = 0
    for g in cuts:
        if not g.valid:
            continue
        for which, strip, _end_pos in g.run_out_strips(run_out):
            hit = [s.label for s in shapes if s.hits_box(strip)]
            if hit:
                clashes += 1
                report.by_kind(
                    rules.run_out_mm.kind, "run_out_clear",
                    (
                        f"Cut {g.cut.order} on slab {slab_id!r} stops inside the "
                        f"slab and the blade would run on into piece(s) "
                        f"{', '.join(hit)}: less than {run_out:g} mm of clear "
                        f"run-out beyond its {which}."
                        + ("" if hard else
                           " (Warning until the run-out is confirmed at the machine.)")
                    ),
                    slab_id, hit,
                )
    return clashes


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def check_plan(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    rules: CuttingRules,
    plan: PlanOption,
    *,
    pattern: str = "random",
) -> CheckReport:
    report = _Report()
    slab_by_id = {s.slab_id: s for s in slabs}
    piece_by_key = {p.key: p for p in pieces}

    if plan.approved:
        report.error(
            "approved",
            "The plan is marked approved. The engine only makes suggestions; "
            "approval happens outside it.",
        )

    # -- every piece placed once or reported --------------------------------
    seen: dict[str, int] = {}
    for sp in plan.slabs:
        for pp in sp.pieces:
            k = piece_key(pp.code, pp.instance)
            seen[k] = seen.get(k, 0) + 1
    for up in plan.unplaced:
        k = piece_key(up.code, up.instance)
        seen[k] = seen.get(k, 0) + 1
        if not up.reason.strip():
            report.error("every_piece_once", f"Piece {k} is not placed but no reason is given.", None, [k])
    for k, count in seen.items():
        if k not in piece_by_key:
            report.error("every_piece_once", f"Piece {k} is in the plan but was not in the request.", None, [k])
        elif count > 1:
            report.error("every_piece_once", f"Piece {k} appears {count} times in the plan.", None, [k])
    for k in piece_by_key:
        if k not in seen:
            report.error("every_piece_once", f"Piece {k} is neither placed nor reported as not placed.", None, [k])

    totals = {
        "cuts": 0, "shared": 0, "stops": 0, "clashes": 0, "outside": 0,
        "approval": 0, "slab_approval": 0,
    }
    slab_ids_seen: set[str] = set()
    for sp in plan.slabs:
        spec = slab_by_id.get(sp.slab_id)
        if spec is None:
            report.error("slab_assignment", f"Slab {sp.slab_id!r} is not in the request.", sp.slab_id)
            continue
        if sp.slab_id in slab_ids_seen:
            report.error("slab_assignment", f"Slab {sp.slab_id!r} appears twice in the plan.", sp.slab_id)
        slab_ids_seen.add(sp.slab_id)
        if (abs(sp.length_mm - spec.length_mm) > TOL
                or abs(sp.width_mm - spec.width_mm) > TOL):
            report.error(
                "sizes_unchanged",
                f"Slab {sp.slab_id!r} is {spec.length_mm:g} x {spec.width_mm:g} mm "
                f"in the request but {sp.length_mm:g} x {sp.width_mm:g} mm in the plan.",
                sp.slab_id,
            )
        if sp.pieces and not spec.cleared:
            report.error(
                "slab_status",
                f"Slab {sp.slab_id!r} is not cleared for cutting (status "
                f"{spec.status or 'missing'!r}) but the plan cuts "
                f"{len(sp.pieces)} piece(s) from it.",
                sp.slab_id, [piece_key(p.code, p.instance) for p in sp.pieces],
            )
        elif sp.pieces and spec.status == "cracked_ok":
            report.warn(
                "slab_status",
                f"Slab {sp.slab_id!r} is cracked but released for cutting: "
                "check where the crack runs.", sp.slab_id,
            )
        got = _check_slab(spec, sp, piece_by_key, rules, pattern, report)
        for name, value in got.items():
            totals[name] += value

    # -- option figures ------------------------------------------------------
    fig = plan.figures
    placed = sum(len(sp.pieces) for sp in plan.slabs)
    for name, claimed, real in (
        ("pieces_placed", fig.pieces_placed, placed),
        ("pieces_not_placed", fig.pieces_not_placed, len(plan.unplaced)),
        ("slabs_used", fig.slabs_used, len(plan.slabs)),
        ("cuts", fig.cuts, totals["cuts"]),
        ("shared_cuts", fig.shared_cuts, totals["shared"]),
        ("cuts_stopping_inside", fig.cuts_stopping_inside, totals["stops"]),
        ("run_out_clashes", fig.run_out_clashes, totals["clashes"]),
        ("pieces_outside_usable", fig.pieces_outside_usable, totals["outside"]),
        ("pieces_needing_approval", fig.pieces_needing_approval, totals["approval"]),
        ("slabs_needing_approval", fig.slabs_needing_approval, totals["slab_approval"]),
    ):
        if claimed != real:
            report.error("figures", f"Figure {name} says {claimed} but the plan has {real}.")
    if plan.stays_inside_usable != (totals["outside"] == 0):
        report.error(
            "figures",
            f"The plan says it {'stays' if plan.stays_inside_usable else 'does not stay'} "
            f"inside the usable area, but {totals['outside']} piece(s) reach past it.",
        )

    real_need = totals["approval"] > 0 or totals["slab_approval"] > 0
    if plan.needs_approval != real_need:
        report.error(
            "needs_approval",
            "The plan says it "
            + ("needs approval" if plan.needs_approval else "needs no approval")
            + f", but {totals['approval']} piece(s) and {totals['slab_approval']} "
            "slab(s) in it need approval.",
        )

    not_checked = rules.not_checked() + [
        "manufacturability of non-rectangular outlines (inside corners, curves)",
        "blade run-out along the edges of pieces that are cut from a DXF outline",
    ]
    if any(s.outline is None for s in slabs):
        not_checked.append(
            "whether a piece is on the stone, for slabs sent without a stone outline"
        )
    return CheckReport(
        passed=not report.errors,
        errors=report.errors,
        warnings=report.warnings,
        checks_run=list(CHECKS),
        not_checked=not_checked,
        summary=summary_lines(report.errors, report.warnings),
    )


# Plain words for each kind of finding, for the short summary.
RULE_WORDS = {
    "every_piece_once": "piece(s) missing, doubled or unexplained",
    "slab_status": "slab(s) not cleared, or cracked",
    "slab_size": "slab(s) whose size is not confirmed",
    "slab_assignment": "piece(s) on the wrong slab",
    "slab_group": "piece(s) on a slab of the wrong group",
    "pattern": "piece(s) that break the pattern",
    "vein_locked": "vein-locked piece(s) that moved",
    "sizes_unchanged": "piece(s) whose size or shape differs from the request",
    "on_stone": "piece(s) that leave the stone",
    "outside_usable": "piece(s) past the usable area",
    "needs_approval": "wrong approval mark(s)",
    "no_overlap": "pair(s) of pieces that overlap",
    "blade_gap": "pair(s) of pieces closer than the blade",
    "avoid_defects": "piece(s) lying over a defect",
    "cuts_cover_pieces": "piece side(s) without a cut",
    "cuts_clear_of_pieces": "cut(s) that go through a piece",
    "run_out_clear": "cut end(s) whose blade run-out reaches a piece",
    "edge_to_edge_claims": "cut(s) described wrongly",
    "offcuts": "offcut problem(s)",
    "figures": "figure(s) that do not match the plan",
    "approved": "plan marked approved",
    "min_piece_side": "piece(s) under the minimum side",
    "min_piece_width": "piece(s) under the minimum width for the material",
    "long_narrow_piece": "long narrow piece(s) that may break",
    "cut_length": "cut(s) longer than the maximum",
}


def summary_lines(
    errors: Sequence[CheckIssue], warnings: Sequence[CheckIssue],
) -> list[str]:
    """The short list: one line per kind of finding."""
    lines: list[str] = []
    for kind, issues in (("ERROR", errors), ("warning", warnings)):
        groups: dict[str, list[CheckIssue]] = {}
        for issue in issues:
            groups.setdefault(issue.rule, []).append(issue)
        for rule, items in groups.items():
            total = sum(_count_of(i) for i in items)
            slabs = sorted({i.slab_id for i in items if i.slab_id})
            where = ""
            if slabs:
                shown = ", ".join(slabs[:12]) + (" ..." if len(slabs) > 12 else "")
                where = f" on {len(slabs)} slab(s): {shown}"
            lines.append(
                f"{kind}: {total} x {RULE_WORDS.get(rule, rule)}{where}."
            )
    return lines


_MORE = " more of this kind on this slab)"


def _count_of(issue: CheckIssue) -> int:
    """How many findings one (possibly condensed) line stands for."""
    if issue.message.endswith(_MORE):
        try:
            return 1 + int(issue.message.rsplit("(+", 1)[1].split(" ", 1)[0])
        except (IndexError, ValueError):
            return 1
    return 1


def condense(report: CheckReport) -> CheckReport:
    """Report one problem once: findings of the same kind on the same
    slab become one line, with the number of findings and every piece
    involved. Used for plans drawn by hand, where one cause (pieces drawn
    touching, say) would otherwise fill hundreds of lines."""

    def fold(issues: Sequence[CheckIssue]) -> list[CheckIssue]:
        order: list[tuple[str, Optional[str]]] = []
        groups: dict[tuple[str, Optional[str]], list[CheckIssue]] = {}
        for issue in issues:
            key = (issue.rule, issue.slab_id)
            if key not in groups:
                order.append(key)
            groups.setdefault(key, []).append(issue)
        out: list[CheckIssue] = []
        for key in order:
            items = groups[key]
            if len(items) == 1 or key[1] is None:
                out.extend(items)
                continue
            pieces: list[str] = []
            for issue in items:
                for k in issue.pieces:
                    if k not in pieces:
                        pieces.append(k)
            out.append(CheckIssue(
                rule=key[0], slab_id=key[1], pieces=pieces,
                message=f"{items[0].message} (+{len(items) - 1}{_MORE}",
            ))
        return out

    errors, warnings = fold(report.errors), fold(report.warnings)
    return report.model_copy(update={
        "errors": errors, "warnings": warnings,
        "summary": summary_lines(errors, warnings),
    })


def _check_slab(
    spec: SlabSpec,
    sp: SlabPlan,
    piece_by_key: dict[str, PieceSpec],
    rules: CuttingRules,
    pattern: str,
    report: _Report,
) -> dict[str, int]:
    sid = spec.slab_id
    length, width = spec.length_mm, spec.width_mm
    blade = rules.blade_width_mm.value
    trim = rules.edge_trim_mm.value
    tol = rules.cutting_tolerance_mm.value
    max_out = rules.max_outside_usable_mm
    # Past the usable rectangle by no more than this, on each side,
    # needs no approval.
    allow = rules.outside_usable_free_mm.value
    if max_out.value is not None:
        allow = min(allow, max_out.value)
    usable: Box = (trim, trim, length - trim, width - trim)
    stone = _poly(spec.outline)
    if spec.outline and stone is None:
        report.warn("on_stone", f"Slab {sid!r}: the stone outline is not a usable polygon and was ignored.", sid)
    if stone is not None:
        sb = stone.bounds
        frame: Box = (
            min(sb[0], usable[0]), min(sb[1], usable[1]),
            max(sb[2], usable[2]), max(sb[3], usable[3]),
        )
    else:
        frame = (0.0, 0.0, length, width)

    shapes: list[_Shape] = []
    used_mm2 = 0.0
    outside_n = 0
    approval_n = 0

    slab_needs = bool(sp.pieces) and not spec.size_confirmed
    if slab_needs:
        report.warn(
            "slab_size",
            f"Slab {sid!r}: its size is not confirmed. Measure it before "
            "cutting; the plan for this slab needs approval.", sid,
        )
    if sp.needs_approval != (not spec.size_confirmed):
        report.error(
            "slab_size",
            f"Slab {sid!r} "
            + ("has an unconfirmed size and must be marked as needing approval."
               if not spec.size_confirmed else
               "is marked as needing approval but its size is confirmed."),
            sid,
        )
    if sp.size_confirmed != spec.size_confirmed:
        report.error("slab_size", f"Slab {sid!r}: size_confirmed does not match the request.", sid)

    for pp in sp.pieces:
        k = piece_key(pp.code, pp.instance)
        want = piece_by_key.get(k)
        rect = _box(pp.x_mm, pp.y_mm, pp.length_mm, pp.width_mm)
        whole = want.cut_whole if want is not None else pp.cut_whole
        poly = None
        if pp.outline_mm and not whole:
            poly = _poly(pp.outline_mm)
            if poly is None:
                report.error("sizes_unchanged", f"Piece {k}: its outline is not a usable polygon.", sid, [k])
        shape = _Shape(k, rect, poly, sawn=poly is None)
        shapes.append(shape)
        used_mm2 += _shoelace(pp.outline_mm) if pp.outline_mm else pp.length_mm * pp.width_mm
        if want is not None:
            _check_piece(spec, pp, k, want, rules, pattern, report, len(sp.pieces))

        # -- on the stone, and inside the usable rectangle -------------------
        b = shape.box
        out = max(usable[0] - b[0], b[2] - usable[2], usable[1] - b[1], b[3] - usable[3], 0.0)
        off_stone = False
        if stone is not None:
            past = _past_stone(shape.geom, stone)
            if past > tol + TOL:
                off_stone = True
                report.error(
                    "on_stone",
                    f"Piece {k} reaches {past:.1f} mm past the stone outline "
                    f"of slab {sid!r}. A piece may never leave the stone.",
                    sid, [k],
                )
        is_outside = out > tol + TOL
        beyond_free = out > max(allow, tol) + TOL
        if is_outside:
            outside_n += 1
            if max_out.value is not None and out > max_out.value + tol:
                report.by_kind(
                    max_out.kind, "outside_usable",
                    f"Piece {k} reaches {out:.1f} mm past the usable area of "
                    f"slab {sid!r}; the most allowed is {max_out.value:g} mm.",
                    sid, [k],
                )
            elif not off_stone:
                if not beyond_free:
                    tail = (
                        f"within the {allow:g} mm allowance, so no approval is "
                        "needed."
                        + (" It stays on the stone." if stone is not None else
                           " (The stone outline was not sent: the stone is "
                           "taken to reach that far.)")
                    )
                elif stone is None:
                    tail = (
                        "needs approval. The stone outline was not sent, so "
                        "it is not known whether the piece is on the stone."
                    )
                else:
                    tail = "it stays on the stone, but needs approval."
                report.warn(
                    "outside_usable",
                    f"Piece {k} reaches {out:.1f} mm past the usable area of "
                    f"slab {sid!r} ({usable[2] - usable[0]:g} x "
                    f"{usable[3] - usable[1]:g} mm): {tail}",
                    sid, [k],
                )
        if abs(pp.outside_usable_mm - (out if out > 0.05 else 0.0)) > 0.11:
            report.error(
                "figures",
                f"Piece {k} says it reaches {pp.outside_usable_mm:g} mm past "
                f"the usable area; measured {out:.1f} mm.", sid, [k],
            )

        # -- defects ----------------------------------------------------------
        asked = locked_over = False
        for d in spec.defects:
            if not d.size_known:
                hit = shape.covers_point(d.x, d.y)
            elif d.polygon:
                area = _poly(d.polygon)
                hit = area is not None and shape.hits_geom(area)
            else:
                hit = shape.hits_box(_box(d.x, d.y, d.w, d.h))
            if not hit:
                continue
            what = d.type.strip() or f"marked {d.action!r}"
            unknown = (
                "" if d.size_known else
                " The size of the damage is not known - please measure it."
            )
            # The designer's own placement over a blue sticker. A polygon is
            # stone that has broken off, so that stays an error.
            if (d.action == "avoid" and want is not None and want.vein_locked
                    and d.type.strip().lower() == "blue" and not d.polygon):
                locked_over = True
                report.warn(
                    "avoid_defects",
                    f"Vein-locked piece {k} on slab {sid!r} was placed by the "
                    f"designer over defect {d.defect_id!r} ({what}): it stays "
                    f"there and needs approval.{unknown}",
                    sid, [k],
                )
            elif d.action == "avoid":
                report.error(
                    "avoid_defects",
                    f"Piece {k} on slab {sid!r} lies over defect "
                    f"{d.defect_id!r} ({what}), which must be avoided.",
                    sid, [k],
                )
            elif d.action == "ask":
                asked = True
                report.warn(
                    "avoid_defects",
                    f"Piece {k} on slab {sid!r} lies over defect "
                    f"{d.defect_id!r} ({what}), which is to be kept clear "
                    f"where possible: the piece needs approval.{unknown}",
                    sid, [k],
                )
            else:
                report.warn(
                    "avoid_defects",
                    f"Piece {k} on slab {sid!r} lies over defect "
                    f"{d.defect_id!r} ({what}): allowed, to be repaired or "
                    f"accepted.{unknown}",
                    sid, [k],
                )

        needs = beyond_free or asked or locked_over
        if needs:
            approval_n += 1
        if pp.needs_approval != needs:
            report.error(
                "needs_approval",
                f"Piece {k} on slab {sid!r} "
                + (("reaches past the free allowance" if beyond_free else
                    "lies over a defect marked 'ask'" if asked else
                    "is locked over a blue sticker")
                   + " and must be marked as needing approval."
                   if needs else "is marked as needing approval but does not need it."),
                sid, [k],
            )

    # -- overlaps and the blade gap -----------------------------------------
    for i in range(len(shapes)):
        a = shapes[i]
        for j in range(i + 1, len(shapes)):
            b = shapes[j]
            if a.hits(b):
                report.error(
                    "no_overlap",
                    f"Pieces {a.label} and {b.label} overlap on slab {sid!r}.",
                    sid, [a.label, b.label],
                )
                continue
            if a.poly is None and b.poly is None:
                x_gap = max(b.box[0] - a.box[2], a.box[0] - b.box[2])
                y_gap = max(b.box[1] - a.box[3], a.box[1] - b.box[3])
                side_by_side = min(a.box[3], b.box[3]) - max(a.box[1], b.box[1]) > TOL
                stacked = min(a.box[2], b.box[2]) - max(a.box[0], b.box[0]) > TOL
                gap = x_gap if side_by_side else (y_gap if stacked else None)
            else:
                gap = a.gap_to(b)
            if gap is not None and gap < blade - TOL:
                report.by_kind(
                    rules.blade_width_mm.kind, "blade_gap",
                    f"Pieces {a.label} and {b.label} on slab {sid!r} are "
                    f"{gap:.2f} mm apart; the blade needs {blade:g} mm.",
                    sid, [a.label, b.label],
                )

    # -- cuts ----------------------------------------------------------------
    geoms = [_CutGeom(c, frame) for c in sp.cuts]
    if rules.pieces_can_be_moved_between_cuts.value:
        walk_cuts(geoms, frame)
    sawn = [s for s in shapes if s.sawn]
    max_len = rules.max_cut_length_mm
    shared_real = 0
    stops_real = 0
    for g in geoms:
        c = g.cut
        if not g.valid:
            report.error("cuts_cover_pieces", f"Cut {c.order} on slab {sid!r} is not a straight horizontal or vertical line.", sid)
            continue
        if abs(c.blade_width_mm - blade) > TOL:
            report.error(
                "blade_gap",
                f"Cut {c.order} on slab {sid!r} uses a {c.blade_width_mm:g} mm "
                f"blade; the rules say {blade:g} mm.", sid,
            )
        if g.a0 < g.along_min - TOL or g.a1 > g.along_max + TOL:
            report.error("cuts_cover_pieces", f"Cut {c.order} runs off slab {sid!r}.", sid)
        hit = [s.label for s in shapes if s.hits_box(g.kerf())]
        if hit:
            report.error(
                "cuts_clear_of_pieces",
                f"Cut {c.order} on slab {sid!r} goes through piece(s) {', '.join(hit)}.",
                sid, hit,
            )
        if c.edge_to_edge != g.edge_to_edge:
            report.error(
                "edge_to_edge_claims",
                f"Cut {c.order} on slab {sid!r} is marked "
                f"{'edge to edge' if c.edge_to_edge else 'stopping inside the slab'} "
                "but the line says otherwise.", sid,
            )
        # (A cut from slab edge to slab edge runs through its part by
        # definition; the mark only matters for the others.)
        if not g.edge_to_edge and c.through_part != g.through:
            report.error(
                "edge_to_edge_claims",
                f"Cut {c.order} on slab {sid!r} is marked "
                f"{'as running' if c.through_part else 'as not running'} right "
                "through its part, but the cuts before it say otherwise.", sid,
            )
        if c.stops_inside_slab != g.stops_inside:
            report.error(
                "edge_to_edge_claims",
                f"Cut {c.order} on slab {sid!r}: 'stops inside the slab' does "
                "not match the line.", sid,
            )
        if g.stops_inside:
            stops_real += 1
        served = _pieces_along(g, sawn)
        is_shared = len(served) >= 2
        if is_shared:
            shared_real += 1
        if c.shared != is_shared:
            report.error(
                "figures",
                f"Cut {c.order} on slab {sid!r} is marked "
                f"{'shared' if c.shared else 'not shared'} but runs along "
                f"{len(served)} piece(s).", sid,
            )
        if abs(c.length_mm - (g.a1 - g.a0)) > 2 * TOL:
            report.error("figures", f"Cut {c.order} on slab {sid!r}: stated length does not match the line.", sid)
        if max_len.value is not None and g.a1 - g.a0 > max_len.value + TOL:
            report.by_kind(
                max_len.kind, "cut_length",
                f"Cut {c.order} on slab {sid!r} is {g.a1 - g.a0:.0f} mm long; "
                f"the maximum is {max_len.value:g} mm.", sid,
            )

    _check_cover(sid, sawn, geoms, frame, report)
    clashes = check_run_out(sid, shapes, geoms, rules, report)

    # -- offcuts -------------------------------------------------------------
    _check_offcuts(spec, sp, shapes, geoms, rules, usable, stone, report)

    # -- slab figures --------------------------------------------------------
    if abs(sp.used_area_m2 - used_mm2 / 1e6) > 1e-4:
        report.error("figures", f"Slab {sid!r}: used area does not match the pieces.", sid)
    slab_area = length * width
    real_waste = 100.0 * (1.0 - used_mm2 / slab_area) if slab_area else 0.0
    if abs(sp.waste_pct - real_waste) > 0.02:
        report.error("figures", f"Slab {sid!r}: waste % does not match the pieces.", sid)
    usable_area = max(usable[2] - usable[0], 0.0) * max(usable[3] - usable[1], 0.0)
    if abs(sp.usable_area_m2 - usable_area / 1e6) > 1e-4:
        report.error("figures", f"Slab {sid!r}: usable area does not match the slab.", sid)
    if sp.shared_cuts != shared_real:
        report.error("figures", f"Slab {sid!r}: says {sp.shared_cuts} shared cuts, the lines show {shared_real}.", sid)
    if sp.cuts_stopping_inside != stops_real:
        report.error("figures", f"Slab {sid!r}: says {sp.cuts_stopping_inside} cuts stop inside the slab, the lines show {stops_real}.", sid)
    if sp.run_out_clashes != clashes:
        report.error("figures", f"Slab {sid!r}: says {sp.run_out_clashes} run-out clashes, the lines show {clashes}.", sid)
    if sp.pieces_outside_usable != outside_n:
        report.error("figures", f"Slab {sid!r}: says {sp.pieces_outside_usable} piece(s) reach past the usable area, measured {outside_n}.", sid)
    return {
        "cuts": len(geoms), "shared": shared_real, "stops": stops_real,
        "clashes": clashes, "outside": outside_n, "approval": approval_n,
        "slab_approval": 1 if slab_needs else 0,
    }


def _turned(px: float, py: float, length: float, width: float, rot: int) -> tuple[float, float]:
    """A point of the piece's own frame after an anticlockwise turn,
    measured from the bottom-left corner of the turned rectangle."""
    if rot == 90:
        return width - py, px
    if rot == 180:
        return length - px, width - py
    if rot == 270:
        return py, length - px
    return px, py


def _check_piece(
    spec: SlabSpec, pp: PlacedPiece, k: str, want: PieceSpec,
    rules: CuttingRules, pattern: str, report: _Report, on_slab: int = 1,
) -> None:
    sid = spec.slab_id
    tol = rules.cutting_tolerance_mm.value
    # A piece drawn touching its neighbour is moved apart by the blade.
    # In a row of n pieces the last one moves by at most (n - 1) blades.
    mdx, mdy = pp.moved_mm or (0.0, 0.0)
    most = rules.blade_width_mm.value * max(on_slab - 1, 0) + 0.05
    if abs(mdx) > most or abs(mdy) > most:
        report.error(
            "vein_locked" if want.vein_locked else "sizes_unchanged",
            f"Piece {k} is said to have moved ({mdx:g}, {mdy:g}) mm to make "
            f"room for the blade; with {on_slab} piece(s) on the slab that "
            f"can be at most {most:.1f} mm.", sid, [k],
        )
    if want.slab_id is not None and want.slab_id != sid:
        report.error(
            "slab_assignment",
            f"Piece {k} belongs on slab {want.slab_id!r} but is placed on {sid!r}.",
            sid, [k],
        )
    if want.slab_id is None and pattern == "fixed":
        report.error(
            "pattern",
            f"The pattern is 'fixed' but piece {k} names no slab, so it may "
            "not be given one.", sid, [k],
        )
    if want.required_group is not None and spec.slab_group != want.required_group:
        report.error(
            "slab_group",
            f"Piece {k} needs a slab of group {want.required_group!r} but "
            f"slab {sid!r} is group {spec.slab_group!r}.", sid, [k],
        )
    if want.vein_locked and (
        abs(pp.x_mm - mdx - (want.locked_x or 0.0)) > 0.05
        or abs(pp.y_mm - mdy - (want.locked_y or 0.0)) > 0.05
        or pp.rotation_deg != want.locked_rotation
    ):
        report.error(
            "vein_locked",
            f"Piece {k} is vein-locked at ({want.locked_x:g}, {want.locked_y:g}) "
            f"mm, {want.locked_rotation} degrees, but the plan has it at "
            f"({pp.x_mm:g}, {pp.y_mm:g}) mm, {pp.rotation_deg} degrees"
            + (f" (after a move of ({mdx:g}, {mdy:g}) mm for the blade)"
               if pp.moved_mm else "") + ".",
            sid, [k],
        )

    def near(a: float, b: float, limit: float) -> bool:
        return abs(a - b) <= limit

    same = near(pp.length_mm, want.length_mm, tol) and near(pp.width_mm, want.width_mm, tol)
    turned = near(pp.length_mm, want.width_mm, tol) and near(pp.width_mm, want.length_mm, tol)
    square = near(want.length_mm, want.width_mm, tol)
    stated_turn = pp.rotation_deg in (90, 270)
    if not (same or turned):
        report.error(
            "sizes_unchanged",
            f"Piece {k} was asked for at {want.length_mm:g} x {want.width_mm:g} mm "
            f"but is {pp.length_mm:g} x {pp.width_mm:g} mm in the plan.",
            sid, [k],
        )
    else:
        is_turned = stated_turn if square else (turned and not same)
        a, b = (want.width_mm, want.length_mm) if is_turned else (want.length_mm, want.width_mm)
        diff = max(abs(pp.length_mm - a), abs(pp.width_mm - b))
        if diff > TOL:
            report.warn(
                "sizes_unchanged",
                f"Piece {k} is {pp.length_mm:g} x {pp.width_mm:g} mm in the plan, "
                f"{diff:.2f} mm off the size asked for ({want.length_mm:g} x "
                f"{want.width_mm:g} mm). That is within the {tol:g} mm cutting "
                "tolerance, but a piece should not be made smaller on purpose.",
                sid, [k],
            )
        if not square and is_turned != stated_turn:
            report.error(
                "sizes_unchanged",
                f"Piece {k}: the stated rotation ({pp.rotation_deg} degrees) does "
                "not match the way it lies on the slab.", sid, [k],
            )
        if (is_turned and not square and not want.vein_locked
                and not (rules.allow_rotation_90.value and want.can_rotate)):
            report.by_kind(
                rules.allow_rotation_90.kind, "sizes_unchanged",
                f"Piece {k} is turned 90 degrees but rotation is not allowed for it.",
                sid, [k],
            )
    if pp.outline_mm:
        xs = [pt[0] for pt in pp.outline_mm]
        ys = [pt[1] for pt in pp.outline_mm]
        if (min(xs) < pp.x_mm - TOL or min(ys) < pp.y_mm - TOL
                or max(xs) > pp.x_mm + pp.length_mm + TOL
                or max(ys) > pp.y_mm + pp.width_mm + TOL):
            report.error("sizes_unchanged", f"Piece {k}: its outline reaches outside its own rectangle.", sid, [k])
        if want.outline:
            given = _poly(pp.outline_mm)
            expected = _poly([
                (pp.x_mm + tx, pp.y_mm + ty)
                for tx, ty in (
                    _turned(px, py, want.length_mm, want.width_mm, pp.rotation_deg)
                    for px, py in want.outline
                )
            ])
            if (given is None or expected is None
                    or given.symmetric_difference(expected).area
                    > 1.0 + 0.02 * expected.length):
                report.error(
                    "sizes_unchanged",
                    f"Piece {k}: its outline is not the one that was asked "
                    "for, turned and placed as the plan says.", sid, [k],
                )
        else:
            report.error("sizes_unchanged", f"Piece {k}: the plan gives it an outline that was not asked for.", sid, [k])
    elif want.outline:
        report.error("sizes_unchanged", f"Piece {k}: the requested outline is missing from the plan.", sid, [k])
    if pp.cut_whole != want.cut_whole:
        report.error(
            "sizes_unchanged",
            f"Piece {k}: the plan says cut_whole = {pp.cut_whole}, the request "
            f"says {want.cut_whole}.", sid, [k],
        )

    narrow = min(want.length_mm, want.width_mm)
    min_side = rules.min_piece_side_mm
    if min_side.value is not None and narrow < min_side.value - TOL:
        report.by_kind(
            min_side.kind, "min_piece_side",
            f"Piece {k}: narrowest side {narrow:g} mm is under the minimum "
            f"{min_side.value:g} mm.", sid, [k],
        )
    material_min = rules.min_piece_width_by_material_mm.value.get(spec.material)
    if material_min is not None:
        longest = max(want.length_mm, want.width_mm)
        long_limit = rules.long_piece_length_mm.value
        margin = rules.long_piece_margin_mm.value
        if narrow < material_min - TOL:
            report.by_kind(
                rules.min_piece_width_by_material_mm.kind, "min_piece_width",
                f"Piece {k}: width {narrow:g} mm is under the minimum "
                f"{material_min:g} mm for {spec.material}.", sid, [k],
            )
        elif (long_limit is not None and margin is not None
              and longest > long_limit and narrow - material_min <= margin + TOL):
            report.warn(
                "long_narrow_piece",
                f"Piece {k} is long and narrow ({longest:g} x {narrow:g} mm) "
                "and may break. (Placeholder rule.)", sid, [k],
            )


def _pieces_along(g: _CutGeom, sawn: Sequence[_Shape]) -> set[str]:
    """Sawn pieces that have a side lying against this cut's blade band."""
    out: set[str] = set()
    for s in sawn:
        x1, y1, x2, y2 = s.box
        if g.horizontal:
            lo, hi, s0, s1 = y1, y2, x1, x2
        else:
            lo, hi, s0, s1 = x1, x2, y1, y2
        against = abs(hi - g.band_lo) <= TOL or abs(lo - g.band_hi) <= TOL
        if against and min(s1, g.a1) - max(s0, g.a0) > TOL:
            out.add(s.label)
    return out


def _check_cover(
    sid: str, sawn: Sequence[_Shape], geoms: Sequence[_CutGeom],
    frame: Box, report: _Report,
) -> None:
    """Every side of a sawn piece that is not on the slab edge needs a
    cut right along it, for its whole length on the stone."""
    fx0, fy0, fx1, fy1 = frame
    for s in sawn:
        x1, y1, x2, y2 = s.box
        sides = []
        if x1 > fx0 + TOL:
            sides.append(("left", False, x1, True, max(y1, fy0), min(y2, fy1)))
        if x2 < fx1 - TOL:
            sides.append(("right", False, x2, False, max(y1, fy0), min(y2, fy1)))
        if y1 > fy0 + TOL:
            sides.append(("bottom", True, y1, True, max(x1, fx0), min(x2, fx1)))
        if y2 < fy1 - TOL:
            sides.append(("top", True, y2, False, max(x1, fx0), min(x2, fx1)))
        for name, horizontal, coord, band_below, s0, s1 in sides:
            spans = sorted(
                (g.a0, g.a1) for g in geoms
                if g.valid and g.horizontal == horizontal
                and abs((g.band_hi if band_below else g.band_lo) - coord) <= TOL
            )
            reach = s0
            for a0, a1 in spans:
                if a0 > reach + TOL:
                    break
                reach = max(reach, a1)
            if reach < s1 - TOL:
                report.error(
                    "cuts_cover_pieces",
                    f"Piece {s.label} on slab {sid!r}: its {name} side has no cut "
                    "along its whole length.", sid, [s.label],
                )


def _classify(length_mm: float, width_mm: float, ownership: str, rules: CuttingRules) -> str:
    longer, shorter = max(length_mm, width_mm), min(length_mm, width_mm)
    if ownership == "customer":
        return "return_to_customer" if shorter > rules.customer_offcut_min_mm.value else "discard"
    need_long, need_short = rules.company_offcut_min_mm.value
    return "keep_as_stock" if (longer > need_long and shorter > need_short) else "sample"


def _check_offcuts(
    spec: SlabSpec, sp: SlabPlan, shapes: Sequence[_Shape],
    geoms: Sequence[_CutGeom], rules: CuttingRules, usable: Box,
    stone: Optional[Polygon], report: _Report,
) -> None:
    sid = spec.slab_id
    taken: list[tuple[str, Box]] = []
    for g in geoms:
        if not g.valid:
            continue
        taken.append((f"cut {g.cut.order}", g.kerf()))
        for _, strip, _ in g.run_out_strips(rules.run_out_mm.value):
            taken.append((f"the blade run-out of cut {g.cut.order}", strip))
    off_boxes: list[Box] = []
    for n, o in enumerate(sp.offcuts, start=1):
        box = _box(o.x_mm, o.y_mm, o.length_mm, o.width_mm)
        if (box[0] < usable[0] - TOL or box[1] < usable[1] - TOL
                or box[2] > usable[2] + TOL or box[3] > usable[3] + TOL):
            report.error("offcuts", f"Offcut {n} on slab {sid!r} reaches outside the usable area.", sid)
        if stone is not None and _past_stone(_shapely_box(*box), stone) > 1.0:
            report.error("offcuts", f"Offcut {n} on slab {sid!r} reaches past the stone outline.", sid)
        for s in shapes:
            if s.hits_box(box):
                report.error("offcuts", f"Offcut {n} on slab {sid!r} overlaps piece {s.label}.", sid)
                break
        else:
            for what, other in taken:
                if _area_overlap(box, other):
                    report.error("offcuts", f"Offcut {n} on slab {sid!r} overlaps {what}.", sid)
                    break
        for m, other in enumerate(off_boxes, start=1):
            if _area_overlap(box, other):
                report.error("offcuts", f"Offcuts {m} and {n} on slab {sid!r} overlap.", sid)
        off_boxes.append(box)
        expected = _classify(o.length_mm, o.width_mm, spec.ownership, rules)
        if o.classification != expected:
            report.error(
                "offcuts",
                f"Offcut {n} on slab {sid!r} ({o.length_mm:g} x {o.width_mm:g} mm, "
                f"{spec.ownership} stone) is marked {o.classification!r} but the "
                f"rules make it {expected!r}.", sid,
            )
        if abs(o.area_m2 - o.length_mm * o.width_mm / 1e6) > 1e-5:
            report.error("offcuts", f"Offcut {n} on slab {sid!r}: stated area does not match its size.", sid)

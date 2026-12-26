"""Independent check of a cut plan.

This module deliberately shares NO logic with the planner: it does not
import ``cuts``, ``offcuts`` or ``suggest``. It only looks at the
finished plan (piece positions, cut lines, offcuts) and the job (slabs,
pieces, rules) and re-measures everything from scratch.

Used for every option before it is returned or exported, and for plans
the designer has edited by hand.

Checks:

* every piece lies inside the usable slab area;
* piece sizes are unchanged (only a permitted 90-degree turn);
* no two pieces overlap, and neighbours are at least one blade apart;
* no piece touches a defect marked "avoid";
* a piece pinned to a slab is on that slab;
* every piece is placed exactly once or reported as not placed;
* every piece side that is not on the slab edge has a cut along it;
* no cut goes through a piece;
* THE COLLISION RULE — the strip one blade wide and ``run_out`` long
  beyond each end of every cut touches no piece;
* cuts marked edge-to-edge really run from slab edge to slab edge;
* offcuts are real leftover stone and are classified correctly;
* the reported figures match the geometry.
"""

from __future__ import annotations

from typing import Optional, Sequence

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
    "slab_assignment",
    "sizes_unchanged",
    "pieces_inside_slab",
    "no_overlap",
    "blade_gap",
    "avoid_defects",
    "cuts_cover_pieces",
    "cuts_clear_of_pieces",
    "run_out_clear",
    "edge_to_edge_claims",
    "offcuts",
    "figures",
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
    ends along its direction."""

    def __init__(self, cut: Cut, slab_length: float, slab_width: float) -> None:
        self.cut = cut
        (x1, y1), (x2, y2) = cut.start_mm, cut.end_mm
        self.valid = True
        half = cut.blade_width_mm / 2.0
        if abs(y1 - y2) <= TOL and abs(x1 - x2) > TOL:
            self.horizontal = True
            self.a0, self.a1 = min(x1, x2), max(x1, x2)
            self.band_lo, self.band_hi = y1 - half, y1 + half
            self.along_max = slab_length
        elif abs(x1 - x2) <= TOL and abs(y1 - y2) > TOL:
            self.horizontal = False
            self.a0, self.a1 = min(y1, y2), max(y1, y2)
            self.band_lo, self.band_hi = x1 - half, x1 + half
            self.along_max = slab_width
        else:
            self.valid = False
            self.horizontal = True
            self.a0 = self.a1 = self.band_lo = self.band_hi = 0.0
            self.along_max = slab_length
        self.starts_on_edge = self.a0 <= TOL
        self.ends_on_edge = self.a1 >= self.along_max - TOL

    @property
    def edge_to_edge(self) -> bool:
        return self.starts_on_edge and self.ends_on_edge

    def band_box(self, a0: float, a1: float) -> Box:
        if self.horizontal:
            return (a0, self.band_lo, a1, self.band_hi)
        return (self.band_lo, a0, self.band_hi, a1)

    def kerf(self) -> Box:
        return self.band_box(self.a0, self.a1)

    def run_out_strips(self, run_out: float) -> list[tuple[str, Box, float]]:
        """``(which end, strip, end position)`` for each end that is not
        on the slab edge."""
        out: list[tuple[str, Box, float]] = []
        if run_out <= 0:
            return out
        if not self.starts_on_edge:
            out.append(("start", self.band_box(self.a0 - run_out, self.a0), self.a0))
        if not self.ends_on_edge:
            out.append(("end", self.band_box(self.a1, self.a1 + run_out), self.a1))
        return out


def check_run_out(
    slab_id: str,
    piece_boxes: Sequence[tuple[str, Box]],
    cuts: Sequence[_CutGeom],
    rules: CuttingRules,
    report: _Report,
) -> None:
    """THE COLLISION RULE, on its own.

    The blade runs ``run_out`` mm past the end of a cut. That strip, one
    blade wide, may cross waste, another cut line or the slab edge, but
    must not touch any piece. A cut that stops at an earlier cut line is
    no exception: the piece on the other side is still in the way —
    unless the factory moves pieces between cuts
    (``pieces_can_be_moved_between_cuts``) and the earlier cut ran from
    edge to edge.
    """
    run_out = rules.run_out_mm.value
    may_move = rules.pieces_can_be_moved_between_cuts.value
    for g in cuts:
        if not g.valid:
            continue
        for which, strip, end_pos in g.run_out_strips(run_out):
            if may_move and _ends_at_earlier_full_cut(g, end_pos, cuts):
                continue
            hit = [label for label, box in piece_boxes if _area_overlap(strip, box)]
            if hit:
                report.by_kind(
                    rules.run_out_mm.kind, "run_out_clear",
                    (
                        f"Cut {g.cut.order} on slab {slab_id!r} stops inside the "
                        f"slab and the blade would run on into piece(s) "
                        f"{', '.join(hit)}: less than {run_out:g} mm of clear "
                        f"run-out beyond its {which}."
                    ),
                    slab_id, hit,
                )


def _ends_at_earlier_full_cut(
    g: _CutGeom, end_pos: float, cuts: Sequence[_CutGeom],
) -> bool:
    for other in cuts:
        if (not other.valid or other.horizontal == g.horizontal
                or other.cut.order >= g.cut.order or not other.edge_to_edge):
            continue
        if other.band_lo - TOL <= end_pos <= other.band_hi + TOL:
            return True
    return False


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def check_plan(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    rules: CuttingRules,
    plan: PlanOption,
) -> CheckReport:
    report = _Report()
    slab_by_id = {s.slab_id: s for s in slabs}
    piece_by_key = {p.key: p for p in pieces}
    blade = rules.blade_width_mm.value
    trim = rules.edge_trim_mm.value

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

    total_cuts = total_shared = total_stops = 0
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
        cuts, shared, stops = _check_slab(spec, sp, piece_by_key, rules, blade, trim, report)
        total_cuts += cuts
        total_shared += shared
        total_stops += stops

    # -- option figures ------------------------------------------------------
    fig = plan.figures
    placed = sum(len(sp.pieces) for sp in plan.slabs)
    for name, claimed, real in (
        ("pieces_placed", fig.pieces_placed, placed),
        ("pieces_not_placed", fig.pieces_not_placed, len(plan.unplaced)),
        ("slabs_used", fig.slabs_used, len(plan.slabs)),
        ("cuts", fig.cuts, total_cuts),
        ("shared_cuts", fig.shared_cuts, total_shared),
        ("cuts_stopping_inside", fig.cuts_stopping_inside, total_stops),
    ):
        if claimed != real:
            report.error("figures", f"Figure {name} says {claimed} but the plan has {real}.")

    return CheckReport(
        passed=not report.errors,
        errors=report.errors,
        warnings=report.warnings,
        checks_run=list(CHECKS),
        not_checked=rules.not_checked() + [
            "manufacturability of non-rectangular outlines (inside corners, curves)",
        ],
    )


def _check_slab(
    spec: SlabSpec,
    sp: SlabPlan,
    piece_by_key: dict[str, PieceSpec],
    rules: CuttingRules,
    blade: float,
    trim: float,
    report: _Report,
) -> tuple[int, int, int]:
    sid = spec.slab_id
    length, width = spec.length_mm, spec.width_mm
    boxes: list[tuple[str, Box]] = []
    used_mm2 = 0.0

    for pp in sp.pieces:
        k = piece_key(pp.code, pp.instance)
        box = _box(pp.x_mm, pp.y_mm, pp.length_mm, pp.width_mm)
        boxes.append((k, box))
        want = piece_by_key.get(k)
        used_mm2 += _shoelace(pp.outline_mm) if pp.outline_mm else pp.length_mm * pp.width_mm
        if want is not None:
            _check_piece(spec, pp, k, want, rules, report)
        # inside the usable area
        if (box[0] < trim - TOL or box[1] < trim - TOL
                or box[2] > length - trim + TOL or box[3] > width - trim + TOL):
            report.error(
                "pieces_inside_slab",
                f"Piece {k} reaches outside the usable area of slab {sid!r} "
                f"({length - 2 * trim:g} x {width - 2 * trim:g} mm).",
                sid, [k],
            )
        # defects marked "avoid"
        for d in spec.defects:
            if d.action == "avoid" and _area_overlap(box, _box(d.x, d.y, d.w, d.h)):
                report.error(
                    "avoid_defects",
                    f"Piece {k} on slab {sid!r} touches defect {d.defect_id!r}, "
                    "which is marked 'avoid'.",
                    sid, [k],
                )

    # -- overlaps and the blade gap -----------------------------------------
    for i in range(len(boxes)):
        ka, a = boxes[i]
        for j in range(i + 1, len(boxes)):
            kb, b = boxes[j]
            if _area_overlap(a, b):
                report.error(
                    "no_overlap",
                    f"Pieces {ka} and {kb} overlap on slab {sid!r}.", sid, [ka, kb],
                )
                continue
            x_gap = max(b[0] - a[2], a[0] - b[2])
            y_gap = max(b[1] - a[3], a[1] - b[3])
            side_by_side = min(a[3], b[3]) - max(a[1], b[1]) > TOL
            stacked = min(a[2], b[2]) - max(a[0], b[0]) > TOL
            gap = x_gap if side_by_side else (y_gap if stacked else None)
            if gap is not None and gap < blade - TOL:
                report.by_kind(
                    rules.blade_width_mm.kind, "blade_gap",
                    f"Pieces {ka} and {kb} on slab {sid!r} are {gap:.2f} mm "
                    f"apart; the blade needs {blade:g} mm.",
                    sid, [ka, kb],
                )

    # -- cuts ----------------------------------------------------------------
    geoms = [_CutGeom(c, length, width) for c in sp.cuts]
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
        if g.a0 < -TOL or g.a1 > g.along_max + TOL:
            report.error("cuts_cover_pieces", f"Cut {c.order} runs off slab {sid!r}.", sid)
        hit = [k for k, box in boxes if _area_overlap(g.kerf(), box)]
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
        if c.stops_inside_slab == g.edge_to_edge:
            report.error(
                "edge_to_edge_claims",
                f"Cut {c.order} on slab {sid!r}: 'stops inside the slab' does "
                "not match the line.", sid,
            )
        if not g.edge_to_edge:
            stops_real += 1
        served = _pieces_along(g, boxes)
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

    _check_cover(sid, boxes, geoms, length, width, report)
    check_run_out(sid, boxes, geoms, rules, report)

    # -- offcuts -------------------------------------------------------------
    _check_offcuts(spec, sp, boxes, geoms, rules, trim, report)

    # -- slab figures --------------------------------------------------------
    if abs(sp.used_area_m2 - used_mm2 / 1e6) > 1e-4:
        report.error("figures", f"Slab {sid!r}: used area does not match the pieces.", sid)
    slab_area = length * width
    real_waste = 100.0 * (1.0 - used_mm2 / slab_area) if slab_area else 0.0
    if abs(sp.waste_pct - real_waste) > 0.02:
        report.error("figures", f"Slab {sid!r}: waste % does not match the pieces.", sid)
    if sp.shared_cuts != shared_real:
        report.error("figures", f"Slab {sid!r}: says {sp.shared_cuts} shared cuts, the lines show {shared_real}.", sid)
    if sp.cuts_stopping_inside != stops_real:
        report.error("figures", f"Slab {sid!r}: says {sp.cuts_stopping_inside} cuts stop inside the slab, the lines show {stops_real}.", sid)
    return len(geoms), shared_real, stops_real


def _check_piece(
    spec: SlabSpec, pp: PlacedPiece, k: str, want: PieceSpec,
    rules: CuttingRules, report: _Report,
) -> None:
    sid = spec.slab_id
    if want.slab_id is not None and want.slab_id != sid:
        report.error(
            "slab_assignment",
            f"Piece {k} belongs on slab {want.slab_id!r} but is placed on {sid!r}.",
            sid, [k],
        )
    same = (abs(pp.length_mm - want.length_mm) <= TOL
            and abs(pp.width_mm - want.width_mm) <= TOL)
    turned = (abs(pp.length_mm - want.width_mm) <= TOL
              and abs(pp.width_mm - want.length_mm) <= TOL)
    square = abs(want.length_mm - want.width_mm) <= TOL
    if not (same or turned):
        report.error(
            "sizes_unchanged",
            f"Piece {k} was asked for at {want.length_mm:g} x {want.width_mm:g} mm "
            f"but is {pp.length_mm:g} x {pp.width_mm:g} mm in the plan.",
            sid, [k],
        )
    elif not square:
        is_turned = turned and not same
        if is_turned != (pp.rotation_deg == 90):
            report.error(
                "sizes_unchanged",
                f"Piece {k}: the stated rotation ({pp.rotation_deg} degrees) does "
                "not match the way it lies on the slab.", sid, [k],
            )
        if is_turned and not (rules.allow_rotation_90.value and want.can_rotate):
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
        if want.outline and abs(_shoelace(pp.outline_mm) - _shoelace(want.outline)) > 1.0:
            report.error("sizes_unchanged", f"Piece {k}: its outline is not the one that was asked for.", sid, [k])
    elif want.outline:
        report.error("sizes_unchanged", f"Piece {k}: the requested outline is missing from the plan.", sid, [k])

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


def _pieces_along(g: _CutGeom, boxes: Sequence[tuple[str, Box]]) -> set[str]:
    """Pieces that have a side lying against this cut's blade band."""
    out: set[str] = set()
    for k, (x1, y1, x2, y2) in boxes:
        if g.horizontal:
            lo, hi, s0, s1 = y1, y2, x1, x2
        else:
            lo, hi, s0, s1 = x1, x2, y1, y2
        against = abs(hi - g.band_lo) <= TOL or abs(lo - g.band_hi) <= TOL
        if against and min(s1, g.a1) - max(s0, g.a0) > TOL:
            out.add(k)
    return out


def _check_cover(
    sid: str, boxes: Sequence[tuple[str, Box]], geoms: Sequence[_CutGeom],
    length: float, width: float, report: _Report,
) -> None:
    """Every piece side that is not on the slab edge needs a cut right
    along it, for its whole length."""
    for k, (x1, y1, x2, y2) in boxes:
        sides = []
        if x1 > TOL:
            sides.append(("left", False, x1, True, y1, y2))
        if x2 < length - TOL:
            sides.append(("right", False, x2, False, y1, y2))
        if y1 > TOL:
            sides.append(("bottom", True, y1, True, x1, x2))
        if y2 < width - TOL:
            sides.append(("top", True, y2, False, x1, x2))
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
                    f"Piece {k} on slab {sid!r}: its {name} side has no cut "
                    "along its whole length.", sid, [k],
                )


def _classify(length_mm: float, width_mm: float, ownership: str, rules: CuttingRules) -> str:
    longer, shorter = max(length_mm, width_mm), min(length_mm, width_mm)
    if ownership == "customer":
        return "return_to_customer" if shorter > rules.customer_offcut_min_mm.value else "discard"
    need_long, need_short = rules.company_offcut_min_mm.value
    return "keep_as_stock" if (longer > need_long and shorter > need_short) else "sample"


def _check_offcuts(
    spec: SlabSpec, sp: SlabPlan, boxes: Sequence[tuple[str, Box]],
    geoms: Sequence[_CutGeom], rules: CuttingRules, trim: float, report: _Report,
) -> None:
    sid = spec.slab_id
    taken: list[tuple[str, Box]] = [(f"piece {k}", b) for k, b in boxes]
    for g in geoms:
        if not g.valid:
            continue
        taken.append((f"cut {g.cut.order}", g.kerf()))
        for _, strip, _ in g.run_out_strips(rules.run_out_mm.value):
            taken.append((f"the blade run-out of cut {g.cut.order}", strip))
    off_boxes: list[Box] = []
    for n, o in enumerate(sp.offcuts, start=1):
        box = _box(o.x_mm, o.y_mm, o.length_mm, o.width_mm)
        if (box[0] < trim - TOL or box[1] < trim - TOL
                or box[2] > spec.length_mm - trim + TOL
                or box[3] > spec.width_mm - trim + TOL):
            report.error("offcuts", f"Offcut {n} on slab {sid!r} reaches outside the usable area.", sid)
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

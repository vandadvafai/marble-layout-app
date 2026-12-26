"""Cut-plan suggestions: several ways to cut a list of pieces from slabs.

Built on the same rectangular-split idea as ``build_cutting_plan`` (place
a piece in the corner of a free rectangle, split what is left into two
rectangles), extended with:

* the blade between neighbouring pieces, an edge trim and 90-degree
  rotation;
* both ways of splitting the leftover rectangle and several piece orders;
* slab pinning (a piece with a ``slab_id`` never leaves that slab);
* defects marked "avoid";
* the blade run-out rule — a rectangular split is NOT enough by itself,
  because a cut that stops at an earlier cut line still runs on into
  whatever lies beyond it. Every placement is tested for that.

Every option is verified by the independent checker
(``placement_engine.cutting.checker``) before it is returned.
"""

from __future__ import annotations

import math
from typing import Optional, Sequence

from placement_engine.cutting import checker
from placement_engine.cutting.cuts import (
    EPS,
    POLICIES,
    CutSeg,
    band_key,
    derive_cuts,
    piece_sides,
    placement_clear,
)
from placement_engine.cutting.offcuts import (
    REUSABLE,
    classify_offcut,
    leftover_rectangles,
    touches_any,
)
from placement_engine.cutting.plan_models import (
    Cut,
    DefectOut,
    OffcutOut,
    OptionFigures,
    PlacedPiece,
    PlanOption,
    SlabPlan,
    UnplacedPiece,
)
from placement_engine.cutting.plan_types import PieceSpec, SlabSpec, piece_key
from placement_engine.cutting.rules import CuttingRules

Rect = tuple[float, float, float, float]

OBJECTIVES = ("least_waste", "largest_offcut", "fewest_cuts")

# Free rectangles thinner than this are numerical dust, not stone.
_MIN_FREE_MM = 1.0
# How many ranked candidates to try per objective before giving up.
_MAX_CHECK_TRIES = 6

FLAG_INSIDE_CORNER = "inside_corner"
FLAG_HAND_FINISH = "hand_finish"
FLAG_WATERJET = "waterjet"

_ORDERS = {
    "area": lambda p: (-(p.length_mm * p.width_mm), -max(p.length_mm, p.width_mm)),
    "long_side": lambda p: (-max(p.length_mm, p.width_mm), -min(p.length_mm, p.width_mm)),
    "short_side": lambda p: (-min(p.length_mm, p.width_mm), -max(p.length_mm, p.width_mm)),
}
_SPLITS = ("auto", "h", "v")


# ---------------------------------------------------------------------------
# Planner state
# ---------------------------------------------------------------------------


class _SlabState:
    __slots__ = (
        "idx", "spec", "ux", "uy", "uw", "uh", "free", "placed", "rects",
        "sides", "lines", "avoid",
    )

    def __init__(self, idx: int, spec: SlabSpec, trim: float) -> None:
        self.idx = idx
        self.spec = spec
        self.ux = trim
        self.uy = trim
        self.uw = spec.length_mm - 2.0 * trim
        self.uh = spec.width_mm - 2.0 * trim
        self.free: list[Rect] = (
            [(self.ux, self.uy, self.uw, self.uh)]
            if self.uw > 0 and self.uh > 0 else []
        )
        # (piece index, x, y, w, h, rotation)
        self.placed: list[tuple[int, float, float, float, float, int]] = []
        self.rects: list[Rect] = []
        self.sides: list[list[tuple[str, float, float, float]]] = []
        self.lines: set[tuple[str, float]] = set()
        self.avoid: list[Rect] = [
            (d.x, d.y, d.w, d.h) for d in spec.defects if d.action == "avoid"
        ]


def _orientations(p: PieceSpec, rules: CuttingRules) -> list[tuple[float, float, int]]:
    out = [(p.length_mm, p.width_mm, 0)]
    if (rules.allow_rotation_90.value and p.can_rotate
            and abs(p.length_mm - p.width_mm) > EPS):
        out.append((p.width_mm, p.length_mm, 90))
    return out


def _best_candidate(
    states: Sequence[_SlabState],
    orients: Sequence[tuple[float, float, int]],
    rules: CuttingRules,
    spacing: float,
    offsets: bool,
    fresh: bool,
):
    """Best placement that passes every hard rule, or ``None``.

    ``offsets=False`` tries only the corner of each free rectangle.
    ``offsets=True`` also tries positions pushed clear of a neighbour by
    the blade run-out, or pushed past an "avoid" defect.
    """
    blade = rules.blade
    run_out = rules.run_out
    cands = []
    for st in states:
        length, width = st.spec.length_mm, st.spec.width_mm
        for fi, (fx, fy, fw, fh) in enumerate(st.free):
            for pw, ph, rot in orients:
                if pw > fw + EPS or ph > fh + EPS:
                    continue
                if offsets:
                    xs = {fx}
                    ys = {fy}
                    if run_out > spacing:
                        if fx > st.ux + EPS:
                            xs.add(fx - spacing + run_out)
                        if fy > st.uy + EPS:
                            ys.add(fy - spacing + run_out)
                    for dx, dy, dw, dh in st.avoid:
                        if fx < dx + dw < fx + fw:
                            xs.add(dx + dw)
                        if fy < dy + dh < fy + fh:
                            ys.add(dy + dh)
                    positions = [
                        (x, y) for x in sorted(xs) for y in sorted(ys)
                        if not (x == fx and y == fy)
                    ]
                else:
                    positions = [(fx, fy)]
                for x, y in positions:
                    if x + pw > fx + fw + EPS or y + ph > fy + fh + EPS:
                        continue
                    sides = piece_sides((x, y, pw, ph), length, width, blade)
                    aligned = (4 - len(sides)) + sum(
                        1 for o, lo, _, _ in sides if band_key(o, lo) in st.lines
                    )
                    n_off = (1 if x != fx else 0) + (1 if y != fy else 0)
                    key = (
                        (st.spec.length_mm * st.spec.width_mm) if fresh else 0.0,
                        n_off,
                        -aligned,
                        # Stone has a direction: do not turn a piece
                        # unless turning is what makes it line up or fit.
                        rot,
                        round(min(fw - (x - fx) - pw, fh - (y - fy) - ph), 3),
                        round(fw * fh, 3),
                        st.idx, y, x,
                    )
                    cands.append((key, st, fi, x, y, pw, ph, rot, sides))
    cands.sort(key=lambda c: c[0])
    for key, st, fi, x, y, pw, ph, rot, sides in cands:
        rect = (x, y, pw, ph)
        if st.avoid and touches_any(rect, st.avoid):
            continue
        if not placement_clear(rect, sides, st.rects, st.sides, blade, run_out):
            continue
        return st, fi, x, y, pw, ph, rot, sides
    return None


def _commit(
    st: _SlabState, fi: int, pi: int, x: float, y: float, pw: float, ph: float,
    rot: int, sides, split: str, spacing: float,
) -> None:
    fx, fy, fw, fh = st.free.pop(fi)
    # The footprint runs from the free rectangle's corner to the far
    # corner of the piece (an offset strip, if any, is lost with it).
    foot_w = (x - fx) + pw
    foot_h = (y - fy) + ph
    right_w = fw - foot_w - spacing
    top_h = fh - foot_h - spacing
    opt_h = [
        (fx + foot_w + spacing, fy, right_w, foot_h),
        (fx, fy + foot_h + spacing, fw, top_h),
    ]
    opt_v = [
        (fx + foot_w + spacing, fy, right_w, fh),
        (fx, fy + foot_h + spacing, foot_w, top_h),
    ]
    if split == "h":
        chosen = opt_h
    elif split == "v":
        chosen = opt_v
    else:
        big_h = max((w * h for _, _, w, h in opt_h if w > 0 and h > 0), default=0.0)
        big_v = max((w * h for _, _, w, h in opt_v if w > 0 and h > 0), default=0.0)
        chosen = opt_h if big_h >= big_v else opt_v
    st.free.extend(
        r for r in chosen if r[2] >= _MIN_FREE_MM and r[3] >= _MIN_FREE_MM
    )
    st.placed.append((pi, x, y, pw, ph, rot))
    st.rects.append((x, y, pw, ph))
    st.sides.append(sides)
    for o, lo, _, _ in sides:
        st.lines.add(band_key(o, lo))


def _fits_empty(
    spec: SlabSpec, orients, rules: CuttingRules, spacing: float,
) -> bool:
    st = _SlabState(0, spec, rules.trim)
    return (
        _best_candidate([st], orients, rules, spacing, False, False) is not None
        or _best_candidate([st], orients, rules, spacing, True, False) is not None
    )


def _reason(
    p: PieceSpec, targets: Sequence[_SlabState], orients, rules: CuttingRules,
    spacing: float, pieces: Sequence[PieceSpec],
) -> str:
    size = f"{p.length_mm:g} x {p.width_mm:g} mm"
    pinned = p.slab_id is not None

    def fits_dims(st: _SlabState) -> bool:
        return any(pw <= st.uw + EPS and ph <= st.uh + EPS for pw, ph, _ in orients)

    big_enough = [st for st in targets if fits_dims(st)]
    if not big_enough:
        extra = ""
        if len(orients) == 1 and any(
            p.width_mm <= st.uw + EPS and p.length_mm <= st.uh + EPS for st in targets
        ):
            extra = " It would fit turned 90 degrees, but rotation is not allowed for it."
        if pinned:
            st = targets[0]
            return (
                f"The piece ({size}) is larger than slab {st.spec.slab_id!r}, "
                f"whose usable area is {st.uw:g} x {st.uh:g} mm.{extra}"
            )
        biggest = max(targets, key=lambda st: (st.uw * st.uh, -st.idx))
        return (
            f"The piece ({size}) is larger than every slab in the request "
            f"(the largest usable area is {biggest.uw:g} x {biggest.uh:g} mm, "
            f"slab {biggest.spec.slab_id!r}).{extra}"
        )

    takes_it_empty = [
        st for st in big_enough if _fits_empty(st.spec, orients, rules, spacing)
    ]
    if not takes_it_empty:
        where = (
            f"slab {targets[0].spec.slab_id!r}" if pinned
            else "any slab that is big enough"
        )
        return (
            f"The piece ({size}) cannot be placed on {where} without "
            "touching a defect marked 'avoid'."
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
            f"({others}) while keeping the blade and its {rules.run_out:g} mm "
            "run-out clear of every piece."
        )
    return (
        f"There is no room left for the piece ({size}) on any slab in the "
        f"request while keeping the blade and its {rules.run_out:g} mm "
        "run-out clear of every piece."
    )


def _run_variant(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    plannable: Sequence[int],
    rules: CuttingRules,
    spacing: float,
    order: str,
    split: str,
):
    states = [_SlabState(i, s, rules.trim) for i, s in enumerate(slabs)]
    by_id = {st.spec.slab_id: st for st in states}
    order_key = _ORDERS[order]
    ordered = sorted(
        plannable,
        key=lambda pi: (
            0 if pieces[pi].slab_id is not None else 1,
            order_key(pieces[pi]),
            pieces[pi].code, pieces[pi].instance,
        ),
    )
    unplaced: list[tuple[int, str]] = []
    for pi in ordered:
        p = pieces[pi]
        targets = [by_id[p.slab_id]] if p.slab_id is not None else states
        orients = _orientations(p, rules)
        used = [st for st in targets if st.placed]
        fresh = [st for st in targets if not st.placed]
        found = None
        for group, offsets, is_fresh in (
            (used, False, False), (used, True, False),
            (fresh, False, True), (fresh, True, True),
        ):
            if not group:
                continue
            found = _best_candidate(group, orients, rules, spacing, offsets, is_fresh)
            if found is not None:
                break
        if found is None:
            unplaced.append(
                (pi, _reason(p, targets, orients, rules, spacing, pieces))
            )
            continue
        st, fi, x, y, pw, ph, rot, sides = found
        _commit(st, fi, pi, x, y, pw, ph, rot, sides, split, spacing)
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
    """Flags and warnings for a piece that is not a plain rectangle."""
    flags: list[str] = []
    warnings: list[str] = []
    if p.outline is None and not p.has_curved_edges:
        return flags, warnings
    pts = list(p.outline or ())
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    n = len(pts)
    curved = p.has_curved_edges
    inside_90 = 0
    inside_other = 0
    if n >= 4:
        signed = sum(
            pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1]
            for i in range(n)
        )
        gentle_run = 0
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
                if gentle_run >= 3:
                    curved = True
            else:
                gentle_run = 0
            if cross * signed < -EPS and turn > 1.0:
                if abs(turn - 90.0) <= 1.0:
                    inside_90 += 1
                else:
                    inside_other += 1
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
    if p.outline is not None:
        warnings.append(
            "Nested by its bounding rectangle. The real outline is kept, but "
            "it was NOT checked for manufacturability."
        )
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
    minimum = rules.min_piece_width_by_material_mm.value.get(slab.material)
    if minimum is None:
        return out
    if narrow < minimum - EPS:
        out.append(
            f"Width {narrow:g} mm is under the minimum {minimum:g} mm for "
            f"{slab.material}."
        )
        return out
    long_limit = rules.long_piece_length_mm.value
    margin = rules.long_piece_margin_mm.value
    if (long_limit is not None and margin is not None
            and longest > long_limit and narrow - minimum <= margin + EPS):
        out.append(
            f"Long narrow piece ({longest:g} x {narrow:g} mm, minimum width "
            f"for {slab.material} is {minimum:g} mm): may break. "
            "(Placeholder rule.)"
        )
    return out


def place_outline(
    p: PieceSpec, x: float, y: float, rot: int,
) -> Optional[list[tuple[float, float]]]:
    """The piece's real outline in slab coordinates. Rotation is 90
    degrees anticlockwise."""
    if p.outline is None:
        return None
    if rot == 90:
        return [(round(x + p.width_mm - py, 3), round(y + px, 3)) for px, py in p.outline]
    return [(round(x + px, 3), round(y + py, 3)) for px, py in p.outline]


# ---------------------------------------------------------------------------
# Turning a layout into a full slab plan
# ---------------------------------------------------------------------------


def cut_models(cuts: Sequence[CutSeg], labels: Sequence[str]) -> list[Cut]:
    out: list[Cut] = []
    for n, c in enumerate(cuts, start=1):
        centre = round(c.centre, 3)
        if c.orient == "h":
            start, end = (round(c.start, 3), centre), (round(c.end, 3), centre)
        else:
            start, end = (centre, round(c.start, 3)), (centre, round(c.end, 3))
        out.append(Cut(
            order=n,
            orientation="horizontal" if c.orient == "h" else "vertical",
            start_mm=start, end_mm=end,
            length_mm=round(c.length, 3),
            blade_width_mm=c.blade,
            edge_to_edge=c.edge_to_edge,
            stops_inside_slab=not c.edge_to_edge,
            shared=c.shared,
            serves=[labels[i] for i in c.serves],
        ))
    return out


def offcut_models(
    spec: SlabSpec, rects: Sequence[Rect], cuts: Sequence[CutSeg],
    rules: CuttingRules,
) -> list[OffcutOut]:
    trim = rules.trim
    usable = (trim, trim, spec.length_mm - 2 * trim, spec.width_mm - 2 * trim)
    obstacles: list[Rect] = list(rects)
    obstacles.extend(c.kerf_rect() for c in cuts)
    for c in cuts:
        obstacles.extend(c.run_out_rects(rules.run_out))
    defects = [(d.x, d.y, d.w, d.h) for d in spec.defects]
    out: list[OffcutOut] = []
    for x, y, w, h in leftover_rectangles(
        usable, obstacles, rules.min_offcut_listed_mm.value,
    ):
        out.append(OffcutOut(
            x_mm=round(x, 3), y_mm=round(y, 3),
            length_mm=round(w, 3), width_mm=round(h, 3),
            area_m2=round(w * h / 1e6, 6),
            classification=classify_offcut(w, h, spec.ownership, rules),
            contains_defect=touches_any((x, y, w, h), defects),
        ))
    return out


def build_slab_plan(
    spec: SlabSpec,
    placed: Sequence[tuple[PieceSpec, float, float, float, float, int]],
    rules: CuttingRules,
    policy: str,
) -> tuple[Optional[SlabPlan], list[str]]:
    """Full plan for one slab from ``(piece, x, y, w, h, rotation)``
    placements. Returns ``(None, problems)`` if the layout cannot be cut."""
    rects = [(x, y, w, h) for _, x, y, w, h, _ in placed]
    max_len = (
        rules.max_cut_length_mm.value
        if rules.max_cut_length_mm.kind == "never_break" else None
    )
    cuts, problems = derive_cuts(
        spec.length_mm, spec.width_mm, rects, rules.blade, rules.run_out,
        policy, max_len,
    )
    if problems:
        labels = [p.key for p, *_ in placed]
        return None, [
            _name_pieces(msg, labels) for msg in problems
        ]
    labels = [p.key for p, *_ in placed]
    pieces_out: list[PlacedPiece] = []
    used_mm2 = 0.0
    for p, x, y, w, h, rot in placed:
        flags, warnings = outline_flags(p, rules)
        warnings = warnings + material_warnings(p, spec, rules)
        used_mm2 += polygon_area(p.outline) if p.outline else p.length_mm * p.width_mm
        pieces_out.append(PlacedPiece(
            code=p.code, instance=p.instance,
            x_mm=round(x, 3), y_mm=round(y, 3),
            length_mm=round(w, 3), width_mm=round(h, 3),
            rotation_deg=rot,
            outline_mm=place_outline(p, x, y, rot),
            flags=flags, warnings=warnings,
        ))
    cut_out = cut_models(cuts, labels)
    slab_area = spec.length_mm * spec.width_mm
    slab_warnings: list[str] = []
    show = [(d.x, d.y, d.w, d.h, d.defect_id) for d in spec.defects if d.action == "show"]
    for p, x, y, w, h, _ in placed:
        for dx, dy, dw, dh, did in show:
            if touches_any((x, y, w, h), [(dx, dy, dw, dh)]):
                slab_warnings.append(
                    f"Piece {p.key} lies over defect {did!r} (marked 'show')."
                )
    return SlabPlan(
        slab_id=spec.slab_id, serial=spec.serial,
        length_mm=spec.length_mm, width_mm=spec.width_mm,
        ownership=spec.ownership, material=spec.material,
        pieces=pieces_out, cuts=cut_out,
        offcuts=offcut_models(spec, rects, cuts, rules),
        defects=[
            DefectOut(
                id=d.defect_id, type=d.type, action=d.action,
                x_mm=round(d.x, 3), y_mm=round(d.y, 3),
                length_mm=round(d.w, 3), width_mm=round(d.h, 3),
            )
            for d in spec.defects
        ],
        used_area_m2=round(used_mm2 / 1e6, 6),
        waste_pct=round(100.0 * (1.0 - used_mm2 / slab_area), 2) if slab_area else 0.0,
        shared_cuts=sum(1 for c in cuts if c.shared),
        cuts_stopping_inside=sum(1 for c in cuts if not c.edge_to_edge),
        warnings=slab_warnings,
    ), []


def _name_pieces(message: str, labels: Sequence[str]) -> str:
    for i in sorted(range(len(labels)), reverse=True):
        message = message.replace(f"piece #{i}", f"piece {labels[i]}")
    return message


def option_figures(slabs: Sequence[SlabPlan], unplaced_count: int) -> OptionFigures:
    slab_area = sum(s.length_mm * s.width_mm for s in slabs) / 1e6
    used = sum(s.used_area_m2 for s in slabs)
    reusable = sum(
        o.area_m2 for s in slabs for o in s.offcuts if o.classification in REUSABLE
    )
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
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def _prescreen(
    slabs: Sequence[SlabSpec], pieces: Sequence[PieceSpec], rules: CuttingRules,
) -> tuple[list[int], list[tuple[int, str]]]:
    """Pieces that can never be planned, whatever the layout."""
    slab_ids = {s.slab_id for s in slabs}
    plannable: list[int] = []
    rejected: list[tuple[int, str]] = []
    min_side = rules.min_piece_side_mm
    max_cut = rules.max_cut_length_mm
    for i, p in enumerate(pieces):
        if p.slab_id is not None and p.slab_id not in slab_ids:
            rejected.append((i, (
                f"The piece asks for slab {p.slab_id!r}, which is not in this "
                "request. It was not moved to another slab."
            )))
        elif (min_side.value is not None and min_side.kind == "never_break"
                and min(p.length_mm, p.width_mm) < min_side.value - EPS):
            rejected.append((i, (
                f"Its narrowest side ({min(p.length_mm, p.width_mm):g} mm) is "
                f"under the minimum piece side of {min_side.value:g} mm."
            )))
        elif (max_cut.value is not None and max_cut.kind == "never_break"
                and max(p.length_mm, p.width_mm) > max_cut.value + EPS):
            rejected.append((i, (
                f"Its longest side ({max(p.length_mm, p.width_mm):g} mm) is "
                f"over the maximum cut length of {max_cut.value:g} mm."
            )))
        else:
            plannable.append(i)
    return plannable, rejected


def suggest_cut_plans(
    slabs: Sequence[SlabSpec],
    pieces: Sequence[PieceSpec],
    rules: Optional[CuttingRules] = None,
    *,
    max_options: int = 3,
    piece_spacing_mm: Optional[float] = None,
) -> list[PlanOption]:
    """Return up to three different, checked cut-plan options.

    ``piece_spacing_mm`` is only for the legacy upload flow, which keeps
    its own fixed spacing between pieces; it is never smaller than the
    blade. New callers leave it out: neighbouring pieces are then
    separated by the blade alone.
    """
    rules = rules or CuttingRules()
    spacing = max(rules.blade, piece_spacing_mm or 0.0)
    plannable, rejected = _prescreen(slabs, pieces, rules)

    slab_cache: dict[tuple, tuple[Optional[SlabPlan], list[str]]] = {}
    candidates: list[dict] = []
    seen_layouts: set[tuple] = set()
    n = 0
    for order in _ORDERS:
        for split in _SPLITS:
            states, unplaced = _run_variant(
                slabs, pieces, plannable, rules, spacing, order, split,
            )
            layout_sig = tuple(
                (st.idx, tuple(sorted(st.placed))) for st in states if st.placed
            )
            if layout_sig in seen_layouts:
                continue
            seen_layouts.add(layout_sig)
            for policy in POLICIES:
                plans: list[SlabPlan] = []
                ok = True
                for st in states:
                    if not st.placed:
                        continue
                    key = (st.idx, tuple(sorted(st.placed)), policy)
                    if key not in slab_cache:
                        slab_cache[key] = build_slab_plan(
                            st.spec,
                            [(pieces[pi], x, y, w, h, rot)
                             for pi, x, y, w, h, rot in sorted(st.placed)],
                            rules, policy,
                        )
                    plan, problems = slab_cache[key]
                    if plan is None:
                        ok = False
                        break
                    plans.append(plan)
                if not ok:
                    continue
                all_unplaced = sorted(rejected + unplaced)
                figures = option_figures(plans, len(all_unplaced))
                candidates.append({
                    "n": n, "plans": plans, "unplaced": all_unplaced,
                    "figures": figures,
                    "unused": [st.spec.slab_id for st in states if not st.placed],
                    "sig": (layout_sig, tuple(
                        (c.orientation, c.start_mm, c.end_mm)
                        for s in plans for c in s.cuts
                    )),
                })
                n += 1

    keys = {
        "least_waste": lambda c: (
            c["figures"].pieces_not_placed, c["figures"].scrap_area_m2,
            c["figures"].cuts_stopping_inside, c["figures"].cuts,
            -c["figures"].shared_cuts, c["n"],
        ),
        "largest_offcut": lambda c: (
            c["figures"].pieces_not_placed, -c["figures"].largest_offcut_m2,
            c["figures"].scrap_area_m2, c["figures"].cuts_stopping_inside, c["n"],
        ),
        "fewest_cuts": lambda c: (
            c["figures"].pieces_not_placed, c["figures"].cuts,
            c["figures"].cuts_stopping_inside, -c["figures"].shared_cuts,
            c["figures"].scrap_area_m2, c["n"],
        ),
    }

    options: list[PlanOption] = []
    by_sig: dict[tuple, PlanOption] = {}
    checked: dict[int, PlanOption] = {}
    for objective in OBJECTIVES[:max(1, min(max_options, len(OBJECTIVES)))]:
        for cand in sorted(candidates, key=keys[objective])[:_MAX_CHECK_TRIES]:
            if cand["n"] not in checked:
                option = PlanOption(
                    objective=objective,
                    figures=cand["figures"],
                    slabs=cand["plans"],
                    unplaced=[
                        _unplaced_model(pieces[pi], reason)
                        for pi, reason in cand["unplaced"]
                    ],
                    unused_slab_ids=cand["unused"],
                )
                option.check = checker.check_plan(slabs, pieces, rules, option)
                checked[cand["n"]] = option
            option = checked[cand["n"]]
            if not option.check.passed:
                continue
            if cand["sig"] in by_sig:
                first = by_sig[cand["sig"]]
                if objective != first.objective and objective not in first.also_best_for:
                    first.also_best_for.append(objective)
            else:
                option = option.model_copy(update={"objective": objective})
                by_sig[cand["sig"]] = option
                options.append(option)
            break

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
        option.check = checker.check_plan(slabs, pieces, rules, option)
        options.append(option)
    return options


def _unplaced_model(p: PieceSpec, reason: str) -> UnplacedPiece:
    return UnplacedPiece(
        code=p.code, instance=p.instance,
        length_mm=p.length_mm, width_mm=p.width_mm,
        slab_id=p.slab_id, reason=reason,
    )

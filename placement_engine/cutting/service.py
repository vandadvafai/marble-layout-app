"""Stateless cut-plan service: request in, response out.

Nothing here reads or writes a session, a file, an Excel sheet or the
"active inventory". Every call builds its own objects from the request
and throws them away afterwards, so two requests at once cannot affect
each other.
"""

from __future__ import annotations

import io
import re
import zipfile
from typing import Any, Optional, Sequence

from pydantic import ValidationError

from placement_engine.config import ENGINE_VERSION
from placement_engine.cutting import checker
from placement_engine.cutting.cuts import POLICY_THROUGH
from placement_engine.cutting.plan_export import export_files, safe_name
from placement_engine.cutting.plan_models import (
    CheckIssue,
    CheckReport,
    CutPlanCheckRequest,
    CutPlanCheckResponse,
    CutPlanDxfRequest,
    CutPlanRequest,
    CutPlanResponse,
    MovedPiece,
    PlanOption,
    SlabPlan,
)
from placement_engine.cutting.plan_types import Job, piece_key
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.shapes import (
    cover_rects,
    footprint,
    placed_outline,
    polygon_of,
)
from placement_engine.cutting.spread import spread_for_blade
from placement_engine.cutting.suggest import (
    PatternNotSupported,
    Ways,
    _SlabGeo,
    build_slab_plan,
    option_figures,
    option_marks,
    suggest_cut_plans,
)
from placement_engine.cutting.units import job_from_request

NOTES = [
    "Every option is a suggestion: approved is always false. The engine "
    "never approves a plan.",
    "Positions are the bottom-left corner of each piece, in mm from the "
    "slab's bottom-left corner; x runs along the slab length.",
    "Neighbouring pieces are separated by the blade only: no joint and no "
    "extra gap.",
    "A piece with an outline is kept to that outline and cut from the DXF, "
    "unless cut_whole is true: then its full rectangle is sawn out and the "
    "outline is shaped later. Outlines are not checked for manufacturability.",
    "The blade run-out is a hard rule: no plan with a clash is offered. "
    "Set the kind of run_out_mm to 'prefer' to count clashes as warnings.",
    "The cut order is a suggestion: the operator may change it or skip a "
    "line. Only the stops are fixed: what is planned after a STOP must not "
    "be cut before the piece has been lifted.",
    "A plan with lifting is only offered when "
    "pieces_can_be_moved_between_cuts is true, and when it places more "
    "pieces or saves a slab. Its stops are in lifting_steps.",
    "Each stop says how the piece is moved: with the machine vacuum, or by "
    "hand when it is finished, small and light enough. An unfinished part is "
    "only ever moved with the machine vacuum. vacuum_reason says what to "
    "check first.",
    "In a two-stage plan the saw makes its cuts first, without lifting. The "
    "sides in hand_cuts are finished by hand afterwards; the extra stone "
    "beside them is waste.",
    "For a cut over cut_length_max_mm the stone is moved with the hand "
    "vacuum and its position is lost: line up the cut again. match_vein: "
    "also match the vein with the neighbouring piece.",
    "A piece may reach up to outside_usable_free_mm past the usable "
    "rectangle on each side without approval. Anything marked "
    "needs_approval is offered only when it saves a slab or places a piece "
    "that would not fit otherwise.",
    "Cut start and end points are the centre line of the blade.",
]


class CutPlanInputError(ValueError):
    """The request is not usable (bad rules, duplicate slab ids, ...)."""


class ExportRefused(ValueError):
    """The plan did not pass the independent check, so nothing is exported."""

    def __init__(self, message: str, report: CheckReport) -> None:
        super().__init__(message)
        self.report = report


def _rules(overrides: dict[str, Any]) -> CuttingRules:
    try:
        return CuttingRules().with_overrides(overrides)
    except (ValidationError, ValueError) as exc:
        raise CutPlanInputError(f"cutting rules: {exc}") from exc


def _job(slabs, pieces, rules: CuttingRules, pattern: str) -> Job:
    if pattern == "bookmatch":
        raise CutPlanInputError(
            "Pattern 'bookmatch' is not supported yet. Use 'random', 'fixed' "
            "or 'vein_matched'."
        )
    try:
        return job_from_request(slabs, pieces, rules.trim, pattern)
    except ValueError as exc:
        raise CutPlanInputError(str(exc)) from exc


def plan(request: CutPlanRequest) -> CutPlanResponse:
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces, rules, request.pattern)
    try:
        options = suggest_cut_plans(
            job.slabs, job.pieces, rules, max_options=request.max_options,
            pattern=job.pattern,
        )
    except PatternNotSupported as exc:
        raise CutPlanInputError(str(exc)) from exc
    return CutPlanResponse(
        engine_version=ENGINE_VERSION,
        approved=False,
        pattern=job.pattern,
        options=options,
        rules_used=rules,
        unconfirmed_rules=rules.unconfirmed(),
        rules_not_checked=rules.not_checked(),
        warnings=job.warnings,
        notes=NOTES,
    )


def _normalise_plan(job: Job, raw: dict[str, Any], rules: CuttingRules) -> dict[str, Any]:
    """Fill in what a plan drawn by hand leaves out, from the request:
    slab sizes, piece instance numbers, piece sizes (from the requested
    size and the rotation), outlines and flags. Nothing that is given is
    changed."""
    data = dict(raw)
    slab_by_id = {s.slab_id: s for s in job.slabs}
    by_code: dict[str, list] = {}
    for p in job.pieces:
        by_code.setdefault(p.code, []).append(p)
    taken: set[str] = set()
    slabs_in = [dict(sp) for sp in data.get("slabs") or [] if isinstance(sp, dict)]
    for sp in slabs_in:
        for pp in sp.get("pieces") or []:
            if isinstance(pp, dict) and "instance" in pp and "code" in pp:
                taken.add(piece_key(str(pp["code"]), pp["instance"]))
    for up in data.get("unplaced") or []:
        if isinstance(up, dict) and "instance" in up and "code" in up:
            taken.add(piece_key(str(up["code"]), up["instance"]))
    for sp in slabs_in:
        spec = slab_by_id.get(sp.get("slab_id"))
        if spec is not None:
            sp.setdefault("length_mm", spec.length_mm)
            sp.setdefault("width_mm", spec.width_mm)
            for name in ("serial", "ownership", "material", "dense", "status",
                         "slab_group", "plus_mark", "size_confirmed"):
                sp.setdefault(name, getattr(spec, name))
            sp.setdefault("thickness_mm", spec.thickness_mm)
            sp.setdefault("vacuum_ok", rules.vacuum_for(spec.vacuum_ok, spec.finish))
            sp.setdefault("needs_approval", not spec.size_confirmed)
            if spec.outline:
                sp.setdefault("stone_outline_mm", [list(pt) for pt in spec.outline])
        pieces_out = []
        for pp in sp.get("pieces") or []:
            if not isinstance(pp, dict):
                pieces_out.append(pp)
                continue
            pp = dict(pp)
            code = pp.get("code")
            if "instance" not in pp and code in by_code:
                options = [
                    p for p in by_code[code] if piece_key(p.code, p.instance) not in taken
                ]
                # A piece meant for this slab first.
                options.sort(key=lambda p: (p.slab_id != sp.get("slab_id"), p.instance))
                if options:
                    pp["instance"] = options[0].instance
                    taken.add(piece_key(code, options[0].instance))
            want = next(
                (p for p in by_code.get(code, []) if p.instance == pp.get("instance")),
                None,
            )
            if want is not None:
                rot = int(pp.get("rotation_deg", 0) or 0)
                if rot in (0, 90, 180, 270):
                    w, h = footprint(want, rot)
                    pp.setdefault("length_mm", w)
                    pp.setdefault("width_mm", h)
                    if (want.outline and "outline_mm" not in pp
                            and "x_mm" in pp and "y_mm" in pp):
                        pp["outline_mm"] = placed_outline(
                            want, float(pp["x_mm"]), float(pp["y_mm"]), rot,
                        )
                pp.setdefault("cut_whole", want.cut_whole)
                pp.setdefault("vein_locked", want.vein_locked)
            pieces_out.append(pp)
        sp["pieces"] = pieces_out
    data["slabs"] = slabs_in
    return data


def _parse_plan(job: Job, raw: dict[str, Any], rules: CuttingRules) -> PlanOption:
    data = _normalise_plan(job, raw, rules)
    data.setdefault("objective", "least_waste")
    # The engine never approves a plan, and never passes an approval on.
    data["approved"] = False
    try:
        return PlanOption.model_validate(data)
    except ValidationError as exc:
        raise CutPlanInputError(f"plan: {exc}") from exc


def _spread(
    job: Job, rules: CuttingRules, option: PlanOption,
) -> tuple[PlanOption, list[MovedPiece], list[CheckIssue], set[str]]:
    """Plans drawn by hand have pieces touching. Pieces drawn 0 to one
    blade apart share one cut: move them apart by the blade width where
    there is room, and say how far each one moved."""
    slab_by_id = {s.slab_id: s for s in job.slabs}
    piece_by_key = {p.key: p for p in job.pieces}
    moved: list[MovedPiece] = []
    issues: list[CheckIssue] = []
    touched: set[str] = set()
    slabs_out: list[SlabPlan] = []
    for sp in option.slabs:
        spec = slab_by_id.get(sp.slab_id)
        if spec is None or len(sp.pieces) < 2:
            slabs_out.append(sp)
            continue
        items = []
        for pp in sp.pieces:
            k = piece_key(pp.code, pp.instance)
            want = piece_by_key.get(k)
            whole = want.cut_whole if want is not None else pp.cut_whole
            rects = [(pp.x_mm, pp.y_mm, pp.length_mm, pp.width_mm)]
            if pp.outline_mm and not whole:
                poly = polygon_of(pp.outline_mm)
                if poly is not None:
                    rects = cover_rects(poly) or rects
            items.append((k, rects))
        geo = _SlabGeo(spec, rules)
        result = spread_for_blade(
            items, rules.blade,
            geo.stone.bounds if geo.stone is not None else geo.free_zone,
        )
        for group in result.no_room:
            issues.append(CheckIssue(
                rule="blade_gap", slab_id=sp.slab_id, pieces=group["pieces"],
                message=(
                    f"Slab {sp.slab_id!r}: {len(group['pieces'])} piece(s) were "
                    "drawn closer than the blade and there is no room to move "
                    f"them apart along the slab {group['along']}: "
                    f"{group['needed_mm']:g} mm more is needed."
                ),
            ))
        if not result.moves:
            slabs_out.append(sp)
            continue
        touched.add(sp.slab_id)
        pieces_out = []
        for pp in sp.pieces:
            k = piece_key(pp.code, pp.instance)
            dx, dy = result.moves.get(k, (0.0, 0.0))
            if not dx and not dy:
                pieces_out.append(pp)
                continue
            before = pp.moved_mm or (0.0, 0.0)
            pieces_out.append(pp.model_copy(update={
                "x_mm": round(pp.x_mm + dx, 3), "y_mm": round(pp.y_mm + dy, 3),
                "outline_mm": (
                    [(round(a + dx, 3), round(b + dy, 3)) for a, b in pp.outline_mm]
                    if pp.outline_mm else None
                ),
                "moved_mm": (round(before[0] + dx, 3), round(before[1] + dy, 3)),
            }))
            moved.append(MovedPiece(
                slab_id=sp.slab_id, code=pp.code, instance=pp.instance,
                dx_mm=dx, dy_mm=dy,
            ))
        slabs_out.append(sp.model_copy(update={"pieces": pieces_out}))
    if not touched:
        return option, moved, issues, touched
    return option.model_copy(update={"slabs": slabs_out}), moved, issues, touched


_PROBLEM_KINDS = (
    ("closer than the blade", "blade_gap",
     "piece side(s) have a neighbour closer than the blade width"),
    ("run into another piece", "run_out_clear",
     "cut(s) would run into a piece within the blade run-out"),
    ("maximum cut length", "cut_length",
     "cut(s) would be longer than the maximum cut length"),
)


def _recompute(
    job: Job, rules: CuttingRules, option: PlanOption, force: bool,
    touched: Sequence[str] = (),
) -> tuple[PlanOption, set[str], list[CheckIssue]]:
    """Work out cuts, offcuts and figures from the piece positions, for
    slabs that arrive without cuts, slabs whose pieces were moved apart
    for the blade, or all slabs when ``force``. A slab that cannot be cut
    as laid out is reported ONCE per kind of problem."""
    slab_by_id = {s.slab_id: s for s in job.slabs}
    piece_by_key = {p.key: p for p in job.pieces}
    derived: set[str] = set()
    issues: list[CheckIssue] = []
    slabs_out: list[SlabPlan] = []
    for sp in option.slabs:
        spec = slab_by_id.get(sp.slab_id)
        known = all(piece_key(p.code, p.instance) in piece_by_key for p in sp.pieces)
        wanted = force or not sp.cuts or sp.slab_id in touched
        if spec is None or not known or not sp.pieces or not wanted:
            slabs_out.append(sp)
            continue
        placed = [
            (piece_by_key[piece_key(p.code, p.instance)],
             p.x_mm, p.y_mm, p.length_mm, p.width_mm, p.rotation_deg)
            for p in sp.pieces
        ]
        moves = {
            piece_key(p.code, p.instance): p.moved_mm for p in sp.pieces if p.moved_mm
        }
        rebuilt, problems = build_slab_plan(
            spec, placed, rules, POLICY_THROUGH, moves=moves, allow_partial=True,
            ways=Ways(
                lift=rules.may_move, by_hand=sp.two_stage or bool(sp.hand_cuts),
                # A plan made without the vacuum stays one.
                unsure=not sp.lifting_steps or any(
                    q.how == "machine_vacuum" for st in sp.lifting_steps for q in st.lifted),
            ),
        )
        derived.add(sp.slab_id)
        for needle, rule, words in _PROBLEM_KINDS:
            hits = [msg for msg in problems if needle in msg]
            if not hits:
                continue
            names: list[str] = []
            for msg in hits:
                m = re.search(r"piece (.+?) (?:has a neighbour|would run|needs a)", msg)
                if m and m.group(1) not in names:
                    names.append(m.group(1))
            issues.append(CheckIssue(
                rule=rule, slab_id=sp.slab_id, pieces=names,
                message=(
                    f"Slab {sp.slab_id!r} cannot be fully cut as laid out: "
                    f"{len(hits)} {words}."
                ),
            ))
        slabs_out.append(rebuilt)
    if not derived:
        return option, derived, issues
    used = {s.slab_id for s in slabs_out}
    figures = option_figures(slabs_out, len(option.unplaced))
    return option.model_copy(update={
        "slabs": slabs_out,
        "figures": figures,
        "stays_inside_usable": figures.pieces_outside_usable == 0,
        "needs_approval": (
            figures.pieces_needing_approval > 0 or figures.slabs_needing_approval > 0
        ),
        "unused_slab_ids": [s.slab_id for s in job.slabs if s.slab_id not in used],
    }), derived, issues


def _mark(option: PlanOption) -> PlanOption:
    """What has to be confirmed or checked is always marked, also when a
    plan was sent without the marks."""
    slabs = []
    for sp in option.slabs:
        locked = any(p.vein_locked for p in sp.pieces)
        slabs.append(sp.model_copy(update={
            "match_vein": locked and any(c.stone_moves for c in sp.cuts),
            "check_vacuum_grips": sp.vacuum_ok == "unknown" and any(
                q.how == "machine_vacuum" for st in sp.lifting_steps for q in st.lifted),
        }))
    return option.model_copy(update={"slabs": slabs, **option_marks(slabs)})


def _checked(
    job: Job, rules: CuttingRules, raw_plan: dict[str, Any], recompute: bool,
    spread: bool = True,
) -> tuple[PlanOption, bool, list[MovedPiece]]:
    option = _parse_plan(job, raw_plan, rules)
    moved: list[MovedPiece] = []
    issues: list[CheckIssue] = []
    touched: set[str] = set()
    if spread:
        option, moved, issues, touched = _spread(job, rules, option)
    option, derived, cut_issues = _recompute(job, rules, option, recompute, touched)
    option = _mark(option)
    report = checker.check_plan(
        job.slabs, job.pieces, rules, option, pattern=job.pattern,
    )
    # Report one problem once, not hundreds of times.
    #  * Where the engine worked out the cuts itself and pieces overlap or
    #    are closer than the blade, "this side has no cut" is only the
    #    same problem again: there is nowhere to put that cut.
    causes = {
        e.slab_id for e in report.errors if e.rule in ("no_overlap", "blade_gap")
    } | {i.slab_id for i in issues}
    errors = [
        e for e in report.errors
        if not (e.rule == "cuts_cover_pieces" and e.slab_id in derived
                and e.slab_id in causes)
    ]
    #  * What the cut list could not do is said once, and only when the
    #    independent check has not already said it for that slab.
    seen = {(e.rule, e.slab_id) for e in errors} | {
        ("blade_gap", i.slab_id) for i in issues
    }
    extra = issues + [i for i in cut_issues if (i.rule, i.slab_id) not in seen]
    report = report.model_copy(update={
        "passed": not (extra or errors), "errors": extra + errors,
    })
    #  * Findings of one kind on one slab become one line.
    report = checker.condense(report)
    return option.model_copy(update={"check": report}), bool(derived), moved


def check(request: CutPlanCheckRequest) -> CutPlanCheckResponse:
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces, rules, request.pattern)
    option, derived, moved = _checked(
        job, rules, request.plan, request.recompute_cuts, request.spread_for_blade,
    )
    warnings = list(job.warnings)
    if moved:
        slabs = sorted({m.slab_id for m in moved})
        far = max(max(abs(m.dx_mm), abs(m.dy_mm)) for m in moved)
        warnings.append(
            f"{len(moved)} piece(s) on {len(slabs)} slab(s) were drawn closer "
            "than the blade. They share a cut, so they were moved apart by "
            f"the blade width ({rules.blade:g} mm); the furthest by {far:g} mm. "
            "See moved_pieces."
        )
    return CutPlanCheckResponse(
        engine_version=ENGINE_VERSION,
        approved=False,
        check=option.check,
        plan=option,
        cuts_were_derived=derived,
        moved_pieces=moved,
        rules_used=rules,
        unconfirmed_rules=rules.unconfirmed(),
        rules_not_checked=rules.not_checked(),
        warnings=warnings,
    )


def refusal_message(report: CheckReport) -> str:
    """Plain sentence naming the slabs and pieces that block an export."""
    slabs = sorted({e.slab_id for e in report.errors if e.slab_id})
    pieces = sorted({p for e in report.errors for p in e.pieces})
    parts = ["The cut plan did not pass the check, so nothing was exported."]
    if slabs:
        parts.append("Slab(s): " + ", ".join(slabs) + ".")
    if pieces:
        parts.append("Piece(s): " + ", ".join(pieces) + ".")
    if report.errors:
        parts.append(report.errors[0].message)
    return " ".join(parts)


def export_zip(request: CutPlanDxfRequest) -> tuple[str, bytes, PlanOption]:
    """Build the export ZIP: one DXF per slab, ``cut_table.csv`` and
    (optionally) one PNG preview per slab. Refuses unless the plan passes
    the independent check. Unless the request says the designer has
    approved the plan, every drawing says DRAFT."""
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces, rules, request.pattern)
    if request.plan is not None:
        option, _, _ = _checked(
            job, rules, request.plan, False, request.spread_for_blade,
        )
    else:
        wanted = request.objective
        options = suggest_cut_plans(
            job.slabs, job.pieces, rules, max_options=3, pattern=job.pattern,
        )
        option = next(
            (o for o in options if o.objective == wanted or wanted in o.also_best_for),
            options[0],
        )
    report = option.check
    if report is None or not report.passed:
        raise ExportRefused(refusal_message(report), report)
    if not option.slabs:
        raise ExportRefused(
            "No piece could be placed on any slab, so there is nothing to export.",
            report,
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in export_files(
            option, rules, include_png=request.include_png,
            draft=not request.approved, language=request.language,
        ):
            zf.writestr(name, content)
    stem = safe_name(request.project_name, fallback="cut_plan")
    return f"{stem}_cut_plan.zip", buf.getvalue(), option

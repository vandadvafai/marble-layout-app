"""Stateless cut-plan service: request in, response out.

Nothing here reads or writes a session, a file, an Excel sheet or the
"active inventory". Every call builds its own objects from the request
and throws them away afterwards, so two requests at once cannot affect
each other.
"""

from __future__ import annotations

import io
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
    PlanOption,
    SlabPlan,
)
from placement_engine.cutting.plan_types import Job, piece_key
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import (
    build_slab_plan,
    option_figures,
    suggest_cut_plans,
)
from placement_engine.cutting.units import job_from_request

NOTES = [
    "Positions are the bottom-left corner of each piece, in mm from the "
    "slab's bottom-left corner; x runs along the slab length.",
    "Pieces with an outline are nested by their bounding rectangle. The "
    "outline is kept, but it was not checked for manufacturability.",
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


def _job(slabs, pieces) -> Job:
    try:
        return job_from_request(slabs, pieces)
    except ValueError as exc:
        raise CutPlanInputError(str(exc)) from exc


def plan(request: CutPlanRequest) -> CutPlanResponse:
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces)
    options = suggest_cut_plans(
        job.slabs, job.pieces, rules, max_options=request.max_options,
    )
    return CutPlanResponse(
        engine_version=ENGINE_VERSION,
        options=options,
        rules_used=rules,
        unconfirmed_rules=rules.unconfirmed(),
        rules_not_checked=rules.not_checked(),
        warnings=job.warnings,
        notes=NOTES,
    )


def _parse_plan(raw: dict[str, Any]) -> PlanOption:
    data = dict(raw)
    data.setdefault("objective", "least_waste")
    try:
        return PlanOption.model_validate(data)
    except ValidationError as exc:
        raise CutPlanInputError(f"plan: {exc}") from exc


def _recompute(
    job: Job, rules: CuttingRules, option: PlanOption, force: bool,
) -> tuple[PlanOption, bool, list[CheckIssue]]:
    """Work out cuts, offcuts and figures from the piece positions, for
    slabs that arrive without cuts (or for all slabs when ``force``)."""
    slab_by_id = {s.slab_id: s for s in job.slabs}
    piece_by_key = {p.key: p for p in job.pieces}
    derived = False
    issues: list[CheckIssue] = []
    slabs_out: list[SlabPlan] = []
    for sp in option.slabs:
        spec = slab_by_id.get(sp.slab_id)
        known = all(piece_key(p.code, p.instance) in piece_by_key for p in sp.pieces)
        if spec is None or not known or not sp.pieces or not (force or not sp.cuts):
            slabs_out.append(sp)
            continue
        placed = [
            (piece_by_key[piece_key(p.code, p.instance)],
             p.x_mm, p.y_mm, p.length_mm, p.width_mm, p.rotation_deg)
            for p in sp.pieces
        ]
        rebuilt, problems = build_slab_plan(spec, placed, rules, POLICY_THROUGH)
        derived = True
        if rebuilt is None:
            issues.extend(
                CheckIssue(
                    rule="run_out_clear", slab_id=sp.slab_id,
                    pieces=[piece_key(p.code, p.instance) for p in sp.pieces],
                    message=f"Slab {sp.slab_id!r} cannot be cut as laid out: {msg}.",
                )
                for msg in problems
            )
            slabs_out.append(sp.model_copy(update={"cuts": [], "offcuts": []}))
        else:
            slabs_out.append(rebuilt)
    if not derived:
        return option, False, issues
    used = {s.slab_id for s in slabs_out}
    return option.model_copy(update={
        "slabs": slabs_out,
        "figures": option_figures(slabs_out, len(option.unplaced)),
        "unused_slab_ids": [s.slab_id for s in job.slabs if s.slab_id not in used],
    }), True, issues


def _checked(
    job: Job, rules: CuttingRules, raw_plan: dict[str, Any], recompute: bool,
) -> tuple[PlanOption, bool]:
    option = _parse_plan(raw_plan)
    option, derived, issues = _recompute(job, rules, option, recompute)
    report = checker.check_plan(job.slabs, job.pieces, rules, option)
    if issues:
        report = report.model_copy(update={
            "passed": False, "errors": issues + report.errors,
        })
    return option.model_copy(update={"check": report}), derived


def check(request: CutPlanCheckRequest) -> CutPlanCheckResponse:
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces)
    option, derived = _checked(job, rules, request.plan, request.recompute_cuts)
    return CutPlanCheckResponse(
        engine_version=ENGINE_VERSION,
        check=option.check,
        plan=option,
        cuts_were_derived=derived,
        rules_used=rules,
        unconfirmed_rules=rules.unconfirmed(),
        rules_not_checked=rules.not_checked(),
        warnings=job.warnings,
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
    the independent check."""
    rules = _rules(request.rules)
    job = _job(request.slabs, request.pieces)
    if request.plan is not None:
        option, _ = _checked(job, rules, request.plan, False)
    else:
        wanted = request.objective
        options = suggest_cut_plans(job.slabs, job.pieces, rules, max_options=3)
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
        for name, content in export_files(option, rules, include_png=request.include_png):
            zf.writestr(name, content)
    stem = safe_name(request.project_name, fallback="cut_plan")
    return f"{stem}_cut_plan.zip", buf.getvalue(), option

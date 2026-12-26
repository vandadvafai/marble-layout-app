"""Cut-plan endpoints (contract v1) — the surface AVANDAD OS talks to.

    POST /api/v1/cut-plans        slabs + pieces -> up to 3 checked options
    POST /api/v1/cut-plans/check  slabs + pieces + a (hand-edited) plan -> check report
    POST /api/v1/cut-plans/dxf    slabs + pieces + plan -> ZIP of DXFs, cut table, PNGs

All three are stateless: no session, no files kept, no Excel, no "active
inventory". See ``docs/ENGINE_CONTRACT.md``.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from placement_engine.cutting import service
from placement_engine.cutting.plan_models import (
    CutPlanCheckRequest,
    CutPlanCheckResponse,
    CutPlanDxfRequest,
    CutPlanRequest,
    CutPlanResponse,
)

router = APIRouter(prefix="/api/v1/cut-plans", tags=["cut-plans"])


@router.post("", response_model=CutPlanResponse)
def create_cut_plans(body: CutPlanRequest) -> CutPlanResponse:
    try:
        return service.plan(body)
    except service.CutPlanInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/check", response_model=CutPlanCheckResponse)
def check_cut_plan(body: CutPlanCheckRequest) -> CutPlanCheckResponse:
    try:
        return service.check(body)
    except service.CutPlanInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/dxf")
def export_cut_plan(body: CutPlanDxfRequest) -> Response:
    try:
        filename, payload, _ = service.export_zip(body)
    except service.CutPlanInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except service.ExportRefused as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "cut_plan_check_failed",
                "message": str(exc),
                "check": exc.report.model_dump() if exc.report else None,
            },
        ) from exc
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )

"""Slab-photo endpoint (photo contract v1).

    POST /api/v1/slab-photos/analyse   one photo + its stock data ->
                                       a suggested usable rectangle

Stateless: the photo is read from the request, analysed and forgotten.
Nothing is written to disk. See ``docs/SLAB_PHOTO_CONTRACT.md``.

This is separate from the old upload flow and its photo intake.
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from placement_engine.slab_photo.analyse import PhotoInputError, analyse_photo
from placement_engine.slab_photo.models import PhotoAnalysis
from placement_engine.slab_photo.settings import PhotoSettings

router = APIRouter(prefix="/api/v1/slab-photos", tags=["slab-photos"])

# Largest photo accepted, in bytes.
MAX_PHOTO_BYTES = 80 * 1024 * 1024


@router.post("/analyse", response_model=PhotoAnalysis)
async def analyse_slab_photo(
    image: UploadFile = File(...),
    stock_length_cm: float = Form(...),
    stock_width_cm: float = Form(...),
    note: Optional[str] = Form(None),
    mm_per_px: Optional[float] = Form(None),
    defect_policy: str = Form("avoid"),
    corner_zone_mm: Optional[float] = Form(None),
    edge_band_mm: Optional[float] = Form(None),
    touch_tolerance_mm: Optional[float] = Form(None),
) -> PhotoAnalysis:
    data = await image.read()
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(status_code=413, detail="The image is larger than 80 MB.")
    changes = {
        key: value
        for key, value in (
            ("corner_zone_mm", corner_zone_mm),
            ("edge_band_mm", edge_band_mm),
            ("touch_tolerance_mm", touch_tolerance_mm),
        )
        if value is not None
    }
    try:
        settings = PhotoSettings(**changes)
        result, _ = analyse_photo(
            data, stock_length_cm, stock_width_cm, note=note, mm_per_px=mm_per_px,
            defect_policy=defect_policy, settings=settings,
        )
    except (PhotoInputError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return result

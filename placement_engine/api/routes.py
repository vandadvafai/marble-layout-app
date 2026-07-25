"""HTTP route handlers.

The foundation milestone exposes two read-only endpoints:

  * ``GET /api/demo-layouts`` — list available demo IDs the
    frontend's demo picker can offer.
  * ``GET /api/demo-layouts/{demo_id}`` — return the layout + plan
    for one demo, generated on demand from the existing engine.

On-demand generation keeps the source of truth in Python (no
pre-baked JSON files to drift). The engine call is fast enough
(< 1 s for any V1 demo) that caching isn't worth the complexity
yet — add an in-memory cache here if profiling later disagrees.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from placement_engine.api.inventory_matching import (
    candidate_to_dict,
    load_inventory_slabs,
    match_piece,
)
from placement_engine.api.inventory_source import (
    resolve_inventory_source,
    source_label_description,
)
from placement_engine.api.factory_layout import (
    AssignmentInput,
    MarginPolicy,
    all_factory_ready,
    build_factory_dxf_bytes,
    build_single_slab_dxf_bytes,
    group_by_slab,
    sanitize_filename_component,
    slab_filename_component,
    validate_factory_fit,
)
from placement_engine.api.inventory_upload import (
    clear_active_upload, get_active_upload, process_upload,
)
from placement_engine.api.serializers import (
    serialize_layout_for_editor,
    serialize_plan_for_editor,
    serialize_rule_report_for_editor,
)
from placement_engine.architectural import (
    ArchitecturalPlan,
    Column,
    Doorway,
    GuideLine,
    Space,
    evaluate_layout,
    load_architectural_plan,
)
from placement_engine.inventory import load_inventory
from placement_engine.layout import generate_tile_layout_from_inventory
from placement_engine.target_area import load_target_geometry_from_dxf

log = logging.getLogger(__name__)

# Resolve project root once so demo paths don't depend on where the
# server is launched from. ``__file__`` is …/placement_engine/api/routes.py
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Bundled sample-plan inventory. Ships with the repo so a fresh
# clone can boot the wizard and demo the sample plans without
# needing any prior upload or generated file. Used ONLY by the
# ``GET /api/demo-layouts/{demo_id}`` endpoint below to seed the
# initial tile size — real-project matching and export go through
# ``resolve_inventory_source`` and never touch this file.
SAMPLE_INVENTORY_PATH = PROJECT_ROOT / "examples/demo/clean_slabs.json"

# Demo registry. Keyed by the URL slug the frontend uses. ``label``
# is the human-readable name the picker shows.
# ``geometry_source`` gates whether inventory-driven regeneration may
# change a floor's OUTER dimensions. Only ``demo_generated`` (the
# bespoke 6+4 L-shape test fixture) is allowed to resize its boundary
# to the usable median. Every other source — ``demo_fixed`` (a fixed
# demo DXF), and the future ``uploaded_dxf`` / ``manual`` — has an
# IMMUTABLE boundary: regeneration only re-tiles seams/pieces inside
# the unchanged floor. This is the production-safety rule: a real
# customer DXF must never be stretched/scaled to suit the inventory.
GEOMETRY_DEMO_GENERATED = "demo_generated"
GEOMETRY_DEMO_FIXED = "demo_fixed"
GEOMETRY_UPLOADED_DXF = "uploaded_dxf"
GEOMETRY_MANUAL = "manual"

DEMOS: dict[str, dict[str, str | Path]] = {
    "l_shape": {
        "label": "L-shape floor",
        "dxf": PROJECT_ROOT / "examples/cad_inputs/demo/demo_l_shape_floor.dxf",
        "plan": PROJECT_ROOT / "examples/architectural/demo_l_shape_floor.json",
        "geometry_source": GEOMETRY_DEMO_GENERATED,
    },
    "apartment": {
        "label": "Irregular apartment floor",
        "dxf": PROJECT_ROOT / "examples/cad_inputs/demo/demo_irregular_apartment_floor.dxf",
        "plan": PROJECT_ROOT / "examples/architectural/demo_irregular_apartment_floor.json",
        "geometry_source": GEOMETRY_DEMO_FIXED,
    },
    "rectangle": {
        "label": "Rectangle floor",
        "dxf": PROJECT_ROOT / "examples/cad_inputs/demo/demo_rectangle_floor.dxf",
        "plan": PROJECT_ROOT / "examples/architectural/demo_rectangle_floor.json",
        "geometry_source": GEOMETRY_DEMO_FIXED,
    },
    "six_slab_grid": {
        "label": "Six slab test grid",
        "dxf": PROJECT_ROOT / "examples/cad_inputs/demo/demo_six_slab_grid.dxf",
        "plan": PROJECT_ROOT / "examples/architectural/demo_six_slab_grid.json",
        # Fixed rectangular QA floor (3000×3200 mm, 6 labelled zones). A
        # plain demo_fixed geometry: regeneration re-tiles pieces inside
        # the unchanged boundary, same as the other rectangular demos.
        "geometry_source": GEOMETRY_DEMO_FIXED,
    },
}


router = APIRouter()


@router.get("/api/demo-layouts")
def list_demos() -> dict:
    """Demo index — used by the frontend's picker so it doesn't
    hard-code the available demos."""
    return {
        "demos": [
            {"demo_id": demo_id, "label": meta["label"]}
            for demo_id, meta in DEMOS.items()
        ],
    }


@router.get("/api/demo-layouts/{demo_id}")
def get_demo_layout(demo_id: str) -> dict:
    """Generate one demo's layout + plan and return both in the
    flattened editor shape.

    The layout is generated using the existing
    ``generate_tile_layout_from_inventory`` with default settings —
    same code path the engine has shipped since 0.1.24. The future
    interactive editor will start from this seed and let the
    designer mutate it.
    """
    meta = DEMOS.get(demo_id)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )

    dxf_path = Path(meta["dxf"])
    plan_path = Path(meta["plan"])

    if not dxf_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"demo DXF missing on disk: {dxf_path}",
        )
    geometry = load_target_geometry_from_dxf(dxf_path)
    plan = (
        load_architectural_plan(plan_path) if plan_path.exists()
        # Plans are optional — return an empty placeholder if the
        # demo only has a DXF. Validation overlays will then be empty.
        else None
    )

    # Part 4 — source of truth: when a valid uploaded inventory exists,
    # the working slab (and therefore every generated piece) comes from
    # the uploaded standardized USABLE median — never the bundled demo
    # inventory, raw Excel dims, or a hard-coded tile. The sample
    # inventory is only the fallback for a fresh install with nothing
    # uploaded yet.
    from placement_engine.api.inventory_source import SOURCE_UPLOADED
    from placement_engine.inventory.fingerprint import inventory_fingerprint
    from placement_engine.layout.inventory_stats import (
        compute_inventory_dimension_summary,
    )
    from placement_engine.layout.l_shape import generate_l_shape_6_4

    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Any real resolved inventory (an upload OR an env-pinned inventory)
    # drives the working slab. Only a fresh install with nothing at all
    # (``is_empty``) falls back to the bundled sample plan.
    using_uploaded = (not source.is_empty) and source.path is not None
    _ = SOURCE_UPLOADED  # kept imported for the source-label vocabulary
    geometry_source = str(meta.get("geometry_source", GEOMETRY_DEMO_FIXED))
    # Signalled to the frontend when a resolved upload turned out to have
    # no usable slabs, so we silently fell back to the sample plan rather
    # than 500. The resolver already screens most empty uploads out; this
    # is the belt-and-suspenders guard the demo path must never skip.
    uploaded_inventory_empty = False
    if using_uploaded:
        active_inv = load_inventory(source.path)
        try:
            summary = compute_inventory_dimension_summary(active_inv.slabs)
        except ValueError:
            # 0 usable slabs — treat as "no usable inventory yet" and
            # fall through to the deterministic sample plan below.
            using_uploaded = False
            uploaded_inventory_empty = True
    if using_uploaded:
        tile_w = float(summary.median_width_mm)
        tile_h = float(summary.median_height_mm)
        fingerprint = inventory_fingerprint(active_inv.slabs)
        layout_source = "uploaded_inventory"
        if geometry_source == GEOMETRY_DEMO_GENERATED:
            # ONLY the bespoke demo fixture may resize its boundary to
            # the usable median (the 6+4 L-shape). Every real/fixed
            # geometry keeps its immutable boundary below.
            layout = generate_l_shape_6_4(tile_w, tile_h)
        else:
            # Immutable floor: re-tile seams/pieces INSIDE the fixed
            # boundary at the usable median — the boundary, bbox, area,
            # vertices and cutouts are never changed.
            layout = generate_tile_layout_from_inventory(
                geometry, active_inv.slabs,
                source_inventory_path=str(source.path),
            )
    else:
        # Fresh install / no upload — bundled sample-plan behaviour.
        if not SAMPLE_INVENTORY_PATH.exists():
            raise HTTPException(
                status_code=500,
                detail=(
                    "Sample-plan inventory missing from the repo at "
                    f"{SAMPLE_INVENTORY_PATH.relative_to(PROJECT_ROOT)!s}. "
                    "Real project uploads are unaffected — the sample "
                    "plan generator needs this bundled fixture."
                ),
            )
        inventory = load_inventory(SAMPLE_INVENTORY_PATH)
        layout = generate_tile_layout_from_inventory(
            geometry, inventory.slabs,
            source_inventory_path=str(SAMPLE_INVENTORY_PATH),
        )
        tile_w = float(layout.tile_width_mm)
        tile_h = float(layout.tile_height_mm)
        fingerprint = ""
        layout_source = "demo"

    log.info(
        "demo %s loaded: %d pieces, source=%s, tile=%.0f×%.0f, plan=%s",
        demo_id, len(layout.pieces), layout_source, tile_w, tile_h,
        "yes" if plan else "no",
    )

    response: dict = {
        "demo_id": demo_id,
        "label": meta["label"],
        "layout": serialize_layout_for_editor(layout),
        # Part 3/4 metadata: lets the frontend persist + detect staleness.
        "layout_source": layout_source,
        "geometry_source": geometry_source,
        "working_slab_mm": {"width": tile_w, "height": tile_h},
        "inventory_fingerprint": fingerprint,
        # True when an active upload existed but had no usable slabs, so
        # the demo silently used the sample plan. The frontend surfaces
        # this as a friendly notice instead of a mysterious "demo" source.
        "uploaded_inventory_empty": uploaded_inventory_empty,
    }
    if plan is not None:
        response["plan"] = serialize_plan_for_editor(plan)
    return response


# ---------------------------------------------------------------------------
# POST /api/demo-layouts/{demo_id}/regenerate — re-grid with custom tile
# ---------------------------------------------------------------------------


class RegenerateLayoutRequest(BaseModel):
    """Custom-tile regeneration body.

    When ``tile_width_mm`` / ``tile_height_mm`` are provided, the
    layout grid is built using exactly those dimensions (typically
    the median of the active uploaded inventory). When both are
    omitted, the regeneration falls back to the inventory-median
    behaviour ``GET /api/demo-layouts/{id}`` already uses.
    """
    tile_width_mm: float | None = None
    tile_height_mm: float | None = None


@router.post("/api/demo-layouts/{demo_id}/regenerate")
def regenerate_demo_layout(
    demo_id: str, body: RegenerateLayoutRequest,
) -> dict:
    """Re-tile the demo's geometry using a caller-supplied tile size.

    Used by the Step-3 "Generate layout from inventory size" button:
    the frontend posts ``{tile_width_mm, tile_height_mm}`` derived
    from the uploaded inventory's median dimensions and gets back a
    fresh layout to seed Step 2 with. The pristine ``GET`` endpoint
    is unchanged — this is an EXPLICIT regeneration that the
    designer triggers.

    Falls back to inventory-median sizing when both dimensions are
    omitted, so the endpoint is safe to call without a body.
    """
    from placement_engine.layout import generate_tile_layout

    meta = DEMOS.get(demo_id)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )

    dxf_path = Path(meta["dxf"])
    plan_path = Path(meta["plan"])
    if not dxf_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"demo DXF missing on disk: {dxf_path}",
        )

    geometry = load_target_geometry_from_dxf(dxf_path)

    # Pull the ACTIVE inventory (uploaded if present) to seed the
    # tile size + surface the source in the response. On a fresh
    # install with no upload, we still allow the sample-plan
    # regeneration by falling back to the bundled sample inventory
    # — real-project regeneration hits the "no inventory uploaded"
    # 400 below when the user picks the inventory-median path.
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    inventory = None
    if source.path is not None:
        inventory = load_inventory(source.path)
    elif SAMPLE_INVENTORY_PATH.exists():
        inventory = load_inventory(SAMPLE_INVENTORY_PATH)

    plan = (
        load_architectural_plan(plan_path) if plan_path.exists()
        else None
    )

    from placement_engine.api.inventory_source import SOURCE_UPLOADED
    from placement_engine.inventory.fingerprint import inventory_fingerprint
    from placement_engine.layout.inventory_stats import (
        compute_inventory_dimension_summary,
    )
    from placement_engine.layout.l_shape import generate_l_shape_6_4

    # Only the demo-generated fixture may resize its boundary; every
    # fixed/real geometry is re-tiled INSIDE its immutable boundary.
    geometry_source = str(meta.get("geometry_source", GEOMETRY_DEMO_FIXED))
    is_resizable_demo = geometry_source == GEOMETRY_DEMO_GENERATED
    tw = body.tile_width_mm
    th = body.tile_height_mm
    if tw is not None and th is not None:
        # Designer-picked explicit tile. The grid generator clamps to
        # >0 for us; relay any ValueError as a 400 so the UI can show
        # a meaningful message.
        if tw <= 0 or th <= 0:
            raise HTTPException(
                status_code=400,
                detail=f"tile dimensions must be positive: {tw}×{th}",
            )
        # The L-shape keeps its 6+4 structure at any working-slab size.
        layout = (
            generate_l_shape_6_4(float(tw), float(th)) if is_resizable_demo
            else generate_tile_layout(
                geometry, tile_width_mm=float(tw), tile_height_mm=float(th),
            )
        )
        chosen = {
            "tile_width_mm": float(tw),
            "tile_height_mm": float(th),
            "basis": "explicit_override",
        }
    else:
        # No explicit tile — must use inventory median. Refuse
        # cleanly when neither an upload nor the sample fallback
        # is available so the frontend can surface an actionable
        # error instead of the layout generator's KeyError.
        if inventory is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    "No inventory available for inventory-median "
                    "regeneration. Upload slab data in Step 3, "
                    "or pass an explicit tile_width_mm + "
                    "tile_height_mm."
                ),
            )
        if is_resizable_demo:
            summary = compute_inventory_dimension_summary(inventory.slabs)
            layout = generate_l_shape_6_4(
                float(summary.median_width_mm),
                float(summary.median_height_mm),
            )
        else:
            layout = generate_tile_layout_from_inventory(
                geometry, inventory.slabs,
                source_inventory_path=str(
                    source.path or SAMPLE_INVENTORY_PATH,
                ),
            )
        chosen = {
            "tile_width_mm": float(layout.tile_width_mm),
            "tile_height_mm": float(layout.tile_height_mm),
            "basis": "inventory_median",
        }

    log.info(
        "regenerated demo %s: %d pieces · tile %s × %s mm (%s)",
        demo_id, len(layout.pieces),
        chosen["tile_width_mm"], chosen["tile_height_mm"], chosen["basis"],
    )

    _ = SOURCE_UPLOADED  # kept for the source-label vocabulary
    layout_source = (
        "uploaded_inventory" if not source.is_empty else "demo"
    )
    response: dict = {
        "demo_id": demo_id,
        "label": meta["label"],
        "layout": serialize_layout_for_editor(layout),
        "tile_choice": chosen,
        "inventory_source_label": source.source_label,
        "layout_source": layout_source,
        "geometry_source": geometry_source,
        "working_slab_mm": {
            "width": chosen["tile_width_mm"],
            "height": chosen["tile_height_mm"],
        },
        "inventory_fingerprint": (
            inventory_fingerprint(inventory.slabs) if inventory else ""
        ),
    }
    if plan is not None:
        response["plan"] = serialize_plan_for_editor(plan)
    return response


# ---------------------------------------------------------------------------
# POST /api/demo-layouts/{demo_id}/validate
# ---------------------------------------------------------------------------


class EditedPiece(BaseModel):
    """One piece in the editor's current state.

    V1 pieces are axis-aligned rectangles. ``polygon`` is optional —
    when omitted the backend reconstructs a rectangle from
    ``nominal_x/y_mm`` + ``nominal_width/height_mm``. The frontend's
    seam-drag mechanic never produces non-rectangular pieces, but
    keeping ``polygon`` as an explicit override leaves the door open
    for future shape-aware edits without breaking the contract.
    """
    piece_id: str
    zone_id: str = ""
    nominal_x_mm: float
    nominal_y_mm: float
    nominal_width_mm: float
    nominal_height_mm: float
    polygon: Optional[list[list[float]]] = None
    notes: list[str] = Field(default_factory=list)


class EditedPlanDoorway(BaseModel):
    """One doorway in the editor's plan-edit state.

    ``segment`` is two [x, y] points; ``width_mm`` documents the
    opening width for designer reference (the rule layer doesn't
    consume it today). ``is_main_entrance`` switches R2's penalty
    multiplier (-50 vs -25).
    """
    doorway_id: str
    segment: list[list[float]]
    is_main_entrance: bool = False
    width_mm: float = 0.0
    name: str = ""


class EditedPlanColumn(BaseModel):
    column_id: str
    polygon: list[list[float]]
    name: str = ""


class EditedPlanGuideLine(BaseModel):
    guide_line_id: str
    segment: list[list[float]]
    priority: int = 0
    name: str = ""


class EditedPlanSpace(BaseModel):
    space_id: str
    name: str = ""
    polygon: list[list[float]]
    visibility: str = "medium"


class EditedPlan(BaseModel):
    """Plan-edit state from the annotation tools.

    When present in the request body, replaces the demo's
    file-backed plan for the duration of THIS validation call —
    the original plan JSON on disk is never modified.
    """
    target_id: str = ""
    spaces: list[EditedPlanSpace] = Field(default_factory=list)
    doorways: list[EditedPlanDoorway] = Field(default_factory=list)
    columns: list[EditedPlanColumn] = Field(default_factory=list)
    guide_lines: list[EditedPlanGuideLine] = Field(default_factory=list)


class ValidateLayoutRequest(BaseModel):
    """Request body for the validate endpoint.

    ``pieces`` is the only required field. ``plan`` is optional —
    when omitted the demo's file-backed architectural plan is used
    (same behaviour the foundation milestone shipped); when
    provided, the frontend's annotation-tool edits override the
    file plan for THIS validation only.

    Target geometry is always pinned by ``demo_id``; the editor
    does not currently let designers redraw the floor boundary.
    """
    pieces: list[EditedPiece]
    plan: Optional[EditedPlan] = None


@router.post("/api/demo-layouts/{demo_id}/validate")
def validate_demo_layout(
    demo_id: str, body: ValidateLayoutRequest,
) -> dict:
    """Run the existing architectural rule layer against an edited
    layout.

    The endpoint is stateless: each POST loads the demo's target
    geometry + plan from the registry, builds a layout dict from the
    request's pieces, computes coverage from those pieces, and runs
    ``evaluate_layout`` from ``architectural.rules``. The same code
    path that scored layouts in the retired selector now scores
    designer-edited layouts behind this endpoint.
    """
    meta = DEMOS.get(demo_id)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )
    dxf_path = Path(meta["dxf"])
    plan_path = Path(meta["plan"])
    if not dxf_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"demo DXF missing on disk: {dxf_path}",
        )

    geometry = load_target_geometry_from_dxf(dxf_path)

    # Plan resolution:
    #   * request carries ``plan`` → use the editor's annotation state
    #     directly (lets the designer validate plans that include
    #     freshly-added doorways/columns/guides that aren't on disk).
    #   * otherwise → fall back to the demo's file-backed plan.
    if body.plan is not None:
        plan = _build_plan_from_edits(body.plan, fallback_target_id=demo_id)
    else:
        plan = (
            load_architectural_plan(plan_path) if plan_path.exists()
            else None
        )
        if plan is None:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"demo {demo_id!r} has no architectural plan on "
                    f"disk and the request did not include one; "
                    f"validation needs a plan to evaluate R2/R5/R6/R7."
                ),
            )

    layout_dict = _build_layout_dict_from_edits(
        geometry, body.pieces,
    )
    report = evaluate_layout(layout_dict, {"pieces": []}, plan)
    return serialize_rule_report_for_editor(report)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _build_layout_dict_from_edits(
    geometry, edited: list[EditedPiece],
) -> dict:
    """Assemble the dict shape ``evaluate_layout`` expects from the
    request's edited pieces + the target geometry.

    Polygons default to axis-aligned rectangles from the nominal
    rect. ``coverage_percentage`` is computed from rectangle areas
    divided by the target's pre-computed ``usable_area_m2`` — a
    cheap approximation that ignores boundary clipping but is
    accurate enough for the V1 editor (pieces don't extend outside
    the boundary under the snap-to-50mm seam drag).
    """
    pieces_out: list[dict] = []
    total_piece_area_mm2 = 0.0
    for ep in edited:
        polygon = ep.polygon or _rect_polygon(
            ep.nominal_x_mm, ep.nominal_y_mm,
            ep.nominal_width_mm, ep.nominal_height_mm,
        )
        bbox_w = ep.nominal_width_mm
        bbox_h = ep.nominal_height_mm
        total_piece_area_mm2 += bbox_w * bbox_h
        pieces_out.append({
            "piece_id": ep.piece_id,
            "zone_id": ep.zone_id,
            "row": 0, "col": 0,
            "nominal_x_mm": ep.nominal_x_mm,
            "nominal_y_mm": ep.nominal_y_mm,
            "nominal_width_mm": ep.nominal_width_mm,
            "nominal_height_mm": ep.nominal_height_mm,
            "bounding_width_mm": bbox_w,
            "bounding_height_mm": bbox_h,
            "actual_cut_polygon": polygon,
            "actual_area_m2": (bbox_w * bbox_h) / 1_000_000.0,
            "is_full_tile": True, "is_edge_piece": False,
            "intersects_hole": False, "interior_holes": [],
            "notes": list(ep.notes),
        })

    usable_m2 = geometry.usable_area_m2 or 0.0
    coverage_pct = (
        (total_piece_area_mm2 / 1_000_000.0) / usable_m2 * 100.0
        if usable_m2 > 0 else 0.0
    )

    return {
        "target": {
            "target_id": geometry.target_id,
            "name": geometry.name,
            "bbox": list(geometry.bbox),
            "boundary": [list(pt) for pt in geometry.boundary],
            "holes": [
                [list(pt) for pt in hole]
                for hole in (geometry.holes or [])
            ],
        },
        "grid": {},
        "pieces": pieces_out,
        "derived": {
            "coverage_percentage": round(coverage_pct, 4),
            "piece_count": len(pieces_out),
        },
    }


def _rect_polygon(x: float, y: float, w: float, h: float) -> list[list[float]]:
    return [
        [x, y],
        [x + w, y],
        [x + w, y + h],
        [x, y + h],
        [x, y],
    ]


def _build_plan_from_edits(
    edited: EditedPlan, *, fallback_target_id: str,
) -> ArchitecturalPlan:
    """Construct an ``ArchitecturalPlan`` from the request's edited
    plan state.

    The frontend sends segments / polygons as ``list[list[float]]``
    because JSON doesn't have tuples; the dataclasses want tuples
    so the conversion happens here. Default thresholds
    (``min_piece_width_mm``, ``min_coverage_ratio``, …) come from
    the dataclass defaults — the editor does not yet expose those
    to designers.
    """
    return ArchitecturalPlan(
        target_id=edited.target_id or fallback_target_id,
        spaces=[
            Space(
                space_id=s.space_id,
                name=s.name,
                polygon=[tuple(pt) for pt in s.polygon],
                visibility=s.visibility,
            )
            for s in edited.spaces
        ],
        doorways=[
            Doorway(
                doorway_id=d.doorway_id,
                segment=(tuple(d.segment[0]), tuple(d.segment[1])),
                is_main_entrance=d.is_main_entrance,
                width_mm=d.width_mm,
                name=d.name,
            )
            for d in edited.doorways
        ],
        columns=[
            Column(
                column_id=c.column_id,
                polygon=[tuple(pt) for pt in c.polygon],
                name=c.name,
            )
            for c in edited.columns
        ],
        guide_lines=[
            GuideLine(
                guide_line_id=g.guide_line_id,
                segment=(tuple(g.segment[0]), tuple(g.segment[1])),
                priority=g.priority,
                name=g.name,
            )
            for g in edited.guide_lines
        ],
    )


# ---------------------------------------------------------------------------
# POST /api/demo-layouts/{demo_id}/match-inventory
# ---------------------------------------------------------------------------


class InventoryMatchPiece(BaseModel):
    """One piece in the matcher request body.

    ``nominal_width_mm`` / ``nominal_height_mm`` are the caller's
    dimensional hint. ``polygon`` (when supplied) is the piece's cut
    ring in floor coordinates; the matcher intersects it with the demo
    floor and matches against the CLIPPED bounding box, so a tile that
    spills past the boundary is matched on the in-floor stone only —
    not the oversized tile rectangle.
    """
    piece_id: str
    nominal_width_mm: float
    nominal_height_mm: float
    polygon: Optional[list[list[float]]] = None


class MatchInventoryRequest(BaseModel):
    """Request body for the inventory-matcher endpoint.

    Same demo_id pinning as ``/validate`` — the target geometry and
    architectural plan don't affect matching at this layer (it's
    purely dimensional), so they're not in the body.

    ``top_k`` controls how many candidates per piece are returned.
    The default of 3 keeps the Step-2 preview compact; Step-4 auto-
    assignment passes a much larger value so it can pick unique
    slabs across many pieces with identical dimensions (the matcher
    otherwise returns the same 3 lowest-waste slabs for every piece
    in a tile-uniform layout, starving the assignment of choices).
    Clamped at 200 to keep response bodies bounded.
    """
    pieces: list[InventoryMatchPiece]
    allow_rotation: bool = True
    top_k: int | None = None


def _empty_match_piece(
    p: "InventoryMatchPiece", dims: tuple[float, float, bool],
) -> dict:
    """A no-inventory match row using floor-clipped required dims."""
    req_w, req_h, clipped = dims
    return {
        "piece_id": p.piece_id,
        "required_width_mm": req_w,
        "required_height_mm": req_h,
        "required_area_m2": round((req_w * req_h) / 1_000_000.0, 4),
        "clipped_to_floor": clipped,
        "status": "no_match",
        "candidates": [],
    }


@router.post("/api/demo-layouts/{demo_id}/match-inventory")
def match_demo_inventory(
    demo_id: str, body: MatchInventoryRequest,
) -> dict:
    """For each piece in the request, return the top inventory slabs
    that can cover it.

    This is a READ-ONLY preview — no slab is reserved, the same
    slab can match multiple pieces. The final assignment layer
    (later milestone) will tighten this into one-slab-per-piece
    with global waste optimisation.

    Inventory source is pinned to the project-wide clean-slabs JSON
    (see ``SAMPLE_INVENTORY_PATH``). When the inventory layer becomes
    per-project this resolution will move into the demo registry.
    """
    if demo_id not in DEMOS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        # Operator set an env override to a nonexistent file. That
        # is a config error, not something the frontend can fix.
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    # Load the demo floor so we can clip each piece to it: the required
    # slab size is the piece intersected with the floor, never the raw
    # tile rectangle when part of it spills past the boundary.
    from placement_engine.layout.floor_clip import clipped_required_dims
    _floor = None
    _dxf_path = Path(DEMOS[demo_id]["dxf"])
    if _dxf_path.exists():
        _floor = load_target_geometry_from_dxf(_dxf_path)

    def _required_dims(p: "InventoryMatchPiece") -> tuple[float, float, bool]:
        """(width, height, clipped_to_floor) for one requested piece."""
        if p.polygon and _floor is not None:
            poly = [(float(x), float(y)) for x, y in p.polygon]
            return clipped_required_dims(poly, _floor)
        return float(p.nominal_width_mm), float(p.nominal_height_mm), False

    if source.is_empty:
        # No inventory uploaded yet — return an empty candidate
        # list per piece so the frontend can render "no inventory"
        # instead of crashing. Same shape as a populated response.
        return {
            "demo_id": demo_id,
            "inventory": _empty_inventory_info_dict(source),
            "inventory_path": None,
            "inventory_count": 0,
            "allow_rotation": body.allow_rotation,
            "pieces": [
                _empty_match_piece(p, _required_dims(p))
                for p in body.pieces
            ],
            "summary": {
                "exact_fit": 0, "multiple_options": 0,
                "matched": 0, "no_match": len(body.pieces),
                "total_pieces": len(body.pieces),
            },
        }
    result = load_inventory_slabs(source.path)
    # Resolve top_k. None / unset → matcher default (3). Anything >0
    # is clamped to 200 (matches what any sensible UI could display
    # without choking on the response body).
    effective_top_k: int | None = None
    if body.top_k is not None and body.top_k > 0:
        effective_top_k = min(int(body.top_k), 200)

    pieces_out = []
    by_status: dict[str, int] = {}
    for p in body.pieces:
        req_w, req_h, clipped = _required_dims(p)
        kwargs: dict = {"allow_rotation": body.allow_rotation}
        if effective_top_k is not None:
            kwargs["top_k"] = effective_top_k
        status, candidates = match_piece(
            req_w, req_h, result.slabs,
            **kwargs,
        )
        by_status[status] = by_status.get(status, 0) + 1
        pieces_out.append({
            "piece_id": p.piece_id,
            "required_width_mm": req_w,
            "required_height_mm": req_h,
            "required_area_m2": round((req_w * req_h) / 1_000_000.0, 4),
            "clipped_to_floor": clipped,
            "status": status,
            "candidates": [candidate_to_dict(c) for c in candidates],
        })

    return {
        "demo_id": demo_id,
        "inventory": _inventory_info_dict(source, result),
        # Legacy top-level fields, kept until the frontend stops
        # reading them. New frontend code should use ``inventory``.
        "inventory_path": _relative_to_root(source.path),
        "inventory_count": result.valid_count,
        "allow_rotation": body.allow_rotation,
        "pieces": pieces_out,
        "summary": {
            "exact_fit": by_status.get("exact_fit", 0),
            "multiple_options": by_status.get("multiple_options", 0),
            "matched": by_status.get("matched", 0),
            "no_match": by_status.get("no_match", 0),
            "total_pieces": len(body.pieces),
        },
    }


# ---------------------------------------------------------------------------
# GET /api/inventory/info
# ---------------------------------------------------------------------------


@router.get("/api/inventory/info")
def get_inventory_info() -> dict:
    """Report which inventory the API is currently using.

    On a fresh install with no upload yet, returns the ``empty``
    source with zero counts so the UI can render "no inventory
    uploaded yet" instead of a 500. Real errors — an env override
    pointing at a nonexistent file — still surface as 500.
    """
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if source.is_empty:
        return _empty_inventory_info_dict(source)
    result = load_inventory_slabs(source.path)
    return _inventory_info_dict(source, result)


def _empty_inventory_info_dict(source) -> dict:
    """Response shape when no inventory has been uploaded yet.

    Same top-level keys as the populated response so the frontend
    only has to check ``valid_count`` (or ``source_label``) to
    decide whether to prompt the designer to upload.
    """
    return {
        "source_label": source.source_label,
        "source_description": source_label_description(source.source_label),
        "source_path": None,
        "valid_count": 0,
        "skipped_count": 0,
        "total_records": 0,
        "stats": None,
    }


def _inventory_info_dict(source, result) -> dict:
    """Shared serialiser for the inventory header block. Both the
    matcher response and the info endpoint use it so the frontend
    sees the same fields in both places.

    0.1.44 — also embeds dimensional statistics (median / mean /
    min / max width × height + slab count) so the Step-3 panel can
    display "median 1790 × 1730 mm · 8 valid slabs" and the user
    can pick the layout-grid size from real numbers, not assumed
    defaults. Stats are skipped (set to None) when the inventory
    has no valid slabs — the engine would refuse to compute them
    in that case anyway.
    """
    from placement_engine.layout.inventory_stats import (
        compute_inventory_dimension_summary,
    )

    stats: dict | None = None
    if result.valid_count > 0:
        try:
            summary = compute_inventory_dimension_summary(result.slabs)
            stats = summary.to_dict()
            # Consistency hint: if the spread between min and max is
            # huge (more than 2× the median), the inventory is bi-modal
            # or contains outliers. Layout sizing from median is still
            # the right call but the UI should warn the designer.
            spread_w = (
                (stats["max_width_mm"] - stats["min_width_mm"])
                / stats["median_width_mm"]
                if stats["median_width_mm"] > 0 else 0.0
            )
            spread_h = (
                (stats["max_height_mm"] - stats["min_height_mm"])
                / stats["median_height_mm"]
                if stats["median_height_mm"] > 0 else 0.0
            )
            stats["is_inconsistent"] = spread_w > 1.0 or spread_h > 1.0
        except Exception as exc:  # pragma: no cover - defensive
            log.warning("inventory stats failed: %s", exc)
            stats = None

    from placement_engine.inventory.fingerprint import inventory_fingerprint

    return {
        "source_label": source.source_label,
        "source_description": source_label_description(source.source_label),
        "source_path": _relative_to_root(source.path),
        "valid_count": result.valid_count,
        "skipped_count": result.skipped_count,
        "total_records": result.total_records,
        "stats": stats,
        # Stale-layout detection: a stable hash of the standardized
        # usable stock. The frontend persists this alongside a
        # generated layout and re-generates when it no longer matches
        # the active inventory (see Part 1/3 of the layout spec).
        "inventory_fingerprint": inventory_fingerprint(result.slabs),
    }


def _relative_to_root(path: Path | None) -> str | None:
    """Return ``path`` relative to PROJECT_ROOT when possible, else as
    its full POSIX form. Returns None when ``path`` is None (empty
    inventory state) so the frontend can render "no inventory"."""
    if path is None:
        return None
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# POST /api/inventory/upload — Step 3 real upload (Excel + photos)
# ---------------------------------------------------------------------------


@router.post("/api/inventory/upload")
async def upload_inventory(
    excel: UploadFile = File(...),
    images: list[UploadFile] = File(default=[]),
) -> dict:
    """Receive an Excel file + slab photos, run the slab-intake
    pipeline, and make the result the active inventory.

    Multipart form fields:
      * ``excel`` — single Excel file (.xlsx / .xls)
      * ``images`` — zero or more image files (jpg / png / etc.)

    Photo matching: the pipeline reads the image filenames (NOT the
    bytes). Filenames carry the suffix-based identifier the project
    has shipped with since V1 — see
    ``placement_engine.slab_intake.pipeline._pick_suffix_candidate``
    for the canonical algorithm. Files whose stems don't map to any
    Excel row come back in ``summary.unmatched_photos`` so the
    designer can fix the naming and re-upload.

    Returns the summary the Step-3 panel renders directly + the
    session id (kept for traceability; not required by other
    endpoints since only one upload is active at a time).
    """
    if not excel.filename:
        raise HTTPException(status_code=400, detail="missing excel file")
    excel_bytes = await excel.read()
    if not excel_bytes:
        raise HTTPException(status_code=400, detail="excel file is empty")

    image_payloads: list[tuple[str, bytes]] = []
    for f in images:
        if not f.filename:
            continue
        data = await f.read()
        if not data:
            continue
        image_payloads.append((f.filename, data))

    try:
        session = process_upload(
            excel_bytes=excel_bytes,
            excel_filename=excel.filename,
            images=image_payloads,
        )
    except ValueError as exc:
        # Structured pipeline errors (missing required columns,
        # empty file, sheet unreadable) — surface them verbatim so
        # the frontend can render the actual reason instead of a
        # "failed to parse upload" wrapper.
        log.warning("inventory upload rejected: %s", exc)
        raise HTTPException(
            status_code=400,
            detail={
                "error": "invalid_excel",
                "message": str(exc),
            },
        ) from exc
    except Exception as exc:
        log.exception("inventory upload failed")
        raise HTTPException(
            status_code=400,
            detail={
                "error": "upload_failed",
                "message": f"Failed to parse upload: {exc}",
            },
        ) from exc

    return {
        "session_id": session.session_id,
        "uploaded_at": session.uploaded_at,
        "excel_filename": session.excel_filename,
        "image_count": session.image_count,
        "summary": session.summary,
        # Per-stage server timing (ms) so the panel can show what took
        # long: write_images / parse_and_match / calibrate / write_inventory.
        "timings": session.summary.get("timings", {}),
    }


@router.get("/api/inventory/current")
def get_current_inventory() -> dict:
    """Report the currently active uploaded inventory, if any.

    Frontend uses this on boot to restore the Step-3 panel state after
    a refresh — the upload itself doesn't survive a server restart
    (tempdir-based storage), but while the server is up the panel can
    show the same summary the upload returned.
    """
    session = get_active_upload()
    if session is None:
        return {"active": False}
    return {
        "active": True,
        "session_id": session.session_id,
        "uploaded_at": session.uploaded_at,
        "excel_filename": session.excel_filename,
        "image_count": session.image_count,
        "summary": session.summary,
    }


@router.delete("/api/inventory/current")
def delete_current_inventory() -> dict:
    """Discard the active uploaded inventory, returning the matcher
    to the demo / real fallback. Used by the Step-3 "remove
    uploaded" button (not yet exposed in the UI but the route lives
    here so the cleanup path is testable)."""
    clear_active_upload()
    return {"active": False}


# ---------------------------------------------------------------------------
# Slab calibration — V1.2 Standardization
# ---------------------------------------------------------------------------


@router.get("/api/calibration/records")
def get_calibration_records() -> dict:
    """Return every calibration record in the active session plus a
    quick per-status count map. Used by the Step-3 calibration view."""
    from placement_engine.api.inventory_upload import (
        calibration_records_dict,
    )
    from placement_engine.calibration import count_by_status
    session = get_active_upload()
    if session is None:
        return {"active": False, "records": [], "counts": {
            "approved": 0, "needs_review": 0,
            "missing_photo": 0, "rejected": 0,
        }}
    return {
        "active": True,
        "session_id": session.session_id,
        "factory_policy_version": "1.0",
        "records": calibration_records_dict(session),
        "counts": count_by_status(session.calibration_records),
    }


@router.get("/api/calibration/{slab_id}/original-image")
def get_calibration_original_image(slab_id: str):
    """Serve the raw uploaded photo for a slab. The manual-review
    modal draws its corner handles on top of this image."""
    from placement_engine.api.inventory_upload import get_active_upload
    session = get_active_upload()
    if session is None:
        raise HTTPException(status_code=404, detail="no active upload")
    rec = next(
        (r for r in session.calibration_records if r.slab_id == slab_id),
        None,
    )
    if rec is None:
        raise HTTPException(
            status_code=404, detail=f"unknown slab_id {slab_id!r}",
        )
    if not rec.original_image_path:
        raise HTTPException(
            status_code=404, detail=f"slab {slab_id!r} has no original photo",
        )
    img = Path(rec.original_image_path)
    if not img.exists():
        raise HTTPException(
            status_code=404, detail="original image missing on disk",
        )
    return FileResponse(img)


@router.get("/api/calibration/{slab_id}/calibrated-image")
def get_calibration_calibrated_image(slab_id: str):
    """Serve the perspective-corrected + edge-deducted image. This
    is what Layout Helper's canvas and the client PNG show."""
    from placement_engine.api.inventory_upload import get_active_upload
    session = get_active_upload()
    if session is None:
        raise HTTPException(status_code=404, detail="no active upload")
    rec = next(
        (r for r in session.calibration_records if r.slab_id == slab_id),
        None,
    )
    if rec is None or not rec.calibrated_image_path:
        raise HTTPException(
            status_code=404,
            detail=f"no calibrated image for slab {slab_id!r}",
        )
    img = Path(rec.calibrated_image_path)
    if not img.exists():
        raise HTTPException(
            status_code=404, detail="calibrated image missing on disk",
        )
    return FileResponse(img)


class ManualCornersBody(BaseModel):
    """Operator-confirmed corners from the manual-review modal.

    ``corners`` is a 4-length list of ``[x, y]`` pixel points in
    the SAME order as ``SlabCorners``: top-left, top-right,
    bottom-right, bottom-left. The frontend enforces this by
    naming its handles rather than relying on drag order.
    """
    corners: list[list[float]] = Field(default_factory=list)


@router.post("/api/calibration/{slab_id}/manual-corners")
def post_manual_corners(slab_id: str, body: ManualCornersBody) -> dict:
    """Re-rectify the slab with operator-supplied corners and mark
    the record approved."""
    from placement_engine.api.inventory_upload import update_manual_corners
    from placement_engine.calibration import SlabCorners
    try:
        corners = SlabCorners.from_iterable(body.corners)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        updated = update_manual_corners(slab_id, corners)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"record": updated.to_dict()}


class CalibrationStatusBody(BaseModel):
    status: str
    # Optional operator explanation, stored on the record when rejecting.
    reason: str | None = None


@router.post("/api/calibration/{slab_id}/status")
def post_calibration_status(
    slab_id: str, body: CalibrationStatusBody,
) -> dict:
    """Flip a calibration record between approved / rejected /
    needs_review. Missing_photo is set by the pipeline, not the UI.

    When ``status`` is ``rejected`` the optional ``reason`` is stored on
    the record so the Rejected section can show why."""
    from placement_engine.api.inventory_upload import set_calibration_status
    from placement_engine.calibration import CalibrationStatus
    try:
        status = CalibrationStatus(body.status)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"unknown status {body.status!r}",
        ) from exc
    if status == CalibrationStatus.MISSING_PHOTO:
        raise HTTPException(
            status_code=400,
            detail="missing_photo is set by the pipeline, not the UI",
        )
    try:
        updated = set_calibration_status(slab_id, status, reason=body.reason)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"record": updated.to_dict()}


@router.delete("/api/calibration/{slab_id}")
def delete_calibration(slab_id: str) -> dict:
    """Delete a rejected / missing-photo calibration record from the
    active session.

    Removes the record from memory, ``calibrations.json`` and the
    regenerated ``clean_slabs.json``, and drops any of its image files
    inside the project. Returns the refreshed ``{active, records,
    counts}`` so the frontend can update Step 3 without a reload.
    Approved / needs-review rows are load-bearing and yield 400."""
    from placement_engine.api.inventory_upload import (
        calibration_records_dict,
        delete_calibration_record,
    )
    from placement_engine.calibration import count_by_status
    try:
        deleted = delete_calibration_record(slab_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    session = get_active_upload()
    if session is None:
        # The delete emptied the session (all records gone).
        return {
            "deleted": True, "slab_id": deleted.slab_id,
            "active": False, "records": [],
            "counts": {
                "approved": 0, "needs_review": 0,
                "missing_photo": 0, "rejected": 0,
            },
        }
    return {
        "deleted": True,
        "slab_id": deleted.slab_id,
        "active": True,
        "records": calibration_records_dict(session),
        "counts": count_by_status(session.calibration_records),
    }


@router.post("/api/calibration/{slab_id}/replace-image")
async def post_replace_image(
    slab_id: str, image: UploadFile = File(...),
) -> dict:
    """Swap a slab's source photo and re-run calibration on it.

    Used by the manual-review modal's "Replace image" action so an
    operator can fix a bad photo without discarding the whole
    project. The new photo goes through the same classifier every
    other slab does — see ``replace_slab_image``."""
    from placement_engine.api.inventory_upload import replace_slab_image
    if not image.filename:
        raise HTTPException(status_code=400, detail="missing image file")
    data = await image.read()
    if not data:
        raise HTTPException(status_code=400, detail="image file is empty")
    try:
        updated = replace_slab_image(slab_id, image.filename, data)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"record": updated.to_dict()}


# ---------------------------------------------------------------------------
# GET /api/inventory/slab-image/{slab_id}
# ---------------------------------------------------------------------------


@router.get("/api/inventory/slab-crop-info/{slab_id}")
def get_slab_crop_info(slab_id: str) -> dict:
    """Tell the frontend whether an APPROVED calibrated image is
    available for this slab. Replaces the old green-box-only check —
    under V1.2 the calibrated image comes from the calibration
    pipeline regardless of source type.

    Returns ``{available: false}`` when no upload session is active
    OR when this slab's record isn't in the metadata map OR when its
    ``green_box_detected`` flag is false. Doesn't 404 (clients can
    call this for any slab id safely)."""
    active = get_active_upload()
    if active is None:
        return {"available": False, "reason": "no_active_upload"}
    rec = next(
        (r for r in active.calibration_records if r.slab_id == slab_id),
        None,
    )
    if rec is None:
        return {"available": False, "reason": "no_calibration_record"}
    if rec.calibration_status.value != "approved":
        return {
            "available": False,
            "reason": rec.calibration_status.value,
            "warnings": list(rec.warnings),
        }
    return {
        "available": True,
        "source_type": rec.source_type.value,
        "confidence_score": rec.calibration_confidence,
        "factory_policy_version": rec.factory_policy_version,
    }


@router.get("/api/inventory/slab-image/{slab_id}")
def get_slab_image(slab_id: str, crop: str | None = None):
    """Serve the on-disk photo for one slab in the active inventory.

    Used by the Step-4 candidate panel to show thumbnails. Returns
    404 when the slab id is unknown OR when the slab has no image
    on disk (the matcher's no-photo flag).

    Query parameter ``crop=safe-area`` (0.1.47) returns the cropped
    "green-box" usable area instead of the raw photo. When the green
    box could not be detected (or the crop pass didn't run), the
    endpoint falls back to the original image and sets
    ``X-Slab-Image-Crop: fallback`` so the UI can show a "safe crop
    not detected" warning. Without the query parameter, behaviour is
    unchanged — the full original image is served.
    """
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if source.is_empty:
        raise HTTPException(
            status_code=404,
            detail=f"unknown slab_id {slab_id!r} (no inventory uploaded yet)",
        )
    result = load_inventory_slabs(source.path)
    slab = next((s for s in result.slabs if s.slab_id == slab_id), None)
    if slab is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown slab_id {slab_id!r}",
        )
    if not slab.image_path:
        raise HTTPException(
            status_code=404,
            detail=f"slab {slab_id!r} has no image",
        )
    img_path = Path(slab.image_path)
    if not img_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"image file missing: {slab.image_path}",
        )

    if crop == "safe-area":
        # V1.2 — serve the CALIBRATED image (already usable-area
        # cropped) when an approved calibration exists. Falls back
        # to the original photo with an ``X-Slab-Image-Crop:
        # fallback`` header if the operator hasn't approved this
        # slab yet — the UI decides whether to surface the warning.
        active = get_active_upload()
        if active is not None:
            rec = next(
                (r for r in active.calibration_records if r.slab_id == slab_id),
                None,
            )
            if (
                rec is not None
                and rec.calibrated_image_path
                and rec.calibration_status.value == "approved"
            ):
                calibrated = Path(rec.calibrated_image_path)
                if calibrated.exists():
                    return FileResponse(
                        calibrated,
                        headers={"X-Slab-Image-Crop": "safe-area"},
                    )
        return FileResponse(
            img_path,
            headers={"X-Slab-Image-Crop": "fallback"},
        )

    return FileResponse(img_path)


# ---------------------------------------------------------------------------
# POST /api/demo-layouts/{demo_id}/export-dxf — factory cut plan
# ---------------------------------------------------------------------------


class ExportDxfPiece(BaseModel):
    """One finalised piece in the export request.

    Polygon is REQUIRED for the DXF (the boundary outline + cuts
    are the whole point of the file). All other geometric fields
    are nominal-rect data the route uses to label the piece and
    fall back to when the matcher response doesn't list this slab
    (e.g. user assigned a slab that has since been replaced)."""
    piece_id: str
    polygon: list[list[float]]
    nominal_width_mm: float
    nominal_height_mm: float


class ManufacturingPolicyBody(BaseModel):
    """Configurable manufacturing tolerances the fit check + writer
    honour. All numeric values are millimetres. Defaults match
    ``placement_engine.api.factory_layout.MarginPolicy``.

    ``profile`` picks which of the three named checks the fit
    validator runs (``strict`` — kerf + trim + tolerance,
    ``standard`` — kerf + tolerance, ``exact`` — geometry only).
    ``exact_edge_action`` decides how flush-with-slab fits are
    scored (``allow`` / ``warn`` / ``block``).
    """
    blade_kerf_mm: float = Field(default=3.0, ge=0.0)
    edge_trim_mm: float = Field(default=0.0, ge=0.0)
    tolerance_mm: float = Field(default=2.0, ge=0.0)
    # V1 defaults treat the imported slab as the usable area — the
    # confirmed factory policy already deducts 20 mm/side ONCE inside
    # calibration, so ``edge_trim_mm`` defaults to 0 here to avoid
    # deducting it again (see ``MarginPolicy`` for the reasoning). A
    # frontend that opts in to Advanced Factory Settings will
    # override these.
    profile: str = Field(default="exact")
    exact_edge_action: str = Field(default="allow")
    exact_edge_epsilon_mm: float = Field(default=0.5, ge=0.0)


class ExportDxfRequest(BaseModel):
    """POST body for the DXF export endpoint.

    The editor sends the FINALISED pieces (those the designer
    locked in at Step 2 → 3) plus the piece_id → slab_id map. The
    backend resolves slab metadata from the active inventory so the
    request stays small and the file stays consistent with whatever
    inventory the matcher is currently using.

    ``manufacturing_policy`` controls the blade kerf, edge trim and
    dimensional tolerance the factory-fit check applies. Omit to
    use the module defaults.

    ``project_name`` seeds the download filename
    (``ProjectName_FactoryCutPlan_Overview_YYYY-MM-DD.dxf``). The
    server sanitizes it to a filesystem-safe fragment; a missing or
    empty value falls back to the demo id.
    """
    pieces: list[ExportDxfPiece]
    assignments: dict[str, str | None]
    # Optional plan annotations — retained for the legacy floor-DXF
    # writer. The factory writer ignores them.
    doorways: list[list[list[float]]] = Field(default_factory=list)
    seams: list[list[list[float]]] = Field(default_factory=list)
    allow_rotation: bool = True
    manufacturing_policy: ManufacturingPolicyBody = Field(
        default_factory=ManufacturingPolicyBody,
    )
    project_name: str | None = None


class ValidateFactoryFitRequest(BaseModel):
    """Request body for the preflight fit endpoint. Same piece +
    assignment shape as ``ExportDxfRequest`` so the frontend can
    reuse its serializer, but without the plan-annotation fields."""
    pieces: list[ExportDxfPiece]
    assignments: dict[str, str | None]
    allow_rotation: bool = True
    manufacturing_policy: ManufacturingPolicyBody = Field(
        default_factory=ManufacturingPolicyBody,
    )


@router.post("/api/demo-layouts/{demo_id}/export-dxf")
def export_demo_dxf(demo_id: str, body: ExportDxfRequest):
    """Build a factory-readable DXF for the current Step-4 assignment.

    Refuses (400) when ANY piece has no slab assigned — the export
    is meant to be the production handoff, not a preview. Use the
    matcher's response only as a metadata fallback; piece geometry
    comes directly from the request body so dragged seams flow into
    the export.
    """
    meta = DEMOS.get(demo_id)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )
    dxf_path = Path(meta["dxf"])
    if not dxf_path.exists():
        raise HTTPException(
            status_code=500,
            detail=f"demo DXF missing on disk: {dxf_path}",
        )

    # Refuse incomplete assignments. We let the FRONTEND disable the
    # button preemptively but still guard here so a malformed request
    # can't slip through.
    unassigned = [
        p.piece_id for p in body.pieces
        if not body.assignments.get(p.piece_id)
    ]
    if not body.pieces:
        raise HTTPException(
            status_code=400, detail="no pieces supplied for export",
        )
    if unassigned:
        raise HTTPException(
            status_code=400,
            detail=(
                "cannot export DXF: "
                f"{len(unassigned)} of {len(body.pieces)} pieces are "
                f"unassigned (first few: {unassigned[:5]})"
            ),
        )

    # Resolve slab metadata (dimensions + serial) for the factory
    # layout. Same source the matcher uses so what the operator sees
    # in the DXF matches what the Step-4 UI showed.
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if source.is_empty:
        raise HTTPException(
            status_code=400,
            detail=(
                "No inventory uploaded yet — cannot resolve slab "
                "metadata for the DXF. Complete Step 3 first."
            ),
        )
    result = load_inventory_slabs(source.path)
    slab_by_id = {s.slab_id: s for s in result.slabs}

    policy = _policy_from_body(body.manufacturing_policy)
    assignments = _build_factory_assignments(
        body.pieces, body.assignments,
        slab_by_id, body.allow_rotation,
        floor=_demo_floor(demo_id),
    )
    fit_results = validate_factory_fit(assignments, policy)

    # Any failing piece blocks the export — the factory can't act on
    # a partial cut plan and a warned-only DXF invites production
    # mistakes.
    if not all_factory_ready(fit_results):
        failing = [
            {
                "piece_id": r.piece_id,
                "slab_id": r.slab_id,
                "verdict": r.verdict,
                "reason": r.reason,
                "margin_width_mm": round(r.margin_width_mm, 2),
                "margin_height_mm": round(r.margin_height_mm, 2),
            }
            for r in fit_results if not r.factory_ready
        ]
        raise HTTPException(
            status_code=400,
            detail={
                "error": "manufacturing_fit_failed",
                "message": (
                    f"{len(failing)} of {len(fit_results)} pieces do not "
                    "meet manufacturing tolerances — export is blocked."
                ),
                "failing": failing,
            },
        )

    payload = build_factory_dxf_bytes(
        demo_id=demo_id,
        assignments=assignments,
        policy=policy,
        fit_results=fit_results,
    )

    project = sanitize_filename_component(
        body.project_name or demo_id, fallback=demo_id,
    )
    from datetime import date
    filename = _overview_filename(project, date.today().isoformat())
    from fastapi.responses import Response
    return Response(
        content=payload,
        media_type="application/dxf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


class ExportFactoryPackageRequest(ExportDxfRequest):
    """Same shape as ``ExportDxfRequest`` — the ZIP export is a
    superset of the single-DXF export. The extra file is the
    per-slab set produced by ``build_single_slab_dxf_bytes``."""


@router.post("/api/demo-layouts/{demo_id}/export-factory-package")
def export_demo_factory_package(
    demo_id: str, body: ExportFactoryPackageRequest,
):
    """Bundle the overview DXF + one DXF per assigned slab into a
    single ZIP that the factory operator downloads once. Same
    manufacturing-fit gate as the single-DXF endpoint — every
    piece must be ``factory_ready`` or the request is refused.

    Filenames follow the V1.1 spec:
      * ``<Project>_FactoryCutPlan_Overview_YYYY-MM-DD.dxf``
      * ``<Project>_Slab_<SlabID>_CutPlan_YYYY-MM-DD.dxf``
    where ``<Project>`` and ``<SlabID>`` are sanitized so the
    resulting names are safe on Windows / macOS / Linux.
    """
    meta = DEMOS.get(demo_id)
    if meta is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )

    unassigned = [
        p.piece_id for p in body.pieces
        if not body.assignments.get(p.piece_id)
    ]
    if not body.pieces:
        raise HTTPException(
            status_code=400, detail="no pieces supplied for export",
        )
    if unassigned:
        raise HTTPException(
            status_code=400,
            detail=(
                "cannot export DXF: "
                f"{len(unassigned)} of {len(body.pieces)} pieces are "
                f"unassigned (first few: {unassigned[:5]})"
            ),
        )

    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if source.is_empty:
        raise HTTPException(
            status_code=400,
            detail=(
                "No inventory uploaded yet — the factory package "
                "needs slab metadata. Complete Step 3 first."
            ),
        )
    result = load_inventory_slabs(source.path)
    slab_by_id = {s.slab_id: s for s in result.slabs}

    policy = _policy_from_body(body.manufacturing_policy)
    assignments = _build_factory_assignments(
        body.pieces, body.assignments,
        slab_by_id, body.allow_rotation,
        floor=_demo_floor(demo_id),
    )
    fit_results = validate_factory_fit(assignments, policy)

    if not all_factory_ready(fit_results):
        failing = [
            {
                "piece_id": r.piece_id,
                "slab_id": r.slab_id,
                "verdict": r.verdict,
                "reason": r.reason,
                "margin_width_mm": round(r.margin_width_mm, 2),
                "margin_height_mm": round(r.margin_height_mm, 2),
            }
            for r in fit_results if not r.factory_ready
        ]
        raise HTTPException(
            status_code=400,
            detail={
                "error": "manufacturing_fit_failed",
                "message": (
                    f"{len(failing)} of {len(fit_results)} pieces do not "
                    "meet manufacturing tolerances — export is blocked."
                ),
                "failing": failing,
            },
        )

    project = sanitize_filename_component(
        body.project_name or demo_id, fallback=demo_id,
    )
    from datetime import date
    today = date.today().isoformat()

    overview_bytes = build_factory_dxf_bytes(
        demo_id=demo_id,
        assignments=assignments,
        policy=policy,
        fit_results=fit_results,
    )

    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(_overview_filename(project, today), overview_bytes)
        for slab_id, slab_assignments in group_by_slab(assignments).items():
            slab_component = slab_filename_component(slab_id)
            slab_bytes = build_single_slab_dxf_bytes(
                slab_assignments=slab_assignments,
                policy=policy,
                fit_results=fit_results,
            )
            zf.writestr(
                _slab_filename(project, slab_component, today),
                slab_bytes,
            )

    from fastapi.responses import Response
    zip_name = f"{project}_FactoryPackage_{today}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{zip_name}"',
        },
    )


def _overview_filename(project: str, iso_date: str) -> str:
    return f"{project}_FactoryCutPlan_Overview_{iso_date}.dxf"


def _slab_filename(project: str, slab_component: str, iso_date: str) -> str:
    return f"{project}_Slab_{slab_component}_CutPlan_{iso_date}.dxf"


# ---------------------------------------------------------------------------
# Preflight fit check — read-only endpoint the frontend calls before
# enabling the "Export factory DXF" button. Same code path the export
# endpoint uses internally, so the two never disagree.
# ---------------------------------------------------------------------------


@router.post("/api/demo-layouts/{demo_id}/validate-factory-fit")
def validate_demo_factory_fit(demo_id: str, body: ValidateFactoryFitRequest):
    if demo_id not in DEMOS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown demo_id {demo_id!r}; "
                   f"available: {sorted(DEMOS.keys())}",
        )
    if not body.pieces:
        return {
            "results": [],
            "factory_ready": False,
            "reason": "no pieces supplied",
        }
    try:
        source = resolve_inventory_source(PROJECT_ROOT)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if source.is_empty:
        return {
            "policy": {
                "blade_kerf_mm": body.manufacturing_policy.blade_kerf_mm,
                "edge_trim_mm": body.manufacturing_policy.edge_trim_mm,
                "tolerance_mm": body.manufacturing_policy.tolerance_mm,
                "profile": body.manufacturing_policy.profile,
                "exact_edge_action": body.manufacturing_policy.exact_edge_action,
                "exact_edge_epsilon_mm": body.manufacturing_policy.exact_edge_epsilon_mm,
            },
            "results": [],
            "factory_ready": False,
            "reason": "no inventory uploaded",
        }
    result = load_inventory_slabs(source.path)
    slab_by_id = {s.slab_id: s for s in result.slabs}

    policy = _policy_from_body(body.manufacturing_policy)
    assignments = _build_factory_assignments(
        body.pieces, body.assignments,
        slab_by_id, body.allow_rotation,
        floor=_demo_floor(demo_id),
    )
    fit_results = validate_factory_fit(assignments, policy)
    return {
        "policy": {
            "blade_kerf_mm": policy.blade_kerf_mm,
            "edge_trim_mm": policy.edge_trim_mm,
            "tolerance_mm": policy.tolerance_mm,
            "profile": policy.profile,
            "exact_edge_action": policy.exact_edge_action,
            "exact_edge_epsilon_mm": policy.exact_edge_epsilon_mm,
        },
        "results": [_fit_result_to_dict(r) for r in fit_results],
        "factory_ready": all_factory_ready(fit_results),
        "unassigned_count": sum(
            1 for p in body.pieces if not body.assignments.get(p.piece_id)
        ),
    }


def _policy_from_body(body: ManufacturingPolicyBody) -> MarginPolicy:
    # Guard against unexpected profile / exact_edge_action values
    # coming off the wire — silently fall back to the defaults
    # rather than raising, so a stale frontend never breaks the
    # export flow.
    profile = body.profile if body.profile in {"strict", "standard", "exact"} else "standard"
    edge = body.exact_edge_action if body.exact_edge_action in {"allow", "warn", "block"} else "warn"
    return MarginPolicy(
        blade_kerf_mm=body.blade_kerf_mm,
        edge_trim_mm=body.edge_trim_mm,
        tolerance_mm=body.tolerance_mm,
        profile=profile,
        exact_edge_action=edge,
        exact_edge_epsilon_mm=body.exact_edge_epsilon_mm,
    )


def _demo_floor(demo_id: str):
    """Load a demo's floor ``TargetGeometry`` (or None if the DXF is
    missing). Used to clip pieces to the boundary before export/fit."""
    meta = DEMOS.get(demo_id)
    if meta is None:
        return None
    dxf_path = Path(meta["dxf"])
    if not dxf_path.exists():
        return None
    return load_target_geometry_from_dxf(dxf_path)


def _build_factory_assignments(
    pieces: list[ExportDxfPiece],
    assignments: dict[str, str | None],
    slab_by_id: dict,
    allow_rotation: bool,
    floor=None,
) -> list[AssignmentInput]:
    """Turn the wire payload into ``AssignmentInput`` records the
    fit checker + writer consume. Re-runs the matcher per piece so
    the rotation and waste fields agree with what the UI showed.

    ``floor`` (a ``TargetGeometry``) clips each piece to the real floor
    boundary first: the fabricated stone — and therefore the fit check,
    the cut dimensions AND the exported polygon — is the in-floor
    intersection, never a tile rectangle that overhangs the boundary.
    """
    from placement_engine.layout.floor_clip import clip_piece_to_floor
    out: list[AssignmentInput] = []
    for p in pieces:
        slab_id = assignments.get(p.piece_id)
        if not slab_id:
            continue  # caller has already refused these cases
        slab = slab_by_id.get(slab_id)
        slab_w = float(slab.width_mm) if slab else 0.0
        slab_h = float(slab.height_mm) if slab else 0.0
        slab_serial = getattr(slab, "serial_number", None) if slab else None
        excel_w = (
            float(slab.excel_width_mm)
            if slab is not None and slab.excel_width_mm else slab_w
        )
        excel_h = (
            float(slab.excel_height_mm)
            if slab is not None and slab.excel_height_mm else slab_h
        )

        # Clip the piece to the floor so no out-of-boundary material is
        # exported or fit-checked. Falls back to the raw polygon when
        # there's no floor or the clip is degenerate.
        raw_polygon = [(float(x), float(y)) for x, y in p.polygon]
        clip_polygon = raw_polygon
        if floor is not None and raw_polygon:
            ring, _clipped = clip_piece_to_floor(raw_polygon, floor)
            if ring:
                clip_polygon = ring
        xs = [pt[0] for pt in clip_polygon] if clip_polygon else [0.0]
        ys = [pt[1] for pt in clip_polygon] if clip_polygon else [0.0]
        req_w = (max(xs) - min(xs)) if clip_polygon else p.nominal_width_mm
        req_h = (max(ys) - min(ys)) if clip_polygon else p.nominal_height_mm

        rotation_needed = False
        waste_fraction: float | None = None
        cut_w = req_w
        cut_h = req_h
        if slab is not None:
            status, candidates = match_piece(
                req_w, req_h,
                [slab],
                allow_rotation=allow_rotation,
            )
            if candidates:
                rotation_needed = candidates[0].rotation_needed
                waste_fraction = candidates[0].waste_fraction
                cut_w = candidates[0].cut_width_mm
                cut_h = candidates[0].cut_height_mm

        out.append(AssignmentInput(
            piece_id=p.piece_id,
            polygon=clip_polygon,
            cut_width_mm=cut_w,
            cut_height_mm=cut_h,
            slab_id=slab_id,
            slab_width_mm=slab_w,
            slab_height_mm=slab_h,
            rotation_needed=rotation_needed,
            waste_fraction=waste_fraction,
            slab_serial=slab_serial,
            excel_width_mm=excel_w,
            excel_height_mm=excel_h,
        ))
    return out


def _fit_result_to_dict(r) -> dict:
    return {
        "piece_id": r.piece_id,
        "slab_id": r.slab_id,
        "verdict": r.verdict,
        "factory_ready": r.factory_ready,
        "reason": r.reason,
        "piece_width_mm": round(r.piece_width_mm, 2),
        "piece_height_mm": round(r.piece_height_mm, 2),
        "slab_width_mm": round(r.slab_width_mm, 2),
        "slab_height_mm": round(r.slab_height_mm, 2),
        "rotation_needed": r.rotation_needed,
        "usable_width_mm": round(r.usable_width_mm, 2),
        "usable_height_mm": round(r.usable_height_mm, 2),
        "margin_width_mm": round(r.margin_width_mm, 2),
        "margin_height_mm": round(r.margin_height_mm, 2),
        "geometric_margin_width_mm": round(r.geometric_margin_width_mm, 2),
        "geometric_margin_height_mm": round(r.geometric_margin_height_mm, 2),
        "manufacturing_margin_width_mm": round(r.manufacturing_margin_width_mm, 2),
        "manufacturing_margin_height_mm": round(r.manufacturing_margin_height_mm, 2),
        "profile": r.profile,
    }

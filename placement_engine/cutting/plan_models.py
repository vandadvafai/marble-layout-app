"""Versioned input / output models for the cut-plan engine (contract v1).

INPUT is what AVANDAD OS sends: slabs and pieces in centimetres, defect
positions as fractions from the slab's TOP LEFT corner.

OUTPUT is millimetres, origin at the slab's BOTTOM LEFT corner, ``x``
along the slab length and ``y`` along the slab width. The single place
that converts between the two is ``placement_engine.cutting.units``.

See ``docs/ENGINE_CONTRACT.md`` for a worked example.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from placement_engine.cutting.rules import CuttingRules

CONTRACT_VERSION = "1"

Ownership = Literal["company", "customer"]
Material = Literal["marble", "granite", "quartzite", "other"]
DefectAction = Literal["avoid", "show"]
OffcutClass = Literal["keep_as_stock", "return_to_customer", "sample", "discard"]
Objective = Literal["least_waste", "largest_offcut", "fewest_cuts"]


class _In(BaseModel):
    # Codes and ids must come through exactly as given: no whitespace
    # stripping, no case folding.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


class DefectIn(_In):
    id: str
    type: str = ""
    action: DefectAction = "avoid"
    # Top-left corner of the defect box, as fractions of the slab length
    # (x, from the left) and slab width (y, from the TOP).
    x: Optional[float] = None
    y: Optional[float] = None
    length_cm: Optional[float] = None
    width_cm: Optional[float] = None


class SlabIn(_In):
    slab_id: str = Field(min_length=1)
    serial: str = ""
    length_cm: float = Field(gt=0)
    width_cm: float = Field(gt=0)
    thickness_cm: Optional[float] = Field(default=None, gt=0)
    ownership: Ownership = "company"
    material: Material = "other"
    finish: str = ""
    defects: list[DefectIn] = Field(default_factory=list)


class PieceIn(_In):
    code: str = Field(min_length=1)
    quantity: int = Field(default=1, ge=1, le=5000)
    length_cm: float = Field(gt=0)
    width_cm: float = Field(gt=0)
    # Optional real outline: points in cm measured from the piece's own
    # TOP LEFT corner (x to the right, y downwards), inside the
    # length_cm x width_cm box.
    outline: Optional[list[tuple[float, float]]] = None
    has_curved_edges: bool = False
    slab_id: Optional[str] = None
    can_rotate: bool = True


class CutPlanRequest(_In):
    contract_version: str = CONTRACT_VERSION
    slabs: list[SlabIn] = Field(min_length=1, max_length=500)
    pieces: list[PieceIn] = Field(default_factory=list, max_length=5000)
    # Any subset of the cutting rules. Bare values or {value, kind, status}.
    rules: dict[str, Any] = Field(default_factory=dict)
    max_options: int = Field(default=3, ge=1, le=3)


# ---------------------------------------------------------------------------
# Output (also the shape of a designer-edited plan sent back for checking)
# ---------------------------------------------------------------------------


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=False)


class PlacedPiece(_Out):
    code: str
    instance: int
    x_mm: float
    y_mm: float
    length_mm: float   # size along x AS PLACED (after rotation)
    width_mm: float    # size along y AS PLACED (after rotation)
    rotation_deg: Literal[0, 90] = 0
    # Real outline in slab coordinates, when the piece is not a rectangle.
    outline_mm: Optional[list[tuple[float, float]]] = None
    flags: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Cut(_Out):
    order: int
    orientation: Literal["horizontal", "vertical"]
    # Centre line of the blade.
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    length_mm: float
    blade_width_mm: float
    edge_to_edge: bool = False
    stops_inside_slab: bool = False
    shared: bool = False
    serves: list[str] = Field(default_factory=list)


class OffcutOut(_Out):
    x_mm: float
    y_mm: float
    length_mm: float
    width_mm: float
    area_m2: float
    classification: OffcutClass
    contains_defect: bool = False


class DefectOut(_Out):
    id: str
    type: str = ""
    action: DefectAction
    x_mm: float
    y_mm: float
    length_mm: float
    width_mm: float


class SlabPlan(_Out):
    slab_id: str
    serial: str = ""
    length_mm: float
    width_mm: float
    ownership: Ownership = "company"
    material: Material = "other"
    pieces: list[PlacedPiece] = Field(default_factory=list)
    cuts: list[Cut] = Field(default_factory=list)
    offcuts: list[OffcutOut] = Field(default_factory=list)
    defects: list[DefectOut] = Field(default_factory=list)
    used_area_m2: float = 0.0
    waste_pct: float = 0.0
    shared_cuts: int = 0
    cuts_stopping_inside: int = 0
    warnings: list[str] = Field(default_factory=list)


class UnplacedPiece(_Out):
    code: str
    instance: int
    length_mm: float
    width_mm: float
    slab_id: Optional[str] = None
    reason: str


class CheckIssue(_Out):
    rule: str
    slab_id: Optional[str] = None
    pieces: list[str] = Field(default_factory=list)
    message: str


class CheckReport(_Out):
    passed: bool
    errors: list[CheckIssue] = Field(default_factory=list)
    warnings: list[CheckIssue] = Field(default_factory=list)
    checks_run: list[str] = Field(default_factory=list)
    not_checked: list[str] = Field(default_factory=list)


class OptionFigures(_Out):
    pieces_placed: int = 0
    pieces_not_placed: int = 0
    slabs_used: int = 0
    used_area_m2: float = 0.0
    slab_area_m2: float = 0.0
    waste_pct: float = 0.0
    scrap_area_m2: float = 0.0
    largest_offcut_m2: float = 0.0
    cuts: int = 0
    shared_cuts: int = 0
    cuts_stopping_inside: int = 0
    total_cut_length_m: float = 0.0


class PlanOption(_Out):
    objective: Objective
    also_best_for: list[Objective] = Field(default_factory=list)
    figures: OptionFigures = Field(default_factory=OptionFigures)
    slabs: list[SlabPlan] = Field(default_factory=list)
    unplaced: list[UnplacedPiece] = Field(default_factory=list)
    unused_slab_ids: list[str] = Field(default_factory=list)
    check: Optional[CheckReport] = None


class CutPlanResponse(_Out):
    contract_version: str = CONTRACT_VERSION
    engine_version: str = ""
    units: str = "mm, origin bottom-left of the slab, x along the slab length"
    options: list[PlanOption] = Field(default_factory=list)
    rules_used: CuttingRules
    unconfirmed_rules: list[str] = Field(default_factory=list)
    rules_not_checked: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class CutPlanCheckRequest(_In):
    contract_version: str = CONTRACT_VERSION
    slabs: list[SlabIn] = Field(min_length=1, max_length=500)
    pieces: list[PieceIn] = Field(default_factory=list, max_length=5000)
    rules: dict[str, Any] = Field(default_factory=dict)
    # The plan to check: one option as returned by /cut-plans, possibly
    # edited by the designer. Cuts may be left out; they are then worked
    # out from the piece positions and returned.
    plan: dict[str, Any]
    # True = ignore any cuts in the plan and work them (and the offcuts
    # and figures) out again from the piece positions. Use this after the
    # designer has moved pieces.
    recompute_cuts: bool = False


class CutPlanCheckResponse(_Out):
    contract_version: str = CONTRACT_VERSION
    engine_version: str = ""
    check: CheckReport
    plan: PlanOption
    cuts_were_derived: bool = False
    rules_used: CuttingRules
    unconfirmed_rules: list[str] = Field(default_factory=list)
    rules_not_checked: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CutPlanDxfRequest(_In):
    contract_version: str = CONTRACT_VERSION
    slabs: list[SlabIn] = Field(min_length=1, max_length=500)
    pieces: list[PieceIn] = Field(default_factory=list, max_length=5000)
    rules: dict[str, Any] = Field(default_factory=dict)
    # Either send the (possibly edited) plan to export, or name the
    # objective and let the engine plan it again.
    plan: Optional[dict[str, Any]] = None
    objective: Objective = "least_waste"
    include_png: bool = True
    project_name: str = ""

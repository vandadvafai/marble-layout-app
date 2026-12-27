"""Versioned input / output models for the cut-plan engine (contract v3).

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

CONTRACT_VERSION = "3"

Ownership = Literal["company", "customer"]
Material = Literal["marble", "granite", "quartzite", "other"]
DefectAction = Literal["avoid", "show", "ask"]
OffcutClass = Literal["keep_as_stock", "return_to_customer", "sample", "discard"]
Objective = Literal[
    "least_waste", "largest_offcut", "fewest_cuts", "with_approval",
    "with_lifting", "with_moved_part",
]
LiftAction = Literal["lift_piece", "move_part"]
Language = Literal["fa", "en"]
SlabStatus = Literal["ok_to_cut", "cracked_ok", "checked_ok", "not_cleared"]
Pattern = Literal["random", "fixed", "vein_matched", "bookmatch"]
Rotation = Literal[0, 90, 180, 270]


class _In(BaseModel):
    # Codes and ids must come through exactly as given: no whitespace
    # stripping, no case folding.
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


class DefectIn(_In):
    id: str
    # "blue"  = broken, cannot be fixed: no piece may ever lie over it.
    # "resin" = black or white sticker, can be repaired: allowed, with a
    #           warning.
    # Anything else follows ``action``.
    type: str = ""
    # "avoid" = never under a piece. "show" = allowed, with a warning.
    # "ask" = keep off it if possible, otherwise use it and mark the piece
    # needs_approval. Left out: "avoid" for blue (always), "show" for
    # resin, "avoid" for any other type.
    action: Optional[DefectAction] = None
    # Fractions of the slab length (x, from the left) and slab width (y,
    # from the TOP): the CENTRE of the mark. With a size the defect is a
    # box centred there; without a size it is a point.
    x: Optional[float] = None
    y: Optional[float] = None
    length_cm: Optional[float] = None
    width_cm: Optional[float] = None
    # The real shape of the damage (a broken corner): [x, y] points in
    # the same fractions as x and y. When given it replaces the box.
    polygon: Optional[list[tuple[float, float]]] = None


class SlabIn(_In):
    slab_id: str = Field(min_length=1)
    serial: str = ""
    length_cm: float = Field(gt=0)
    width_cm: float = Field(gt=0)
    thickness_cm: Optional[float] = Field(default=None, gt=0)
    ownership: Ownership = "company"
    material: Material = "other"
    # Dense stone (black granite): thinner strips hold. Left out = not
    # known, and the stricter minimum width is used.
    dense: Optional[bool] = None
    finish: str = ""
    defects: list[DefectIn] = Field(default_factory=list)
    # A slab with status "not_cleared", or with no status, is never used.
    status: Optional[SlabStatus] = None
    slab_group: Optional[str] = None
    plus_mark: bool = False
    # False = the size was not measured. The slab is used, with a warning,
    # and its plan is marked needs_approval.
    size_confirmed: bool = True
    # The real stone edge: points in mm measured from the BOTTOM LEFT
    # corner of the usable rectangle (x along the length, y up). The
    # stone usually reaches past the usable rectangle, so values can be
    # negative.
    outline_mm: Optional[list[tuple[float, float]]] = None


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
    # True = reserve and cut the full length x width rectangle; the
    # outline is shaped later.
    cut_whole: bool = False
    slab_id: Optional[str] = None
    # The piece may only come from a slab whose slab_group is the same.
    required_group: Optional[str] = None
    can_rotate: bool = True
    # A vein-locked piece keeps its slab, position and rotation. It needs
    # slab_id, x_mm and y_mm (bottom-left corner of the piece as placed,
    # in mm from the slab's bottom-left corner) and a quantity of 1.
    vein_locked: bool = False
    x_mm: Optional[float] = None
    y_mm: Optional[float] = None
    rotation_deg: Rotation = 0


class CutPlanRequest(_In):
    contract_version: str = CONTRACT_VERSION
    slabs: list[SlabIn] = Field(min_length=1, max_length=500)
    pieces: list[PieceIn] = Field(default_factory=list, max_length=5000)
    # Any subset of the cutting rules. Bare values or {value, kind, status}.
    rules: dict[str, Any] = Field(default_factory=dict)
    max_options: int = Field(default=3, ge=1, le=3)
    pattern: Pattern = "random"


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
    rotation_deg: Rotation = 0
    # Real outline in slab coordinates, when the piece is not a rectangle.
    outline_mm: Optional[list[tuple[float, float]]] = None
    cut_whole: bool = False
    vein_locked: bool = False
    # How far the piece reaches past the usable rectangle (0 = inside).
    outside_usable_mm: float = 0.0
    needs_approval: bool = False
    # How far the piece was moved from where it was drawn, to make room
    # for the blade between touching pieces: [dx, dy] in mm.
    moved_mm: Optional[tuple[float, float]] = None
    flags: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CutPart(_Out):
    """One go of the saw on a line that is too long for the machine. The
    stone is moved between two parts."""

    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    length_mm: float   # on the stone


class LiftingStep(_Out):
    """STOP: the operator stops the blade after cut ``after_cut`` and
    lifts something out of the way before going on."""

    stop: int                       # 1, 2, 3 ... on this slab
    after_cut: int
    # "lift_piece" = lift finished pieces, already cut free on all sides.
    # "move_part"  = no piece in the way is finished yet: move a separated
    #                part of the slab, with these pieces in it, aside. They
    #                are cut there afterwards.
    action: LiftAction = "lift_piece"
    pieces: list[str] = Field(default_factory=list)
    # move_part: the cut that separates the part.
    along_cut: Optional[int] = None
    # The cuts that need the room.
    makes_room_for: list[int] = Field(default_factory=list)
    text: str = ""


class Cut(_Out):
    order: int
    orientation: Literal["horizontal", "vertical"]
    # Centre line of the blade.
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    length_mm: float
    blade_width_mm: float
    edge_to_edge: bool = False
    # Only after a "move_part" step: the cut runs right through the part
    # it is cutting, which was moved away from the rest of the slab.
    through_part: bool = False
    stops_inside_slab: bool = False
    shared: bool = False
    serves: list[str] = Field(default_factory=list)
    # The length on the real stone (the same as length_mm when the stone
    # outline is not known). This is what the machine limits look at.
    machine_length_mm: Optional[float] = None
    # Over cut_length_normal_mm, but still possible in one go.
    near_machine_limit: bool = False
    # Over cut_length_max_mm: the parts, in order. The stone is moved
    # between two parts. Empty = cut in one go.
    parts: list[CutPart] = Field(default_factory=list)
    stone_moves: int = 0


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
    # False = a sticker marking a point; the damage size is not known.
    size_known: bool = True
    polygon_mm: Optional[list[tuple[float, float]]] = None


class SlabPlan(_Out):
    slab_id: str
    serial: str = ""
    length_mm: float
    width_mm: float
    ownership: Ownership = "company"
    material: Material = "other"
    dense: Optional[bool] = None
    status: Optional[SlabStatus] = None
    slab_group: Optional[str] = None
    plus_mark: bool = False
    size_confirmed: bool = True
    # True when the slab's size is not confirmed: measure it first.
    needs_approval: bool = False
    stone_outline_mm: Optional[list[tuple[float, float]]] = None
    pieces: list[PlacedPiece] = Field(default_factory=list)
    # In the suggested order. The operator may change it or skip a line,
    # but nothing planned after a STOP may be cut before it.
    cuts: list[Cut] = Field(default_factory=list)
    lifting_steps: list[LiftingStep] = Field(default_factory=list)
    lifting_stops: int = 0
    # True = an unfinished part has to be moved aside. The factory has not
    # confirmed that it works that way: confirm with the factory first.
    confirm_with_factory: bool = False
    stone_moves: int = 0
    offcuts: list[OffcutOut] = Field(default_factory=list)
    defects: list[DefectOut] = Field(default_factory=list)
    used_area_m2: float = 0.0
    usable_area_m2: float = 0.0
    waste_pct: float = 0.0
    shared_cuts: int = 0
    cuts_stopping_inside: int = 0
    # Cut ends whose blade run-out strip touches a piece.
    run_out_clashes: int = 0
    pieces_outside_usable: int = 0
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
    # One line per kind of finding: what, how many, on which slabs.
    summary: list[str] = Field(default_factory=list)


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
    run_out_clashes: int = 0
    usable_area_m2: float = 0.0
    usable_area_used_pct: float = 0.0
    pieces_outside_usable: int = 0
    pieces_needing_approval: int = 0
    slabs_needing_approval: int = 0
    lifting_stops: int = 0
    # Of these, stops at which an unfinished part is moved aside.
    parts_moved_aside: int = 0
    stone_moves: int = 0
    cuts_near_machine_limit: int = 0
    cuts_over_machine_limit: int = 0


class PlanOption(_Out):
    objective: Objective
    also_best_for: list[Objective] = Field(default_factory=list)
    # Every result is a suggestion. The engine never approves a plan.
    approved: bool = False
    # False = at least one piece reaches past the usable rectangle.
    stays_inside_usable: bool = True
    # True = at least one piece or slab in this option needs approval.
    needs_approval: bool = False
    # Why an option that needs approval is offered ("saves 1 slab", ...).
    approval_reason: str = ""
    # True = the operator has to stop the blade and lift something.
    lifting: bool = False
    # Why an option with lifting is offered ("places 9 more pieces", ...).
    lifting_reason: str = ""
    # True = the plan needs a "move_part" step, which the factory has not
    # confirmed. The best plan without it is always offered as well, first.
    confirm_with_factory: bool = False
    confirm_reason: str = ""
    figures: OptionFigures = Field(default_factory=OptionFigures)
    slabs: list[SlabPlan] = Field(default_factory=list)
    unplaced: list[UnplacedPiece] = Field(default_factory=list)
    unused_slab_ids: list[str] = Field(default_factory=list)
    check: Optional[CheckReport] = None


class CutPlanResponse(_Out):
    contract_version: str = CONTRACT_VERSION
    engine_version: str = ""
    units: str = "mm, origin bottom-left of the slab, x along the slab length"
    approved: bool = False
    pattern: Pattern = "random"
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
    pattern: Pattern = "random"
    # The plan to check: one option as returned by /cut-plans, possibly
    # edited by the designer. Cuts may be left out; they are then worked
    # out from the piece positions and returned.
    plan: dict[str, Any]
    # True = ignore any cuts in the plan and work them (and the offcuts
    # and figures) out again from the piece positions. Use this after the
    # designer has moved pieces.
    recompute_cuts: bool = False
    # Plans drawn by hand have pieces touching. True (default) = pieces
    # drawn 0 to one blade apart are treated as sharing one cut and are
    # moved apart by the blade width where there is room.
    spread_for_blade: bool = True


class MovedPiece(_Out):
    slab_id: str
    code: str
    instance: int
    dx_mm: float
    dy_mm: float


class CutPlanCheckResponse(_Out):
    contract_version: str = CONTRACT_VERSION
    engine_version: str = ""
    approved: bool = False
    check: CheckReport
    plan: PlanOption
    cuts_were_derived: bool = False
    # Pieces moved apart to make room for the blade, and how far.
    moved_pieces: list[MovedPiece] = Field(default_factory=list)
    rules_used: CuttingRules
    unconfirmed_rules: list[str] = Field(default_factory=list)
    rules_not_checked: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class CutPlanDxfRequest(_In):
    contract_version: str = CONTRACT_VERSION
    slabs: list[SlabIn] = Field(min_length=1, max_length=500)
    pieces: list[PieceIn] = Field(default_factory=list, max_length=5000)
    rules: dict[str, Any] = Field(default_factory=dict)
    pattern: Pattern = "random"
    # Either send the (possibly edited) plan to export, or name the
    # objective and let the engine plan it again.
    plan: Optional[dict[str, Any]] = None
    objective: Objective = "least_waste"
    include_png: bool = True
    project_name: str = ""
    # The engine never approves anything. This says the designer has
    # approved the plan in the OS. Without it every drawing says DRAFT.
    approved: bool = False
    spread_for_blade: bool = True
    # The language on the drawings: Persian or English.
    language: Language = "fa"

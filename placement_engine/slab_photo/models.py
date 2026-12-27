"""What the photo step returns. Everything is in millimetres measured
from the photo's top-left corner: x to the right, y DOWN."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from placement_engine.slab_photo.settings import (
    PHOTO_CONTRACT_VERSION,
    SUPPORTED_STICKER_COLOURS,
    UNSUPPORTED_STICKER_COLOURS,
    PhotoSettings,
)

DefectPolicy = Literal["avoid", "allow_and_flag"]
PhotoStatus = Literal[
    "ready_for_designer", "needs_customer_approval", "needs_inspection",
]
Point = tuple[float, float]


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StickerOut(_Out):
    id: str
    x_mm: float
    y_mm: float
    colour: str
    confidence: float
    diameter_mm: Optional[float] = None
    # edge_corner / inner_corner / other
    kind: str
    corner: Optional[str] = None
    edge_distance_mm: float
    inside_rectangle: bool
    # "show customer before use"
    show_customer_before_use: bool = False


class NoteOut(_Out):
    text: str = ""
    sides: list[str] = Field(default_factory=list)
    corners: list[str] = Field(default_factory=list)
    problems: list[str] = Field(default_factory=list)
    repairable: Optional[bool] = None
    # "severe" / "minor", when the note says so.
    severity: Optional[Literal["severe", "minor"]] = None
    # The damage or the vein is in the middle of the slab.
    in_middle: bool = False
    # The size was not reduced for the damage: the designer must decide.
    # False when the note also says that it was reduced.
    size_not_reduced: bool = False
    size_reduced: bool = False
    # Sizes written in the note, as written (cm).
    size_before_reduction_cm: Optional[tuple[float, float]] = None
    usable_size_cm: Optional[tuple[float, float]] = None
    # Thickness as written, and its unit if one was written (cm / mm).
    thickness: Optional[float] = None
    thickness_unit: Optional[Literal["cm", "mm"]] = None
    # Uneven thickness: the number written for each place, e.g.
    # {"top_left": 17, "bottom": 20}.
    thickness_at: dict[str, float] = Field(default_factory=dict)
    unread_text: str = ""


class RectangleOut(_Out):
    # Top-left corner and size along the photo's x and y.
    x_mm: float
    y_mm: float
    size_x_mm: float
    size_y_mm: float
    # The stock size it was given, and which way the length runs.
    length_mm: float
    width_mm: float
    length_along: Literal["x", "y"]
    rotated: bool = False
    inside_stone: bool
    clear_of_damaged_corners: bool


class SizeHintOut(_Out):
    kind: Literal["shorter_length", "shorter_width"]
    length_mm: float
    width_mm: float
    x_mm: float
    y_mm: float


class PhotoAnalysis(_Out):
    contract_version: str = PHOTO_CONTRACT_VERSION
    engine_version: str = ""
    units: str = "mm, origin top-left of the photo, x right, y down"
    # Always false: the result is a suggestion for the designer.
    approved: bool = False
    sha256: str
    image_width_px: Optional[int] = None
    image_height_px: Optional[int] = None

    mm_per_px: Optional[float] = None
    mm_per_px_source: Literal["given", "dpi_tag", "unknown"]

    stock_length_mm: float
    stock_width_mm: float
    defect_policy: DefectPolicy = "avoid"

    stone_outline_mm: Optional[list[Point]] = None
    stone_outline_confidence: Optional[float] = None
    stone_corners_mm: Optional[dict[str, Point]] = None

    stickers: list[StickerOut] = Field(default_factory=list)
    sticker_colours_supported: list[str] = Field(
        default_factory=lambda: list(SUPPORTED_STICKER_COLOURS))
    sticker_colours_not_supported: list[str] = Field(
        default_factory=lambda: list(UNSUPPORTED_STICKER_COLOURS))
    damaged_corners_mm: dict[str, list[Point]] = Field(default_factory=dict)

    note: NoteOut = Field(default_factory=NoteOut)

    usable_rectangle: Optional[RectangleOut] = None
    status: Optional[PhotoStatus] = None
    reason: str = ""
    # Only with status needs_inspection: sizes that would fit. A hint;
    # the final size is measured by a person at the inspection.
    smaller_sizes_hint: list[SizeHintOut] = Field(default_factory=list)

    warnings: list[str] = Field(default_factory=list)
    settings_used: PhotoSettings = Field(default_factory=PhotoSettings)

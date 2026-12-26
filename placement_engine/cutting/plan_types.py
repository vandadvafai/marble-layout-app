"""Internal millimetre data types shared by the cut-plan planner, the
independent checker and the exporters.

Everything here is in mm with the origin at the slab's bottom-left
corner, ``x`` along the slab length. These are plain facts about the job
(what was asked for) — they contain no planning logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class DefectSpec:
    defect_id: str
    type: str
    action: str  # "avoid" | "show"
    x: float
    y: float
    w: float  # along the slab length
    h: float  # along the slab width


@dataclass(frozen=True)
class SlabSpec:
    slab_id: str
    length_mm: float
    width_mm: float
    serial: str = ""
    thickness_mm: Optional[float] = None
    ownership: str = "company"
    material: str = "other"
    finish: str = ""
    defects: tuple[DefectSpec, ...] = ()


@dataclass(frozen=True)
class PieceSpec:
    """One physical piece (a quantity of 3 becomes 3 of these)."""

    code: str
    instance: int
    length_mm: float
    width_mm: float
    slab_id: Optional[str] = None
    can_rotate: bool = True
    # Real outline in the piece's own frame: mm, origin bottom-left of
    # its length x width box. ``None`` for a plain rectangle.
    outline: Optional[tuple[tuple[float, float], ...]] = None
    has_curved_edges: bool = False

    @property
    def key(self) -> str:
        return piece_key(self.code, self.instance)


def piece_key(code: str, instance: int) -> str:
    """Stable label for one physical piece, e.g. ``"A-12#2"``."""
    return f"{code}#{instance}"


@dataclass
class Job:
    """A converted request: what the planner and the checker both see."""

    slabs: list[SlabSpec] = field(default_factory=list)
    pieces: list[PieceSpec] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

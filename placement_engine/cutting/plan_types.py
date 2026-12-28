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
    # "avoid" = never under a piece; "show" = allowed, with a warning;
    # "ask" = keep off it if possible, otherwise use it and ask for approval.
    action: str
    # Bottom-left corner and size of the defect's box. For a polygon this
    # is its bounding box; for a point (size not known) w and h are 0 and
    # (x, y) is the point itself.
    x: float
    y: float
    w: float  # along the slab length
    h: float  # along the slab width
    # False = a sticker marking a POINT (x, y); the size of the damage is
    # not known and is never guessed (w and h are then 0).
    size_known: bool = True
    # The real shape of the damage (a broken corner), in slab coordinates.
    polygon: Optional[tuple[tuple[float, float], ...]] = None


# A slab may only be cut with one of these statuses. "not_cleared" or no
# status at all means: never use it.
CLEARED_STATUSES = ("ok_to_cut", "cracked_ok", "checked_ok")


@dataclass(frozen=True)
class SlabSpec:
    slab_id: str
    length_mm: float
    width_mm: float
    serial: str = ""
    thickness_mm: Optional[float] = None
    ownership: str = "company"
    material: str = "other"
    # True = dense stone (black granite). None = not known.
    dense: Optional[bool] = None
    finish: str = ""
    # Can the vacuum hold a piece of this slab? "yes", "no" or "unknown",
    # as sent. The finish can overrule it: see CuttingRules.vacuum_for.
    vacuum_ok: Optional[str] = None
    defects: tuple[DefectSpec, ...] = ()
    status: Optional[str] = None
    # Vein direction / pattern family. A piece with a ``required_group``
    # may only be cut from a slab with the same ``slab_group``.
    slab_group: Optional[str] = None
    plus_mark: bool = False
    # The real stone edge in slab coordinates (it may reach past the
    # usable rectangle, so points can be negative). ``None`` = unknown.
    outline: Optional[tuple[tuple[float, float], ...]] = None
    # False = the size was not measured: the slab may be used, but its
    # plan needs approval.
    size_confirmed: bool = True

    @property
    def cleared(self) -> bool:
        return self.status in CLEARED_STATUSES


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
    required_group: Optional[str] = None
    # True = cut the full length x width rectangle; the outline is shaped
    # later. False = the real outline is what the piece reserves.
    cut_whole: bool = False
    # Vein-locked pieces keep their slab, position and rotation. The
    # position is the bottom-left corner of the piece's bounding
    # rectangle AS PLACED, in slab coordinates.
    vein_locked: bool = False
    locked_x: Optional[float] = None
    locked_y: Optional[float] = None
    locked_rotation: int = 0

    @property
    def needs_straight_cuts(self) -> bool:
        """Rectangles and cut-whole pieces are sawn out along their
        rectangle; a piece kept to its real outline is cut from the DXF."""
        return self.outline is None or self.cut_whole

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
    pattern: str = "random"

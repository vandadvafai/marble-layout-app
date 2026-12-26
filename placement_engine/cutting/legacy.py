"""Bridge from the old factory export (upload flow) to the checked cut plan.

The old writers used to stack every piece in one column and never asked
whether the pieces on a slab fit together. They now ask this module for
positions: it runs the cut-plan planner for one slab, lets the
independent checker verify the result, and either returns a position
for every piece or raises :class:`PiecesDoNotFitError` naming the slab
and the pieces.

The old flow's own numbers are passed in by the caller and are not
changed here: its spacing between pieces and its edge trim.
"""

from __future__ import annotations

from typing import Sequence

from placement_engine.cutting.plan_types import PieceSpec, SlabSpec
from placement_engine.cutting.rules import CuttingRules
from placement_engine.cutting.suggest import suggest_cut_plans


class PiecesDoNotFitError(ValueError):
    def __init__(self, slab_id: str, piece_ids: Sequence[str], detail: str = "") -> None:
        self.slab_id = slab_id
        self.piece_ids = list(piece_ids)
        self.detail = detail
        message = (
            f"The pieces assigned to slab {slab_id!r} do not fit on it "
            f"together: {', '.join(self.piece_ids)}."
        )
        if detail:
            message += f" {detail}"
        super().__init__(message)


def plan_slab_positions(
    slab_id: str,
    slab_width_mm: float,
    slab_height_mm: float,
    items: Sequence[tuple[str, float, float]],
    *,
    edge_trim_mm: float = 0.0,
    spacing_mm: float = 0.0,
    size_tolerance_mm: float = 0.0,
) -> list[tuple[float, float]]:
    """Bottom-left position for each ``(piece_id, width, height)`` item,
    in the order given. Sizes are as they will lie on the slab (already
    turned if the matcher turned them); pieces are not turned again.

    ``size_tolerance_mm`` lets a piece that is a hair larger than the
    usable slab (measurement rounding the old fit check already accepts)
    count as an exact fit.
    """
    piece_ids = [pid for pid, _, _ in items]
    if slab_width_mm <= 0 or slab_height_mm <= 0:
        raise PiecesDoNotFitError(slab_id, piece_ids, "The slab has no known size.")
    usable_w = slab_width_mm - 2.0 * edge_trim_mm
    usable_h = slab_height_mm - 2.0 * edge_trim_mm
    # The old flow keeps its own numbers: its edge trim, and no allowance
    # past the usable rectangle.
    rules = CuttingRules().with_overrides({
        "edge_trim_mm": {"value": edge_trim_mm, "status": "confirmed"},
        "outside_usable_free_mm": {"value": 0.0, "status": "confirmed"},
    })
    pieces: list[PieceSpec] = []
    for n, (pid, w, h) in enumerate(items, start=1):
        if 0 < w - usable_w <= size_tolerance_mm:
            w = usable_w
        if 0 < h - usable_h <= size_tolerance_mm:
            h = usable_h
        # The index keeps every item distinct even if ids repeat.
        pieces.append(PieceSpec(
            code=f"{n}", instance=1, length_mm=w, width_mm=h,
            slab_id=slab_id, can_rotate=False,
        ))
    # The old upload flow has its own approval step: only approved slabs
    # reach an export, so the slab counts as cleared here.
    slab = SlabSpec(
        slab_id=slab_id, length_mm=slab_width_mm, width_mm=slab_height_mm,
        status="ok_to_cut",
    )
    option = suggest_cut_plans(
        [slab], pieces, rules, max_options=1, piece_spacing_mm=spacing_mm,
    )[0]
    if option.unplaced or option.check is None or not option.check.passed:
        detail = option.unplaced[0].reason if option.unplaced else ""
        for n, pid in enumerate(piece_ids, start=1):
            detail = detail.replace(f"{n}#1", pid)
        raise PiecesDoNotFitError(slab_id, piece_ids, detail)
    by_code = {p.code: (p.x_mm, p.y_mm) for sp in option.slabs for p in sp.pieces}
    return [by_code[f"{n}"] for n in range(1, len(items) + 1)]

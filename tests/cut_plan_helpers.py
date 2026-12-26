"""Shared helpers for the cut-plan tests. All ids and serials are made up."""
from __future__ import annotations

from placement_engine.cutting.plan_models import (
    Cut, OptionFigures, PlacedPiece, PlanOption, SlabPlan,
)
from placement_engine.cutting.plan_types import PieceSpec, SlabSpec

BLADE = 3.5


def slab(slab_id="TEST-SLAB-A", length=3000.0, width=2000.0, **kw) -> SlabSpec:
    return SlabSpec(slab_id=slab_id, length_mm=length, width_mm=width, **kw)


def piece(code, length, width, instance=1, **kw) -> PieceSpec:
    return PieceSpec(code=code, instance=instance, length_mm=length, width_mm=width, **kw)


def hcut(order, band_lo, x1, x2, slab_length=3000.0, blade=BLADE, shared=False) -> Cut:
    """A hand-written horizontal cut whose blade band starts at ``band_lo``."""
    e2e = x1 <= 0 and x2 >= slab_length
    y = band_lo + blade / 2
    return Cut(order=order, orientation="horizontal", start_mm=(x1, y), end_mm=(x2, y),
               length_mm=x2 - x1, blade_width_mm=blade, edge_to_edge=e2e,
               stops_inside_slab=not e2e, shared=shared)


def vcut(order, band_lo, y1, y2, slab_width=2000.0, blade=BLADE, shared=False) -> Cut:
    e2e = y1 <= 0 and y2 >= slab_width
    x = band_lo + blade / 2
    return Cut(order=order, orientation="vertical", start_mm=(x, y1), end_mm=(x, y2),
               length_mm=y2 - y1, blade_width_mm=blade, edge_to_edge=e2e,
               stops_inside_slab=not e2e, shared=shared)


def hand_plan(spec: SlabSpec, placed, cuts, unplaced=()) -> PlanOption:
    """Build a plan by hand: ``placed`` is ``[(PieceSpec, x, y, rot)]``.
    Figures are filled in honestly so only the geometry is under test."""
    pieces = []
    used = 0.0
    for p, x, y, rot in placed:
        length, width = (p.width_mm, p.length_mm) if rot == 90 else (p.length_mm, p.width_mm)
        pieces.append(PlacedPiece(code=p.code, instance=p.instance, x_mm=x, y_mm=y,
                                  length_mm=length, width_mm=width, rotation_deg=rot))
        used += p.length_mm * p.width_mm
    area = spec.length_mm * spec.width_mm
    shared = sum(1 for c in cuts if c.shared)
    stops = sum(1 for c in cuts if not c.edge_to_edge)
    sp = SlabPlan(slab_id=spec.slab_id, length_mm=spec.length_mm, width_mm=spec.width_mm,
                  ownership=spec.ownership, material=spec.material,
                  pieces=pieces, cuts=list(cuts), used_area_m2=used / 1e6,
                  waste_pct=100 * (1 - used / area), shared_cuts=shared,
                  cuts_stopping_inside=stops)
    return PlanOption(
        objective="least_waste", slabs=[sp], unplaced=list(unplaced),
        figures=OptionFigures(pieces_placed=len(pieces), pieces_not_placed=len(unplaced),
                              slabs_used=1, cuts=len(cuts), shared_cuts=shared,
                              cuts_stopping_inside=stops),
    )

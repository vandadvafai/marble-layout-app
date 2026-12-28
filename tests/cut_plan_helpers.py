"""Shared helpers for the cut-plan tests. All ids and serials are made up."""
from __future__ import annotations

from placement_engine.cutting.plan_models import (
    Cut, LiftedPiece, OptionFigures, PlacedPiece, PlanOption, SlabPlan,
)
from placement_engine.cutting.plan_types import PieceSpec, SlabSpec
from placement_engine.cutting.rules import CuttingRules

BLADE = 3.5


def slab(slab_id="TEST-SLAB-A", length=3000.0, width=2000.0, **kw) -> SlabSpec:
    # A slab with no status is never used, so test slabs are cleared
    # unless a test says otherwise.
    kw.setdefault("status", "ok_to_cut")
    return SlabSpec(slab_id=slab_id, length_mm=length, width_mm=width, **kw)


def piece(code, length, width, instance=1, **kw) -> PieceSpec:
    return PieceSpec(code=code, instance=instance, length_mm=length, width_mm=width, **kw)


def hcut(order, band_lo, x1, x2, slab_length=3000.0, blade=BLADE, shared=False,
         through=False) -> Cut:
    """A hand-written horizontal cut whose blade band starts at ``band_lo``.
    ``through`` marks a cut that runs right through the part it lies in
    (only meaningful when pieces are moved between cuts)."""
    e2e = x1 <= 0 and x2 >= slab_length
    y = band_lo + blade / 2
    return Cut(order=order, orientation="horizontal", start_mm=(x1, y), end_mm=(x2, y),
               length_mm=x2 - x1, blade_width_mm=blade, edge_to_edge=e2e,
               through_part=through, stops_inside_slab=not (e2e or through),
               shared=shared)


def vcut(order, band_lo, y1, y2, slab_width=2000.0, blade=BLADE, shared=False,
         through=False) -> Cut:
    e2e = y1 <= 0 and y2 >= slab_width
    x = band_lo + blade / 2
    return Cut(order=order, orientation="vertical", start_mm=(x, y1), end_mm=(x, y2),
               length_mm=y2 - y1, blade_width_mm=blade, edge_to_edge=e2e,
               through_part=through, stops_inside_slab=not (e2e or through),
               shared=shared)


RULES = CuttingRules()


def _moved(step, spec, pieces):
    """Fill in how a stop moves its pieces, unless the test says so."""
    if step.lifted:
        return step
    if step.action == "move_part":
        x0, y0, x1, y1 = step.part_mm or (0, 0, 0, 0)
        sizes = [(None, x1 - x0, y1 - y0)]
    else:
        at = {f"{p.code}#{p.instance}": p for p in pieces}
        sizes = [(k, at[k].length_mm, at[k].width_mm) for k in step.pieces if k in at]
    lifted = []
    for name, a, b in sizes:
        hand = name is not None and min(a, b) < 300
        kg = RULES.weight_kg(a, b, spec.thickness_mm)
        lifted.append(LiftedPiece(
            piece=name, how="by_hand" if hand else "machine_vacuum", length_mm=a, width_mm=b,
            weight_kg=kg, check_weight=hand and kg is None,
            large_piece=not hand and (max(a, b) > 1550 or min(a, b) > 1420)))
    return step.model_copy(update={"lifted": lifted})


def hand_plan(spec: SlabSpec, placed, cuts, unplaced=(), clashes=0, outside=(),
              trim=0.0, lifting=()) -> PlanOption:
    """Build a plan by hand: ``placed`` is ``[(PieceSpec, x, y, rot)]``.
    Figures are filled in honestly so only the geometry is under test:
    ``clashes`` is the number of run-out clashes the test expects, and
    ``outside`` maps a piece key to ``(mm past the usable area, needs
    approval)`` for pieces the test puts outside on purpose. ``lifting``
    lists the stops."""
    outside = dict(outside)
    pieces = []
    used = 0.0
    for p, x, y, rot in placed:
        length, width = (p.width_mm, p.length_mm) if rot == 90 else (p.length_mm, p.width_mm)
        out_mm, needs = outside.get(p.key, (0.0, False))
        outline = None
        if p.outline is not None:
            outline = [
                (x + (p.width_mm - py if rot == 90 else px),
                 y + (px if rot == 90 else py))
                for px, py in p.outline
            ]
        pieces.append(PlacedPiece(code=p.code, instance=p.instance, x_mm=x, y_mm=y,
                                  length_mm=length, width_mm=width, rotation_deg=rot,
                                  outline_mm=outline, cut_whole=p.cut_whole,
                                  vein_locked=p.vein_locked,
                                  outside_usable_mm=out_mm, needs_approval=needs))
        used += p.length_mm * p.width_mm
    area = spec.length_mm * spec.width_mm
    lifts = len({st.after_cut for st in lifting})
    asides = sum(st.action == "move_part" for st in lifting)
    lifting = [_moved(st, spec, pieces) for st in lifting]
    moved = [q for st in lifting for q in st.lifted]
    vacuum = RULES.vacuum_for(spec.vacuum_ok, spec.finish)
    grips = vacuum == "unknown" and any(q.how == "machine_vacuum" for q in moved)
    shared = sum(1 for c in cuts if c.shared)
    stops = sum(1 for c in cuts if c.stops_inside_slab)
    n_out = sum(1 for p in pieces if p.outside_usable_mm > 0)
    n_app = sum(1 for p in pieces if p.needs_approval)
    usable = (spec.length_mm - 2 * trim) * (spec.width_mm - 2 * trim)
    sp = SlabPlan(slab_id=spec.slab_id, length_mm=spec.length_mm, width_mm=spec.width_mm,
                  ownership=spec.ownership, material=spec.material,
                  size_confirmed=spec.size_confirmed,
                  needs_approval=not spec.size_confirmed,
                  pieces=pieces, cuts=list(cuts), used_area_m2=used / 1e6,
                  usable_area_m2=usable / 1e6,
                  waste_pct=100 * (1 - used / area), shared_cuts=shared,
                  cuts_stopping_inside=stops, run_out_clashes=clashes,
                  pieces_outside_usable=n_out,
                  lifting_steps=list(lifting), lifting_stops=lifts,
                  vacuum_ok=vacuum, check_vacuum_grips=grips,
                  thickness_mm=spec.thickness_mm)
    return PlanOption(
        objective="least_waste", slabs=[sp], unplaced=list(unplaced),
        stays_inside_usable=n_out == 0, lifting=lifts > 0,
        check_vacuum_grips=grips,
        large_piece=any(q.large_piece for q in moved),
        check_weight=any(q.check_weight for q in moved),
        needs_approval=n_app > 0 or not spec.size_confirmed,
        figures=OptionFigures(pieces_placed=len(pieces), pieces_not_placed=len(unplaced),
                              slabs_used=1, cuts=len(cuts), shared_cuts=shared,
                              cuts_stopping_inside=stops, run_out_clashes=clashes,
                              pieces_outside_usable=n_out, lifting_stops=lifts,
                              parts_moved_aside=asides,
                              pieces_lifted_by_hand=sum(q.how == "by_hand" for q in moved),
                              largest_lift_m2=round(max(
                                  (q.length_mm * q.width_mm / 1e6 for q in moved), default=0), 4),
                              heaviest_lift_kg=max(
                                  (q.weight_kg for q in moved if q.weight_kg), default=None),
                              pieces_needing_approval=n_app,
                              slabs_needing_approval=0 if spec.size_confirmed else 1),
    )

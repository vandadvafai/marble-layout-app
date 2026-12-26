"""THE one place where OS units become engine units.

OS side (input):
  * sizes in centimetres;
  * defect ``x`` / ``y`` are fractions 0-1 of the slab length / width,
    measured from the slab's TOP LEFT corner, and give the top-left
    corner of the defect box (``length_cm`` runs to the right,
    ``width_cm`` runs downwards);
  * a piece outline is in cm from the piece's own TOP LEFT corner,
    ``y`` pointing down.

Engine side (everything else):
  * millimetres;
  * origin at the BOTTOM LEFT corner, ``x`` along the length, ``y`` up.

No other module multiplies by 10 or flips an axis.
"""

from __future__ import annotations

from typing import Iterable, Optional

from placement_engine.cutting.plan_models import DefectIn, PieceIn, SlabIn
from placement_engine.cutting.plan_types import (
    DefectSpec,
    Job,
    PieceSpec,
    SlabSpec,
)

MM_PER_CM = 10.0


def cm_to_mm(value_cm: float) -> float:
    # Round away binary noise (e.g. 15.55 cm -> 155.5 mm, not 155.50000000000003).
    return round(float(value_cm) * MM_PER_CM, 6)


def flip_y_mm(y_from_top_mm: float, height_mm: float, box_height_mm: float = 0.0) -> float:
    """Turn a distance measured down from the top edge into the engine's
    bottom-left ``y`` for a box ``box_height_mm`` tall."""
    return round(height_mm - y_from_top_mm - box_height_mm, 6)


def defect_to_mm(
    defect: DefectIn, slab_length_mm: float, slab_width_mm: float,
) -> tuple[Optional[DefectSpec], Optional[str]]:
    """Convert one defect. Returns ``(spec, warning)``.

    A defect with no position or no size is never guessed: it comes back
    as ``(None, warning)``. A defect that sticks out of the slab is
    clipped to the slab and reported.
    """
    missing = [
        name for name in ("x", "y", "length_cm", "width_cm")
        if getattr(defect, name) is None
    ]
    if missing:
        return None, (
            f"Defect {defect.id!r} has no {' / '.join(missing)}, so it was "
            "not placed on the slab and NOT taken into account. Its position "
            "was not guessed."
        )
    if not (0.0 <= defect.x <= 1.0 and 0.0 <= defect.y <= 1.0):
        return None, (
            f"Defect {defect.id!r} has a position outside 0-1 "
            f"(x={defect.x}, y={defect.y}), so it was NOT taken into account."
        )
    if defect.length_cm <= 0 or defect.width_cm <= 0:
        return None, (
            f"Defect {defect.id!r} has a zero or negative size, so it was "
            "NOT taken into account."
        )
    w = cm_to_mm(defect.length_cm)
    h = cm_to_mm(defect.width_cm)
    x = round(defect.x * slab_length_mm, 6)
    y = flip_y_mm(defect.y * slab_width_mm, slab_width_mm, h)
    warning = None
    x2 = min(x + w, slab_length_mm)
    y2 = y + h
    y_clipped = max(y, 0.0)
    if x2 < x + w - 1e-6 or y_clipped > y + 1e-6:
        warning = (
            f"Defect {defect.id!r} reaches past the slab edge; only the part "
            "on the slab is used."
        )
    spec = DefectSpec(
        defect_id=defect.id, type=defect.type, action=defect.action,
        x=x, y=y_clipped, w=x2 - x, h=y2 - y_clipped,
    )
    if spec.w <= 0 or spec.h <= 0:
        return None, (
            f"Defect {defect.id!r} lies entirely off the slab, so it was "
            "NOT taken into account."
        )
    return spec, warning


def slab_to_mm(slab: SlabIn) -> tuple[SlabSpec, list[str]]:
    length = cm_to_mm(slab.length_cm)
    width = cm_to_mm(slab.width_cm)
    defects: list[DefectSpec] = []
    warnings: list[str] = []
    for d in slab.defects:
        spec, warning = defect_to_mm(d, length, width)
        if warning:
            warnings.append(f"Slab {slab.slab_id!r}: {warning}")
        if spec is not None:
            defects.append(spec)
            if spec.action == "show":
                warnings.append(
                    f"Slab {slab.slab_id!r}: defect {spec.defect_id!r} is "
                    "marked 'show' - pieces may be placed over it."
                )
    return SlabSpec(
        slab_id=slab.slab_id,
        serial=slab.serial,
        length_mm=length,
        width_mm=width,
        thickness_mm=cm_to_mm(slab.thickness_cm) if slab.thickness_cm else None,
        ownership=slab.ownership,
        material=slab.material,
        finish=slab.finish,
        defects=tuple(defects),
    ), warnings


def outline_to_mm(
    outline_cm: Iterable[tuple[float, float]], width_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Piece outline: cm from the piece's top-left (y down) -> mm from its
    bottom-left (y up)."""
    return tuple(
        (cm_to_mm(x), flip_y_mm(cm_to_mm(y), width_mm)) for x, y in outline_cm
    )


def pieces_to_mm(pieces: Iterable[PieceIn]) -> tuple[list[PieceSpec], list[str]]:
    """Expand quantities into physical pieces, numbering the instances of
    each code 1, 2, 3 ... in request order. Codes are kept verbatim."""
    out: list[PieceSpec] = []
    warnings: list[str] = []
    next_instance: dict[str, int] = {}
    for p in pieces:
        length = cm_to_mm(p.length_cm)
        width = cm_to_mm(p.width_cm)
        outline = None
        if p.outline:
            if len(p.outline) < 3:
                warnings.append(
                    f"Piece {p.code!r}: outline has fewer than 3 points and "
                    "was ignored; the piece is treated as a rectangle."
                )
            else:
                outline = outline_to_mm(p.outline, width)
                xs = [pt[0] for pt in outline]
                ys = [pt[1] for pt in outline]
                if (min(xs) < -0.5 or min(ys) < -0.5
                        or max(xs) > length + 0.5 or max(ys) > width + 0.5):
                    warnings.append(
                        f"Piece {p.code!r}: outline reaches outside its "
                        f"{p.length_cm} x {p.width_cm} cm box and was ignored; "
                        "the piece is treated as a rectangle."
                    )
                    outline = None
        for _ in range(p.quantity):
            n = next_instance.get(p.code, 0) + 1
            next_instance[p.code] = n
            out.append(PieceSpec(
                code=p.code, instance=n,
                length_mm=length, width_mm=width,
                slab_id=p.slab_id, can_rotate=p.can_rotate,
                outline=outline, has_curved_edges=p.has_curved_edges,
            ))
    return out, warnings


def job_from_request(slabs: Iterable[SlabIn], pieces: Iterable[PieceIn]) -> Job:
    job = Job()
    seen: set[str] = set()
    for s in slabs:
        if s.slab_id in seen:
            raise ValueError(
                f"slab_id {s.slab_id!r} appears more than once; slab_id is "
                "the only slab identity and must be unique in a request."
            )
        seen.add(s.slab_id)
        spec, warnings = slab_to_mm(s)
        job.slabs.append(spec)
        job.warnings.extend(warnings)
    specs, warnings = pieces_to_mm(pieces)
    job.pieces = specs
    job.warnings.extend(warnings)
    return job

"""THE one place where OS units become engine units.

OS side (input):
  * slab and piece sizes in centimetres;
  * defect ``x`` / ``y`` are fractions 0-1 of the slab length / width,
    measured from the slab's TOP LEFT corner: the CENTRE of the mark.
    With a size the defect is a box centred there (``length_cm`` along
    the slab length, ``width_cm`` along the slab width); without a size
    it is the point the sticker marks. A defect ``polygon`` uses the
    same fractions;
  * a piece outline is in cm from the piece's own TOP LEFT corner,
    ``y`` pointing down;
  * anything named ``*_mm`` is ALREADY in engine units: the slab's
    ``outline_mm`` (measured from the usable rectangle's bottom-left
    corner) and a vein-locked piece's ``x_mm`` / ``y_mm``.

Engine side (everything else):
  * millimetres;
  * origin at the slab's BOTTOM LEFT corner, ``x`` along the length,
    ``y`` up.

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

DEFECT_BLUE = "blue"
DEFECT_RESIN = "resin"


def cm_to_mm(value_cm: float) -> float:
    # Round away binary noise (e.g. 15.55 cm -> 155.5 mm, not 155.50000000000003).
    return round(float(value_cm) * MM_PER_CM, 6)


def flip_y_mm(y_from_top_mm: float, height_mm: float, box_height_mm: float = 0.0) -> float:
    """Turn a distance measured down from the top edge into the engine's
    bottom-left ``y`` for a box ``box_height_mm`` tall."""
    return round(height_mm - y_from_top_mm - box_height_mm, 6)


def defect_action(defect: DefectIn) -> tuple[str, Optional[str]]:
    """What a defect means for planning: ``("avoid" | "show" | "ask",
    warning)``.

    Blue is broken stone and is ALWAYS avoided. Resin can be repaired, so
    a piece may lie over it (with a warning) unless the request says
    otherwise. Any other type follows its ``action``; with none it is
    avoided. "ask" = keep off it if possible, otherwise use it and ask
    for approval.
    """
    kind = defect.type.strip().lower()
    if kind == DEFECT_BLUE:
        if defect.action in ("show", "ask"):
            return "avoid", (
                f"Defect {defect.id!r} is blue (broken, cannot be fixed): "
                f"its action {defect.action!r} was ignored and no piece is "
                "placed over it."
            )
        return "avoid", None
    if kind == DEFECT_RESIN:
        return defect.action or "show", None
    return defect.action or "avoid", None


_CONSEQUENCE = {
    "avoid": "no piece is placed over {what}",
    "show": "a piece over {what} gets a warning",
    "ask": "a piece is kept off {what} if possible, otherwise it needs approval",
}

# A mark may sit in the stone's margin, a little outside the usable
# rectangle. Further out than this it is taken to be a mistake.
_FRACTION_MIN, _FRACTION_MAX = -0.5, 1.5


def defect_to_mm(
    defect: DefectIn, slab_length_mm: float, slab_width_mm: float,
) -> tuple[Optional[DefectSpec], Optional[str]]:
    """Convert one defect. Returns ``(spec, warning)``.

    * ``x``, ``y`` are the CENTRE of the mark.
    * A polygon (a broken corner) is used as drawn.
    * No position: never guessed, comes back as ``(None, warning)``.
    * A position but no size: a sticker marking a POINT. The point is
      used; the size of the damage is not guessed, and the warning asks
      for it.
    """
    action, action_warning = defect_action(defect)

    def ok(v: float) -> bool:
        return _FRACTION_MIN <= v <= _FRACTION_MAX

    if defect.polygon:
        if len(defect.polygon) < 3 or not all(ok(a) and ok(b) for a, b in defect.polygon):
            return None, (
                f"Defect {defect.id!r} has a polygon with fewer than 3 points "
                "or points far outside the slab, so it was NOT taken into "
                "account."
            )
        pts = tuple(
            (round(a * slab_length_mm, 6), flip_y_mm(b * slab_width_mm, slab_width_mm))
            for a, b in defect.polygon
        )
        xs = [pt[0] for pt in pts]
        ys = [pt[1] for pt in pts]
        if max(xs) - min(xs) <= 0 or max(ys) - min(ys) <= 0:
            return None, (
                f"Defect {defect.id!r} has a polygon with no area, so it was "
                "NOT taken into account."
            )
        return DefectSpec(
            defect_id=defect.id, type=defect.type, action=action,
            x=min(xs), y=min(ys), w=max(xs) - min(xs), h=max(ys) - min(ys),
            polygon=pts,
        ), action_warning
    if defect.x is None or defect.y is None:
        missing = [n for n in ("x", "y") if getattr(defect, n) is None]
        return None, (
            f"Defect {defect.id!r} has no {' / '.join(missing)}, so it was "
            "not placed on the slab and NOT taken into account. Its position "
            "was not guessed."
        )
    if not (ok(defect.x) and ok(defect.y)):
        return None, (
            f"Defect {defect.id!r} has a position far outside the slab "
            f"(x={defect.x}, y={defect.y}), so it was NOT taken into account."
        )
    cx = round(defect.x * slab_length_mm, 6)
    cy = flip_y_mm(defect.y * slab_width_mm, slab_width_mm)
    sized = (
        defect.length_cm is not None and defect.width_cm is not None
        and defect.length_cm > 0 and defect.width_cm > 0
    )
    if not sized:
        what = defect.type.strip() or "defect"
        spec = DefectSpec(
            defect_id=defect.id, type=defect.type, action=action,
            x=cx, y=cy, w=0.0, h=0.0, size_known=False,
        )
        warning = (
            f"Defect {defect.id!r} ({what}) marks a point; the size of the "
            "damage is not known and was NOT guessed. Please measure it. "
            "Until then only the point itself is used: "
            f"{_CONSEQUENCE[action].format(what='the marked point')}."
        )
        return spec, " ".join(w for w in (action_warning, warning) if w)
    w = cm_to_mm(defect.length_cm)
    h = cm_to_mm(defect.width_cm)
    return DefectSpec(
        defect_id=defect.id, type=defect.type, action=action,
        x=round(cx - w / 2.0, 6), y=round(cy - h / 2.0, 6), w=w, h=h,
    ), action_warning


def stone_outline_to_slab(
    outline_mm: Iterable[tuple[float, float]], edge_trim_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Stone outline: mm from the usable rectangle's bottom-left corner
    -> mm from the slab's bottom-left corner (they differ by the edge
    trim, which is 0 unless the rules say otherwise)."""
    pts = [
        (round(float(x) + edge_trim_mm, 6), round(float(y) + edge_trim_mm, 6))
        for x, y in outline_mm
    ]
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return tuple(pts)


def slab_to_mm(slab: SlabIn, edge_trim_mm: float = 0.0) -> tuple[SlabSpec, list[str]]:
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
            if spec.action == "show" and spec.size_known:
                warnings.append(
                    f"Slab {slab.slab_id!r}: defect {spec.defect_id!r} "
                    f"({spec.type.strip() or 'marked show'}) can be repaired "
                    "or shown - pieces may be placed over it."
                )
            elif spec.action == "ask" and spec.size_known:
                warnings.append(
                    f"Slab {slab.slab_id!r}: defect {spec.defect_id!r} "
                    f"({spec.type.strip() or 'marked ask'}) is kept clear "
                    "where possible; a piece placed over it needs approval."
                )
    outline = None
    if slab.outline_mm:
        outline = stone_outline_to_slab(slab.outline_mm, edge_trim_mm)
        if len(outline) < 3:
            warnings.append(
                f"Slab {slab.slab_id!r}: the stone outline has fewer than 3 "
                "points and was ignored; pieces stay inside the usable "
                "rectangle."
            )
            outline = None
    if slab.status is None:
        warnings.append(
            f"Slab {slab.slab_id!r} has no status, so it is NOT used. Send "
            "ok_to_cut, cracked_ok or checked_ok to release it."
        )
    elif slab.status == "not_cleared":
        warnings.append(
            f"Slab {slab.slab_id!r} is not cleared (status 'not_cleared'), "
            "so it is NOT used."
        )
    elif slab.status == "cracked_ok":
        warnings.append(
            f"Slab {slab.slab_id!r} is cracked but released for cutting "
            "(status 'cracked_ok'): check where the crack runs."
        )
    if not slab.size_confirmed:
        warnings.append(
            f"Slab {slab.slab_id!r}: its size is not confirmed. Measure it "
            "before cutting; any plan for this slab needs approval."
        )
    if slab.plus_mark:
        warnings.append(
            f"Slab {slab.slab_id!r} carries a plus mark. This is a note "
            "only: damaged areas come from the defects and the stone outline."
        )
    return SlabSpec(
        slab_id=slab.slab_id,
        serial=slab.serial,
        length_mm=length,
        width_mm=width,
        thickness_mm=cm_to_mm(slab.thickness_cm) if slab.thickness_cm else None,
        ownership=slab.ownership,
        material=slab.material,
        dense=slab.dense,
        finish=slab.finish,
        vacuum_ok=slab.vacuum_ok,
        defects=tuple(defects),
        status=slab.status,
        slab_group=slab.slab_group,
        plus_mark=slab.plus_mark,
        outline=outline,
        size_confirmed=slab.size_confirmed,
    ), warnings


def outline_to_mm(
    outline_cm: Iterable[tuple[float, float]], width_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Piece outline: cm from the piece's top-left (y down) -> mm from its
    bottom-left (y up)."""
    pts = [
        (cm_to_mm(x), flip_y_mm(cm_to_mm(y), width_mm)) for x, y in outline_cm
    ]
    if len(pts) >= 2 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return tuple(pts)


def pieces_to_mm(pieces: Iterable[PieceIn]) -> tuple[list[PieceSpec], list[str]]:
    """Expand quantities into physical pieces, numbering the instances of
    each code 1, 2, 3 ... in request order. Codes are kept verbatim.

    Raises ``ValueError`` for a vein-locked piece that does not say where
    it is: a locked position is never guessed.
    """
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
        if p.vein_locked:
            missing = [
                name for name, value in (
                    ("slab_id", p.slab_id), ("x_mm", p.x_mm), ("y_mm", p.y_mm),
                ) if value is None
            ]
            if missing:
                raise ValueError(
                    f"Piece {p.code!r} is vein_locked but has no "
                    f"{' / '.join(missing)}. A locked piece keeps its slab, "
                    "position and rotation, so all three must be given."
                )
            if p.quantity != 1:
                raise ValueError(
                    f"Piece {p.code!r} is vein_locked with quantity "
                    f"{p.quantity}. A locked position belongs to one piece: "
                    "send each locked piece on its own line."
                )
        elif p.x_mm is not None or p.y_mm is not None or p.rotation_deg:
            warnings.append(
                f"Piece {p.code!r} has a position or rotation but is not "
                "vein_locked, so the engine is free to place it."
            )
        for _ in range(p.quantity):
            n = next_instance.get(p.code, 0) + 1
            next_instance[p.code] = n
            out.append(PieceSpec(
                code=p.code, instance=n,
                length_mm=length, width_mm=width,
                slab_id=p.slab_id, can_rotate=p.can_rotate,
                outline=outline, has_curved_edges=p.has_curved_edges,
                required_group=p.required_group,
                cut_whole=p.cut_whole and outline is not None,
                vein_locked=p.vein_locked,
                locked_x=float(p.x_mm) if p.vein_locked else None,
                locked_y=float(p.y_mm) if p.vein_locked else None,
                locked_rotation=int(p.rotation_deg) if p.vein_locked else 0,
            ))
    return out, warnings


def job_from_request(
    slabs: Iterable[SlabIn], pieces: Iterable[PieceIn],
    edge_trim_mm: float = 0.0, pattern: str = "random",
) -> Job:
    job = Job(pattern=pattern)
    seen: set[str] = set()
    for s in slabs:
        if s.slab_id in seen:
            raise ValueError(
                f"slab_id {s.slab_id!r} appears more than once; slab_id is "
                "the only slab identity and must be unique in a request."
            )
        seen.add(s.slab_id)
        spec, warnings = slab_to_mm(s, edge_trim_mm)
        job.slabs.append(spec)
        job.warnings.extend(warnings)
    specs, warnings = pieces_to_mm(pieces)
    job.pieces = specs
    job.warnings.extend(warnings)
    return job

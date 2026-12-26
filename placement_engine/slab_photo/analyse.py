"""One slab photo + its stock data -> a suggested usable rectangle.

Nothing is stored: the photo comes in as bytes and only the answer
leaves. The answer is always a suggestion (``approved`` is false).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np
from shapely.geometry import Polygon

from placement_engine.config import ENGINE_VERSION
from placement_engine.slab_photo.models import (
    NoteOut,
    PhotoAnalysis,
    RectangleOut,
    SizeHintOut,
    StickerOut,
)
from placement_engine.slab_photo.note import read_note
from placement_engine.slab_photo.outline import find_stone
from placement_engine.slab_photo.rectangle import Sticker, suggest_rectangle
from placement_engine.slab_photo.scale import SOURCE_UNKNOWN, read_header, resolve_scale
from placement_engine.slab_photo.settings import PhotoSettings
from placement_engine.slab_photo.stickers import find_blue_stickers

# The photo is read at up to this many mm per pixel: fine enough to see
# the shape of a 12 mm sticker, small enough to be quick.
WORK_MM_PER_PX = 1.1
# Coarser than this, a 12 mm sticker is too few pixels to recognise.
STICKER_MM_PER_PX = 1.5

_REDUCED = {
    2: cv2.IMREAD_REDUCED_COLOR_2, 4: cv2.IMREAD_REDUCED_COLOR_4,
    8: cv2.IMREAD_REDUCED_COLOR_8,
}


class PhotoInputError(ValueError):
    """The request cannot be used (bad picture, bad size, bad policy)."""


@dataclass
class Decoded:
    """The picture as it was read, for drawing an overlay afterwards."""
    bgr: np.ndarray
    factor: int              # full-resolution pixels per pixel of ``bgr``


def _decode(data: bytes, mm_per_px: Optional[float]) -> Decoded:
    factor = 1
    if mm_per_px:
        for f in (8, 4, 2):
            if mm_per_px * f <= WORK_MM_PER_PX:
                factor = f
                break
    buf = np.frombuffer(data, np.uint8)
    flag = _REDUCED.get(factor, cv2.IMREAD_COLOR)
    bgr = cv2.imdecode(buf, flag) if len(buf) else None
    if bgr is None:
        raise PhotoInputError("The image could not be read.")
    return Decoded(bgr, factor)


def analyse_photo(
    data: bytes,
    stock_length_cm: float,
    stock_width_cm: float,
    note: Optional[str] = None,
    mm_per_px: Optional[float] = None,
    defect_policy: str = "avoid",
    settings: Optional[PhotoSettings] = None,
    keep_picture: bool = False,
) -> tuple[PhotoAnalysis, Optional[Decoded]]:
    """Analyse one photo. Returns the answer and, with ``keep_picture``,
    the picture as read (for an overlay)."""
    settings = settings or PhotoSettings()
    if not data:
        raise PhotoInputError("The image is empty.")
    if stock_length_cm <= 0 or stock_width_cm <= 0:
        raise PhotoInputError("Stock length and width must be greater than 0.")
    if defect_policy not in ("avoid", "allow_and_flag"):
        raise PhotoInputError("defect_policy must be 'avoid' or 'allow_and_flag'.")
    if mm_per_px is not None and mm_per_px <= 0:
        raise PhotoInputError("mm_per_px must be greater than 0.")
    length_mm, width_mm = stock_length_cm * 10.0, stock_width_cm * 10.0

    scale, source = resolve_scale(data, mm_per_px)
    reading = read_note(note)
    result = PhotoAnalysis(
        engine_version=ENGINE_VERSION,
        sha256=hashlib.sha256(data).hexdigest(),
        mm_per_px=round(scale, 6) if scale else None,
        mm_per_px_source=source,
        stock_length_mm=length_mm, stock_width_mm=width_mm,
        defect_policy=defect_policy,
        note=NoteOut(
            text=reading.text, sides=reading.sides, corners=reading.corners,
            problems=reading.problems, repairable=reading.repairable,
            size_not_reduced=reading.size_not_reduced, unread_text=reading.unread,
        ),
        settings_used=settings,
    )
    warnings = result.warnings
    if reading.unread:
        warnings.append(f"note text that was not understood: {reading.unread}")
    if reading.size_not_reduced:
        warnings.append("designer must decide the size")
    warnings.append(
        "black and white stickers (fixable with resin) are not supported yet: "
        "only blue stickers are looked for"
    )

    decoded = _decode(data, scale)
    h, w = decoded.bgr.shape[:2]
    size = read_header(data)[0]
    if size and abs(size[0] - w * decoded.factor) < decoded.factor:
        result.image_width_px, result.image_height_px = size
    else:       # turned by its EXIF tag, or a format PIL does not read
        result.image_width_px, result.image_height_px = w * decoded.factor, h * decoded.factor

    if source == SOURCE_UNKNOWN:
        # Never guess: without a scale nothing can be said in mm.
        result.reason = "scale unknown"
        warnings.insert(0, (
            "scale unknown: mm_per_px was not sent and the file has no DPI tag. "
            "No outline, stickers or rectangle are returned."
        ))
        return result, (decoded if keep_picture else None)

    work_scale = scale * decoded.factor                    # mm per pixel of the picture read
    stone = find_stone(decoded.bgr)
    if stone is None:
        result.reason = "stone not found"
        warnings.insert(0, "the stone could not be told apart from the table in this photo")
        return result, (decoded if keep_picture else None)
    outline_mm = [(round(x * work_scale, 1), round(y * work_scale, 1)) for x, y in stone.points_px]
    polygon = Polygon(outline_mm)
    if not polygon.is_valid:
        polygon = polygon.buffer(0)
        if polygon.geom_type != "Polygon":
            polygon = max(polygon.geoms, key=lambda p: p.area)
    result.stone_outline_mm = outline_mm
    result.stone_outline_confidence = stone.confidence
    if stone.confidence < 0.25:
        warnings.append(
            "the stone and the table look alike in this photo: check the outline"
        )

    if stone.touches:
        warnings.append(
            "the stone reaches the " + ", ".join(stone.touches) + " edge of the photo: "
            "part of it may be outside the picture"
        )

    if work_scale > STICKER_MM_PER_PX:
        warnings.append(
            f"the photo is too coarse to find stickers reliably ({work_scale:.2f} mm per "
            f"pixel; {STICKER_MM_PER_PX:g} or finer is needed)"
        )

    mask = cv2.resize(stone.mask, (w, h), interpolation=cv2.INTER_NEAREST)
    found = find_blue_stickers(decoded.bgr, work_scale, mask)
    stickers = [
        Sticker(
            id=f"blue-{i + 1}", x=round(s.x_px * work_scale, 1), y=round(s.y_px * work_scale, 1),
            colour=s.colour, confidence=s.confidence,
        )
        for i, s in enumerate(found)
    ]
    diameters = {f"blue-{i + 1}": s.diameter_mm for i, s in enumerate(found)}

    placed = suggest_rectangle(
        polygon, stickers, length_mm, width_mm, defect_policy,
        sorted(reading.damaged_sides), settings,
    )
    result.stone_corners_mm = placed.stone_corners
    result.damaged_corners_mm = placed.damaged_corners
    result.stickers = [
        StickerOut(
            id=s.id, x_mm=s.x, y_mm=s.y, colour=s.colour, confidence=s.confidence,
            diameter_mm=diameters.get(s.id), kind=s.kind, corner=s.corner,
            edge_distance_mm=s.edge_distance_mm, inside_rectangle=s.inside_rectangle,
            show_customer_before_use=s.show_customer,
        )
        for s in placed.stickers
    ]
    result.usable_rectangle = RectangleOut(
        x_mm=placed.x, y_mm=placed.y, size_x_mm=placed.size_x, size_y_mm=placed.size_y,
        length_mm=length_mm, width_mm=width_mm, length_along=placed.length_along,
        inside_stone=placed.inside_stone,
        clear_of_damaged_corners=placed.clear_of_damaged_corners,
    )
    result.status = placed.status
    result.reason = placed.reason
    result.smaller_sizes_hint = [
        SizeHintOut(kind=hint.kind, length_mm=hint.length_mm, width_mm=hint.width_mm,
                    x_mm=hint.x, y_mm=hint.y)
        for hint in placed.hints
    ]
    warnings.extend(placed.warnings)
    return result, (decoded if keep_picture else None)

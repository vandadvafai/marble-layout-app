"""Scale of a photo: millimetres per pixel.

Rule: use ``mm_per_px`` if it was sent, else the file's DPI tag
(96 DPI = 0.264583 mm/px). If neither exists the scale is unknown and
nothing is returned in mm. The scale is never guessed.
"""

from __future__ import annotations

import io
import warnings
from typing import Optional

from PIL import Image

from placement_engine.slab_photo.settings import MM_PER_INCH

SOURCE_GIVEN = "given"
SOURCE_DPI = "dpi_tag"
SOURCE_UNKNOWN = "unknown"

def read_header(data: bytes) -> tuple[Optional[tuple[int, int]], object]:
    """``((width, height), dpi tag)`` from the file's header, without
    reading the picture. Slab photos are large: PIL's warning about big
    pictures is silenced here only, not for the rest of the program."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as im:
                return im.size, im.info.get("dpi")
    except Exception:
        return None, None


def dpi_tag(data: bytes) -> Optional[float]:
    """The file's own DPI tag, or ``None``. Only the header is read. A
    file whose two directions disagree has no usable tag."""
    dpi = read_header(data)[1]
    if not dpi:
        return None
    try:
        dx, dy = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError, IndexError):
        return None
    if dx <= 1 or dy <= 1 or abs(dx - dy) > 0.01 * max(dx, dy):
        return None
    # Some formats store the tag in pixels per metre, so 96 DPI comes back
    # as 96.012: a value this close to a whole number is that number.
    if abs(dx - round(dx)) < 0.05:
        dx = float(round(dx))
    return dx


def resolve_scale(data: bytes, mm_per_px: Optional[float]) -> tuple[Optional[float], str]:
    """``(mm per pixel, where it came from)``."""
    if mm_per_px is not None:
        if mm_per_px <= 0:
            raise ValueError("mm_per_px must be greater than 0.")
        return float(mm_per_px), SOURCE_GIVEN
    dpi = dpi_tag(data)
    if dpi is not None:
        return MM_PER_INCH / dpi, SOURCE_DPI
    return None, SOURCE_UNKNOWN

"""Draw what the photo step found on top of the photo, for the designer.

Used by the benchmark script. The overlays show real slabs, so they are
always written OUTSIDE the repository.
"""

from __future__ import annotations

from typing import Optional, Sequence

import cv2
import numpy as np

from placement_engine.slab_photo.analyse import Decoded
from placement_engine.slab_photo.models import PhotoAnalysis

_STATUS_COLOUR = {
    "ready_for_designer": (60, 170, 60),
    "needs_customer_approval": (0, 165, 255),
    "needs_inspection": (40, 40, 220),
}


def draw_overlay(
    picture: Decoded, result: PhotoAnalysis, title: str = "",
    other_rectangle_mm: Optional[Sequence[float]] = None, max_width: int = 1800,
) -> bytes:
    """A JPEG of the photo with the outline, stickers, damaged corners and
    the suggested rectangle. ``other_rectangle_mm`` (x, y, size_x, size_y)
    draws a second rectangle, e.g. the designer's, dashed in white."""
    k = min(1.0, max_width / picture.bgr.shape[1])
    img = cv2.resize(picture.bgr, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 \
        else picture.bgr.copy()
    if not result.mm_per_px:
        _text(img, f"{title}  scale unknown", (12, 30), (40, 40, 220))
        return _jpeg(img)
    px = k / (result.mm_per_px * picture.factor)          # mm -> pixels of img

    def pt(p):
        return int(round(p[0] * px)), int(round(p[1] * px))

    if result.stone_outline_mm:
        cv2.polylines(img, [np.array([pt(p) for p in result.stone_outline_mm], np.int32)],
                      True, (255, 200, 0), 2)
    for points in result.damaged_corners_mm.values():
        pts = np.array([pt(p) for p in points], np.int32)
        if len(pts) >= 3:
            shade = img.copy()
            cv2.fillPoly(shade, [pts], (40, 40, 220))
            img = cv2.addWeighted(shade, 0.35, img, 0.65, 0)
        cv2.polylines(img, [pts], len(pts) >= 3, (40, 40, 220), 2)
    colour = _STATUS_COLOUR.get(result.status or "", (200, 200, 200))
    if other_rectangle_mm is not None:
        x, y, sx, sy = other_rectangle_mm
        _dashed(img, pt((x, y)), pt((x + sx, y + sy)), (255, 255, 255))
    r = result.usable_rectangle
    if r is not None:
        cv2.rectangle(img, pt((r.x_mm, r.y_mm)),
                      pt((r.x_mm + r.size_x_mm, r.y_mm + r.size_y_mm)), colour, 3)
    for hint in result.smaller_sizes_hint:
        sx, sy = (hint.length_mm, hint.width_mm) if r and r.length_along == "x" \
            else (hint.width_mm, hint.length_mm)
        _dashed(img, pt((hint.x_mm, hint.y_mm)), pt((hint.x_mm + sx, hint.y_mm + sy)),
                (0, 220, 220))
    kinds = {"edge_corner": (40, 40, 220), "inner_corner": (0, 165, 255), "other": (255, 120, 0)}
    for s in result.stickers:
        c = pt((s.x_mm, s.y_mm))
        cv2.circle(img, c, 12, kinds.get(s.kind, (255, 120, 0)), 2)
        _text(img, s.id.replace("blue-", "") + ("!" if s.show_customer_before_use else ""),
              (c[0] + 14, c[1] + 5), kinds.get(s.kind, (255, 120, 0)), 0.5)
    lines = [f"{title}  {result.status or result.reason}".strip()]
    if r is not None:
        lines.append(f"stock {r.length_mm:g} x {r.width_mm:g} mm, {len(result.stickers)} blue sticker(s)")
    for hint in result.smaller_sizes_hint:
        lines.append(f"hint {hint.kind}: {hint.length_mm:g} x {hint.width_mm:g} mm")
    for i, line in enumerate(lines):
        _text(img, line, (12, 30 + 26 * i), colour)
    return _jpeg(img)


def _text(img, text, org, colour, size=0.7):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, size, (0, 0, 0), 4, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, size, colour, 2, cv2.LINE_AA)


def _dashed(img, p0, p1, colour, dash=14):
    (x0, y0), (x1, y1) = p0, p1
    for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)),
                 ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        length = int(np.hypot(b[0] - a[0], b[1] - a[1]))
        for t in range(0, length, 2 * dash):
            s = (a[0] + (b[0] - a[0]) * t // max(length, 1),
                 a[1] + (b[1] - a[1]) * t // max(length, 1))
            e = (a[0] + (b[0] - a[0]) * min(t + dash, length) // max(length, 1),
                 a[1] + (b[1] - a[1]) * min(t + dash, length) // max(length, 1))
            cv2.line(img, s, e, colour, 2)


def _jpeg(img) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise RuntimeError("could not encode the overlay")
    return buf.tobytes()

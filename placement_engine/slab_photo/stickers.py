"""Find blue stickers on the stone.

Blue = broken, cannot be fixed. Black or white stickers (fixable with
resin) are NOT looked for: there are no samples yet.

The recipe was measured on real slab photos of 0.264583 mm per pixel
(96 DPI), at full size: a light blur, one range of blue, a closing that
joins a sticker cut in two by glare or a pen mark, then size and shape.
Every length is kept here in millimetres, so photos of another scale are
handled the same way. A reduced copy of the photo is not good enough: a
sticker is only 7 to 13 mm across.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# The scale the recipe was measured at.
_REF = 0.264583

# OpenCV hue runs 0-179; pure blue is 120. Saturation over 135, value
# over 95.
BLUE_LOW = (99, 136, 96)
BLUE_HIGH = (122, 255, 255)

BLUR_MM = 5 * _REF                      # 5 x 5 pixels
CLOSE_MM = 11 * _REF                    # 11 x 11 pixels
MIN_AREA_MM2 = 500 * _REF ** 2          # 35 mm2: a disc of 6.7 mm
MAX_AREA_MM2 = 9000 * _REF ** 2         # 630 mm2: a disc of 28 mm
MIN_ASPECT, MAX_ASPECT = 0.55, 1.8      # width / height
MIN_FILL = 0.55                         # share of the box around it (a disc: 0.79)
# Too few pixels to tell a sticker from anything else.
MIN_PIXELS = 12
# A sticker on the very edge of the stone still counts.
EDGE_MARGIN_MM = 15.0

_STRIP = 1024       # rows read at a time (a full photo is about 100 megapixels)
_COARSE = 8         # blue is first located on a grid this many pixels wide


@dataclass
class FoundSticker:
    x_px: float          # centre, in pixels of the picture given
    y_px: float
    diameter_mm: float
    confidence: float
    colour: str = "blue"


def _odd(value: float) -> int:
    """The odd whole number closest to ``value``, at least 1."""
    return max(1, 2 * int(round((value - 1) / 2.0)) + 1)


def _blue_mask(bgr: np.ndarray, blur: int) -> np.ndarray:
    """Blue pixels of the whole picture, worked out strip by strip."""
    h, w = bgr.shape[:2]
    out = np.empty((h, w), np.uint8)
    pad = blur
    for y0 in range(0, h, _STRIP):
        y1 = min(h, y0 + _STRIP)
        a, b = max(0, y0 - pad), min(h, y1 + pad)
        part = bgr[a:b]
        if blur > 1:
            part = cv2.GaussianBlur(part, (blur, blur), 0)
        hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
        out[y0:y1] = cv2.inRange(hsv, BLUE_LOW, BLUE_HIGH)[y0 - a:y1 - a]
    return out


def _regions(blue: np.ndarray, reach: int):
    """Boxes ``(x0, y0, x1, y1)`` that each hold whole patches of blue:
    patches closer than ``reach`` pixels always share a box."""
    h, w = blue.shape
    ch, cw = -(-h // _COARSE), -(-w // _COARSE)
    padded = np.zeros((ch * _COARSE, cw * _COARSE), np.uint8)
    padded[:h, :w] = blue
    coarse = padded.reshape(ch, _COARSE, cw, _COARSE).max(axis=(1, 3))
    if not coarse.any():
        return
    grow = -(-reach // _COARSE) + 1
    coarse = cv2.dilate(coarse, np.ones((2 * grow + 1, 2 * grow + 1), np.uint8))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(coarse, 8)
    for i in range(1, n):
        x, y, cwid, chei = (int(v) for v in stats[i, :4])
        own = labels[y:y + chei, x:x + cwid] == i
        x0, y0 = x * _COARSE, y * _COARSE
        x1, y1 = min(w, (x + cwid) * _COARSE), min(h, (y + chei) * _COARSE)
        mine = np.repeat(np.repeat(own, _COARSE, 0), _COARSE, 1)[:y1 - y0, :x1 - x0]
        yield x0, y0, np.where(mine, blue[y0:y1, x0:x1], 0).astype(np.uint8)


def find_blue_stickers(
    bgr: np.ndarray, mm_per_px: float, stone_mask: np.ndarray | None = None,
) -> list[FoundSticker]:
    """Blue stickers in the picture. ``mm_per_px`` is the scale of the
    picture given; ``stone_mask`` (non-zero = stone, any size: it is
    stretched over the picture) limits the search to the stone."""
    h, w = bgr.shape[:2]
    blue = _blue_mask(bgr, _odd(BLUR_MM / mm_per_px))
    close = _odd(CLOSE_MM / mm_per_px)
    kernel = np.ones((close, close), np.uint8)
    near = None
    if stone_mask is not None:
        mh, mw = stone_mask.shape[:2]
        gx = max(1, int(np.ceil(EDGE_MARGIN_MM / mm_per_px * mw / w)))
        gy = max(1, int(np.ceil(EDGE_MARGIN_MM / mm_per_px * mh / h)))
        near = cv2.dilate(stone_mask, np.ones((2 * gy + 1, 2 * gx + 1), np.uint8))

    found: list[FoundSticker] = []
    for x0, y0, patch in _regions(blue, 2 * close):
        # Room around it, so that closing works up to the patch's border.
        patch = cv2.copyMakeBorder(patch, close, close, close, close, cv2.BORDER_CONSTANT, value=0)
        patch = cv2.morphologyEx(patch, cv2.MORPH_CLOSE, kernel)
        n, labels, stats, centroids = cv2.connectedComponentsWithStats(patch, 8)
        for i in range(1, n):
            left, top, bw, bh, area = (int(v) for v in stats[i])
            area_mm2 = area * mm_per_px ** 2
            if area < MIN_PIXELS or not MIN_AREA_MM2 <= area_mm2 <= MAX_AREA_MM2:
                continue
            if not MIN_ASPECT <= bw / bh <= MAX_ASPECT:
                continue
            fill = area / (bw * bh)
            if fill < MIN_FILL:
                continue
            cx = x0 - close + float(centroids[i][0])
            cy = y0 - close + float(centroids[i][1])
            if near is not None:
                my = min(near.shape[0] - 1, max(0, int((cy + 0.5) * near.shape[0] / h)))
                mx = min(near.shape[1] - 1, max(0, int((cx + 0.5) * near.shape[1] / w)))
                if near[my, mx] == 0:
                    continue
            # 1 for a clean disc, lower for a stretched or ragged patch.
            aspect = min(bw, bh) / max(bw, bh)
            confidence = float(np.clip(
                0.5 * min(1.0, fill / 0.75) + 0.5 * min(1.0, aspect / 0.9), 0.0, 1.0,
            ))
            found.append(FoundSticker(
                x_px=cx + 0.5, y_px=cy + 0.5,
                diameter_mm=round(2.0 * float(np.sqrt(area_mm2 / np.pi)), 1),
                confidence=round(confidence, 2),
            ))
    found.sort(key=lambda s: (round(s.y_px), round(s.x_px)))
    return found

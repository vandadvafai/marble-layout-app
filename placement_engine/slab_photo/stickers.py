"""Find blue stickers on the stone.

Blue = broken, cannot be fixed. Black or white stickers (fixable with
resin) are NOT looked for: there are no samples yet.

A blue sticker is a small, solid, round patch of blue on the stone
(about 12 mm across on the photos seen so far). Rings and their coloured
fringes (the scanner's target marks), lines, tape and writing are not
stickers: they are not solid discs.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

# OpenCV hue runs 0-179; pure blue is 120.
BLUE_LOW = (96, 90, 60)
BLUE_HIGH = (132, 255, 255)

# Size of a sticker, as the diameter of a circle of the same area.
MIN_DIAMETER_MM = 8.0
MAX_DIAMETER_MM = 45.0
# Too few pixels to tell a disc from anything else.
MIN_PIXELS = 30


@dataclass
class FoundSticker:
    x_px: float          # centre, in pixels of the picture given
    y_px: float
    diameter_mm: float
    confidence: float
    colour: str = "blue"


def find_blue_stickers(
    bgr: np.ndarray, mm_per_px: float, stone_mask: np.ndarray | None = None,
) -> list[FoundSticker]:
    """Blue stickers in the picture. ``mm_per_px`` is the scale of the
    picture given; ``stone_mask`` (same size, non-zero = stone) limits
    the search to the stone."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, BLUE_LOW, BLUE_HIGH)
    if stone_mask is not None:
        # A sticker on the very edge still counts: grow the stone a little.
        grow = max(1, int(round(15.0 / mm_per_px)))
        near = cv2.dilate(stone_mask, np.ones((2 * grow + 1, 2 * grow + 1), np.uint8))
        blue[near == 0] = 0
    blue = cv2.morphologyEx(blue, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

    n, labels, stats, centroids = cv2.connectedComponentsWithStats(blue, 8)
    found: list[FoundSticker] = []
    for i in range(1, n):
        area_px = float(stats[i, cv2.CC_STAT_AREA])
        w = float(stats[i, cv2.CC_STAT_WIDTH])
        h = float(stats[i, cv2.CC_STAT_HEIGHT])
        diameter = 2.0 * np.sqrt(area_px / np.pi) * mm_per_px
        if area_px < MIN_PIXELS or not MIN_DIAMETER_MM <= diameter <= MAX_DIAMETER_MM:
            continue
        aspect = min(w, h) / max(w, h)
        if aspect < 0.7:
            continue
        top, left = int(stats[i, cv2.CC_STAT_TOP]), int(stats[i, cv2.CC_STAT_LEFT])
        patch = (labels[top:top + int(h), left:left + int(w)] == i).astype(np.uint8)
        contours, _ = cv2.findContours(patch, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        contour = max(contours, key=cv2.contourArea)
        # How much of the smallest circle around it the patch fills: 1 for
        # a disc, low for an arc, a ring or a line.
        _, radius = cv2.minEnclosingCircle(contour)
        roundness = area_px / (np.pi * (radius + 0.5) ** 2)
        if roundness < 0.62:
            continue
        sat = float(np.mean(hsv[..., 1][top:top + int(h), left:left + int(w)][patch > 0])) / 255.0
        confidence = float(np.clip(
            0.5 * min(1.0, roundness / 0.85) + 0.2 * aspect + 0.3 * min(1.0, sat / 0.45),
            0.0, 1.0,
        ))
        found.append(FoundSticker(
            x_px=float(centroids[i][0]) + 0.5, y_px=float(centroids[i][1]) + 0.5,
            diameter_mm=round(diameter, 1), confidence=round(confidence, 2),
        ))
    found.sort(key=lambda s: (round(s.y_px), round(s.x_px)))
    return found

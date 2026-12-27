"""Find the stone in a slab photo.

The slab lies on a table of rails and yellow rollers. The stone is the
one large, even area in the middle; the table is what the photo shows
along its top, left and right borders. No colour is assumed for the
stone, so light and dark stone are handled the same way:

1. the picture is shrunk to a working size;
2. a first guess: the even area around the middle, as far as the nearest
   sharp edges (so glare on the stone still counts as stone);
3. the colours of the border (table) and of that guess (stone) are
   learned from this photo, and every pixel is given to one or the other
   (GrabCut). Yellow rollers are table whatever they touch;
4. the largest piece that covers the middle is kept, thin strips sticking
   out of it (a rail of the same colour) are cut off, and holes (stickers,
   marks, veins) are filled;
5. a straight line is fitted to each of the four sides, and notches that
   dark veins cut into the edge are filled (see ``sides``). A corner that
   has really broken off stays as it is;
6. its edge is returned as a polygon in pixels of the full photo.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from placement_engine.slab_photo.sides import straighten

# Working width in pixels: enough for a stone edge good to a few mm.
WORK_WIDTH = 1200
# Rows at the bottom of the working picture that are taken as table.
BOTTOM_BORDER = 3


@dataclass
class StoneOutline:
    # Polygon in full-resolution pixels, clockwise from the top left.
    points_px: list[tuple[float, float]]
    # Share of the photo the stone covers, 0-1.
    area_share: float
    # 0-1: how sure the outline is (how cleanly stone and table separate).
    confidence: float
    # Stone mask at working size, and the factor from working size to
    # full-resolution pixels.
    mask: np.ndarray
    scale: float
    # Borders of the photo the stone reaches ("top", "bottom", "left",
    # "right"): part of the stone may be outside the picture there.
    touches: list[str] = field(default_factory=list)
    # Sides where a notch was taken for a dark vein and filled.
    filled_sides: list[str] = field(default_factory=list)


def yellow_mask(bgr: np.ndarray) -> np.ndarray:
    """The yellow rollers of the table."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return cv2.inRange(hsv, (18, 70, 90), (40, 255, 255))


def _largest_component(mask: np.ndarray, must_touch: Optional[np.ndarray] = None) -> np.ndarray:
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    best, best_score = 0, 0
    for i in range(1, n):
        score = int(stats[i, cv2.CC_STAT_AREA])
        if must_touch is not None:
            score = int(np.count_nonzero(must_touch[labels == i]))
            if score == 0:
                continue
            score += int(stats[i, cv2.CC_STAT_AREA])
        if score > best_score:
            best, best_score = i, score
    out = np.zeros_like(mask)
    if best:
        out[labels == best] = 255
    return out


def _even_area(work: np.ndarray, centre: np.ndarray, radius: int) -> np.ndarray:
    """The area without sharp edges that holds the middle of the picture."""
    grey = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
    edges = cv2.dilate(cv2.Canny(grey, 30, 90), np.ones((3, 3), np.uint8))
    even = _largest_component(cv2.bitwise_not(edges), centre)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1))
    # Cut what hangs on through a small gap in an edge.
    return _largest_component(cv2.morphologyEx(even, cv2.MORPH_OPEN, kernel), centre)


def _fill_holes(mask: np.ndarray) -> np.ndarray:
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = np.zeros_like(mask)
    cv2.drawContours(out, contours, -1, 255, thickness=cv2.FILLED)
    return out


def find_stone(
    bgr: np.ndarray, full_width: Optional[int] = None, mm_per_px: Optional[float] = None,
) -> Optional[StoneOutline]:
    """The stone in the picture, or ``None`` when nothing in the middle
    stands out from the table.

    ``bgr`` may already be a reduced copy of the photo; ``full_width`` is
    then the width of the full photo, so the outline comes back in
    full-resolution pixels. ``mm_per_px`` is the scale of ``bgr``;
    without it the sides are not straightened.
    """
    h0, w0 = bgr.shape[:2]
    full_width = full_width or w0
    k = WORK_WIDTH / w0
    if k < 1:
        work = cv2.resize(bgr, (WORK_WIDTH, max(1, round(h0 * k))), interpolation=cv2.INTER_AREA)
    else:
        work = bgr.copy()
    h, w = work.shape[:2]
    scale = full_width / w
    work = cv2.GaussianBlur(work, (0, 0), 1.2)

    yellow = cv2.dilate(yellow_mask(work), np.ones((5, 5), np.uint8))
    r = max(3, int(0.012 * w))
    cy0, cy1, cx0, cx1 = int(h * 0.30), int(h * 0.70), int(w * 0.30), int(w * 0.70)
    centre = np.zeros((h, w), np.uint8)
    centre[cy0:cy1, cx0:cx1] = 255
    gc = np.full((h, w), cv2.GC_PR_BGD, np.uint8)
    even = _even_area(work, centre, r)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    sure = cv2.bitwise_and(cv2.erode(even, kernel), centre)
    if np.count_nonzero(even) >= 0.08 * h * w and sure.any():
        # The even area around the middle, and what lies right next to it
        # (a mark near the edge, the edge itself), is probably stone; the
        # part of it in the middle surely is ...
        near = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (4 * r + 1, 4 * r + 1))
        gc[cv2.dilate(even, near) > 0] = cv2.GC_PR_FGD
        gc[sure > 0] = cv2.GC_FGD
    else:
        # Edges everywhere (a strongly veined stone): fall back on the
        # middle of the picture.
        gc[int(h * 0.12):int(h * 0.92), int(w * 0.12):int(w * 0.88)] = cv2.GC_PR_FGD
        gc[cy0:cy1, cx0:cx1] = cv2.GC_FGD
    # ... the borders of the picture are table (only a thin line at the
    # bottom, where the stone often lies close to the border), and so is
    # anything yellow.
    b = max(4, int(0.012 * w))
    gc[:b, :] = cv2.GC_BGD
    gc[:, :b] = cv2.GC_BGD
    gc[:, w - b:] = cv2.GC_BGD
    gc[h - BOTTOM_BORDER:, :] = cv2.GC_BGD
    gc[yellow > 0] = cv2.GC_BGD
    # A yellow mark on the stone itself must not punch a hole in the seed.
    gc[(centre > 0) & (yellow > 0)] = cv2.GC_PR_FGD

    bgd, fgd = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
    cv2.setRNGSeed(0)          # the same photo always gives the same outline
    try:
        cv2.grabCut(work, gc, None, bgd, fgd, 5, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return None
    mask = np.where((gc == cv2.GC_FGD) | (gc == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)

    # Cut off thin strips (a rail the colour of the stone) and specks.
    opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    stone = _largest_component(opened, centre)
    if not stone.any():
        return None
    stone = _fill_holes(stone)
    # Opening rounds corners: give the stone back what lies close to it
    # and was stone before - enough for a sharp corner, not for the stub
    # of a rail.
    back = max(2, int(np.ceil(0.45 * r)))
    grown = cv2.dilate(stone, cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (2 * back + 1, 2 * back + 1)))
    stone = _largest_component(cv2.bitwise_and(grown, _fill_holes(mask)), centre)
    stone = _fill_holes(stone)
    small = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    stone = cv2.morphologyEx(stone, cv2.MORPH_OPEN, small)
    # A mark that touches the edge (tape, a label) leaves a narrow nick:
    # close nicks narrower than the opening radius.
    nick = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * (r // 2) + 1, 2 * (r // 2) + 1))
    pad = r
    padded = cv2.copyMakeBorder(stone, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    stone = cv2.morphologyEx(padded, cv2.MORPH_CLOSE, nick)[pad:-pad, pad:-pad]
    stone = _fill_holes(_largest_component(stone, centre))

    lab = cv2.cvtColor(work, cv2.COLOR_BGR2LAB).astype(np.float32)
    filled: list[str] = []
    if mm_per_px:
        straight = straighten(stone, bgr, mm_per_px * w0 / w, yellow_mask(bgr))
        filled = straight.filled
        # Without the slivers left between a break and a line.
        stone = _largest_component(cv2.morphologyEx(straight.mask, cv2.MORPH_OPEN, small), centre)
        if not stone.any():
            return None

    area_share = float(np.count_nonzero(stone)) / (h * w)
    if area_share < 0.08:
        return None
    contours, _ = cv2.findContours(stone, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    contour = max(contours, key=cv2.contourArea)
    approx = cv2.approxPolyDP(contour, 1.2, True).reshape(-1, 2).astype(np.float64)
    if len(approx) < 3:
        return None
    # Pixel centres -> full-resolution pixel coordinates.
    points = [((x + 0.5) * scale, (y + 0.5) * scale) for x, y in approx]
    points = _clockwise_from_top_left(points)

    # Confidence: how different stone and table are along the edge.
    ring_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    inner = cv2.subtract(stone, cv2.erode(stone, ring_k))
    outer = cv2.subtract(cv2.dilate(stone, ring_k), stone)
    outer[yellow > 0] = 0
    if inner.any() and outer.any():
        diff = float(np.linalg.norm(
            np.median(lab[inner > 0], axis=0) - np.median(lab[outer > 0], axis=0)
        ))
        confidence = float(np.clip(diff / 60.0, 0.0, 1.0))
    else:
        confidence = 0.0
    ys, xs = np.nonzero(stone)
    touches = [
        name for name, reached in (
            ("top", ys.min() <= b + 2), ("bottom", ys.max() >= h - 1 - BOTTOM_BORDER - 2),
            ("left", xs.min() <= b + 2), ("right", xs.max() >= w - 1 - b - 2),
        ) if reached
    ]
    return StoneOutline(points, area_share, round(confidence, 2), stone, scale, touches, filled)


def _clockwise_from_top_left(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    area = 0.0
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
        area += x1 * y2 - x2 * y1
    if area < 0:              # y runs down, so positive = clockwise on screen
        points = points[::-1]
    start = min(range(len(points)), key=lambda i: points[i][0] + points[i][1])
    return points[start:] + points[:start]

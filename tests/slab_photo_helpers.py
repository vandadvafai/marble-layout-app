"""Made-up slab photos for the photo-step tests.

Every picture is drawn here: a table of rails and yellow rollers, a stone
(light or dark) and round stickers. No real photo, serial or customer
name is used anywhere in these tests.
"""
from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image

MM_PER_PX = 1.0
PHOTO_MM = (2600.0, 1800.0)          # width, height of the made-up photo

# BGR colours.
LIGHT_STONE = (228, 232, 232)
DARK_STONE = (34, 30, 30)
STICKER_BLUE = (150, 81, 41)         # hue 109, saturation 185: as on real photos
YELLOW = (60, 205, 232)


def rect_stone(x0=350.0, y0=200.0, x1=2250.0, y1=1600.0):
    """A stone of 1900 x 1400 mm."""
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def broken_stone():
    """The same stone with its top-right corner broken off."""
    return [(350, 200), (1800, 200), (2250, 700), (2250, 1600), (350, 1600)]


def draw_photo(stone=None, colour=LIGHT_STONE, blue=(), black=(), rings=(),
               mm_per_px=MM_PER_PX, seed=7) -> np.ndarray:
    """The made-up photo as a BGR picture. Positions are in mm from the
    top-left corner."""
    stone = stone if stone is not None else rect_stone()
    rng = np.random.default_rng(seed)
    w, h = int(PHOTO_MM[0] / mm_per_px), int(PHOTO_MM[1] / mm_per_px)

    def px(v):
        return int(round(v / mm_per_px))

    img = np.full((h, w, 3), (62, 64, 66), np.uint8)
    # Rails: light bars across, darker bars down.
    for y in (260, 720, 1180, 1640):
        cv2.rectangle(img, (0, px(y)), (w, px(y + 80)), (150, 152, 150), -1)
    for x in (180, 700, 1220, 1740, 2330):
        cv2.rectangle(img, (px(x), 0), (px(x + 70), h), (100, 102, 104), -1)
    # Yellow rollers on four lines, also under the stone's edges.
    for x in (60, 2420, 290, 2200):
        for y in range(60, int(PHOTO_MM[1]), 170):
            cv2.rectangle(img, (px(x), px(y)), (px(x + 110), px(y + 120)), YELLOW, -1)
    img = np.clip(img.astype(np.int16) + rng.integers(-9, 10, img.shape), 0, 255).astype(np.uint8)

    pts = np.array([(px(x), px(y)) for x, y in stone], np.int32)
    layer = img.copy()
    cv2.fillPoly(layer, [pts], colour)
    # A few veins, lighter or darker than the stone.
    vein = tuple(int(c) + (60 if sum(colour) < 300 else -22) for c in colour)
    x0, y0 = pts.min(axis=0)
    x1, y1 = pts.max(axis=0)
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [pts], 255)
    veins = layer.copy()
    for _ in range(6):
        a = (int(rng.integers(x0, x1)), int(rng.integers(y0, y1)))
        b = (int(rng.integers(x0, x1)), int(rng.integers(y0, y1)))
        cv2.line(veins, a, b, vein, 2, cv2.LINE_AA)
    layer[mask > 0] = veins[mask > 0]
    noise = rng.integers(-4, 5, layer.shape)
    layer = np.clip(layer.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    img[mask > 0] = layer[mask > 0]

    for x, y in blue:
        cv2.circle(img, (px(x), px(y)), max(2, px(6.5)), STICKER_BLUE, -1, cv2.LINE_AA)
    for x, y in black:
        cv2.circle(img, (px(x), px(y)), max(2, px(6.5)), (25, 25, 25), -1, cv2.LINE_AA)
    for x, y in rings:           # the scanner's target mark: rings, not a disc
        cv2.circle(img, (px(x), px(y)), px(20), (30, 30, 30), 2, cv2.LINE_AA)
        cv2.circle(img, (px(x), px(y)), px(10), (150, 70, 60), 1, cv2.LINE_AA)
    return cv2.GaussianBlur(img, (3, 3), 0)


def encode(img: np.ndarray, fmt="PNG", dpi=None) -> bytes:
    """The picture as file bytes, with or without a DPI tag."""
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    out = io.BytesIO()
    kw = {"dpi": (dpi, dpi)} if dpi else {}
    if fmt == "JPEG":
        kw["quality"] = 92
    pil.save(out, fmt, **kw)
    return out.getvalue()


def photo_bytes(**kw) -> bytes:
    fmt = kw.pop("fmt", "PNG")
    dpi = kw.pop("dpi", None)
    return encode(draw_photo(**kw), fmt=fmt, dpi=dpi)

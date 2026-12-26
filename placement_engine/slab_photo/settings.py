"""Every number of the photo step, in one place. All can be overridden
per request."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

PHOTO_CONTRACT_VERSION = "1"

# Sticker colours. Blue = broken, cannot be fixed. Black or white =
# broken, fixable with resin: no samples yet, so not built.
SUPPORTED_STICKER_COLOURS = ("blue",)
UNSUPPORTED_STICKER_COLOURS = ("black", "white")

MM_PER_INCH = 25.4


class PhotoSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A sticker this close to a stone corner, in both directions, is a
    # corner sticker.
    corner_zone_mm: float = Field(default=500.0, ge=0)
    # A corner sticker this close to the stone edge is an EDGE corner
    # sticker (severe crack: that part breaks off). Further in, it is an
    # INNER corner sticker.
    edge_band_mm: float = Field(default=150.0, ge=0)
    # The rectangle may come this close to a sticker, a damaged corner or
    # the stone edge before it counts as touching it.
    touch_tolerance_mm: float = Field(default=10.0, ge=0)
    # Step of the position search.
    grid_mm: float = Field(default=2.0, gt=0, le=20)
    # Smallest hint offered at an inspection, as a share of the stock size.
    min_hint_share: float = Field(default=0.5, gt=0, le=1)

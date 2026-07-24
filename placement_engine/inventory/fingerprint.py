"""Stable fingerprint of a standardized usable inventory.

The fingerprint lets the frontend detect when a persisted (cached)
layout was generated against a *different* inventory than the one now
active — the stale-layout problem where a demo-seeded or previous
project's working-slab size lingers after a new upload.

It is computed ONLY from the standardized **usable** dimensions
(``width_mm`` / ``height_mm`` on each slab, i.e. Excel − 40 mm) plus the
slab ids — never the raw ``excel_*`` fields — so two inventories that
would drive the same auto-layout produce the same fingerprint, and any
change to the approved usable stock changes it.
"""

from __future__ import annotations

import hashlib
from typing import Iterable, Protocol


class _HasUsableDims(Protocol):
    slab_id: str
    width_mm: float
    height_mm: float


def inventory_fingerprint(slabs: Iterable[_HasUsableDims]) -> str:
    """Return a short stable hash of the usable inventory.

    Order-independent (slabs are sorted) and rounded to 0.1 mm so
    floating-point noise never flips the fingerprint. Returns the empty
    string for an empty inventory so callers can treat "no inventory"
    distinctly from any real fingerprint.
    """
    parts = sorted(
        f"{s.slab_id}:{round(float(s.width_mm), 1)}x{round(float(s.height_mm), 1)}"
        for s in slabs
    )
    if not parts:
        return ""
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return digest[:16]

"""Tests for the standardized-usable-inventory fingerprint used to
detect stale/incompatible cached layouts."""

from __future__ import annotations

from dataclasses import dataclass

from placement_engine.inventory.fingerprint import inventory_fingerprint


@dataclass
class _Slab:
    slab_id: str
    width_mm: float
    height_mm: float
    # excel_* present to prove the fingerprint IGNORES them.
    excel_width_mm: float = 9999.0
    excel_height_mm: float = 9999.0


def test_fingerprint_is_stable_and_order_independent():
    a = [_Slab("s1", 1550, 1940), _Slab("s2", 1560, 2650)]
    b = [_Slab("s2", 1560, 2650), _Slab("s1", 1550, 1940)]  # reversed
    fp = inventory_fingerprint(a)
    assert fp == inventory_fingerprint(b)
    assert len(fp) == 16


def test_fingerprint_changes_when_usable_dims_change():
    base = [_Slab("s1", 1550, 1940)]
    changed = [_Slab("s1", 1560, 1940)]  # +10mm usable width
    assert inventory_fingerprint(base) != inventory_fingerprint(changed)


def test_fingerprint_uses_usable_not_excel_dims():
    # Two slabs with identical usable dims but wildly different excel_*
    # must fingerprint identically — layout is driven by usable only.
    a = [_Slab("s1", 1550, 1940, excel_width_mm=1590, excel_height_mm=1980)]
    b = [_Slab("s1", 1550, 1940, excel_width_mm=2000, excel_height_mm=3000)]
    assert inventory_fingerprint(a) == inventory_fingerprint(b)


def test_empty_inventory_fingerprint_is_empty_string():
    assert inventory_fingerprint([]) == ""


def test_fingerprint_changes_when_a_slab_is_added_or_removed():
    a = [_Slab("s1", 1550, 1940)]
    b = [_Slab("s1", 1550, 1940), _Slab("s2", 1560, 2650)]
    assert inventory_fingerprint(a) != inventory_fingerprint(b)

"""CuttingRules: one validated place for every factory number."""
from __future__ import annotations

import pytest

from placement_engine.cutting.rules import CuttingRules


def test_defaults_match_the_factory_manager_update():
    r = CuttingRules()
    assert (r.blade_width_mm.value, r.blade_width_mm.status) == (3.5, "confirmed")
    assert (r.edge_trim_mm.value, r.edge_trim_mm.status) == (0.0, "confirmed")
    # UPDATE 2: the run-out is a WARNING until it is confirmed at the machine.
    assert (r.run_out_mm.value, r.run_out_mm.kind, r.run_out_mm.status) == (
        100.0, "prefer", "unconfirmed")
    assert not r.run_out_is_hard
    assert r.pieces_can_be_moved_between_cuts.value is False
    assert r.pieces_can_be_moved_between_cuts.status == "unconfirmed"
    assert r.allow_rotation_90.value is True
    assert r.inside_corner_stop_mm.value == 70.0
    assert r.min_piece_width_by_material_mm.value == {
        "marble": None, "granite": 40.0, "quartzite": 70.0, "other": None}
    assert r.min_piece_width_by_material_mm.status == "unconfirmed"
    assert (r.company_offcut_min_mm.value, r.company_offcut_min_mm.status) == (
        (1200.0, 600.0), "confirmed")
    assert (r.customer_offcut_min_mm.value, r.customer_offcut_min_mm.status) == (
        200.0, "confirmed")


def test_removed_rules_are_gone():
    fields = set(CuttingRules.model_fields)
    assert "piece_gap_mm" not in fields
    assert "edge_to_edge_cuts_only" not in fields


def test_every_rule_carries_value_unit_kind_status():
    r = CuttingRules()
    for name in CuttingRules.model_fields:
        rule = getattr(r, name)
        assert rule.unit
        assert rule.kind in ("never_break", "prefer")
        assert rule.status in ("confirmed", "unconfirmed")
        assert hasattr(rule, "value")


def test_none_means_not_checked_and_is_reported():
    r = CuttingRules()
    not_checked = r.not_checked()
    assert "min_piece_side_mm" in not_checked
    assert "max_cut_length_mm" in not_checked
    assert "min_piece_width_by_material_mm.marble" in not_checked
    assert "min_piece_width_by_material_mm.granite" not in not_checked


def test_unconfirmed_rules_are_listed():
    u = CuttingRules().unconfirmed()
    assert "run_out_mm" in u and "allow_rotation_90" in u
    assert "blade_width_mm" not in u and "edge_trim_mm" not in u


def test_bare_override_changes_value_and_marks_unconfirmed():
    r = CuttingRules().with_overrides({"blade_width_mm": 3.25})
    assert r.blade_width_mm.value == 3.25
    assert r.blade_width_mm.status == "unconfirmed"
    assert CuttingRules().blade_width_mm.value == 3.5  # defaults untouched


def test_full_override_and_same_value_keeps_status():
    r = CuttingRules().with_overrides({
        "run_out_mm": {"value": 120, "status": "confirmed"},
        "blade_width_mm": 3.5,
        "min_piece_width_by_material_mm": {"marble": 30},
    })
    assert (r.run_out_mm.value, r.run_out_mm.status) == (120, "confirmed")
    assert r.blade_width_mm.status == "confirmed"
    assert r.min_piece_width_by_material_mm.value["marble"] == 30
    assert r.min_piece_width_by_material_mm.value["granite"] == 40.0


@pytest.mark.parametrize("bad", [
    {"piece_gap_mm": 5},
    {"blade_width_mm": 0},
    {"blade_width_mm": -1},
    {"run_out_mm": {"value": 100, "kind": "sometimes"}},
    {"min_piece_width_by_material_mm": {"basalt": 10}},
])
def test_bad_overrides_are_rejected(bad):
    with pytest.raises(ValueError):
        CuttingRules().with_overrides(bad)


def test_run_out_can_be_switched_back_to_a_hard_rule():
    hard = CuttingRules().with_overrides({"run_out_mm": {"value": 100, "kind": "never_break"}})
    assert hard.run_out_is_hard
    assert hard.run_out_mm.kind == "never_break"


def test_update_3_and_4_settings():
    r = CuttingRules()
    assert (r.cutting_tolerance_mm.value, r.cutting_tolerance_mm.status) == (3.0, "unconfirmed")
    assert (r.max_outside_usable_mm.value, r.max_outside_usable_mm.status) == (None, "unconfirmed")
    assert (r.outside_usable_free_mm.value, r.outside_usable_free_mm.status) == (
        10.0, "unconfirmed")
    assert r.free_outside == 10.0
    # A hard cap on going outside also caps the free allowance.
    assert r.with_overrides({"max_outside_usable_mm": 4}).free_outside == 4.0
    assert "max_outside_usable_mm" in r.not_checked()
    for name in ("cutting_tolerance_mm", "max_outside_usable_mm", "outside_usable_free_mm"):
        assert name in r.unconfirmed()

"""CuttingRules: one validated place for every factory number."""
from __future__ import annotations

import pytest

from placement_engine.cutting.rules import CuttingRules


def test_defaults_match_the_factory_manager_update():
    r = CuttingRules()
    assert (r.blade_width_mm.value, r.blade_width_mm.status) == (3.5, "confirmed")
    assert (r.edge_trim_mm.value, r.edge_trim_mm.status) == (0.0, "confirmed")
    # Confirmed by the factory manager: 100 mm, and a hard rule.
    assert (r.run_out_mm.value, r.run_out_mm.kind, r.run_out_mm.status) == (
        100.0, "never_break", "confirmed")
    assert r.run_out_is_hard
    assert r.pieces_can_be_moved_between_cuts.value is False
    assert r.pieces_can_be_moved_between_cuts.status == "confirmed"
    assert r.allow_rotation_90.value is True
    assert r.inside_corner_stop_mm.value == 70.0
    assert (r.cut_length_normal_mm.value, r.cut_length_max_mm.value) == (3100.0, 3200.0)
    assert r.cut_length_normal_mm.status == r.cut_length_max_mm.status == "confirmed"
    assert r.min_piece_width_by_length_mm.value == {
        "marble": [(1000, 50), (2000, 60), (3000, 70)],
        "granite_dense": [(1000, 40), (2000, 50), (3000, 70)],
        "granite_light": [(1500, 60)], "quartzite": [(1500, 60)]}
    assert (r.min_piece_width_by_length_mm.kind, r.min_piece_width_by_length_mm.status) == (
        "prefer", "confirmed")
    # Replaced by the table above; only an optional extra now.
    assert set(r.min_piece_width_by_material_mm.value.values()) == {None}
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
    assert not any(n.startswith("min_piece_width_by_length_mm") for n in not_checked)


def test_unconfirmed_rules_are_listed():
    u = CuttingRules().unconfirmed()
    assert "inside_corner_stop_mm" in u and "allow_rotation_90" in u
    assert "run_out_mm" not in u and "cut_length_max_mm" not in u
    assert "blade_width_mm" not in u and "edge_trim_mm" not in u


def test_bare_override_changes_value_and_marks_unconfirmed():
    r = CuttingRules().with_overrides({"blade_width_mm": 3.25})
    assert r.blade_width_mm.value == 3.25
    assert r.blade_width_mm.status == "unconfirmed"
    assert CuttingRules().blade_width_mm.value == 3.5  # defaults untouched


def test_factory_blades_stay_confirmed_and_others_do_not():
    for blade in (3.0, 3.2, 3.5):
        r = CuttingRules().with_overrides({"blade_width_mm": blade})
        assert (r.blade, r.blade_width_mm.status) == (blade, "confirmed")
    assert CuttingRules().with_overrides(
        {"blade_width_mm": 4.0}).blade_width_mm.status == "unconfirmed"


def test_cut_length_limits_have_to_make_sense_and_a_retired_rule_is_ignored():
    with pytest.raises(ValueError):
        CuttingRules().with_overrides({"cut_length_normal_mm": 3300})
    assert CuttingRules().with_overrides({"long_piece_length_mm": 1500}) == CuttingRules()


def test_full_override_and_same_value_keeps_status():
    r = CuttingRules().with_overrides({
        "run_out_mm": {"value": 120, "status": "confirmed"},
        "blade_width_mm": 3.5,
        "min_piece_width_by_material_mm": {"marble": 30},
    })
    assert (r.run_out_mm.value, r.run_out_mm.status) == (120, "confirmed")
    assert r.blade_width_mm.status == "confirmed"
    assert r.min_piece_width_by_material_mm.value["marble"] == 30
    assert r.min_piece_width_by_material_mm.value["granite"] is None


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

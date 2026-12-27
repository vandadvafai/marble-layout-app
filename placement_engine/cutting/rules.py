"""Cutting rules — every factory number the cut-plan engine uses lives here.

Nothing in the cut-plan planner, checker or exporters hard-codes a rule
number. They all read a validated :class:`CuttingRules` instance.

Each rule carries four things:

* ``value``  — the number / switch itself (``None`` means "not checked").
* ``unit``   — what the value is measured in.
* ``kind``   — ``"never_break"`` (a plan that breaks it is rejected) or
               ``"prefer"`` (breaking it only produces a warning).
* ``status`` — ``"confirmed"`` (signed off by the factory) or
               ``"unconfirmed"`` (a working assumption).

A request can override any value; the result always echoes the exact
rules that were used and lists the unconfirmed ones.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

RuleKind = Literal["never_break", "prefer"]
RuleStatus = Literal["confirmed", "unconfirmed"]

CUTTING_RULES_VERSION = "5"

# The factory's cutting blades. Any other width can be sent, but is then
# marked unconfirmed.
FACTORY_BLADES_MM = (3.0, 3.2, 3.5)

# Rules that no longer exist. Still accepted in a request, and ignored, so
# that a caller who sends old rules back is not refused.
RETIRED_RULES = ("long_piece_length_mm",)

MATERIALS = ("marble", "granite", "quartzite", "other")


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    unit: str
    kind: RuleKind
    status: RuleStatus
    note: str = ""


class LengthRule(_Rule):
    """A required length (mm). Never ``None``."""

    value: float = Field(ge=0.0)
    unit: str = "mm"


class OptionalLengthRule(_Rule):
    """A length (mm) that may be switched off with ``None`` = not checked."""

    value: Optional[float] = Field(default=None, ge=0.0)
    unit: str = "mm"


class SwitchRule(_Rule):
    value: bool
    unit: str = "yes/no"


class SizeRule(_Rule):
    """A two-sided minimum size: ``[long side, short side]`` in mm."""

    value: tuple[float, float]
    unit: str = "mm x mm"

    @model_validator(mode="after")
    def _ordered(self) -> "SizeRule":
        a, b = self.value
        if a < 0 or b < 0:
            raise ValueError("size values must not be negative")
        if a < b:
            self.value = (b, a)
        return self


class MaterialLengthRule(_Rule):
    """One optional length per material. ``None`` = not set for that material."""

    value: dict[str, Optional[float]]
    unit: str = "mm"

    @model_validator(mode="after")
    def _known_materials(self) -> "MaterialLengthRule":
        for name, v in self.value.items():
            if name not in MATERIALS:
                raise ValueError(
                    f"unknown material {name!r}; expected one of {MATERIALS}"
                )
            if v is not None and v < 0:
                raise ValueError("material minimum must not be negative")
        for name in MATERIALS:
            self.value.setdefault(name, None)
        return self


WIDTH_CLASSES = ("marble", "granite_dense", "granite_light", "quartzite")


class WidthByLengthRule(_Rule):
    """Minimum piece width by stone and piece length: for each stone a
    list of ``[up to this length, minimum width]`` steps, in mm. An empty
    list = not set for that stone. Only ever a warning."""

    value: dict[str, list[tuple[float, float]]]
    unit: str = "mm: [up to length, minimum width]"

    @model_validator(mode="after")
    def _ordered_steps(self) -> "WidthByLengthRule":
        if self.kind != "prefer":
            raise ValueError("the minimum width by length is a warning: kind must be 'prefer'")
        for name, steps in self.value.items():
            if name not in WIDTH_CLASSES:
                raise ValueError(
                    f"unknown stone {name!r}; expected one of {WIDTH_CLASSES}"
                )
            lengths = [a for a, _ in steps]
            if any(a <= 0 or b < 0 for a, b in steps) or lengths != sorted(set(lengths)):
                raise ValueError(
                    f"{name}: lengths must be above 0 and rising, widths not negative"
                )
        for name in WIDTH_CLASSES:
            self.value.setdefault(name, [])
        return self


class CuttingRules(BaseModel):
    """The full, validated rule set used for one cut-plan request."""

    model_config = ConfigDict(extra="forbid")

    edge_trim_mm: LengthRule = LengthRule(
        value=0.0, kind="never_break", status="confirmed",
        note="Slab sizes sent by the OS are already the usable size.",
    )
    blade_width_mm: LengthRule = LengthRule(
        value=3.5, kind="never_break", status="confirmed",
        note=(
            "Pieces that share one straight cut line are separated by the "
            "blade only. The factory's blades are 3.0 and 3.2 mm; 3.5 mm is "
            "the default. Choose per job. No gap at the slab edge."
        ),
    )
    run_out_mm: LengthRule = LengthRule(
        value=100.0, kind="never_break", status="confirmed",
        note=(
            "The blade runs this far past the end of a cut, in the blade's "
            "direction. That strip, one blade wide, must not enter another "
            "piece. Running into waste, along an earlier cut or past the "
            "slab edge is fine. Set kind to prefer to count clashes as "
            "warnings instead."
        ),
    )
    pieces_can_be_moved_between_cuts: SwitchRule = SwitchRule(
        value=False, kind="never_break", status="confirmed",
        note=(
            "The factory can do this: the operator stops the blade, lifts a "
            "piece that is already cut free, and continues. False: only "
            "plans without lifting are offered. True: a plan with lifting "
            "is offered as well, when it places more pieces or saves a "
            "slab. Every stop is listed in lifting_steps. Off by default so "
            "that nobody receives a plan with stops without asking for it."
        ),
    )
    allow_rotation_90: SwitchRule = SwitchRule(
        value=True, kind="never_break", status="unconfirmed",
        note="A piece can switch this off for itself with can_rotate: false.",
    )
    min_piece_side_mm: OptionalLengthRule = OptionalLengthRule(
        value=None, kind="never_break", status="unconfirmed",
    )
    max_cut_length_mm: OptionalLengthRule = OptionalLengthRule(
        value=None, kind="never_break", status="unconfirmed",
        note=(
            "Optional hard limit, normally not set. The saw's own limits are "
            "cut_length_normal_mm and cut_length_max_mm."
        ),
    )
    cut_length_normal_mm: LengthRule = LengthRule(
        value=3100.0, kind="prefer", status="confirmed",
        note=(
            "Cuts up to this length are normal. Longer ones, up to "
            "cut_length_max_mm, are allowed and marked near_machine_limit. "
            "Measured to the real stone edge when the outline is known."
        ),
    )
    cut_length_max_mm: LengthRule = LengthRule(
        value=3200.0, kind="never_break", status="confirmed",
        note=(
            "The longest cut in one go. A longer line is cut in parts: cut "
            "the first part, move the stone, continue. Each move is counted."
        ),
    )
    inside_corner_stop_mm: LengthRule = LengthRule(
        value=70.0, kind="prefer", status="unconfirmed",
        note=(
            "The saw stops this far before a 90-degree inside corner; the "
            "rest is cut by hand."
        ),
    )
    min_piece_width_by_length_mm: WidthByLengthRule = WidthByLengthRule(
        value={
            "marble": [(1000.0, 50.0), (2000.0, 60.0), (3000.0, 70.0)],
            "granite_dense": [(1000.0, 40.0), (2000.0, 50.0), (3000.0, 70.0)],
            "granite_light": [(1500.0, 60.0)],
            "quartzite": [(1500.0, 60.0)],
        },
        kind="prefer", status="confirmed",
        note=(
            "Narrower pieces get a warning, never a refusal. Granite counts "
            "as dense only when the slab says dense: true. A stone that is "
            "not known uses the strictest list. A narrow piece longer than "
            "the list goes: likely to break."
        ),
    )
    min_piece_width_by_material_mm: MaterialLengthRule = MaterialLengthRule(
        value={name: None for name in MATERIALS},
        kind="prefer", status="unconfirmed",
        note=(
            "Optional extra minimum per material, whatever the length. "
            "Replaced by min_piece_width_by_length_mm; normally not set."
        ),
    )
    long_piece_margin_mm: OptionalLengthRule = OptionalLengthRule(
        value=50.0, kind="prefer", status="unconfirmed",
        note=(
            "What counts as narrow for a piece longer than the minimum-width "
            "list goes: up to this much wider than the last minimum. The "
            "factory gave no number for this."
        ),
    )
    company_offcut_min_mm: SizeRule = SizeRule(
        value=(1200.0, 600.0), kind="never_break", status="confirmed",
        note="Company stone is kept as stock only if BOTH sides are strictly over.",
    )
    customer_offcut_min_mm: LengthRule = LengthRule(
        value=200.0, kind="never_break", status="confirmed",
        note="Customer stone is returned only if the SHORT side is strictly over.",
    )
    min_offcut_listed_mm: LengthRule = LengthRule(
        value=50.0, kind="prefer", status="unconfirmed",
        note=(
            "Leftover strips with a short side below this are counted as "
            "waste but not listed one by one."
        ),
    )

    cutting_tolerance_mm: LengthRule = LengthRule(
        value=3.0, kind="prefer", status="unconfirmed",
        note=(
            "From the approved floor drawing. Used only when COMPARING sizes "
            "and positions (does this piece match what was asked, is it "
            "inside the usable area, is it on the stone). Never used to "
            "shrink a piece."
        ),
    )
    max_outside_usable_mm: OptionalLengthRule = OptionalLengthRule(
        value=None, kind="never_break", status="unconfirmed",
        note=(
            "How far a piece may reach past the usable rectangle. Not set = "
            "limited only by the stone outline. A piece never leaves the "
            "stone outline, whatever this says."
        ),
    )
    outside_usable_free_mm: LengthRule = LengthRule(
        value=10.0, kind="prefer", status="unconfirmed",
        note=(
            "On each side, a piece may reach this far past the usable "
            "rectangle without approval. It must stay on the stone: with a "
            "stone outline that is checked; without one the stone is taken "
            "to reach this far. Going further is only ever a suggestion "
            "that needs approval."
        ),
    )

    # -- convenience accessors (plain values) ------------------------------

    @property
    def trim(self) -> float:
        return float(self.edge_trim_mm.value)

    @property
    def blade(self) -> float:
        return float(self.blade_width_mm.value)

    @property
    def run_out(self) -> float:
        return float(self.run_out_mm.value)

    @property
    def run_out_is_hard(self) -> bool:
        """True when a run-out clash rejects a plan instead of warning."""
        return self.run_out_mm.kind == "never_break" and self.run_out_mm.value > 0

    @property
    def cut_normal(self) -> float:
        return float(self.cut_length_normal_mm.value)

    @property
    def cut_max(self) -> float:
        return float(self.cut_length_max_mm.value)

    @property
    def tolerance(self) -> float:
        return float(self.cutting_tolerance_mm.value)

    @property
    def free_outside(self) -> float:
        """How far past the usable rectangle a piece may go, per side,
        without approval (never more than ``max_outside_usable_mm``)."""
        free = float(self.outside_usable_free_mm.value)
        cap = self.max_outside_usable_mm.value
        return free if cap is None else min(free, float(cap))

    @property
    def may_move(self) -> bool:
        return bool(self.pieces_can_be_moved_between_cuts.value)

    @model_validator(mode="after")
    def _consistent(self) -> "CuttingRules":
        if self.blade_width_mm.value <= 0:
            raise ValueError("blade_width_mm must be greater than 0")
        if not 0 < self.cut_length_normal_mm.value <= self.cut_length_max_mm.value:
            raise ValueError(
                "cut_length_normal_mm must be above 0 and not over cut_length_max_mm"
            )
        return self

    # -- reporting ----------------------------------------------------------

    def unconfirmed(self) -> list[str]:
        """Names of the rules that are still working assumptions."""
        return [
            name for name in type(self).model_fields
            if getattr(self, name).status == "unconfirmed"
        ]

    def not_checked(self) -> list[str]:
        """Names of the rules whose value is ``None`` — i.e. not checked."""
        out: list[str] = []
        for name in type(self).model_fields:
            rule = getattr(self, name)
            if rule.value is None:
                out.append(name)
            elif isinstance(rule, MaterialLengthRule):
                out.extend(
                    f"{name}.{material}"
                    for material in MATERIALS
                    if rule.value.get(material) is None
                )
            elif isinstance(rule, WidthByLengthRule):
                out.extend(
                    f"{name}.{stone}" for stone in WIDTH_CLASSES
                    if not rule.value.get(stone)
                )
        return out

    # -- overrides ----------------------------------------------------------

    def with_overrides(self, overrides: dict[str, Any] | None) -> "CuttingRules":
        """Return a new rule set with ``overrides`` applied.

        Each override is either a bare value (``{"blade_width_mm": 3.25}``)
        or a partial rule (``{"run_out_mm": {"value": 120, "status":
        "confirmed"}}``). A bare value that differs from the current one is
        marked ``unconfirmed`` because nobody signed off on the new number.
        Unknown rule names are rejected.
        """
        if not overrides:
            return self
        data = self.model_dump()
        for name, raw in overrides.items():
            if name in RETIRED_RULES:
                continue
            if name not in data:
                raise ValueError(
                    f"unknown cutting rule {name!r}; known rules: "
                    f"{sorted(data)}"
                )
            current = data[name]
            if isinstance(raw, dict) and "value" in raw:
                extra = set(raw) - {"value", "unit", "kind", "status", "note"}
                if extra:
                    raise ValueError(
                        f"rule {name!r}: unknown field(s) {sorted(extra)}"
                    )
                merged = {**current, **raw}
                if "status" not in raw and _differs(raw["value"], current["value"]):
                    merged["status"] = "unconfirmed"
            else:
                merged = {**current, "value": raw}
                if _differs(raw, current["value"]):
                    merged["status"] = "unconfirmed"
            if isinstance(merged["value"], dict) and isinstance(current["value"], dict):
                merged["value"] = {**current["value"], **merged["value"]}
            if (name == "blade_width_mm" and not (isinstance(raw, dict) and "status" in raw)
                    and merged["value"] in FACTORY_BLADES_MM):
                merged["status"] = "confirmed"
            data[name] = merged
        return CuttingRules.model_validate(data)


def _plain(v: Any) -> Any:
    return [_plain(x) for x in v] if isinstance(v, (list, tuple)) else v


def _differs(a: Any, b: Any) -> bool:
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return [float(v) for v in a] != [float(v) for v in b]
    if isinstance(a, dict) and isinstance(b, dict):
        return any(_plain(b.get(k)) != _plain(v) for k, v in a.items())
    return a != b


def default_rules() -> CuttingRules:
    return CuttingRules()

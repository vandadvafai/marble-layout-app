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

CUTTING_RULES_VERSION = "7"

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


VacuumAnswer = Literal["yes", "no", "unknown"]


class VacuumByFinishRule(_Rule):
    """Can the vacuum hold a slab with this finish? Capitals, spaces and
    dashes do not matter. A finish that is not listed is unknown."""

    value: dict[str, VacuumAnswer]
    unit: str = "yes/no/unknown per finish"


class FinishListRule(_Rule):
    value: list[str]
    unit: str = "finishes"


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
            "piece that is already cut free with the vacuum, moves it as far "
            "as the run-out, and continues. Only on slabs the vacuum can "
            "hold (vacuum_ok). False: only "
            "plans without lifting are offered. True: a plan with lifting "
            "is offered as well, when it places more pieces or saves a "
            "slab. Every stop is listed in lifting_steps. Off by default so "
            "that nobody receives a plan with stops without asking for it."
        ),
    )
    vacuum_by_finish: VacuumByFinishRule = VacuumByFinishRule(
        value={
            "Polished": "yes", "Honed": "yes", "Hydro": "yes",
            "Leather": "yes", "Linear": "yes", "Rock": "no", "Super Rock": "no",
        },
        kind="never_break", status="confirmed",
        note=(
            "The machine vacuum needs a smooth surface; it keeps the position "
            "of the stone. Any other finish is unknown. A slab's own "
            "vacuum_ok goes before this list, except that a finish with 'no' "
            "is never lifted with it."
        ),
    )
    vacuum_min_short_side_mm: LengthRule = LengthRule(
        value=300.0, kind="never_break", status="confirmed",
        note="Machine vacuum: the smallest side it can hold.",
    )
    vacuum_max_long_side_mm: LengthRule = LengthRule(
        value=3000.0, kind="never_break", status="confirmed",
        note="Machine vacuum: the longest side it can hold. Never a whole slab.",
    )
    vacuum_large_piece_mm: SizeRule = SizeRule(
        value=(1550.0, 1420.0), kind="prefer", status="confirmed",
        note="Anything larger is marked 'large piece, check the vacuum'.",
    )
    porous_finishes: FinishListRule = FinishListRule(
        value=["Leather"], kind="prefer", status="confirmed",
        note="Marked 'porous surface' at the vacuum; smaller pieces are preferred.",
    )
    hand_lift_max_kg: LengthRule = LengthRule(
        value=50.0, unit="kg", kind="never_break", status="unconfirmed",
        note=(
            "By hand: only a finished piece, cut free on all sides, that is "
            "too narrow for the vacuum or has a textured surface."
        ),
    )
    thickness_if_unknown_mm: LengthRule = LengthRule(
        value=30.0, kind="prefer", status="unconfirmed",
        note=(
            "For a slab sent without a thickness: only to decide whether a "
            "piece is light enough to lift by hand. Never shown as a weight."
        ),
    )
    stone_density_t_m3: LengthRule = LengthRule(
        value=2.7, unit="t/m3", kind="prefer", status="confirmed",
        note="For the weight of a lifted piece: length x width x thickness.",
    )
    two_stage_plans: SwitchRule = SwitchRule(
        value=True, kind="never_break", status="confirmed",
        note=(
            "The saw cuts full strips, then workers cut the pieces to size by "
            "hand. Offered when it places more pieces or saves a slab."
        ),
    )
    hand_cut_extra_mm: LengthRule = LengthRule(
        value=50.0, kind="never_break", status="confirmed",
        note=(
            "The least extra stone beside a piece on every side that is "
            "finished by hand. It is waste. Two such sides facing each other "
            "each need their own."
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
    def hand_gap(self) -> float:
        """The extra stone beside a side that is finished by hand."""
        return max(float(self.hand_cut_extra_mm.value), self.blade)

    @property
    def may_finish_by_hand(self) -> bool:
        """Two-stage plans exist to respect a hard run-out rule."""
        return bool(self.two_stage_plans.value) and self.run_out_is_hard

    def vacuum_for(self, vacuum_ok: Optional[str], finish: str) -> str:
        """``yes``, ``no`` or ``unknown``: can the vacuum hold this slab?"""
        listed = {
            _plain_name(name): answer for name, answer in self.vacuum_by_finish.value.items()
        }.get(_plain_name(finish), "unknown")
        if "no" in (listed, vacuum_ok):
            return "no"
        return vacuum_ok if vacuum_ok in ("yes",) else listed

    def weight_kg(self, length: float, width: float, thickness: Optional[float]) -> Optional[float]:
        """Weight of a rectangle of stone; ``None`` without a thickness."""
        if not thickness:
            return None
        return length * width * thickness * float(self.stone_density_t_m3.value) / 1e6

    def vacuum_fits(self, length: float, width: float) -> bool:
        """Within the size the machine vacuum can hold."""
        return (
            max(length, width) <= self.vacuum_max_long_side_mm.value + 1e-6
            and min(length, width) >= self.vacuum_min_short_side_mm.value - 1e-6
        )

    def is_large(self, length: float, width: float) -> bool:
        big, small = self.vacuum_large_piece_mm.value
        return max(length, width) > big + 1e-6 or min(length, width) > small + 1e-6

    def is_porous(self, finish: str) -> bool:
        return _plain_name(finish) in {_plain_name(f) for f in self.porous_finishes.value}

    def by_hand_ok(
        self, length: float, width: float, thickness: Optional[float], vacuum: str,
    ) -> bool:
        """A FINISHED piece that may be lifted by hand. ``vacuum`` is the
        answer of :meth:`vacuum_for`; anything but "yes" is textured."""
        if vacuum == "yes" and min(length, width) >= self.vacuum_min_short_side_mm.value - 1e-6:
            return False
        weight = self.weight_kg(
            length, width, thickness or float(self.thickness_if_unknown_mm.value))
        return weight is not None and weight <= self.hand_lift_max_kg.value + 1e-6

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


def _plain_name(name: str) -> str:
    """"Super-Rock" and "super rock" are the same; "plain honed" is honed."""
    name = "".join(ch for ch in (name or "").casefold() if ch.isalnum())
    return name.removeprefix("plain") or name


def _plain(v: Any) -> Any:
    return [_plain(x) for x in v] if isinstance(v, (list, tuple)) else v


def _differs(a: Any, b: Any) -> bool:
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return _plain(a) != _plain(b)
    if isinstance(a, dict) and isinstance(b, dict):
        return any(_plain(b.get(k)) != _plain(v) for k, v in a.items())
    return a != b


def default_rules() -> CuttingRules:
    return CuttingRules()

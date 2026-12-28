"""Exports for a checked cut plan: one DXF per slab, a cut table for the
operator, and a PNG preview per slab.

The DXF keeps the factory's existing layer names for the existing kinds
of content (``SLAB_BOUNDARY``, ``SLAB_USABLE_AREA``, ``CUT_PIECES``,
``DIMENSIONS``, ``LABELS``). Content the old export never had goes on
its own layers (``CUT_LINES``, ``DEFECTS``, ``OFFCUTS``, ``LIFTING``,
``STONE_MOVES``, ``HAND_CUTS``) so it can be switched off without touching the piece
contours.

Every cut carries its number in a circle. The order is a suggestion; a
STOP is not, so stops are written out in words next to the slab. Sides
that are finished by hand after the saw are numbered H1, H2, H3 ... and
listed on their own.

The words are Persian (``language="fa"``, the default) or English. See
:mod:`placement_engine.cutting.drawing_text`.
"""

from __future__ import annotations

import csv
import io
from typing import Iterable, Optional, Sequence

import ezdxf
import ezdxf.enums

from placement_engine.cutting.drawing_text import (
    FONT, Language, Words, alone, has_persian, plain, text_areas, visual,
)
from placement_engine.cutting.plan_models import PlanOption, SlabPlan
from placement_engine.cutting.rules import CuttingRules

LAYERS: dict[str, dict] = {
    "SLAB_BOUNDARY":    {"color": 7},
    "SLAB_USABLE_AREA": {"color": 8},
    "CUT_PIECES":       {"color": 5},
    "DIMENSIONS":       {"color": 4},
    "LABELS":           {"color": 2},
    "CUT_LINES":        {"color": 1},
    "DEFECTS":          {"color": 6},
    "OFFCUTS":          {"color": 3},
    "STONE_OUTLINE":    {"color": 9},
    "DRAFT":            {"color": 1},
    "LIFTING":          {"color": 30},
    "STONE_MOVES":      {"color": 200},
    "HAND_CUTS":        {"color": 94},
}

# Persian text in the DXF is drawn as outlines; its words are kept with it
# under this name, so that they can still be read by a program.
TEXT_TAG = "MARBLE_TEXT"


TABLE_COLUMNS = (
    "slab_id", "serial", "code", "instance", "length_mm", "width_mm",
    "x_mm", "y_mm", "rotation_deg", "shape", "flags",
    "outside_usable_mm", "needs_approval", "vein_locked",
)


def _text_height(slab: SlabPlan) -> float:
    return max(20.0, min(max(slab.length_mm, slab.width_mm) / 60.0, 200.0))


def repeated_codes(pieces: Iterable) -> frozenset[str]:
    """The codes that occur more than once. Only these need their number
    ("A#1", "A#2") on a drawing."""
    seen: dict[str, int] = {}
    for p in pieces:
        seen[p.code] = max(seen.get(p.code, 0) + 1, int(p.instance))
    return frozenset(code for code, n in seen.items() if n > 1)


def plan_codes(plan: PlanOption) -> frozenset[str]:
    """:func:`repeated_codes` for the whole job, unplaced pieces too."""
    return repeated_codes(
        [p for slab in plan.slabs for p in slab.pieces] + list(plan.unplaced))


def _short(key: str, repeated: frozenset[str]) -> str:
    code, _, _number = key.rpartition("#")
    return key if code in repeated else code


def _number_spots(slab: SlabPlan, radius: float) -> dict[int, tuple[float, float]]:
    """Where each cut's number goes: on its line, near the start, clear
    of the other numbers, the piece names and the stone moves."""
    names = [
        (p.x_mm + p.length_mm / 2, p.y_mm + p.width_mm / 2) for p in slab.pieces
    ]
    moves = [at for _order, _n, at in _move_points(slab)]
    spots: dict[int, tuple[float, float]] = {}
    for c in slab.cuts:
        (x1, y1), (x2, y2) = c.start_mm, c.end_mm
        best = None
        for share in (0.06, 0.14, 0.24, 0.34, 0.44, 0.56, 0.66, 0.76, 0.86, 0.94):
            x, y = x1 + (x2 - x1) * share, y1 + (y2 - y1) * share
            room = min(
                [((x - a) ** 2 + (y - b) ** 2) ** 0.5 for a, b in spots.values()]
                + [((x - a) ** 2 + (y - b) ** 2) ** 0.5 / 1.5 for a, b in names]
                + [((x - a) ** 2 + (y - b) ** 2) ** 0.5 / 2.5 for a, b in moves],
                default=1e9,
            )
            if room >= 2.3 * radius:
                best = (room, x, y)
                break
            if best is None or room > best[0]:
                best = (room, x, y)
        spots[c.order] = (best[1], best[2])
    return spots


def _move_points(slab: SlabPlan) -> list[tuple[int, int, tuple[float, float]]]:
    """``(cut, move number on that cut, point)`` for every stone move."""
    return [
        (c.order, n, tuple(part.end_mm))
        for c in slab.cuts for n, part in enumerate(c.parts[:-1], start=1)
    ]


def _hand_spot(h) -> tuple[float, float]:
    """Where a hand cut's number goes: in its extra stone, near the middle."""
    out = h.extra_mm / 2 * (1 if h.side in ("right", "top") else -1)
    # Facing sides keep their numbers apart.
    part = 0.58 if h.side in ("right", "top") else 0.42
    x = h.start_mm[0] + (h.end_mm[0] - h.start_mm[0]) * part
    y = h.start_mm[1] + (h.end_mm[1] - h.start_mm[1]) * part
    return (x, y + out) if h.orientation == "horizontal" else (x + out, y)


def _lift_marks(slab: SlabPlan) -> dict[str, tuple[int, int, str]]:
    """Piece -> ``(stop, after which cut, word)``: when it is lifted, or
    else when the part it lies in is moved aside."""
    marks: dict[str, tuple[int, int, str]] = {}
    for step in slab.lifting_steps:
        for name in step.pieces:
            if step.action == "lift_piece":
                marks[name] = (step.stop, step.after_cut, "mark_lift")
            else:
                marks.setdefault(name, (step.stop, step.after_cut, "mark_part"))
    return marks


def hand_number(n: int) -> str:
    return f"H{n}"


def work_lines(
    slab: SlabPlan, language: Language = "fa",
    repeated: Optional[frozenset[str]] = None,
) -> list[tuple[str, str]]:
    """The work on one slab in words, in order: ``(kind, line)`` with the
    kinds cut, stop, part, move, stage and hand. ``repeated``: see :func:`plan_codes`."""
    t = Words(language)
    repeated = repeated_codes(slab.pieces) if repeated is None else repeated
    lines: list[tuple[str, str]] = []
    if slab.hand_cuts:
        lines.append(("stage", t("saw_title")))
    for c in slab.cuts:
        real = c.length_mm if c.machine_length_mm is None else c.machine_length_mm
        text = t("cut_across" if c.orientation == "horizontal" else "cut_up",
                 order=c.order, length=f"{real:.0f}")
        if c.near_machine_limit:
            text += "  " + t("near_loud")
        lines.append(("cut", text))
        for n, part in enumerate(c.parts, start=1):
            lines.append(("part", t("part", n=n, length=f"{part.length_mm:.0f}")))
            if n < len(c.parts):
                lines.append(("move", t("move_line")))
                lines.append(("move", t("line_up_line")))
                if slab.match_vein:
                    lines += [("move", t("vein_line")), ("move", t("vein_line_2"))]
        for step in slab.lifting_steps:
            if step.after_cut != c.order:
                continue
            names = t("comma").join(alone(_short(k, repeated)) for k in step.pieces)
            aside = step.action == "move_part"
            if aside:
                lines.append(("stop", t("stop_part", stop=step.stop)))
                lines.append(("stop", t("stop_part_with", pieces=names)))
            else:
                lines.append(("stop", t("stop_lift", stop=step.stop, pieces=names)))
            for q in step.lifted:
                piece = _short(q.piece, repeated) if q.piece else t("the_part")
                size = f"{q.length_mm:g} x {q.width_mm:g}"
                lines.append(("stop", t(q.how, piece=piece)))
                lines.append(("stop", t("moved_size_unknown", size=size) if q.weight_kg is None
                              else t("moved_size", size=size, kg=f"{q.weight_kg:.0f}")))
                if q.large_piece:
                    lines.append(("stop", t("large_line")))
                if q.check_weight:
                    lines.append(("stop", t("weight_line")))
            if any(q.how == "machine_vacuum" for q in step.lifted):
                if slab.porous_surface:
                    lines.append(("stop", t("porous_line")))
                if slab.check_vacuum_grips:
                    lines.append(("stop", t("grips_line")))
    if slab.hand_cuts:
        lines.append(("stage", t("hand_title")))
        lines.append(("hand", t("hand_extra", n=f"{slab.hand_cuts[0].extra_mm:g}")))
    for h in slab.hand_cuts:
        lines.append(("hand", t("hand_line", number=hand_number(h.number),
                                piece=_short(h.piece, repeated), side=t(h.side))))
        lines.append(("hand", t("hand_size", size=f"{h.piece_length_mm:g} x {h.piece_width_mm:g}")))
    return lines


def _tagged(text: str) -> list[tuple[int, str]]:
    """The words, in the lengths a DXF allows."""
    words = plain(text)
    return [(1000, words[i:i + 250]) for i in range(0, len(words), 250)]


def _label(p, repeated: frozenset[str]) -> str:
    return alone(p.code) + (f" #{p.instance}" if p.code in repeated else "")


def _warn_marks(slab: SlabPlan) -> tuple[tuple[bool, str], ...]:
    return ((slab.check_vacuum_grips, "grips"), (slab.porous_surface, "porous"))


def _defect_words(t: Words, d) -> str:
    what = t.value(d.type) if d.type else alone(d.id)
    return f"{t.value(d.action)}: {what}" + ("" if d.size_known else " " + t("size_unknown"))


def slab_dxf_bytes(
    slab: SlabPlan, rules: CuttingRules, *, draft: bool = True,
    language: Language = "fa", repeated: Optional[frozenset[str]] = None,
) -> bytes:
    """One slab, drawn once, with all its pieces. Units: mm, origin at
    the slab's bottom-left corner. ``draft`` writes DRAFT across the
    drawing: the engine never approves a plan, so every drawing is a
    draft unless the request says the designer approved it."""
    t = Words(language)
    repeated = repeated_codes(slab.pieces) if repeated is None else repeated
    doc = ezdxf.new(dxfversion="R2013", setup=True)
    doc.units = ezdxf.units.MM
    for name, attrs in LAYERS.items():
        if name not in doc.layers:
            doc.layers.add(name=name, **attrs)
    msp = doc.modelspace()
    length, width = slab.length_mm, slab.width_mm
    th = _text_height(slab)
    doc.appids.add(TEXT_TAG)
    alignments = {
        "left": ezdxf.enums.TextEntityAlignment.LEFT,
        "right": ezdxf.enums.TextEntityAlignment.RIGHT,
        "middle": ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER,
    }
    # Whole lines start at the right edge of the slab in Persian.
    start, start_x = ("right", length) if t.rtl else ("left", 0.0)

    def put(text: str, height: float, layer: str, at, align: str = "left",
            filled: bool = True) -> None:
        """Latin text as a normal text; Persian as filled outlines, which
        look the same on every computer."""
        if not has_persian(text):
            msp.add_text(plain(text), height=height, dxfattribs={"layer": layer}
                         ).set_placement(at, align=alignments[align])
            return
        areas = text_areas(visual(text, rtl=t.rtl), height, at, align)
        if not filled:
            for outline, holes in areas:
                for ring in (outline, *holes):
                    msp.add_lwpolyline(
                        ring, close=True, dxfattribs={"layer": layer},
                    ).set_xdata(TEXT_TAG, _tagged(text))
            return
        hatch = msp.add_hatch(color=256, dxfattribs={"layer": layer, "hatch_style": 0})
        for outline, holes in areas:
            hatch.paths.add_polyline_path(outline, is_closed=True, flags=1)
            for hole in holes:
                hatch.paths.add_polyline_path(hole, is_closed=True, flags=16)
        hatch.set_xdata(TEXT_TAG, _tagged(text))

    def rect(x, y, w, h, layer, **extra):
        return msp.add_lwpolyline(
            [(x, y), (x + w, y), (x + w, y + h), (x, y + h)],
            close=True, dxfattribs={"layer": layer, **extra},
        )

    rect(0.0, 0.0, length, width, "SLAB_BOUNDARY")
    if slab.stone_outline_mm:
        msp.add_lwpolyline(
            [tuple(pt) for pt in slab.stone_outline_mm], close=True,
            dxfattribs={"layer": "STONE_OUTLINE"},
        )
    trim = rules.trim
    if length - 2 * trim > 0 and width - 2 * trim > 0:
        rect(trim, trim, length - 2 * trim, width - 2 * trim,
             "SLAB_USABLE_AREA", linetype="DASHED")

    head = t("slab", id=slab.slab_id)
    if slab.serial:
        head += " · " + t("serial", serial=slab.serial)
    put(head, th * 0.9, "LABELS", (start_x, width + th * 0.4), start)
    facts = [
        t("slab_size", size=f"{length:g} x {width:g}"),
        t.value(slab.material), t.value(slab.ownership),
        t("waste", n=f"{slab.waste_pct:g}%"),
        t("blade", n=f"{rules.blade:g}"),
    ]
    if slab.status:
        facts.append(t("status", status=t.value(slab.status)))
    if slab.slab_group:
        facts.append(t("group", group=slab.slab_group))
    if slab.lifting_stops:
        facts.append(t("stops_loud", n=slab.lifting_stops))
    if slab.hand_cuts:
        facts.append(t("hands_loud", n=len(slab.hand_cuts)))
    for flag, words in _warn_marks(slab):
        if flag:
            facts.append(t(words))
    if slab.stone_moves:
        facts.append(t("moves_loud", n=slab.stone_moves))
    if slab.run_out_clashes:
        facts.append(t("clashes_loud", n=slab.run_out_clashes))
    if slab.needs_approval:
        facts.append(t("unsure_size"))
    facts.append(t("draft_long" if draft else "approved_long"))
    put(" · ".join(facts), th * 0.55, "DIMENSIONS", (start_x, width + th * 1.45), start)

    for o in slab.offcuts:
        rect(o.x_mm, o.y_mm, o.length_mm, o.width_mm, "OFFCUTS")
        if min(o.length_mm, o.width_mm) >= th * 2:
            put(f"{t.value(o.classification)} " + alone(f"{o.length_mm:g} x {o.width_mm:g}"),
                th * 0.4, "OFFCUTS",
                (o.x_mm + o.length_mm / 2, o.y_mm + o.width_mm / 2), "middle")

    if draft:
        # Only its outline: the piece codes under it stay readable.
        # It stands at the height that is furthest from them.
        names = [p.y_mm + p.width_mm / 2 for p in slab.pieces]
        level = max(
            (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74),
            key=lambda f: round(min((abs(f * width - y) for y in names), default=0.0), 3),
        ) if t.rtl else 0.5
        put(t("draft"), min(length, width) / 5.0 if t.rtl else min(length, width) / 4.0,
            "DRAFT", (length / 2, width * level), "middle", filled=False)

    for d in slab.defects:
        if d.polygon_mm:
            msp.add_lwpolyline(
                [tuple(pt) for pt in d.polygon_mm], close=True,
                dxfattribs={"layer": "DEFECTS"},
            )
        elif d.size_known:
            rect(d.x_mm, d.y_mm, d.length_mm, d.width_mm, "DEFECTS")
        else:
            # A sticker: a point whose damage size is not known.
            arm = th * 0.6
            msp.add_line((d.x_mm - arm, d.y_mm), (d.x_mm + arm, d.y_mm),
                         dxfattribs={"layer": "DEFECTS"})
            msp.add_line((d.x_mm, d.y_mm - arm), (d.x_mm, d.y_mm + arm),
                         dxfattribs={"layer": "DEFECTS"})
        put(_defect_words(t, d), th * 0.35, "DEFECTS",
            (d.x_mm, d.y_mm + d.width_mm + th * 0.1))

    for p in slab.pieces:
        if p.outline_mm:
            msp.add_lwpolyline(
                [tuple(pt) for pt in p.outline_mm], close=True,
                dxfattribs={"layer": "CUT_PIECES"},
            )
        else:
            rect(p.x_mm, p.y_mm, p.length_mm, p.width_mm, "CUT_PIECES")
        cx = p.x_mm + p.length_mm / 2
        cy = p.y_mm + p.width_mm / 2
        small = min(p.length_mm, p.width_mm)
        put(_label(p, repeated), min(th, max(small / 4, 8.0)), "LABELS", (cx, cy), "middle")
        size = f"{p.length_mm:g} x {p.width_mm:g}" + (" · R90" if p.rotation_deg else "")
        note = " · ".join([alone(size)] + (
            [t("comma").strip().join(t.value(f) for f in p.flags)] if p.flags else []))
        put(note, min(th * 0.5, max(small / 8, 5.0)), "DIMENSIONS",
            (cx, cy - min(th, max(small / 4, 8.0))), "middle")

    radius = th * 0.42
    spots = _number_spots(slab, radius)
    for c in slab.cuts:
        msp.add_line(
            tuple(c.start_mm), tuple(c.end_mm), dxfattribs={"layer": "CUT_LINES"},
        )
        at = spots[c.order]
        msp.add_circle(at, radius, dxfattribs={"layer": "CUT_LINES"})
        msp.add_text(
            str(c.order), height=th * 0.42, dxfattribs={"layer": "CUT_LINES"},
        ).set_placement(at, align=alignments["middle"])
        if c.near_machine_limit:
            put(t("near"), th * 0.35, "STONE_MOVES",
                (at[0] + radius * 1.4, at[1] + radius * 0.3))

    for order, _n, (x, y) in _move_points(slab):
        msp.add_circle((x, y), radius * 0.7, dxfattribs={"layer": "STONE_MOVES"})
        put(t("move_here", order=order), th * 0.4, "STONE_MOVES",
            (x + radius, y + radius * 0.6))

    marks = _lift_marks(slab)
    for p in slab.pieces:
        mark = marks.get(f"{p.code}#{p.instance}")
        if mark is None:
            continue
        stop, after, word = mark
        inset = min(th * 0.4, min(p.length_mm, p.width_mm) / 8)
        rect(p.x_mm + inset, p.y_mm + inset, p.length_mm - 2 * inset,
             p.width_mm - 2 * inset, "LIFTING", linetype="DASHED")
        words = t(word, stop=stop)
        put(f"{words} " + t("after_cut", n=after),
            min(th * 0.6, max(min(p.length_mm, p.width_mm) / 7, 8.0)), "LIFTING",
            (p.x_mm + p.length_mm / 2, p.y_mm + p.width_mm / 2
             + min(th, max(min(p.length_mm, p.width_mm) / 4, 8.0)) * 1.3), "middle")

    for h in slab.hand_cuts:
        msp.add_line(tuple(h.start_mm), tuple(h.end_mm),
                     dxfattribs={"layer": "HAND_CUTS", "linetype": "DASHED", "lineweight": 50})
        x, y = _hand_spot(h)
        rect(x - radius, y - radius * 0.75, 2 * radius, 1.5 * radius, "HAND_CUTS")
        put(hand_number(h.number), th * 0.36, "HAND_CUTS", (x, y), "middle")

    # The work in words, below the slab.
    y0 = -th * 1.5
    if slab.stone_outline_mm:
        y0 += min(0.0, min(pt[1] for pt in slab.stone_outline_mm))
    note = t("order_note") + (" " + t("order_note_stops") if slab.lifting_steps else "")
    put(note, th * 0.5, "LABELS", (start_x, y0), start)
    for n, (kind, text) in enumerate(work_lines(slab, language, repeated), start=1):
        # An indented line starts further in, also when it is drawn.
        inset = th * 0.25 * (len(text) - len(text.lstrip()))
        put(text.strip(), th * 0.5,
            {"stop": "LIFTING", "move": "STONE_MOVES", "hand": "HAND_CUTS",
             "stage": "LABELS"}.get(kind, "CUT_LINES"),
            (start_x + (-inset if t.rtl else inset), y0 - n * th * 0.85), start)

    sink = io.StringIO()
    doc.write(sink)
    return sink.getvalue().encode("utf-8")


def cut_table_rows(plan: PlanOption) -> list[dict]:
    """One row per placed piece — what the operator types into the saw.

    Positions are the piece's bottom-left corner on the slab, in mm from
    the slab's bottom-left corner. ``length_mm`` runs along the slab
    length AS PLACED (i.e. already turned if ``rotation_deg`` is 90).
    """
    rows: list[dict] = []
    for slab in plan.slabs:
        for p in sorted(slab.pieces, key=lambda p: (p.y_mm, p.x_mm)):
            rows.append({
                "slab_id": slab.slab_id,
                "serial": slab.serial,
                "code": p.code,
                "instance": p.instance,
                "length_mm": p.length_mm,
                "width_mm": p.width_mm,
                "x_mm": p.x_mm,
                "y_mm": p.y_mm,
                "rotation_deg": p.rotation_deg,
                "shape": "outline" if p.outline_mm else "rectangle",
                "flags": " ".join(p.flags),
                "outside_usable_mm": p.outside_usable_mm,
                "needs_approval": "yes" if p.needs_approval else "",
                "vein_locked": "yes" if p.vein_locked else "",
            })
    return rows


def cut_table_csv(plan: PlanOption) -> bytes:
    sink = io.StringIO()
    writer = csv.DictWriter(sink, fieldnames=TABLE_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in cut_table_rows(plan):
        writer.writerow(row)
    # BOM so Excel opens non-Latin piece codes correctly.
    return ("\ufeff" + sink.getvalue()).encode("utf-8")


# ---------------------------------------------------------------------------
# PNG preview
# ---------------------------------------------------------------------------

_OFFCUT_COLOURS = {
    "keep_as_stock": "#cfe8cf",
    "return_to_customer": "#cfe0f2",
    "sample": "#f1ecd6",
    "discard": "#eeeeee",
}


def slab_png_bytes(
    slab: SlabPlan, rules: CuttingRules, *, dpi: int = 130, draft: bool = True,
    language: Language = "fa", repeated: Optional[frozenset[str]] = None,
) -> bytes:
    """Preview of one slab: outline, piece codes and sizes, cut lines,
    defects, offcuts and waste %. ``draft`` writes DRAFT across it."""
    import matplotlib

    matplotlib.use("Agg")
    with matplotlib.rc_context({"font.family": FONT}):
        return _slab_png(slab, rules, dpi, draft, Words(language), (
            repeated_codes(slab.pieces) if repeated is None else repeated))


def _slab_png(
    slab: SlabPlan, rules: CuttingRules, dpi: int, draft: bool, t: Words,
    repeated: frozenset[str],
) -> bytes:
    import matplotlib.patches as mpatches
    import matplotlib.pyplot as plt

    def seen(text: str) -> str:
        return visual(text, rtl=t.rtl)

    length, width = slab.length_mm, slab.width_mm
    aspect = width / length if length else 1.0
    fig_w = 11.0
    fig_h = max(3.5, min(11.0, fig_w * aspect)) + 1.3
    work = work_lines(slab, t.language, repeated)
    fig_h = max(fig_h, 0.175 * len(work) + 1.6)
    fig, (ax, side) = plt.subplots(
        1, 2, figsize=(fig_w + 3.2, fig_h), gridspec_kw={"width_ratios": [fig_w, 3.2]},
    )
    fig.subplots_adjust(wspace=0.03)
    marks = _lift_marks(slab)
    ax.set_aspect("equal")

    xs, ys = [0.0, length], [0.0, width]
    if slab.stone_outline_mm:
        ax.add_patch(mpatches.Polygon(
            [tuple(pt) for pt in slab.stone_outline_mm], closed=True,
            facecolor="#efece2", edgecolor="#6b5d3a", linewidth=1.2, zorder=0,
        ))
        xs += [pt[0] for pt in slab.stone_outline_mm]
        ys += [pt[1] for pt in slab.stone_outline_mm]
    for p in slab.pieces:
        xs += [p.x_mm, p.x_mm + p.length_mm]
        ys += [p.y_mm, p.y_mm + p.width_mm]
    ax.add_patch(mpatches.Rectangle(
        (0, 0), length, width, facecolor="#fbfbf8", edgecolor="#202020",
        linewidth=1.6, zorder=1,
        linestyle="--" if slab.stone_outline_mm else "-",
    ))
    for o in slab.offcuts:
        ax.add_patch(mpatches.Rectangle(
            (o.x_mm, o.y_mm), o.length_mm, o.width_mm,
            facecolor=_OFFCUT_COLOURS.get(o.classification, "#eeeeee"),
            edgecolor="#9a9a9a", linewidth=0.5, hatch="///", zorder=2,
        ))
        if min(o.length_mm, o.width_mm) >= 0.07 * max(length, width):
            ax.text(
                o.x_mm + o.length_mm / 2, o.y_mm + o.width_mm / 2,
                seen(t.value(o.classification).replace("_", " "))
                + f"\n{o.length_mm:g} x {o.width_mm:g}"
                + ("\n" + seen(t("has_defect")) if o.contains_defect else ""),
                ha="center", va="center", fontsize=6.5, color="#505050", zorder=3,
            )
    for p in slab.pieces:
        if p.outline_mm:
            ax.add_patch(mpatches.Rectangle(
                (p.x_mm, p.y_mm), p.length_mm, p.width_mm, facecolor="none",
                edgecolor="#7c93b8", linewidth=0.6, linestyle=":", zorder=4,
            ))
            ax.add_patch(mpatches.Polygon(
                [tuple(pt) for pt in p.outline_mm], closed=True,
                facecolor="#bcd0ee", edgecolor="#1f3f77", linewidth=1.1, zorder=4,
            ))
        else:
            mark = marks.get(f"{p.code}#{p.instance}")
            ax.add_patch(mpatches.Rectangle(
                (p.x_mm, p.y_mm), p.length_mm, p.width_mm,
                facecolor="#ffe08a" if mark else
                "#f3c9a5" if p.needs_approval else "#bcd0ee",
                edgecolor="#1f3f77", linewidth=1.1, zorder=4,
            ))
        small = min(p.length_mm, p.width_mm)
        label = f"{_label(p, repeated)}\n{p.length_mm:g} x {p.width_mm:g}"
        if p.rotation_deg:
            label += " R90"
        if p.flags:
            label += "\n" + t("comma").join(t.value(f) for f in p.flags)
        mark = marks.get(f"{p.code}#{p.instance}")
        if mark:
            stop = t(mark[2], stop=mark[0])
            after = t("after_cut", n=mark[1])
            if small < 0.05 * max(length, width):       # a strip: two lines only
                label = (f"{stop} {after}\n"
                         + label.replace("\n", "  "))
            else:
                label = f"{stop}\n{after}\n" + label
        ax.text(
            p.x_mm + p.length_mm / 2, p.y_mm + p.width_mm / 2, seen(label),
            ha="center", va="center", zorder=6, color="#10213f",
            linespacing=1.35 if t.rtl and "\n" in label and small >= 0.05 * max(length, width)
            else 1.2,
            fontsize=7.5 if small >= 0.12 * max(length, width) else 5.5,
            rotation=90 if p.width_mm > 1.6 * p.length_mm else 0,
        )
    for d in slab.defects:
        avoid = d.action == "avoid"
        if d.polygon_mm:
            ax.add_patch(mpatches.Polygon(
                [tuple(pt) for pt in d.polygon_mm], closed=True,
                facecolor="#e2574c" if avoid else "#f0a23a", alpha=0.45,
                edgecolor="#9c1f16" if avoid else "#9a5a00", linewidth=1.0,
                hatch="xx", zorder=5,
            ))
            ax.text(
                d.x_mm + d.length_mm / 2, d.y_mm + d.width_mm / 2,
                seen(_defect_words(t, d)), ha="center", va="center",
                fontsize=6, color="#7a1810" if avoid else "#7a4800", zorder=6,
            )
            continue
        if not d.size_known:
            ax.plot([d.x_mm], [d.y_mm], marker="x", markersize=7,
                    color="#9c1f16" if avoid else "#9a5a00", zorder=6)
            ax.text(d.x_mm, d.y_mm + 0.012 * width,
                    seen(_defect_words(t, d)), ha="center",
                    va="bottom", fontsize=6,
                    color="#7a1810" if avoid else "#7a4800", zorder=6)
            continue
        ax.add_patch(mpatches.Rectangle(
            (d.x_mm, d.y_mm), d.length_mm, d.width_mm,
            facecolor="#e2574c" if avoid else "#f0a23a", alpha=0.45,
            edgecolor="#9c1f16" if avoid else "#9a5a00", linewidth=1.0,
            hatch="xx", zorder=5,
        ))
        ax.text(
            d.x_mm + d.length_mm / 2, d.y_mm + d.width_mm + 0.008 * width,
            seen(_defect_words(t, d)), ha="center", va="bottom",
            fontsize=6, color="#7a1810" if avoid else "#7a4800", zorder=6,
        )
    spots = _number_spots(slab, 0.016 * max(length, width))
    for c in slab.cuts:
        (x1, y1), (x2, y2) = c.start_mm, c.end_mm
        whole = c.edge_to_edge or c.through_part
        ax.plot(
            [x1, x2], [y1, y2], color="#c62828",
            linewidth=1.3 if whole else 0.9,
            linestyle="-" if whole else (0, (5, 2)), zorder=7,
        )
        x, y = spots[c.order]
        ax.text(
            x, y, str(c.order), fontsize=8, fontweight="bold", color="white",
            ha="center", va="center", zorder=11,
            bbox={"boxstyle": "circle,pad=0.22", "facecolor": "#c62828",
                  "edgecolor": "white", "linewidth": 0.8},
        )
        if c.near_machine_limit:
            ax.annotate(
                seen(t("near")), (x, y), xytext=(12, 5),
                textcoords="offset points", fontsize=6.5, color="#5b2a86", zorder=11,
            )
    for h in slab.hand_cuts:
        (x1, y1), (x2, y2) = h.start_mm, h.end_mm
        out = h.extra_mm * (1 if h.side in ("right", "top") else -1)
        flat = h.orientation == "horizontal"
        ax.add_patch(mpatches.Rectangle(
            (x1, min(y1, y1 + out)) if flat else (min(x1, x1 + out), y1),
            x2 - x1 if flat else abs(out), abs(out) if flat else y2 - y1,
            facecolor="#d6ecd2", edgecolor="none", zorder=3,
        ))
        ax.plot([x1, x2], [y1, y2], color="#1b7a34", linewidth=2.4,
                linestyle=(0, (2, 1.2)), zorder=8)
        x, y = _hand_spot(h)
        ax.text(
            x, y, hand_number(h.number), fontsize=7.5, fontweight="bold", color="white",
            ha="center", va="center", zorder=11,
            bbox={"boxstyle": "square,pad=0.25", "facecolor": "#1b7a34",
                  "edgecolor": "white", "linewidth": 0.8},
        )
    for order, _n, (x, y) in _move_points(slab):
        ax.plot([x], [y], marker="D", markersize=8, color="#5b2a86",
                markeredgecolor="white", zorder=11)
        ax.annotate(
            seen(t("move_here", order=order)), (x, y), xytext=(0, 9),
            textcoords="offset points", ha="center", fontsize=7.5,
            fontweight="bold", color="#5b2a86", zorder=12,
            bbox={"boxstyle": "round,pad=0.15", "facecolor": "white",
                  "edgecolor": "#5b2a86", "linewidth": 0.6},
        )

    # The work in words.
    side.axis("off")
    side.set_xlim(0, 1)
    row = 0.175 / fig_h * 1.25
    note = t("order_note_short") + (
        "\n" + t("order_note_stops_short") if slab.lifting_steps else "")
    side_x, side_ha = (0.98, "right") if t.rtl else (0.02, "left")
    side.text(side_x, 1.0, seen(t("order_title")), fontsize=9.5, fontweight="bold",
              va="top", ha=side_ha, transform=side.transAxes)
    side.text(side_x, 1.0 - 1.4 * row, seen(note), fontsize=6.8, va="top", ha=side_ha,
              multialignment=side_ha, color="#505050", transform=side.transAxes)
    top = 1.0 - (3.6 + (2.0 if slab.lifting_steps else 0.0)) * row
    row = min(row, top / max(len(work), 1))
    colours = {"stop": "#8a5a00", "move": "#5b2a86", "stage": "#000000", "hand": "#1b7a34"}
    for n, (kind, text) in enumerate(work):
        loud = kind in colours and not (kind == "hand" and text.startswith(" "))
        side.text(
            side_x, top - n * row, seen(text), fontsize=7.6, va="top", ha=side_ha,
            fontweight="bold" if loud else "normal",
            color=colours.get(kind, "#202020"), transform=side.transAxes, wrap=False,
            bbox={"boxstyle": "round,pad=0.12", "facecolor": "#ffe08a",
                  "edgecolor": "none"} if kind == "stop" else None,
        )

    pad = 0.03 * max(length, width)
    ax.set_xlim(min(xs) - pad, max(xs) + pad)
    ax.set_ylim(min(ys) - pad, max(ys) + pad)
    ax.tick_params(labelsize=6)
    ax.set_xlabel(seen(t("axis")), fontsize=7)
    lines = [
        [t("slab_title", id=slab.slab_id)]
        + ([f"({t('serial', serial=slab.serial)})"] if slab.serial else [])
        + [t("size", size=f"{length:g} x {width:g}"),
           t("comma").join((t.value(slab.material), t.value(slab.ownership)))],
        [t("pieces", n=len(slab.pieces)), t("waste", n=f"{slab.waste_pct:g}%"),
         t("cuts", n=len(slab.cuts), shared=slab.shared_cuts,
           inside=slab.cuts_stopping_inside),
         t("blade", n=f"{rules.blade:g}")],
        [t("stops", n=slab.lifting_stops), t("hands", n=len(slab.hand_cuts)),
         t("moves", n=slab.stone_moves),
         t("clashes", n=slab.run_out_clashes), t("outside", n=slab.pieces_outside_usable)]
        + ([t("status", status=t.value(slab.status))] if slab.status else [])
        + ([t("group", group=slab.slab_group)] if slab.slab_group else [])
        + ([t("unsure_size")] if slab.needs_approval else [])
        + [t("draft_long" if draft else "approved_long")],
    ]
    marked = [t(words) for flag, words in _warn_marks(slab) if flag]
    if marked:
        lines.append(marked)
    ax.set_title("\n".join(seen("   ".join(line)) for line in lines), fontsize=9)
    if draft:
        ax.text(
            (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, seen(t("draft")),
            ha="center", va="center", rotation=25, fontsize=90,
            color="#c62828", alpha=0.16, fontweight="bold", zorder=9,
        )
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def safe_name(raw: str, fallback: str = "slab") -> str:
    out = "".join(ch if (ch.isalnum() and ch.isascii()) or ch in "-_" else "_" for ch in raw)
    out = "_".join(part for part in out.split("_") if part)
    return out or fallback


def export_files(
    plan: PlanOption, rules: CuttingRules, *, include_png: bool = True,
    draft: bool = True, language: Language = "fa",
) -> list[tuple[str, bytes]]:
    """Every file of an export, as ``(name, content)`` pairs. Every
    drawing says DRAFT unless ``draft`` is false. ``language`` is for the
    drawings; the cut table keeps its column names."""
    look = {"draft": draft, "language": language, "repeated": plan_codes(plan)}
    files: list[tuple[str, bytes]] = [("cut_table.csv", cut_table_csv(plan))]
    for n, slab in enumerate(plan.slabs, start=1):
        stem = f"slab_{n:02d}_{safe_name(slab.slab_id)}"
        files.append((f"{stem}.dxf", slab_dxf_bytes(slab, rules, **look)))
        if include_png:
            files.append((f"{stem}.png", slab_png_bytes(slab, rules, **look)))
    return files

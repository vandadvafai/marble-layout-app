"""Exports for a checked cut plan: one DXF per slab, a cut table for the
operator, and a PNG preview per slab.

The DXF keeps the factory's existing layer names for the existing kinds
of content (``SLAB_BOUNDARY``, ``SLAB_USABLE_AREA``, ``CUT_PIECES``,
``DIMENSIONS``, ``LABELS``). Content the old export never had goes on
its own layers (``CUT_LINES``, ``DEFECTS``, ``OFFCUTS``) so it can be
switched off without touching the piece contours.
"""

from __future__ import annotations

import csv
import io
from typing import Sequence

import ezdxf
import ezdxf.enums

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
}

DRAFT_WORD = "DRAFT"


TABLE_COLUMNS = (
    "slab_id", "serial", "code", "instance", "length_mm", "width_mm",
    "x_mm", "y_mm", "rotation_deg", "shape", "flags",
    "outside_usable_mm", "needs_approval", "vein_locked",
)


def _text_height(slab: SlabPlan) -> float:
    return max(20.0, min(max(slab.length_mm, slab.width_mm) / 60.0, 200.0))


def _status_words(draft: bool) -> str:
    return (
        f"{DRAFT_WORD} - not approved" if draft
        else "approved by the designer (as stated in the request)"
    )


def slab_dxf_bytes(slab: SlabPlan, rules: CuttingRules, *, draft: bool = True) -> bytes:
    """One slab, drawn once, with all its pieces. Units: mm, origin at
    the slab's bottom-left corner. ``draft`` writes DRAFT across the
    drawing: the engine never approves a plan, so every drawing is a
    draft unless the request says the designer approved it."""
    doc = ezdxf.new(dxfversion="R2013", setup=True)
    doc.units = ezdxf.units.MM
    for name, attrs in LAYERS.items():
        if name not in doc.layers:
            doc.layers.add(name=name, **attrs)
    msp = doc.modelspace()
    length, width = slab.length_mm, slab.width_mm
    th = _text_height(slab)
    left = ezdxf.enums.TextEntityAlignment.LEFT
    middle = ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER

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

    head = f"SLAB {slab.slab_id}"
    if slab.serial:
        head += f" · S/N {slab.serial}"
    msp.add_text(head, height=th * 0.9, dxfattribs={"layer": "LABELS"}).set_placement(
        (0.0, width + th * 0.4), align=left)
    msp.add_text(
        f"slab {length:g} x {width:g} mm · {slab.material} · {slab.ownership} · "
        f"waste {slab.waste_pct:g}% · blade {rules.blade:g} mm"
        + (f" · status {slab.status}" if slab.status else "")
        + (f" · group {slab.slab_group}" if slab.slab_group else "")
        + (f" · {slab.run_out_clashes} run-out clash(es)" if slab.run_out_clashes else "")
        + (" · SIZE NOT CONFIRMED" if slab.needs_approval else "")
        + f" · {_status_words(draft)}",
        height=th * 0.55, dxfattribs={"layer": "DIMENSIONS"},
    ).set_placement((0.0, width + th * 1.45), align=left)

    for o in slab.offcuts:
        rect(o.x_mm, o.y_mm, o.length_mm, o.width_mm, "OFFCUTS")
        if min(o.length_mm, o.width_mm) >= th * 2:
            msp.add_text(
                f"{o.classification} {o.length_mm:g} x {o.width_mm:g}",
                height=th * 0.4, dxfattribs={"layer": "OFFCUTS"},
            ).set_placement(
                (o.x_mm + o.length_mm / 2, o.y_mm + o.width_mm / 2), align=middle)

    if draft:
        msp.add_text(
            DRAFT_WORD, height=min(length, width) / 4.0,
            dxfattribs={"layer": "DRAFT"},
        ).set_placement((length / 2, width / 2), align=middle)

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
        msp.add_text(
            f"{d.action}: {d.type or d.id}"
            + ("" if d.size_known else " (size unknown)"), height=th * 0.35,
            dxfattribs={"layer": "DEFECTS"},
        ).set_placement((d.x_mm, d.y_mm + d.width_mm + th * 0.1), align=left)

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
        msp.add_text(
            f"{p.code} #{p.instance}", height=min(th, max(small / 4, 8.0)),
            dxfattribs={"layer": "LABELS"},
        ).set_placement((cx, cy), align=middle)
        note = f"{p.length_mm:g} x {p.width_mm:g}"
        if p.rotation_deg:
            note += " · R90"
        if p.flags:
            note += " · " + ",".join(p.flags)
        msp.add_text(
            note, height=min(th * 0.5, max(small / 8, 5.0)),
            dxfattribs={"layer": "DIMENSIONS"},
        ).set_placement((cx, cy - min(th, max(small / 4, 8.0))), align=middle)

    for c in slab.cuts:
        msp.add_line(
            tuple(c.start_mm), tuple(c.end_mm), dxfattribs={"layer": "CUT_LINES"},
        )
        msp.add_text(
            str(c.order), height=th * 0.35, dxfattribs={"layer": "CUT_LINES"},
        ).set_placement(tuple(c.start_mm), align=left)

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
) -> bytes:
    """Preview of one slab: outline, piece codes and sizes, cut lines,
    defects, offcuts and waste %. ``draft`` writes DRAFT across it."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patches as mpatches
    import matplotlib.pyplot as plt

    length, width = slab.length_mm, slab.width_mm
    aspect = width / length if length else 1.0
    fig_w = 11.0
    fig_h = max(3.5, min(11.0, fig_w * aspect)) + 1.3
    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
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
                f"{o.classification.replace('_', ' ')}\n"
                f"{o.length_mm:g} x {o.width_mm:g}"
                + ("\n(has a defect)" if o.contains_defect else ""),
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
            ax.add_patch(mpatches.Rectangle(
                (p.x_mm, p.y_mm), p.length_mm, p.width_mm,
                facecolor="#f3c9a5" if p.needs_approval else "#bcd0ee",
                edgecolor="#1f3f77", linewidth=1.1, zorder=4,
            ))
        small = min(p.length_mm, p.width_mm)
        label = f"{p.code} #{p.instance}\n{p.length_mm:g} x {p.width_mm:g}"
        if p.rotation_deg:
            label += " R90"
        if p.flags:
            label += "\n" + ", ".join(p.flags)
        ax.text(
            p.x_mm + p.length_mm / 2, p.y_mm + p.width_mm / 2, label,
            ha="center", va="center", zorder=6, color="#10213f",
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
                f"{d.action}: {d.type or d.id}", ha="center", va="center",
                fontsize=6, color="#7a1810" if avoid else "#7a4800", zorder=6,
            )
            continue
        if not d.size_known:
            ax.plot([d.x_mm], [d.y_mm], marker="x", markersize=7,
                    color="#9c1f16" if avoid else "#9a5a00", zorder=6)
            ax.text(d.x_mm, d.y_mm + 0.012 * width,
                    f"{d.action}: {d.type or d.id} (size unknown)", ha="center",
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
            f"{d.action}: {d.type or d.id}", ha="center", va="bottom",
            fontsize=6, color="#7a1810" if avoid else "#7a4800", zorder=6,
        )
    for c in slab.cuts:
        (x1, y1), (x2, y2) = c.start_mm, c.end_mm
        whole = c.edge_to_edge or c.through_part
        ax.plot(
            [x1, x2], [y1, y2], color="#c62828",
            linewidth=1.3 if whole else 0.9,
            linestyle="-" if whole else (0, (5, 2)), zorder=7,
        )
        ax.text(x1, y1, str(c.order), fontsize=5, color="#c62828",
                ha="left", va="bottom", zorder=8)

    pad = 0.03 * max(length, width)
    ax.set_xlim(min(xs) - pad, max(xs) + pad)
    ax.set_ylim(min(ys) - pad, max(ys) + pad)
    ax.tick_params(labelsize=6)
    ax.set_xlabel("mm along the slab length", fontsize=7)
    title = f"Slab {slab.slab_id}"
    if slab.serial:
        title += f"  (S/N {slab.serial})"
    title += (
        f"   {length:g} x {width:g} mm   {slab.material}, {slab.ownership}\n"
        f"{len(slab.pieces)} pieces   waste {slab.waste_pct:g}%   "
        f"{len(slab.cuts)} cuts ({slab.shared_cuts} shared, "
        f"{slab.cuts_stopping_inside} stop inside the slab; dashed)   "
        f"blade {rules.blade:g} mm\n"
        f"run-out clashes {slab.run_out_clashes}   "
        f"pieces outside the usable area {slab.pieces_outside_usable}"
        + (f"   status {slab.status}" if slab.status else "")
        + (f"   group {slab.slab_group}" if slab.slab_group else "")
        + ("   SIZE NOT CONFIRMED" if slab.needs_approval else "")
        + f"   {_status_words(draft)}"
    )
    ax.set_title(title, fontsize=9)
    if draft:
        ax.text(
            (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, DRAFT_WORD,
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
    draft: bool = True,
) -> list[tuple[str, bytes]]:
    """Every file of an export, as ``(name, content)`` pairs. Every
    drawing says DRAFT unless ``draft`` is false."""
    files: list[tuple[str, bytes]] = [("cut_table.csv", cut_table_csv(plan))]
    for n, slab in enumerate(plan.slabs, start=1):
        stem = f"slab_{n:02d}_{safe_name(slab.slab_id)}"
        files.append((f"{stem}.dxf", slab_dxf_bytes(slab, rules, draft=draft)))
        if include_png:
            files.append((f"{stem}.png", slab_png_bytes(slab, rules, draft=draft)))
    return files

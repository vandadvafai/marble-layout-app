"""Run the photo step over a folder of real photos and compare it with a
benchmark file. Used by ``scripts/run_slab_photo_benchmark.py`` and by the
tests that only run when real photos are available.

Real photos, stock files, serials and customer names never go into the
repository: this module only reads what it is pointed at, and writes its
overlays to a folder OUTSIDE the repository.

The benchmark file is JSON: a list of slabs, or ``{"slabs": [...]}``.
Each slab may carry (several spellings are accepted, see ``_first``):

    slab            its number
    file            the photo's file name
    length_cm, width_cm     the stock size
    note            the Farsi note
    mm_per_px       the scale, when it is not in the file's DPI tag
    designer_rectangle      {x, y, width, height} or [x, y, width, height]
    blue_stickers           [[x, y], ...] or [{x, y}, ...]
    photo_reliable          false when the file is known not to show this slab

Positions are in mm from the photo's top-left corner unless ``units`` is
"px" (on the slab or on the whole file), in which case they are pixels.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from shapely.geometry import Polygon

from placement_engine.slab_photo.analyse import analyse_photo
from placement_engine.slab_photo.duplicates import PHOTO_SUFFIXES, find_duplicates
from placement_engine.slab_photo.models import PhotoAnalysis
from placement_engine.slab_photo.overlay import draw_overlay
from placement_engine.slab_photo.rectangle import Sticker, classify_stickers, overlap_with

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass
class BenchmarkSlab:
    number: str
    file: Optional[str] = None
    length_cm: Optional[float] = None
    width_cm: Optional[float] = None
    note: Optional[str] = None
    mm_per_px: Optional[float] = None
    designer_rectangle: Optional[tuple[float, float, float, float]] = None
    blue_stickers: Optional[list[tuple[float, float]]] = None
    units: str = "mm"
    photo_reliable: bool = True


@dataclass
class SlabResult:
    number: str
    file: str
    result: Optional[PhotoAnalysis] = None
    error: str = ""
    seconds: float = 0.0
    same_file_as: Optional[str] = None           # an earlier photo with the same bytes
    overlap: Optional[dict[str, float]] = None   # against the designer's rectangle
    stickers_listed: Optional[int] = None
    stickers_found: Optional[int] = None         # listed ones that were found
    stickers_false: Optional[int] = None         # found, not listed
    # Listed ones that were missed: x, y in mm and the stone corner they
    # belong to (None = not a corner sticker).
    stickers_missed: list[tuple[float, float, Optional[str]]] = field(default_factory=list)
    overlay: Optional[str] = None
    photo_reliable: bool = True                  # false: reported, never counted


@dataclass
class BenchmarkReport:
    slabs: list[SlabResult] = field(default_factory=list)
    duplicate_groups: list[list[str]] = field(default_factory=list)

    def lines(self) -> list[str]:
        """The report in plain words."""
        out: list[str] = []
        analysed = [s for s in self.slabs if s.result is not None]
        done = [s for s in analysed if s.photo_reliable]
        out.append(f"{len(self.slabs)} photo(s), {len(analysed)} analysed.")
        for s in self.slabs:
            if not s.photo_reliable:
                out.append(f"slab {s.number}: photo not reliable (left out of the counts below)")
        for group in self.duplicate_groups:
            out.append("same file: " + " = ".join(group))
        compared = [s for s in done if s.overlap]
        for s in compared:
            o = s.overlap
            out.append(
                f"slab {s.number}: overlap {o['overlap_pct']:.0f}%, "
                f"{abs(o['dx_mm']):.0f} mm {'right' if o['dx_mm'] >= 0 else 'left'}, "
                f"{abs(o['dy_mm']):.0f} mm {'down' if o['dy_mm'] >= 0 else 'up'}"
            )
        counted = [s for s in done if s.stickers_listed is not None and not s.same_file_as]
        if counted:
            listed = sum(s.stickers_listed for s in counted)
            found = sum(s.stickers_found for s in counted)
            false = sum(s.stickers_false for s in counted)
            out.append(f"blue stickers: {found} of {listed} listed found, {false} false.")
            for s in counted:
                for x, y, corner in s.stickers_missed:
                    out.append(
                        f"slab {s.number}: missed " + ("corner sticker" if corner else "sticker")
                        + f" at {x:.0f}, {y:.0f} mm"
                        + (f" ({corner.replace('_', ' ')})" if corner else "")
                    )
        for status, words in (
            ("ready_for_designer", "ready for designer"),
            ("needs_customer_approval", "customer approval"),
            ("needs_inspection", "inspection"),
        ):
            names = [s.number for s in done
                     if s.result.status == status and not s.same_file_as]
            out.append(f"{words}: {', '.join(names) if names else 'none'}")
        bad = [f"{s.number} ({s.error or s.result.reason})" for s in self.slabs
               if s.photo_reliable and (s.result is None or s.result.status is None)]
        out.append("no rectangle: " + (", ".join(bad) if bad else "none"))
        if done:
            out.append(f"slowest photo: {max(s.seconds for s in done):.1f} s")
        return out


def _first(entry: dict, *names: str) -> Any:
    for name in names:
        if name in entry and entry[name] is not None:
            return entry[name]
    return None


def _rectangle(value: Any) -> Optional[tuple[float, float, float, float]]:
    if value is None:
        return None
    if isinstance(value, dict):
        x = _first(value, "x", "x_mm", "left")
        y = _first(value, "y", "y_mm", "top")
        w = _first(value, "width", "w", "size_x", "size_x_mm", "width_mm")
        h = _first(value, "height", "h", "size_y", "size_y_mm", "height_mm")
        if None in (x, y, w, h):
            raise ValueError(f"designer rectangle not understood: {value}")
        return float(x), float(y), float(w), float(h)
    if isinstance(value, (list, tuple)) and len(value) == 4:
        return tuple(float(v) for v in value)       # type: ignore[return-value]
    raise ValueError(f"designer rectangle not understood: {value}")


def _points(value: Any) -> Optional[list[tuple[float, float]]]:
    if value is None:
        return None
    points = []
    for item in value:
        if isinstance(item, dict):
            colour = str(item.get("colour", item.get("color", "blue"))).lower()
            if colour != "blue":
                continue
            points.append((float(_first(item, "x", "x_mm")), float(_first(item, "y", "y_mm"))))
        else:
            points.append((float(item[0]), float(item[1])))
    return points


def load_benchmark(path: Path) -> list[BenchmarkSlab]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    units = "mm"
    if isinstance(raw, dict):
        units = str(raw.get("units", "mm")).lower()
        entries = _first(raw, "slabs", "photos", "items")
        if entries is None:
            raise ValueError("the benchmark file has no 'slabs' list")
    else:
        entries = raw
    if isinstance(entries, dict):           # {"5": {...}, "7": {...}}
        entries = [dict(v, slab=k) for k, v in entries.items()]
    slabs = []
    for i, entry in enumerate(entries):
        number = _first(entry, "slab", "slab_no", "slab_number", "number", "no", "id", "index")
        slabs.append(BenchmarkSlab(
            number=str(number if number is not None else i + 1),
            file=_first(entry, "file", "photo", "filename", "file_name", "image"),
            length_cm=_first(entry, "stock_length_cm", "length_cm", "length"),
            width_cm=_first(entry, "stock_width_cm", "width_cm", "width"),
            note=_first(entry, "note", "note_fa"),
            mm_per_px=_first(entry, "mm_per_px"),
            designer_rectangle=_rectangle(_first(
                entry, "designer_rectangle", "designer_rectangle_mm", "designer_rect",
                "designer_rectangle_px", "rectangle")),
            blue_stickers=_points(_first(
                entry, "blue_stickers", "blue_stickers_mm", "blue_stickers_px", "stickers")),
            units=str(entry.get("units", units)).lower(),
            photo_reliable=entry.get("photo_reliable") is not False,
        ))
    return slabs


def _outside_repo(folder: Path) -> Path:
    folder = Path(folder).expanduser().resolve()
    if folder == REPO_ROOT or REPO_ROOT in folder.parents:
        raise ValueError(
            "Overlays show real slabs: choose an output folder outside the repository."
        )
    return folder


def run_benchmark(
    photo_dir: Path,
    benchmark: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    size_from_name: Optional[str] = None,
    default_size_cm: Optional[tuple[float, float]] = None,
    defect_policy: str = "avoid",
    match_mm: float = 30.0,
    not_reliable: Sequence[str] = (),
) -> BenchmarkReport:
    """Analyse every photo of ``photo_dir`` (or every slab of the benchmark
    file) and compare with the benchmark where it has something to compare.

    ``size_from_name`` is a regular expression with groups ``length`` and
    ``width`` (cm) for folders whose file names carry the stock size.

    ``not_reliable`` names slabs whose photo is known to be the wrong one:
    they are analysed and reported as "photo not reliable", and left out
    of every count. A number that matches no slab is refused.
    """
    photo_dir = Path(photo_dir)
    if out_dir is not None:
        out_dir = _outside_repo(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
    photos = sorted(
        p for p in photo_dir.rglob("*") if p.is_file() and p.suffix.lower() in PHOTO_SUFFIXES
    )
    by_name = {p.name: p for p in photos}
    by_stem = {p.stem: p for p in photos}
    if benchmark is not None:
        slabs = load_benchmark(benchmark)
    else:
        slabs = [BenchmarkSlab(number=p.stem, file=p.name) for p in photos]

    wrong = {str(n) for n in not_reliable}
    unknown = wrong - {s.number for s in slabs}
    if unknown:
        raise ValueError("not in the benchmark: slab " + ", ".join(sorted(unknown)))

    report = BenchmarkReport()
    groups = find_duplicates(photo_dir)
    same_as: dict[Path, Path] = {}
    for group in groups:
        for p in group[1:]:
            same_as[p] = group[0]
    number_of: dict[Path, str] = {}
    pattern = re.compile(size_from_name) if size_from_name else None

    import time
    for slab in slabs:
        path = None
        if slab.file:
            path = by_name.get(Path(slab.file).name) or by_stem.get(Path(slab.file).stem)
        row = SlabResult(
            number=slab.number, file=slab.file or "",
            photo_reliable=slab.photo_reliable and slab.number not in wrong,
        )
        report.slabs.append(row)
        if path is None:
            row.error = "photo not found"
            continue
        number_of.setdefault(path, slab.number)
        length, width = slab.length_cm, slab.width_cm
        if (length is None or width is None) and pattern is not None:
            match = pattern.search(path.name)
            if match:
                length, width = float(match.group("length")), float(match.group("width"))
        if (length is None or width is None) and default_size_cm:
            length, width = default_size_cm
        if length is None or width is None:
            row.error = "no stock size"
            continue
        started = time.time()
        try:
            result, picture = analyse_photo(
                path.read_bytes(), float(length), float(width), note=slab.note,
                mm_per_px=slab.mm_per_px, defect_policy=defect_policy,
                keep_picture=out_dir is not None,
            )
        except Exception as exc:                     # one bad photo must not stop the run
            row.error = f"{type(exc).__name__}: {exc}"
            continue
        row.seconds = time.time() - started
        row.result = result
        if path in same_as:
            row.same_file_as = number_of.get(same_as[path], same_as[path].name)

        k = result.mm_per_px if slab.units == "px" and result.mm_per_px else 1.0
        designer = None
        if slab.designer_rectangle and result.usable_rectangle and (slab.units != "px" or result.mm_per_px):
            designer = tuple(v * k for v in slab.designer_rectangle)
            r = result.usable_rectangle
            row.overlap = overlap_with((r.x_mm, r.y_mm, r.size_x_mm, r.size_y_mm), designer)
        if slab.blue_stickers is not None and result.mm_per_px:
            listed = [(x * k, y * k) for x, y in slab.blue_stickers]
            found = [(s.x_mm, s.y_mm) for s in result.stickers]
            used: set[int] = set()
            hits = 0
            for lx, ly in listed:
                best, best_d = None, match_mm
                for i, (fx, fy) in enumerate(found):
                    d = ((fx - lx) ** 2 + (fy - ly) ** 2) ** 0.5
                    if i not in used and d <= best_d:
                        best, best_d = i, d
                if best is not None:
                    used.add(best)
                    hits += 1
                else:
                    corner = None
                    if result.stone_outline_mm:
                        stone = Polygon(result.stone_outline_mm).buffer(0)
                        corner = classify_stickers(
                            stone, [Sticker("listed", lx, ly)], result.settings_used,
                        )[0].corner
                    row.stickers_missed.append((lx, ly, corner))
            row.stickers_listed = len(listed)
            row.stickers_found = hits
            row.stickers_false = len(found) - len(used)
        if out_dir is not None and picture is not None:
            target = out_dir / f"slab_{_safe(slab.number)}.jpg"
            target.write_bytes(draw_overlay(
                picture, result, title=f"slab {slab.number}", other_rectangle_mm=designer,
            ))
            row.overlay = str(target)
    report.duplicate_groups = [
        [f"{number_of[p]} ({p.name})" if p in number_of else p.name for p in group]
        for group in groups
    ]
    return report


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text) or "x"

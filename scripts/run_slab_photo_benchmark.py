"""Run the slab-photo step over a folder of real photos.

    python scripts/run_slab_photo_benchmark.py --photos <folder> \\
        [--benchmark <photo_benchmark.json>] --out <folder outside the repo>

Prints, in plain words: photos that are the same file, the overlap with
the designer's rectangles, how many listed blue stickers were found, and
which slabs need customer approval or an inspection. Writes one overlay
picture per slab into ``--out``.

The repository is public. Real photos, stock files, serials and customer
names stay outside it: ``--out`` is refused if it lies inside the
repository, and nothing else is written.

Without a benchmark file the stock size comes from ``--size L W`` (cm,
the same for every photo) or from the file names with ``--size-from-name``
(a regular expression with the groups ``length`` and ``width``, in cm).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from placement_engine.slab_photo.benchmark import run_benchmark  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--photos", required=True, type=Path)
    parser.add_argument("--benchmark", type=Path)
    parser.add_argument("--out", type=Path, help="folder for the overlays, outside the repo")
    parser.add_argument("--size", nargs=2, type=float, metavar=("LENGTH_CM", "WIDTH_CM"))
    parser.add_argument("--size-from-name")
    parser.add_argument("--defect-policy", default="avoid", choices=("avoid", "allow_and_flag"))
    parser.add_argument(
        "--not-reliable", nargs="+", default=[], metavar="SLAB",
        help="slabs whose photo is known to be the wrong one: reported as "
             "'photo not reliable' and left out of the counts",
    )
    args = parser.parse_args(argv)
    try:
        report = run_benchmark(
            args.photos, args.benchmark, args.out, size_from_name=args.size_from_name,
            default_size_cm=tuple(args.size) if args.size else None,
            defect_policy=args.defect_policy, not_reliable=args.not_reliable,
        )
    except (ValueError, OSError) as exc:
        print(exc)
        return 2
    for line in report.lines():
        print(line)
    if args.out:
        print(f"overlays: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

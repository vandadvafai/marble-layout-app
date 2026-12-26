"""Find photos that are the same file under different names. Read only.

    python -m placement_engine.slab_photo.duplicates <folder>

Two files are "the same" when their bytes are identical (same SHA-256).
Nothing is changed, moved or deleted.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def find_duplicates(folder: Path, recursive: bool = True) -> list[list[Path]]:
    """Groups of two or more photos with identical content, each group
    sorted by name, the groups sorted by their first name."""
    folder = Path(folder)
    if not folder.is_dir():
        raise NotADirectoryError(f"{folder} is not a folder")
    walk = folder.rglob("*") if recursive else folder.glob("*")
    photos = sorted(
        p for p in walk if p.is_file() and p.suffix.lower() in PHOTO_SUFFIXES
    )
    # Files of different sizes cannot be the same: only hash the rest.
    by_size: dict[int, list[Path]] = {}
    for p in photos:
        by_size.setdefault(p.stat().st_size, []).append(p)
    by_hash: dict[str, list[Path]] = {}
    for same_size in by_size.values():
        if len(same_size) < 2:
            continue
        for p in same_size:
            by_hash.setdefault(sha256_of(p), []).append(p)
    groups = [sorted(g) for g in by_hash.values() if len(g) > 1]
    return sorted(groups, key=lambda g: str(g[0]))


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    folder = Path(argv[1])
    try:
        groups = find_duplicates(folder)
    except NotADirectoryError as exc:
        print(exc)
        return 2
    if not groups:
        print("No photos with identical content.")
        return 0
    print(f"{len(groups)} group(s) of photos that are the same file:")
    for group in groups:
        print("  " + "  =  ".join(str(p.relative_to(folder)) for p in group))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

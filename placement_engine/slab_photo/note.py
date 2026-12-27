"""Read the Farsi note that comes with a slab.

What is read: the side or corner (top, bottom, left, right) or the middle,
the problem (broken, crack, chipped, damage, hole, vein, uneven thickness),
how bad it is, whether it can be repaired, whether the size was reduced for
it, and the sizes and the thickness written in it. Anything that is not understood comes back as unread text, so
it can be shown as a warning. Nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

TOP, BOTTOM, LEFT, RIGHT = "top", "bottom", "left", "right"

_VERTICAL = {"بالا": TOP, "بالای": TOP, "بالایی": TOP, "فوقانی": TOP,
             "پایین": BOTTOM, "پایینی": BOTTOM, "پائین": BOTTOM, "تحتانی": BOTTOM}
_HORIZONTAL = {"چپ": LEFT, "راست": RIGHT}
_CORNER = {"گوشه", "کنج", "گوشه‌ی", "گوشهی"}

# Words that carry no information of their own.
_FILLER = {
    "از", "در", "به", "و", "با", "که", "را", "یک", "این", "آن", "هم", "نیز",
    "است", "هست", "می", "باشد", "میباشد", "شده", "شد", "دارد", "دارای", "دارا", "داره",
    "سمت", "طرف", "قسمت", "ناحیه", "ضلع", "لبه", "کنار", "محل", "بخش",
    "اسلب", "سنگ", "تخته", "اندازه", "حدود", "حدودا", "تقریبا",
    "ی", "ای", "های", "ها", "دو", "هر",
}

_CHAR_MAP = str.maketrans({
    "ي": "ی", "ى": "ی", "ئ": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا", "إ": "ا",
    "‌": " ", "‏": " ", "‎": " ", "ـ": "",
    "۰": "0", "۱": "1", "۲": "2", "۳": "3", "۴": "4",
    "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9",
    "٠": "0", "١": "1", "٢": "2", "٣": "3", "٤": "4",
    "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9",
})
_MARKS = re.compile("[ً-ْٰ]")           # vowel marks
# A point or slash between two digits is a decimal sign, not punctuation.
_SPLIT = re.compile(r"(?:[،,؛;!؟?\n\r\-–—|()\[\]:]|(?<![0-9])[./]|[./](?![0-9]))+")

# Phrases, longest first. Each is removed from the text once matched.
_NOT_REPAIRABLE = (
    "غیر قابل ترمیم", "غیرقابل ترمیم", "قابل ترمیم نیست", "قابل ترمیم نمی باشد",
    "ترمیم نمی شود", "ترمیم نمیشود", "ترمیم ناپذیر", "ترمیم پذیر نیست",
    "غیر قابل تعمیر", "غیرقابل تعمیر", "قابل تعمیر نیست", "قابل رفع نیست",
)
_REPAIRABLE = (
    "قابل ترمیم است", "قابل ترمیم", "ترمیم پذیر", "قابل تعمیر", "ترمیم می شود",
    "ترمیم میشود", "با رزین", "رزین", "رزین پرشدگی",
)
_SIZE_NOT_REDUCED = (
    "از ابعاد کم نشده", "از ابعاد کسر نشده", "ابعاد کم نشده", "ابعاد کسر نشده",
    "از سایز کم نشده", "سایز کم نشده", "از اندازه کم نشده", "اندازه کم نشده",
    "از متراژ کم نشده", "متراژ کم نشده", "از طول کم نشده", "از عرض کم نشده",
    "کم نشده", "کسر نشده", "لحاظ نشده",
)
_SIZE_REDUCED = (
    "از ابعاد کم شده", "از ابعاد کسر شده", "ابعاد کم شده", "ابعاد کسر شده", "از سایز کم شده",
    "سایز کم شده", "از متراژ کم شده", "از طول کم شده", "از عرض کم شده",
    "کم شده", "کسر شده", "لحاظ شده",
)
_USABLE_SIZE = ("ابعاد مفید", "سایز مفید", "اندازه مفید")
_BROKEN = ("شکستگی", "شکسته", "شکست", "شکستن")
_CRACK = ("ترک خورده", "ترک خوردگی", "ترک دار", "ترک")
_CHIPPED = ("لب پریدگی", "لب پر", "لبپر", "پریدگی", "پریده")
_DAMAGE = ("خرابی", "خراب")
_HOLE = ("سوراخ", "سوراخ دار")
_VEIN = ("رگه", "رگه دار", "رگه ها", "رگه های")
_UNEVEN = ("اختلاف ضخامت",)
_SEVERE = ("شدید", "شدیدا")
_MINOR = ("جزئی", "جزیی")
_MIDDLE = ("وسط", "در وسط")

_SIZED = "sizedphrase"
_NUM = r"([0-9]+(?:[./][0-9]+)?)"
_TIMES = r"\s*(?:[*×xX]|در)\s*"
_UNIT = r"(?:\s*(سانتیمتر|سانتی متر|سانتی|سانت|cm|میلیمتر|میلی متر|میلی|میل|mm)(?!\S))?"
_LINK = r"\s*:?\s*"
_SIZE = _LINK + _NUM + _TIMES + _NUM + _UNIT


@dataclass
class NoteReading:
    text: str = ""
    sides: list[str] = field(default_factory=list)        # top / bottom / left / right
    corners: list[str] = field(default_factory=list)      # e.g. "top_right"
    problems: list[str] = field(default_factory=list)     # broken / crack / chipped
    repairable: Optional[bool] = None
    size_not_reduced: bool = False
    size_reduced: bool = False
    severity: Optional[str] = None                        # severe / minor
    in_middle: bool = False
    size_before_reduction_cm: Optional[tuple[float, float]] = None
    usable_size_cm: Optional[tuple[float, float]] = None
    thickness: Optional[float] = None                     # as written
    thickness_unit: Optional[str] = None                  # cm / mm, if written
    # Uneven thickness: what was measured where ("top_left", "bottom", ...).
    thickness_at: dict[str, float] = field(default_factory=dict)
    unread: str = ""

    @property
    def damaged_sides(self) -> set[str]:
        """Every side the note points at, corners included."""
        sides = set(self.sides)
        for corner in self.corners:
            sides.update(corner.split("_"))
        return sides


def normalise(text: str) -> str:
    text = _MARKS.sub("", text.translate(_CHAR_MAP))
    # A number written against a word ("چپ17") is a word of its own.
    text = re.sub(r"(?<=[آ-ی])(?=[0-9])|(?<=[0-9])(?=[آ-ی])", " ", text)
    # Punctuation stands on its own, so "شکسته،" is still the word "شکسته".
    text = _SPLIT.sub(lambda m: f" {m.group(0)} ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _take(text: str, phrases) -> tuple[str, bool]:
    """Remove every listed phrase from the text; say whether any was there."""
    found = False
    for phrase in sorted(phrases, key=len, reverse=True):
        pattern = r"(?<!\S)" + r"\s*".join(map(re.escape, phrase.split())) + r"(?!\S)"
        text, n = re.subn(pattern, " ", text)
        found = found or n > 0
    return text, found


def _phrase(phrases) -> str:
    return "(?:" + "|".join(
        r"\s*".join(map(re.escape, normalise(p).split()))
        for p in sorted(phrases, key=len, reverse=True)
    ) + ")"


def _number(text: str) -> float:
    return float(text.replace("/", "."))       # 1/8 is how 1.8 is written


def _unit(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    return "mm" if text.startswith(("میل", "mm")) else "cm"


def _take_size(text: str, phrases, mark: str = ""):
    """The size written right after one of the phrases, in cm. The
    phrase and the size are replaced by ``mark``; other words are kept."""
    # A word or two may stand in between ("ابعاد کم نشده ترک 183*255").
    match = re.search(
        r"(?<!\S)(" + _phrase(phrases) + r"(?:\s+[آ-ی]+){0,2})" + _SIZE + r"(?!\S)", text)
    if not match:
        return text, None
    k = 0.1 if _unit(match.group(4)) == "mm" else 1.0
    size = (_number(match.group(2)) * k, _number(match.group(3)) * k)
    words = re.sub(r"^" + _phrase(phrases), " ", match.group(1))
    return f"{text[:match.start()]} {mark} {words} {text[match.end():]}", size


def _corners_of(first: str, second: str) -> str:
    v, h = (first, second) if first in (TOP, BOTTOM) else (second, first)
    return f"{v}_{h}"


def _take_thickness_list(text: str) -> tuple[str, bool, dict[str, float]]:
    """"Difference in thickness at the four corners: top right 18, top left
    17 ...". The places in such a list are where it was measured, not
    where the stone is damaged, so the whole list is taken out."""
    match = re.search(r"(?<!\S)" + _phrase(_UNEVEN) + r"(?!\S)", text)
    if not match:
        return text, False, {}
    ways = {**_VERTICAL, **_HORIZONTAL}
    measured: dict[str, float] = {}
    rest = text[match.end():]
    number = re.match(_LINK + _NUM + _UNIT + r"(?!\S)", rest)
    if number:                                  # the size of the difference
        rest = rest[number.end():]
    place = "|".join(map(re.escape, sorted(
        [*ways, "سمت", "طرف", "گوشه", "اسلب", "در", "و", "چهار", "های"], key=len, reverse=True)))
    item = re.compile(
        r"[\s،,؛;./:\-]*((?:(?:" + place + r")(?!\S)[\s،,؛;./:\-]*)+)" + _NUM + _UNIT + r"(?!\S)")
    while True:
        found = item.match(rest)
        if not found:
            break
        sides = [ways[w] for w in found.group(1).split() if w in ways]
        if len(sides) == 2 and (sides[0] in (TOP, BOTTOM)) != (sides[1] in (TOP, BOTTOM)):
            measured[_corners_of(*sides)] = _number(found.group(2))
        elif len(sides) == 1:
            measured[sides[0]] = _number(found.group(2))
        else:
            break                               # not a list of places after all
        rest = rest[found.end():]
    return f"{text[:match.start()]} {rest}", True, measured


def read_note(note: Optional[str]) -> NoteReading:
    reading = NoteReading(text=note or "")
    if not note or not note.strip():
        return reading
    text = normalise(note)

    text, reading.size_before_reduction_cm = _take_size(text, _SIZE_NOT_REDUCED, _SIZED)
    text, reading.usable_size_cm = _take_size(text, _USABLE_SIZE)
    # "Difference in thickness" first: its number is not the thickness.
    text, uneven, reading.thickness_at = _take_thickness_list(text)
    match = re.search(r"(?<!\S)ضخامت" + _LINK + _NUM + _UNIT + r"(?!\S)", text)
    if match:
        reading.thickness = _number(match.group(1))
        reading.thickness_unit = _unit(match.group(2))
        text = f"{text[:match.start()]} {text[match.end():]}"

    text, not_repairable = _take(text, _NOT_REPAIRABLE)
    text, repairable = _take(text, _REPAIRABLE)
    if not_repairable:
        reading.repairable = False
    elif repairable:
        reading.repairable = True
    if reading.size_before_reduction_cm:
        # The words that came with a size: taken apart from any others.
        text, _ = _take(text, [_SIZED])
    text, bare = _take(text, _SIZE_NOT_REDUCED)
    text, reading.size_reduced = _take(text, _SIZE_REDUCED)
    # "Reduced" and "not reduced 183*255": the second is the size from before
    # the reduction, and the stock size is already the reduced one. "Not
    # reduced" without a size is about a damage that was NOT taken off,
    # whatever is said about another one.
    reading.size_not_reduced = bare or (
        reading.size_before_reduction_cm is not None and not reading.size_reduced)
    for name, phrases in (
        ("broken", _BROKEN), ("crack", _CRACK), ("chipped", _CHIPPED),
        ("damage", _DAMAGE), ("hole", _HOLE), ("vein", _VEIN),
    ):
        text, found = _take(text, phrases)
        if found:
            reading.problems.append(name)
    if uneven:
        reading.problems.append("uneven_thickness")
    text, severe = _take(text, _SEVERE)
    text, minor = _take(text, [normalise(p) for p in _MINOR])
    if severe or minor:                         # the worst one named
        reading.severity = "severe" if severe else "minor"
    text, reading.in_middle = _take(text, _MIDDLE)

    unread: list[str] = []
    for clause in _SPLIT.split(text):
        words = clause.split()
        if not words:
            continue
        has_corner = any(w in _CORNER for w in words)
        # "The corners": both corners of a side, or all four.
        plural = any(a in _CORNER and b in ("ها", "های") for a, b in zip(words, words[1:])) \
            or "گوشهها" in words or "گوشههای" in words
        # Directions in the order they are written, with what stood
        # between two of them ("و" = and).
        found: list[tuple[str, str, bool]] = []     # (axis, side, joined by "and")
        joined = False
        for w in words:
            if w in _VERTICAL:
                found.append(("v", _VERTICAL[w], joined))
                joined = False
            elif w in _HORIZONTAL:
                found.append(("h", _HORIZONTAL[w], joined))
                joined = False
            elif w == "و":
                joined = True
            elif w in _CORNER or w in _FILLER:
                continue
            elif re.fullmatch(r"[0-9./]+|cm|mm|سانت|سانتی|سانتیمتر|متر|میلیمتر|میلی", w):
                continue
            else:
                unread.append(w)
        def add_corner(corner: str) -> None:
            if corner not in reading.corners:
                reading.corners.append(corner)

        i = 0
        last: Optional[tuple[str, str]] = None      # the corner just read
        if plural and (not found or found[0][0] == "v"):
            for v in ([found[0][1]] if found else [TOP, BOTTOM]):
                add_corner(f"{v}_{LEFT}")
                add_corner(f"{v}_{RIGHT}")
            i = 1
        while i < len(found):
            axis, side, with_and = found[i]
            nxt = found[i + 1] if i + 1 < len(found) else None
            # "top right" (or "corner ... top and right"): one corner.
            if nxt and nxt[0] != axis and (has_corner or not nxt[2]):
                v, h = (side, nxt[1]) if axis == "v" else (nxt[1], side)
                add_corner(f"{v}_{h}")
                last = (v, h)
                i += 2
                continue
            # "left top and bottom": the second one is a corner as well.
            if last and with_and and axis == "v":
                add_corner(f"{side}_{last[1]}")
                last = None
                i += 1
                continue
            last = None
            if side not in reading.sides:
                reading.sides.append(side)
            i += 1
    reading.unread = " ".join(unread)
    return reading

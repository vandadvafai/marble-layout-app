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

_VERTICAL = {"بالا": TOP, "بالایی": TOP, "فوقانی": TOP,
             "پایین": BOTTOM, "پایینی": BOTTOM, "پائین": BOTTOM, "تحتانی": BOTTOM}
_HORIZONTAL = {"چپ": LEFT, "راست": RIGHT}
_CORNER = {"گوشه", "کنج", "گوشه‌ی", "گوشهی"}

# Words that carry no information of their own.
_FILLER = {
    "از", "در", "به", "و", "با", "که", "را", "یک", "این", "آن", "هم", "نیز",
    "است", "هست", "می", "باشد", "شده", "شد", "دارد", "دارای", "داره",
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
    "ترمیم میشود", "با رزین", "رزین",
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


def _take_size(text: str, phrases):
    """The size written right after one of the phrases, in cm. Only the
    size is removed from the text; the phrase is read afterwards."""
    match = re.search(r"(?<!\S)(" + _phrase(phrases) + r")" + _SIZE + r"(?!\S)", text)
    if not match:
        return text, None
    k = 0.1 if _unit(match.group(4)) == "mm" else 1.0
    size = (_number(match.group(2)) * k, _number(match.group(3)) * k)
    return f"{text[:match.start()]} {match.group(1)} {text[match.end():]}", size


def read_note(note: Optional[str]) -> NoteReading:
    reading = NoteReading(text=note or "")
    if not note or not note.strip():
        return reading
    text = normalise(note)

    text, reading.size_before_reduction_cm = _take_size(text, _SIZE_NOT_REDUCED)
    text, reading.usable_size_cm = _take_size(text, _USABLE_SIZE)
    text, _ = _take(text, _USABLE_SIZE)
    # "Difference in thickness" first: its number is not the thickness.
    text, uneven = re.subn(
        r"(?<!\S)" + _phrase(_UNEVEN) + f"(?:{_LINK}{_NUM}{_UNIT})?" + r"(?!\S)", " ", text)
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
    text, reading.size_not_reduced = _take(text, _SIZE_NOT_REDUCED)
    text, reading.size_reduced = _take(text, _SIZE_REDUCED)
    if reading.size_reduced:
        # Both are named: "not reduced" then gives the size from before the
        # reduction, and the stock size is already the reduced one.
        reading.size_not_reduced = False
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
    if severe != minor:
        reading.severity = "severe" if severe else "minor"
    text, reading.in_middle = _take(text, _MIDDLE)

    unread: list[str] = []
    for clause in _SPLIT.split(text):
        words = clause.split()
        if not words:
            continue
        has_corner = any(w in _CORNER for w in words)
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
        i = 0
        while i < len(found):
            axis, side, _ = found[i]
            nxt = found[i + 1] if i + 1 < len(found) else None
            # "top right" (or "corner ... top and right"): one corner.
            if nxt and nxt[0] != axis and (has_corner or not nxt[2]):
                v, h = (side, nxt[1]) if axis == "v" else (nxt[1], side)
                corner = f"{v}_{h}"
                if corner not in reading.corners:
                    reading.corners.append(corner)
                i += 2
                continue
            if side not in reading.sides:
                reading.sides.append(side)
            i += 1
    reading.unread = " ".join(unread)
    return reading

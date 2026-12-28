"""The words on the factory drawings, in Persian and English, and how
Persian is put on a drawing.

Neither matplotlib nor most DXF viewers join Persian letters or write
from right to left. So :func:`visual` does both here: it returns the
text with joined letter forms, in the order the eye sees from left to
right. Numbers, sizes and piece codes stay as they are, in Latin digits,
so they can be compared with the cut table and the saw.

In a DXF a font is only named, never included, and a computer without
that font shows boxes. Persian text is therefore drawn as filled
outlines (:func:`text_areas`) of DejaVu Sans, the font that comes with
matplotlib: it looks the same in every viewer.
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache
from typing import Iterable, Literal

Language = Literal["fa", "en"]
FONT = "DejaVu Sans"
# Height of a capital letter or digit in that font, as a share of its size.
_CAP_HEIGHT = 0.729

# Marks round a value that is put into a sentence: it is laid out on its
# own, so a code such as "Q*#7" never gets mixed up with the words.
_OPEN, _CLOSE = "\u2068", "\u2069"
_ZWNJ = "\u200c"
_MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")

WORDS: dict[str, tuple[str, str]] = {          # key: (English, Persian)
    "draft": ("DRAFT", "پیش‌نویس"),
    "draft_long": ("DRAFT - not approved", "پیش‌نویس - تأیید نشده"),
    "approved_long": (
        "approved by the designer (as stated in the request)",
        "تأیید شده توسط طراح (طبق درخواست)"),
    "slab": ("SLAB {id}", "اسلب {id}"),
    "slab_title": ("Slab {id}", "اسلب {id}"),
    "serial": ("S/N {serial}", "سریال {serial}"),
    "size": ("{size} mm", "{size} میلی‌متر"),
    "slab_size": ("slab {size} mm", "اندازه اسلب {size} میلی‌متر"),
    "waste": ("waste {n}", "پرت {n}"),
    "blade": ("blade {n} mm", "تیغه {n} میلی‌متر"),
    "status": ("status {status}", "وضعیت: {status}"),
    "group": ("group {group}", "گروه {group}"),
    "stops_loud": ("{n} STOP(S) FOR LIFTING", "{n} توقف برای برداشتن قطعه"),
    "moves_loud": ("{n} STONE MOVE(S)", "{n} بار جابه‌جایی سنگ"),
    "clashes_loud": ("{n} run-out clash(es)", "{n} برخورد تیغه با قطعه"),
    "unsure_size": ("SIZE NOT CONFIRMED", "اندازه تأیید نشده"),
    "grips": ("CHECK THAT THE VACUUM GRIPS", "گیرایی وکیوم بررسی شود"),
    "porous": ("POROUS SURFACE", "سطح متخلخل"),
    "hands_loud": ("{n} SIDE(S) TO FINISH BY HAND", "{n} ضلع برای تکمیل دستی"),
    "hands": ("hand cuts {n}", "برش دستی: {n}"),
    "pieces": ("{n} pieces", "{n} قطعه"),
    "cuts": ("{n} cuts ({shared} shared, {inside} stop inside the slab; dashed)",
             "{n} برش ({shared} مشترک، {inside} نیمه‌کاره با خط‌چین)"),
    "stops": ("stops for lifting {n}", "توقف برای برداشتن قطعه: {n}"),
    "moves": ("stone moves {n}", "جابه‌جایی سنگ: {n}"),
    "clashes": ("run-out clashes {n}", "برخورد تیغه: {n}"),
    "outside": ("pieces outside the usable area {n}", "قطعه بیرون از محدوده مفید: {n}"),
    "order_title": ("CUTTING ORDER", "ترتیب برش"),
    "order_note": (
        "Cut order is a suggestion: change it or skip a line if needed.",
        "ترتیب برش پیشنهادی است؛ در صورت نیاز آن را تغییر دهید یا خطی را رد کنید."),
    "order_note_stops": (
        "Never cut past a STOP before the piece is lifted.",
        "پیش از برداشتن قطعه، از «توقف» جلوتر نروید."),
    "order_note_short": (
        "Order is a suggestion: change it\nor skip a line if needed.",
        "ترتیب پیشنهادی است؛ در صورت نیاز\nتغییر دهید یا خطی را رد کنید."),
    "order_note_stops_short": (
        "Never cut past a STOP before\nthe piece is lifted.",
        "پیش از برداشتن قطعه،\nاز «توقف» جلوتر نروید."),
    "cut_across": ("{order}. across {length} mm", "{order}. افقی {length} میلی‌متر"),
    "cut_up": ("{order}. up {length} mm", "{order}. عمودی {length} میلی‌متر"),
    "near_loud": ("NEAR MACHINE LIMIT", "نزدیک حد دستگاه"),
    "near": ("near machine limit", "نزدیک حد دستگاه"),
    "part": ("    part {n}: {length} mm", "    بخش {n}: {length} میلی‌متر"),
    "move_line": ("    MOVE STONE HERE (hand vacuum)",
                  "    سنگ را اینجا جابه‌جا کنید (وکیوم دستی)"),
    "move_here": ("move stone here (cut {order})", "اینجا سنگ را جابه‌جا کنید (برش {order})"),
    "stop_lift": ("STOP {stop}: LIFT {pieces}", "توقف {stop}: قطعه {pieces} را بردارید"),
    "stop_part": ("STOP {stop}: MOVE PART ASIDE", "توقف {stop}: جابه‌جایی بخش بریده‌نشده"),
    "stop_part_with": ("    with {pieces}", "    شامل قطعه {pieces}"),
    "machine_vacuum": ("    {piece}: machine vacuum", "    {piece}: با وکیوم دستگاه"),
    "by_hand": ("    {piece}: by hand", "    {piece}: با دست"),
    "the_part": ("part", "بخش"),
    "moved_size": ("    {size}, {kg} kg", "    {size}، {kg} کیلوگرم"),
    "moved_size_unknown": ("    {size}, weight not known", "    {size}، وزن نامعلوم"),
    "large_line": ("    large piece, check the vacuum", "    قطعه بزرگ؛ وکیوم بررسی شود"),
    "porous_line": ("    porous surface", "    سطح متخلخل"),
    "weight_line": ("    check the weight first", "    اول وزن قطعه بررسی شود"),
    "grips_line": ("    check that the vacuum grips", "    گیرایی وکیوم بررسی شود"),
    "line_up_line": ("    line up the cut again", "    خط برش را دوباره تنظیم کنید"),
    "vein_line": ("    match the vein with the", "    رگه را با قطعه کناری"),
    "vein_line_2": ("    neighbouring piece", "    هماهنگ کنید"),
    "saw_title": ("STAGE 1: SAW", "مرحله 1: برش با دستگاه"),
    "hand_title": ("STAGE 2: FINISH BY HAND", "مرحله 2: تکمیل دستی"),
    "hand_extra": ("    at least {n} mm extra stone (waste)", "    دست‌کم {n} میلی‌متر سنگ اضافه (پرت)"),
    "hand_line": ("{number}. {piece}, {side} side", "{number}. {piece}، ضلع {side}"),
    "hand_size": ("    finished size {size}", "    اندازه نهایی {size}"),
    "left": ("left", "چپ"), "right": ("right", "راست"),
    "top": ("top", "بالا"), "bottom": ("bottom", "پایین"),
    "mark_lift": ("STOP {stop}: LIFT", "توقف {stop}: بردارید"),
    "mark_part": ("STOP {stop}: MOVE ASIDE", "توقف {stop}: کنار ببرید"),
    "after_cut": ("after cut {n}", "بعد از برش {n}"),
    "comma": (", ", "، "),
    "has_defect": ("(has a defect)", "(دارای عیب)"),
    "size_unknown": ("(size unknown)", "(اندازه نامعلوم)"),
    "axis": ("mm along the slab length", "میلی‌متر در طول اسلب"),
}

# Values that come from the plan itself. In English they are shown as
# they are; anything not listed here is shown as it was sent.
VALUES_FA: dict[str, str] = {
    "marble": "مرمر", "granite": "گرانیت", "quartzite": "کوارتزیت", "other": "سنگ دیگر",
    "company": "شرکت", "customer": "مشتری",
    "ok_to_cut": "آماده برش", "cracked_ok": "ترک‌دار، قابل برش",
    "checked_ok": "بررسی شده، قابل برش", "not_cleared": "آزاد نشده",
    "keep_as_stock": "نگهداری در انبار", "return_to_customer": "برگشت به مشتری",
    "sample": "نمونه", "discard": "دورریز",
    "inside_corner": "گوشه داخلی", "hand_finish": "تکمیل دستی", "waterjet": "واترجت",
    "needs_dxf": "برش از روی DXF", "cut_whole": "برش مستطیل کامل",
    "vein_locked": "رگه ثابت", "outside_usable": "بیرون از محدوده مفید",
    "needs_approval": "نیاز به تأیید",
    "avoid": "ممنوع", "show": "توجه", "ask": "سؤال شود",
    "blue": "آبی", "resin": "رزین", "crack": "ترک", "stain": "لکه",
}


def alone(value: object) -> str:
    """A value that keeps its own direction inside a sentence."""
    return f"{_OPEN}{value}{_CLOSE}"


class Words:
    """The texts of one language."""

    def __init__(self, language: Language = "fa") -> None:
        if language not in ("fa", "en"):
            raise ValueError(f"unknown language {language!r}; expected 'fa' or 'en'")
        self.language = language
        self.rtl = language == "fa"

    def __call__(self, key: str, **values: object) -> str:
        text = WORDS[key][1 if self.rtl else 0]
        return text.format(**{k: alone(v) for k, v in values.items()})

    def value(self, raw: str) -> str:
        return VALUES_FA.get(raw, alone(raw)) if self.rtl else raw


# ---------------------------------------------------------------------------
# Joining and ordering
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _forms() -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
    """Joined forms per letter, and per lam-alef pair, from Unicode."""
    single: dict[str, dict[str, str]] = {}
    pairs: dict[str, dict[str, str]] = {}
    for cp in (*range(0xFB50, 0xFE00), *range(0xFE70, 0xFEFD)):
        kind, *codes = (unicodedata.decomposition(chr(cp)) or "-").split()
        if kind not in ("<isolated>", "<initial>", "<medial>", "<final>"):
            continue
        base = "".join(chr(int(c, 16)) for c in codes)
        if len(base) == 1:
            single.setdefault(base, {}).setdefault(kind[1:-1], chr(cp))
        elif len(base) == 2 and base[0] == "\u0644" and base[1] in "\u0622\u0623\u0625\u0627":
            pairs.setdefault(base, {}).setdefault(kind[1:-1], chr(cp))
    return single, pairs


def _is_persian(ch: str) -> bool:
    """A letter or sign of the Arabic script, but not a digit."""
    return ("\u0600" <= ch <= "\u06ff" or "\ufb50" <= ch <= "\ufdff"
            or "\ufe70" <= ch <= "\ufefc") and not ch.isdigit()


def has_persian(text: str) -> bool:
    return any(_is_persian(ch) for ch in text)


def _join(word: str) -> str:
    single, pairs = _forms()
    # Vowel signs are not drawn; they would land beside their letter.
    word = "".join(ch for ch in word if unicodedata.category(ch) != "Mn")
    out: list[str] = []
    before = False                       # does the letter before reach over?
    i = 0
    while i < len(word):
        two = word[i:i + 2]
        forms = pairs.get(two) or single.get(word[i])
        step = 2 if two in pairs else 1
        if forms is None:
            if word[i] != _ZWNJ:
                out.append(word[i])
            before = False
            i += step
            continue
        after = word[i + step:i + step + 1]
        reaches = "initial" in forms and "final" in single.get(after, {})
        joined = before and "final" in forms
        kind = ("medial" if joined and reaches else "final" if joined
                else "initial" if reaches else "isolated")
        out.append(forms.get(kind, word[i]))
        before = reaches
        i += step
    return "".join(out)


def _pieces(text: str) -> list[tuple[str, str]]:
    """``(kind, text)``: a value on its own, a run of Latin letters and
    digits, or anything else."""
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        if text[i] == _OPEN:
            depth, j = 1, i + 1
            while j < len(text) and depth:
                depth += {_OPEN: 1, _CLOSE: -1}.get(text[j], 0)
                j += 1
            out.append(("value", text[i + 1:j - 1] if not depth else text[i + 1:]))
            i = j
        elif text[i].isalnum() and not _is_persian(text[i]):
            j = end = i + 1
            while j < len(text) and not (
                text[j].isspace() or _is_persian(text[j]) or text[j] in (_OPEN, _CLOSE)
            ):
                j += 1
                if text[j - 1].isalnum() or text[j - 1] in "%*#+":
                    end = j
            out.append(("latin", text[i:end]))
            i = end
        else:
            j = i + 1
            while j < len(text) and text[j] != _OPEN and (
                not text[j].isalnum() or _is_persian(text[j])
            ):
                j += 1
            out.append(("other", text[i:j]))
            i = j
    return out


def _starts_persian(text: str) -> bool:
    return next((_is_persian(ch) for ch in text if ch.isalnum()), has_persian(text))


def _right_to_left(text: str) -> str:
    out = []
    for kind, part in _pieces(text):
        if kind == "value":
            out.append(visual(
                part, rtl=_OPEN in part or _starts_persian(part),
            ))
        elif kind == "latin":
            out.append(part)
        else:
            out.append(_join(part)[::-1].translate(_MIRROR))
    return "".join(reversed(out))


def plain(text: str) -> str:
    """The text in reading order, without the marks round its values."""
    return text.replace(_OPEN, "").replace(_CLOSE, "")


def visual(text: str, *, rtl: bool) -> str:
    """``text`` as it is seen from left to right, letters joined. Text
    without Persian comes back unchanged."""
    if "\n" in text:
        return "\n".join(visual(line, rtl=rtl) for line in text.split("\n"))
    if not has_persian(text):
        return plain(text)
    if rtl:
        return _right_to_left(text)
    # A Persian word or code inside a left-to-right line.
    out: list[str] = []
    run = ""
    for ch in plain(text) + "\0":
        if ch != "\0" and (_is_persian(ch) or run and ch in f" {_ZWNJ}"):
            run += ch
            continue
        if run:
            words = run.rstrip()
            out += [_right_to_left(words), run[len(words):]]
            run = ""
        out.append(ch)
    return "".join(out)[:-1]


# ---------------------------------------------------------------------------
# Text as filled outlines
# ---------------------------------------------------------------------------


@lru_cache(maxsize=2048)
def _areas(text: str) -> tuple:
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextPath
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    path = TextPath((0, 0), text, size=100, prop=FontProperties(family=FONT), usetex=False)
    solid, holes = [], []
    for ring in path.to_polygons(closed_only=True):
        if len(ring) < 4:
            continue
        # TrueType: outer lines run clockwise, holes the other way.
        turn = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring[:-1], ring[1:]))
        (solid if turn < 0 else holes).append(Polygon(ring).buffer(0))
    if not solid:
        return ()
    whole = unary_union(solid)
    if holes:
        whole = whole.difference(unary_union(holes))
    whole = whole.simplify(0.25)             # a quarter of a percent of the size
    return tuple(g for g in getattr(whole, "geoms", [whole])
                 if g.geom_type == "Polygon" and g.area > 0)


def text_areas(
    seen: str, height: float, at: tuple[float, float], align: str = "left",
) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    """``seen`` (from :func:`visual`) as ``(outline, holes)`` areas.
    ``height`` is the height of a digit; ``align`` is left, middle or
    right, and middle also centres it up and down."""
    areas = _areas(seen)
    if not areas:
        return []
    k = height / (_CAP_HEIGHT * 100)
    left, right = min(a.bounds[0] for a in areas), max(a.bounds[2] for a in areas)
    dx = at[0] - k * {"left": left, "middle": (left + right) / 2, "right": right}[align]
    dy = at[1] - (height / 2 if align == "middle" else 0.0)

    def put(ring: Iterable) -> list[tuple[float, float]]:
        return [(round(dx + k * x, 3), round(dy + k * y, 3)) for x, y in ring]

    return [(put(a.exterior.coords[:-1]), [put(r.coords[:-1]) for r in a.interiors])
            for a in areas]

"""Reading a line description into a product key, a display name and a pack size (S-19.1).

    "AMUL TONED MILK 1 LTR"  → key "amul toned milk", name "Amul Toned Milk", 1 L
    "Almarai Laban 6 x 200ml" → key "almarai laban",   name "Almarai Laban",   1.2 L
    "Eggs pack of 30"         → key "egg",             name "Eggs",            30 pcs
    "Tomatoes - 1 kg"         → key "tomato",          name "Tomatoes",        1 kg

The key is what products are matched on: brand and variant words, lower case, with the size, the
unit and pack words (pack, pouch, btl, tetra…) taken out, and each word reduced to its stem
(`stem`), so "Tomato" and "Tomatoes", or "Diaper" and "Diapers", are one product (S-34.16). A
weight range ("9-14 kg" on a diaper pack) says who the product is for: it stays in the name and is
never read as the pack size. Sizes are converted to a base unit
(`L`, `kg` or `pcs`), so prices per litre or per kg can be compared across pack sizes. A
multipack is its total ("6 x 200ml" is 1.2 L).
"""

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.categorise.service import normalise
from app.models import ProductUnit

KEY_MAX = 255

# Spelling (lower case) → (base unit, how many base units one is).
_UNITS: dict[str, tuple[ProductUnit, Decimal]] = {}
for _spellings, _unit, _factor in (
    (("ml", "mls", "millilitre", "millilitres", "milliliter", "milliliters"), "L", "0.001"),
    (("cl",), "L", "0.01"),
    (("l", "lt", "ltr", "ltrs", "lit", "litre", "litres", "liter", "liters"), "L", "1"),
    (("g", "gm", "gms", "gr", "grm", "grms", "gram", "grams", "gramme", "grammes"), "kg", "0.001"),
    (("kg", "kgs", "kilo", "kilos", "kilogram", "kilograms"), "kg", "1"),
    (("pc", "pcs", "piece", "pieces", "nos", "count", "ct"), "pcs", "1"),
):
    for _spelling in _spellings:
        _UNITS[_spelling] = (ProductUnit(_unit), Decimal(_factor))

# Words about the packaging, not the product: left out of the key and the name.
PACK_WORDS = frozenset(
    {
        "pack", "packs", "pk", "pkt", "pkts", "packet", "packets", "pouch", "bottle", "btl",
        "tetra", "tetrapak", "tetrapack", "carton", "ctn", "jar", "tin", "can", "box", "sachet",
        "tub", "x",
    }
)  # fmt: skip

_UNIT = "|".join(sorted(map(re.escape, _UNITS), key=len, reverse=True))
_NUM = r"\d+(?:[.,]\d+)?"
_START = r"(?<![\w.,])"  # not in the middle of a word or a number
# Not the upper end of a range ("9-14 kg", "9 - 14 kg", or with an en dash): that's a variant,
# not the pack size.
_NOT_RANGE = "".join(
    rf"(?<!\d{before}{dash}{after})"
    for dash in ("-", "\u2013")
    for before in ("", " ")
    for after in ("", " ")
)
_END = r"(?![\w])"
_TIMES = r"\s*[x\u00d7*]\s*"  # x, the multiplication sign or *
# "6 x 200ml", "200ml x 6", "1L", "500 g", "30 pcs"; then counts: "pack of 6", "6 pack", "x6".
_COUNT_THEN_SIZE = re.compile(rf"{_START}(\d+){_TIMES}({_NUM})\s*({_UNIT}){_END}", re.IGNORECASE)
_SIZE_THEN_COUNT = re.compile(rf"{_START}({_NUM})\s*({_UNIT}){_TIMES}(\d+){_END}", re.IGNORECASE)
_SIZE = re.compile(rf"{_START}{_NOT_RANGE}({_NUM})\s*({_UNIT}){_END}", re.IGNORECASE)
_PACK_OF = re.compile(r"(?<!\w)(?:pack|pk|pkt)\s*of\s*(\d+)(?!\w)", re.IGNORECASE)
_N_PACK = re.compile(rf"{_START}(\d+)\s*-?\s*(?:pack|pk|pkt)(?!\w)", re.IGNORECASE)
_X_COUNT = re.compile(r"(?<![\w.,])[x\u00d7]\s*(\d+)(?!\w)", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedName:
    key: str  # "amul taaza": brand and variant, lower case; "" when nothing is left
    name: str  # "Amul Taaza": for display
    pack_size: Decimal | None  # in `unit`; None when the description gives no size
    unit: ProductUnit | None


def stem(word: str) -> str:
    """A key word without its plural ending, so singular and plural read the same: "tomatoes"
    and "tomato" → "tomato", "berries" and "berry" → "berry", "cookies" and "cookie" → "cooky",
    "peaches" → "peach", "eggs" → "egg". Short words, words with a digit and words ending in
    "ss", "us" or "is" (glass, hummus, iris) stay as they are. The stem is only compared, never
    shown."""
    if len(word) <= 3 or not word.isalpha() or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"  # berries → berry, cookies → cooky
    if word.endswith("ie") and len(word) > 4:
        return word[:-2] + "y"  # cookie → cooky
    if word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]  # peaches → peach, boxes → box
    if word.endswith("oes"):
        return word[:-2]  # tomatoes → tomato, shoes → sho
    if word.endswith("oe"):
        return word[:-1]  # shoe → sho
    if word.endswith("s"):
        return word[:-1]  # eggs → egg, diapers → diaper
    return word


def stem_key(key: str) -> str:
    """`key` with every word stemmed: how two keys are compared, including keys stored before
    stems were used ("tomatoes" then, "tomato" now)."""
    return " ".join(stem(w) for w in key.split())


def _number(text: str) -> Decimal | None:
    # "1,000" is a thousand; "1,5" is one and a half.
    text = text.replace(",", "") if re.fullmatch(r"\d+,\d{3}", text) else text.replace(",", ".")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value > 0 else None


def _is_network(m: re.Match[str]) -> bool:
    """ "4G" or "5G" on a phone or router is a network generation, not grams."""
    return m[2] == "G" and m[1] in {"2", "3", "4", "5"}


def _measure(number: str, spelling: str) -> tuple[Decimal, ProductUnit] | None:
    value = _number(number)
    unit, factor = _UNITS[spelling.casefold()]
    return None if value is None else (value * factor, unit)


def _size(text: str) -> tuple[Decimal | None, ProductUnit | None, list[tuple[int, int]]]:
    """The pack size in a base unit, and the spans of `text` it was read from."""
    spans: list[tuple[int, int]] = []
    measured: tuple[Decimal, ProductUnit] | None = None
    count: Decimal | None = None

    if m := _COUNT_THEN_SIZE.search(text):
        measured, count = _measure(m[2], m[3]), _number(m[1])
        spans.append(m.span())
    elif m := _SIZE_THEN_COUNT.search(text):
        measured, count = _measure(m[1], m[2]), _number(m[3])
        spans.append(m.span())
    elif m := next((m for m in _SIZE.finditer(text) if not _is_network(m)), None):
        measured = _measure(m[1], m[2])
        spans.append(m.span())

    if count is None:
        for pattern in (_PACK_OF, _N_PACK, _X_COUNT):
            if m := pattern.search(text):
                count = _number(m[1])
                spans.append(m.span())
                break

    if measured is not None:
        value, unit = measured
        if unit is not ProductUnit.PIECE and count is not None:
            value *= count  # a multipack: its total
        elif unit is ProductUnit.PIECE and count is not None:
            value = max(value, count)  # "30 pcs pack of 30" says the same thing twice
    elif count is not None:
        value, unit = count, ProductUnit.PIECE
    else:
        return None, None, spans
    # Three decimals, no trailing zeros and never an exponent (10, not 1E+1).
    return Decimal(format(value.quantize(Decimal("0.001")).normalize(), "f")), unit, spans


def base_unit(spelling: str | None) -> tuple[ProductUnit, Decimal] | None:
    """A unit as printed ("kg", "ltr", "g", "pcs") → its base unit and how many base units one is.
    None when it isn't a weight, a volume or a count ("box", "")."""
    return _UNITS.get((spelling or "").strip().rstrip(".").casefold())


def _without(text: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + " " + text[end:]
    return text


def parse(description: str) -> ParsedName:
    """The product key, display name and pack size of a raw line description."""
    text = unicodedata.normalize("NFKC", description or "")
    pack_size, unit, spans = _size(text)
    rest = _without(text, spans)

    words = [
        w.strip(" ,.;:-_()[]/*+&")
        for w in rest.split()
        if not set(normalise(w).split()) <= PACK_WORDS
    ]
    words = [w for w in words if w]
    name = " ".join(words)
    if name and not any(c.islower() for c in name):  # "AMUL TONED MILK" → "Amul Toned Milk"
        name = name.title()
    key = " ".join(stem(w) for w in normalise(name).split() if w not in PACK_WORDS)
    key = key[:KEY_MAX].strip()
    return ParsedName(key=key, name=name[:KEY_MAX].strip(), pack_size=pack_size, unit=unit)

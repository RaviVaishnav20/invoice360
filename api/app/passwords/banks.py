"""Which of the user's banks a file is from, by its name (S-24.2, architecture §9.2).

Statement files are usually named after the bank: `EmiratesNBD_Statement_Nov.pdf`,
`ENBD-estatement.pdf`, `HDFC_CC_Statement.pdf`. A bank matches when its name, written without
spaces or punctuation (`emiratesnbd`), appears in the file name written the same way, or when one
of its short names (`ENBD`, `FAB`, `HDFC`) is a whole word of the file name. Short names under
five letters only match whole words, so `fab` doesn't match `fabric.pdf`.

Only the user's own banks (from their accounts and saved passwords) are candidates. The email
sender can be another source later (M7).
"""

import re
from collections.abc import Iterable

# Short names of common UAE and Indian banks, keyed by the full name without spaces, lower case.
# A user's bank matches its key, or the key without a trailing "bank".
ALIASES: dict[str, frozenset[str]] = {
    "emiratesnbd": frozenset({"enbd", "emiratesnbd"}),
    "firstabudhabibank": frozenset({"fab"}),
    "fab": frozenset({"fab", "firstabudhabibank"}),
    "abudhabicommercialbank": frozenset({"adcb"}),
    "adcb": frozenset({"adcb", "abudhabicommercialbank"}),
    "dubaiislamicbank": frozenset({"dib"}),
    "abudhabiislamicbank": frozenset({"adib"}),
    "mashreq": frozenset({"mashreq", "mashreqbank"}),
    "rakbank": frozenset({"rakbank", "rak"}),
    "nationalbankofrasalkhaimah": frozenset({"rakbank", "rak"}),
    "commercialbankofdubai": frozenset({"cbd"}),
    "hdfcbank": frozenset({"hdfc"}),
    "icicibank": frozenset({"icici"}),
    "statebankofindia": frozenset({"sbi"}),
    "sbicard": frozenset({"sbi", "sbicard"}),
    "axisbank": frozenset({"axis"}),
    "kotakmahindrabank": frozenset({"kotak"}),
    "kotak": frozenset({"kotak"}),
    "indusindbank": frozenset({"indusind"}),
    "yesbank": frozenset({"yesbank"}),
    "americanexpress": frozenset({"amex"}),
}

MIN_SUBSTRING = 5  # shorter names must be a whole word of the file name

_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_NOT_ALNUM = re.compile(r"[^0-9a-zA-Z]+")


def compact(value: str) -> str:
    """Lower case, letters and digits only: "Emirates NBD" -> "emiratesnbd"."""
    return _NOT_ALNUM.sub("", value).lower()


def _words(filename: str) -> set[str]:
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    words: set[str] = set()
    for part in _NOT_ALNUM.split(stem):
        if not part:
            continue
        words.add(part.lower())
        words.update(w.lower() for w in _CAMEL.split(part) if w)
    return words


def names_for(bank: str) -> frozenset[str]:
    """Every way a file name may refer to `bank`."""
    key = compact(bank)
    if not key:
        return frozenset()
    names = {key}
    if key.endswith("bank") and len(key) > len("bank"):
        names.add(key.removesuffix("bank"))
    for name in list(names):
        names |= ALIASES.get(name, frozenset())
    return frozenset(names)


def same_bank(a: str, b: str) -> bool:
    """Whether two ways of writing a bank name are the same bank ("HDFC" and "HDFC Bank")."""
    return bool(names_for(a) & names_for(b))


def bank_from_filename(filename: str | None, banks: Iterable[str]) -> str | None:
    """The one of `banks` that `filename` names, or None. When more than one matches, the one
    with the longest matching name wins (`adib` over `dib`)."""
    if not filename:
        return None
    words = _words(filename)
    joined = compact(filename.rsplit(".", 1)[0])
    best: tuple[int, str] | None = None
    for bank in banks:
        for name in names_for(bank):
            hit = name in words or (len(name) >= MIN_SUBSTRING and name in joined)
            if hit and (best is None or len(name) > best[0]):
                best = (len(name), bank)
    return best[1] if best else None

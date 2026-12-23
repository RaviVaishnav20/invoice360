"""Which of the user's banks a file is from, by its name (S-24.2, architecture §9.2).

Statement files are usually named after the bank: `EmiratesNBD_Statement_Nov.pdf`,
`ENBD-estatement.pdf`, `HDFC_CC_Statement.pdf`. A bank matches when its name, written without
spaces or punctuation (`emiratesnbd`), appears in the file name written the same way, or when one
of its short names (`ENBD`, `FAB`, `HDFC`) is a whole word of the file name. Short names under
five letters only match whole words, so `fab` doesn't match `fabric.pdf`.

An email's sender names its bank too (S-32.2, `bank_from_sender`): the domain of the address
(`estatements@emiratesnbd.com`, `alerts@hdfcbank.net`), else the sender's name ("FAB e-Statements"),
read by the same rules. The part before the `@` is not used: it is often generic (`noreply`).

Only the user's own banks (from their accounts and saved passwords) are candidates.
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

# Banks a transfer's description may name (S-27.3), with their country: the bank an account added
# from "Looks like a transfer to your own account" gets, and where it is.
KNOWN_BANKS: dict[str, str] = {
    "Emirates NBD": "AE",
    "First Abu Dhabi Bank": "AE",
    "Abu Dhabi Commercial Bank": "AE",
    "Dubai Islamic Bank": "AE",
    "Abu Dhabi Islamic Bank": "AE",
    "Mashreq": "AE",
    "RAKBANK": "AE",
    "Commercial Bank of Dubai": "AE",
    "HDFC Bank": "IN",
    "ICICI Bank": "IN",
    "State Bank of India": "IN",
    "Axis Bank": "IN",
    "Kotak Mahindra Bank": "IN",
    "IndusInd Bank": "IN",
    "Yes Bank": "IN",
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


def _named(words: set[str], joined: str, banks: Iterable[str]) -> str | None:
    best: tuple[int, str] | None = None
    for bank in banks:
        for name in names_for(bank):
            hit = name in words or (len(name) >= MIN_SUBSTRING and name in joined)
            if hit and (best is None or len(name) > best[0]):
                best = (len(name), bank)
    return best[1] if best else None


def bank_from_filename(filename: str | None, banks: Iterable[str]) -> str | None:
    """The one of `banks` that `filename` names, or None. When more than one matches, the one
    with the longest matching name wins (`adib` over `dib`)."""
    if not filename:
        return None
    return _named(_words(filename), compact(filename.rsplit(".", 1)[0]), banks)


def bank_in_text(text: str | None, banks: Iterable[str]) -> str | None:
    """The one of `banks` that a line of text (a transaction's description) names, by the same
    rules as a file name; None when it names none."""
    if not text:
        return None
    words: set[str] = set()
    for part in _NOT_ALNUM.split(text):
        if part:
            words.add(part.lower())
            # An IFSC code names its bank: "HDFC0001234".
            if m := re.fullmatch(r"([A-Za-z]{4})0[A-Za-z0-9]{6}", part):
                words.add(m.group(1).lower())
    return _named(words, compact(text), banks)


def bank_from_sender(
    from_email: str | None, from_name: str | None, banks: Iterable[str]
) -> str | None:
    """The one of `banks` an email's sender names: by the domain of `from_email`, else by
    `from_name`; None when neither names one."""
    banks = list(banks)
    domain = (from_email or "").rpartition("@")[2]
    if domain:
        # Leave out the last label (`com`, `ae`, `net`): `fab.ae` reads as "fab".
        labels = domain.split(".")
        found = bank_in_text(" ".join(labels[:-1] if len(labels) > 1 else labels), banks)
        if found is not None:
            return found
    return bank_in_text(from_name, banks)

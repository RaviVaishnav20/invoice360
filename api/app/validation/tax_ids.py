"""Tax registration numbers (architecture §6.3).

- India GSTIN: 15 characters, a valid state code first, and a check character last (the GSTN's
  base-36 checksum).
- UAE TRN: 15 digits. Spaces and hyphens printed between groups are ignored.
"""

import re

_GSTIN_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_GSTIN_SHAPE = re.compile(r"^[0-9]{2}[0-9A-Z]{13}$")
# 01 to 38 are states and union territories; 97 is "other territory", 99 the centre's jurisdiction.
GSTIN_STATE_CODES = frozenset({f"{n:02d}" for n in range(1, 39)} | {"97", "99"})
_SEPARATORS = re.compile(r"[\s-]+")


def _clean(value: str) -> str:
    return _SEPARATORS.sub("", value).upper()


def gstin_check_char(first14: str) -> str:
    """The 15th character of a GSTIN whose first 14 are given."""
    total = 0
    for i, char in enumerate(first14):
        product = _GSTIN_CHARS.index(char) * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GSTIN_CHARS[(36 - total % 36) % 36]


def gstin_problem(value: str) -> str | None:
    """Why `value` isn't a valid GSTIN, or None if it is."""
    gstin = _clean(value)
    if not _GSTIN_SHAPE.match(gstin):
        return "GSTIN must be 15 letters and digits, starting with a 2-digit state code."
    if gstin[:2] not in GSTIN_STATE_CODES:
        return "GSTIN has an unknown state code."
    if gstin_check_char(gstin[:14]) != gstin[14]:
        return "GSTIN check digit doesn't match; a character may be misread."
    return None


def trn_problem(value: str) -> str | None:
    """Why `value` isn't a valid UAE TRN, or None if it is."""
    if not re.fullmatch(r"[0-9]{15}", _clean(value)):
        return "TRN must be 15 digits."
    return None

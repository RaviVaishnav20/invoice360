"""Remove a customer's personal details from an extraction before it is stored or sent (S-11.2,
architecture §5.4, §15).

The type generator sends the samples' extractions to the model as JSON, never images. They go
through `redact` first (no example is stored since S-36.7):

- **Keys about the customer are dropped:** a key that names the customer or a way to reach them
  (`customer_name`, `buyer`, `bill_to`, `ship_to_address`, `recipient`, `patient_name`, `phone`,
  `mobile`, `email`, `contact`, …), whatever it holds. An amount or date under such a key is kept
  (`patient_share` is what the patient paid, not who they are).
- **Strings are scrubbed** everywhere else: email addresses become `[email]`, UAE and Indian phone
  numbers `[phone]` (not in `invoice_no` and `order_no`, whose digits are references), Emirates
  IDs (`784-1990-1234567-1`, dashed, spaced or not) `[emirates id]`, Indian PANs (`ABCDE1234F`)
  `[pan]`, and any run of 12 or more digits (a card or account number), also written in groups
  split by spaces or dashes (`4111 1111 1111 1111`; in `invoice_no` and `order_no` only a run in
  a row), keeps its last 4 only (S-36.7).
- `card_last4` is kept: it is at most 4 digits by schema.

The input is never changed; a redacted copy is returned.
"""

import re
from typing import Any

PII_KEY = re.compile(
    r"(customer|buyer|bill_?to|billing|sold_?to|ship_?to|deliver(?:y|ed)_?to|recipient|consignee"
    r"|patient|passenger|guest_?name|card_?member|card_?holder|member_?(?:no|number|id)"
    r"|loyalty_?(?:no|number|id|card)|address|phone|mobile|telephone|whatsapp|e_?mail|contact)"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# +971 50 123 4567, 050-1234567, 00971501234567, +91 98765 43210, 098765 43210
PHONE = re.compile(r"(?<![\w-])(?:(?:\+|00)(?:971|91)|0)[\s-]?\d(?:[\s-]?\d){7,9}(?![\w-])")
# 784-YYYY-NNNNNNN-N, with dashes, spaces or nothing between the parts.
EMIRATES_ID = re.compile(r"(?<![\w-])784[\s-]?\d{4}[\s-]?\d{7}[\s-]?\d(?![\w-])")
# Five letters (the fourth says who holds it: P for a person, C for a company, …), four digits, a
# letter. Upper case only, as printed, so ordinary words and references in lower case are left.
PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z](?![A-Za-z0-9])")
# 12 or more digits in a row, or in groups of 3 or more split by single spaces or dashes.
LONG_DIGITS = re.compile(r"(?<!\d)\d{3,}(?:[ -]?\d{3,})*(?!\d)")
LONG_DIGITS_MIN = 12
# In `invoice_no` and `order_no`, grouped digits are the reference itself: only a run in a row.
LONG_DIGITS_IN_A_ROW = re.compile(r"\d{12,}")
AMOUNT_OR_DATE = re.compile(r"^-?[0-9]+\.[0-9]{2}$|^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

REFERENCE_KEYS = frozenset({"invoice_no", "order_no"})

EMAIL_MARK = "[email]"
PHONE_MARK = "[phone]"
EMIRATES_ID_MARK = "[emirates id]"
PAN_MARK = "[pan]"


def redact(data: Any) -> Any:
    """A copy of `data` (JSON values) without the customer's personal details."""
    return _redact(data, None)


def is_pii_key(key: str) -> bool:
    return PII_KEY.search(key.lower()) is not None


def _redact(value: Any, key: str | None) -> Any:
    if isinstance(value, dict):
        return {
            k: _redact(v, k)
            for k, v in value.items()
            if not (is_pii_key(str(k)) and not _harmless(v))
        }
    if isinstance(value, list):
        return [_redact(item, key) for item in value]
    if isinstance(value, str):
        return scrub(value, phones=key not in REFERENCE_KEYS)
    return value


def _harmless(value: Any) -> bool:
    """A value that can't identify anyone: null, a number, a boolean, an amount or a date."""
    if value is None or isinstance(value, bool | int | float):
        return True
    return isinstance(value, str) and AMOUNT_OR_DATE.fullmatch(value) is not None


def scrub(text: str, *, phones: bool = True) -> str:
    """`text` with emails, phone numbers, Emirates IDs, PANs and long digit runs removed."""
    text = EMAIL.sub(EMAIL_MARK, text)
    text = EMIRATES_ID.sub(EMIRATES_ID_MARK, text)
    text = PAN.sub(PAN_MARK, text)
    if not phones:  # a reference: its digits and groups are the reference itself
        return LONG_DIGITS_IN_A_ROW.sub(_mask_digits, text)
    text = PHONE.sub(PHONE_MARK, text)
    return LONG_DIGITS.sub(_mask_digits, text)


def _mask_digits(match: re.Match[str]) -> str:
    """A run of 12 or more digits (spaces and dashes between groups not counted) as `****` and
    its last 4 digits; a shorter run unchanged."""
    digits = re.sub(r"\D", "", match.group())
    return "*" * 4 + digits[-4:] if len(digits) >= LONG_DIGITS_MIN else match.group()

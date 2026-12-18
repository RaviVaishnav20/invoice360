"""Remove a customer's personal details from an extraction before it is stored or sent (S-11.2,
architecture §5.4, §15).

Generated types keep few-shot examples as extracted JSON, never images, and the type generator
sends the samples' generic extractions to the model. Both go through `redact` first:

- **Keys about the customer are dropped:** a key that names the customer or a way to reach them
  (`customer_name`, `buyer`, `bill_to`, `ship_to_address`, `recipient`, `patient_name`, `phone`,
  `mobile`, `email`, `contact`, …), whatever it holds. An amount or date under such a key is kept
  (`patient_share` is what the patient paid, not who they are).
- **Strings are scrubbed** everywhere else: email addresses become `[email]`, UAE and Indian phone
  numbers `[phone]` (not in `invoice_no` and `order_no`, whose digits are references), and any run
  of 12 or more digits (a card or account number) keeps its last 4 only.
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
LONG_DIGITS = re.compile(r"\d{12,}")
AMOUNT_OR_DATE = re.compile(r"^-?[0-9]+\.[0-9]{2}$|^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

REFERENCE_KEYS = frozenset({"invoice_no", "order_no"})

EMAIL_MARK = "[email]"
PHONE_MARK = "[phone]"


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
    """`text` with emails, phone numbers and long digit runs removed."""
    text = EMAIL.sub(EMAIL_MARK, text)
    if phones:
        text = PHONE.sub(PHONE_MARK, text)
    return LONG_DIGITS.sub(lambda m: "*" * 4 + m.group()[-4:], text)

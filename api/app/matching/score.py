"""How well a transaction fits an invoice (S-28.1, architecture §10.4). Pure functions, no database.

A transaction is a **candidate** for an invoice when:

- **Date.** It is dated (its transaction or posting date) 0 to `max_days` days after the invoice.
- **Amount.** In the invoice's currency it is exactly the invoice's total: the row's own amount,
  or the foreign amount the bank printed next to it. Otherwise the two AED amounts are within
  `fx_tolerance` of the invoice's (the card's FX markup).
- **Card.** When the invoice prints a card's last 4 and the transaction's account has a different
  one, another card paid: never a candidate. The same when the user said which account paid it
  ("Paid with", S-34.9) and the transaction is in another account.

Its **score**, 0 to 1, adds:

- amount (`W_AMOUNT`): exact, or within half the FX tolerance, scores in full; beyond that it falls
  linearly to half at the tolerance's edge;
- date (`W_DATE`): 0 or 1 day apart scores in full, falling linearly to 0.4 at `max_days`;
- merchant (`W_MERCHANT`): how close the invoice merchant's names (its name, aliases and platform)
  are to the transaction's merchant or description (`merchant_similarity`);
- card (`W_CARD`): a bonus when the invoice's card last 4 is the transaction's account's, or the
  transaction is in the account the invoice was paid with.

Exact amount, next day and the same merchant: 0.45 + 0.20 + 0.35 = 1.0. Exact amount and date
with an unknown merchant: 0.65 (0.75 with the card's last 4): a suggestion, never a link.

**Paid late** (`late_score`, REVIEW.md H5): a bill is often paid well after its date. A charge
past `max_days` but within `late_days` is still a candidate when it is exactly the invoice's
amount and names its merchant in full. It scores with no date part (0.80, or 0.90 with the card)
and is only ever suggested (`app.matching.engine.work_out`).
"""

import datetime as dt
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from rapidfuzz import fuzz

W_AMOUNT = Decimal("0.45")
W_DATE = Decimal("0.20")
W_MERCHANT = Decimal("0.35")
W_CARD = Decimal("0.10")

DATE_FLOOR = Decimal("0.4")  # the date part at `max_days` apart
FX_FLOOR = Decimal("0.5")  # the amount part at the FX tolerance's edge
NAME_FULL = 90  # rapidfuzz ratio from which two names are the same
NAME_NONE = 60  # below this they are unrelated
PREFIX_MIN = 4  # a word cut short still names the merchant from this many letters
SCORE_PLACES = Decimal("0.001")

_DIGITS = re.compile(r"\d")


@dataclass(frozen=True)
class InvoiceSide:
    id: uuid.UUID
    date: dt.date
    currency: str
    total: Decimal
    total_aed: Decimal | None
    card_last4: str | None
    # The merchant's names (normalised name, aliases, platform), normalised.
    names: frozenset[str]
    # The account the user said paid it ("Paid with", S-34.9); None when not set.
    account_id: uuid.UUID | None = None


@dataclass(frozen=True)
class TxnSide:
    id: uuid.UUID
    txn_date: dt.date | None
    post_date: dt.date | None
    currency: str | None
    amount: Decimal
    amount_aed: Decimal | None
    foreign_amount: Decimal | None
    foreign_currency: str | None
    account_last4: str | None
    # The merchant name and the description, normalised.
    texts: frozenset[str]
    account_id: uuid.UUID | None = None  # the account whose statement it is on


@dataclass(frozen=True)
class Rules:
    max_days: int
    fx_tolerance: Decimal
    late_days: int = 0  # a late payment is suggested up to this many days after (`late_score`)


def days_after(invoice: InvoiceSide, txn: TxnSide, max_days: int) -> int | None:
    """The fewest days the transaction (by either of its dates) comes after the invoice, within
    `max_days`; None when neither date is in the window."""
    gaps = [(day - invoice.date).days for day in (txn.txn_date, txn.post_date) if day is not None]
    inside = [g for g in gaps if 0 <= g <= max_days]
    return min(inside) if inside else None


def date_part(gap: int, max_days: int) -> Decimal:
    if gap <= 1 or max_days <= 1:
        return Decimal(1)
    return Decimal(1) - (Decimal(1) - DATE_FLOOR) * Decimal(gap - 1) / Decimal(max_days - 1)


def amount_part(invoice: InvoiceSide, txn: TxnSide, fx_tolerance: Decimal) -> Decimal | None:
    """1 for an exact amount in the invoice's currency; across currencies, from the AED amounts
    (1 within half the tolerance, down to `FX_FLOOR` at its edge). None when it can't be the
    payment."""
    if txn.currency == invoice.currency:
        return Decimal(1) if txn.amount == invoice.total else None
    if txn.foreign_currency == invoice.currency and txn.foreign_amount is not None:
        return Decimal(1) if txn.foreign_amount == invoice.total else None
    if invoice.total_aed is None or txn.amount_aed is None or invoice.total_aed <= 0:
        return None
    gap = abs(txn.amount_aed - invoice.total_aed) / invoice.total_aed
    if gap > fx_tolerance:
        return None
    half = fx_tolerance / 2
    if gap <= half or half == 0:
        return Decimal(1)
    return Decimal(1) - (Decimal(1) - FX_FLOOR) * (gap - half) / half


def _words(text: str) -> list[str]:
    """The words that can name a merchant: no numbers or codes, no single letters."""
    return [w for w in text.split() if len(w) > 1 and not _DIGITS.search(w)]


def _same_word(a: str, b: str) -> bool:
    """Equal, one cut short from the other as banks do (`hyperma`, `starbuck`), or a typo away."""
    if a == b:
        return True
    short, long = sorted((a, b), key=len)
    if len(short) >= PREFIX_MIN and long.startswith(short):
        return True
    return fuzz.ratio(a, b) >= NAME_FULL


def _covers(words: list[str], others: list[str]) -> bool:
    return all(any(_same_word(w, o) for o in others) for w in words)


def name_similarity(name: str, text: str) -> Decimal:
    """1 when every word of `name` is in `text` (or the reverse), word by word as banks shorten
    them, or the two are close; 0 when they are unrelated; in between, linear in the rapidfuzz
    ratio."""
    a, b = _words(name), _words(text)
    if not a or not b:
        return Decimal(0)
    if _covers(a, b) or _covers(b, a):
        return Decimal(1)
    ratio = max(
        fuzz.token_sort_ratio(" ".join(a), " ".join(b)),
        fuzz.ratio("".join(a), "".join(b)),  # "lulu hyper market" and "luluhypermarket"
    )
    if ratio >= NAME_FULL:
        return Decimal(1)
    if ratio < NAME_NONE:
        return Decimal(0)
    return Decimal(str(round((ratio - NAME_NONE) / (NAME_FULL - NAME_NONE), 3)))


def merchant_similarity(names: Iterable[str], texts: Iterable[str]) -> Decimal:
    texts = list(texts)
    return max((name_similarity(n, t) for n in names for t in texts), default=Decimal(0))


def _other_card(invoice: InvoiceSide, txn: TxnSide) -> bool:
    """The transaction is on another card than the invoice prints, or in another account than
    the one the user said paid it (S-34.9): it can't be the payment."""
    if invoice.account_id is not None and txn.account_id not in (None, invoice.account_id):
        return True
    return (
        invoice.card_last4 is not None
        and txn.account_last4 is not None
        and invoice.card_last4 != txn.account_last4
    )


def _same_card(invoice: InvoiceSide, txn: TxnSide) -> bool:
    """The transaction is on the card the invoice prints, or in the account it was paid with."""
    if invoice.account_id is not None and invoice.account_id == txn.account_id:
        return True
    return invoice.card_last4 is not None and invoice.card_last4 == txn.account_last4


def late_score(invoice: InvoiceSide, txn: TxnSide, rules: Rules) -> Decimal | None:
    """The score of a payment made after `max_days` but within `late_days`: only for exactly the
    invoice's amount at its merchant, named in full. None otherwise."""
    if rules.late_days <= rules.max_days or _other_card(invoice, txn):
        return None
    if days_after(invoice, txn, rules.max_days) is not None:
        return None  # in the normal window: `score` decides
    if days_after(invoice, txn, rules.late_days) is None:
        return None
    if amount_part(invoice, txn, rules.fx_tolerance) != 1:
        return None
    if invoice.currency != txn.currency and txn.foreign_currency != invoice.currency:
        return None  # only an exact amount: never across currencies through the AED amounts
    if merchant_similarity(invoice.names, txn.texts) < 1:
        return None
    total = W_AMOUNT + W_MERCHANT
    if _same_card(invoice, txn):
        total += W_CARD
    return min(Decimal(1), total).quantize(SCORE_PLACES)


def score(invoice: InvoiceSide, txn: TxnSide, rules: Rules) -> Decimal | None:
    """The pair's score, or None when the transaction can't be the invoice's payment."""
    if _other_card(invoice, txn):
        return None
    gap = days_after(invoice, txn, rules.max_days)
    if gap is None:
        return None
    amount = amount_part(invoice, txn, rules.fx_tolerance)
    if amount is None:
        return None
    total = (
        W_AMOUNT * amount
        + W_DATE * date_part(gap, rules.max_days)
        + W_MERCHANT * merchant_similarity(invoice.names, txn.texts)
    )
    if _same_card(invoice, txn):
        total += W_CARD
    return min(Decimal(1), total).quantize(SCORE_PLACES)

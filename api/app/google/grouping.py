"""Grouping a Gmail review page and marking what the user already has (S-31.3, architecture §8.3).

Run when a page's quick read is saved (`app.google.label`), with the same transaction as the
default ticks.

**Groups.** Emails about one order or trip share the AI's `reference` (order number, booking
reference or PNR). `group_key` is that reference upper-cased, letters and digits only, and kept
only from `GROUP_MIN` characters. A refund, statement, wallet top-up, OTP or promotion never joins
a group: a refund is money back, not another copy of the purchase. On one page, emails with the
same key are one row on the review screen: its **lead** is the best email (`RANK`: the invoice
over the receipt or booking, over the payment, over the shipping update; then the one with a PDF,
then the newest). Only the lead may stay ticked.

**Markers** (`mail_messages.markers`):

- `already_imported`: the email was imported before (`import_status` is `done`; a processed
  email whose import is queued or failed isn't). A Gmail id belongs to one mailbox, and its row is
  unique per account, so it is the same row seen again. The API works it out again as it answers
  (`already_imported`), so it follows an import that finishes after the page was saved.
- `matches_invoice`: a bill (invoice, receipt, booking, renewal, refund) with the same currency,
  the same total and a similar merchant as an invoice the user has, dated within
  `BILL_DAYS` of it. A refund matches only a refund.
- `pays_invoice`: a payment confirmation with the same currency, total and merchant, dated from
  1 day before to `PAYMENT_DAYS` after the invoice.

An email with `matches_invoice` or `pays_invoice` is unticked: the user already has it. A decided
email keeps its tick. Pure functions apart from `known_invoices`; amounts are Decimal.
"""

import datetime as dt
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.documents.payments import merchant_names
from app.documents.screenshots import FINISHED
from app.matching.score import merchant_similarity
from app.models import Document, ImportStatus, Invoice, Merchant
from app.models.invoice import REFUND

GROUP_MIN = 5  # shorter references (a flight number, "12") are too likely to clash
GROUP_KEY_MAX = 128
BILL_DAYS = 3
PAYMENT_DAYS = 45
MERCHANT_MIN = Decimal("0.8")

ALREADY_IMPORTED = "already_imported"
MATCHES_INVOICE = "matches_invoice"
PAYS_INVOICE = "pays_invoice"
MARKERS = (ALREADY_IMPORTED, MATCHES_INVOICE, PAYS_INVOICE)
KNOWN = frozenset({MATCHES_INVOICE, PAYS_INVOICE})  # an email the user already has: unticked

PAYMENT = "payment_confirmation"
BILLS = frozenset(
    {
        "invoice",
        "receipt",
        "flight_booking",
        "hotel_booking",
        "car_booking",
        "subscription_renewal",
        REFUND,
    }
)
UNGROUPED = frozenset({REFUND, "statement", "wallet_topup", "otp", "promotion"})
# Lower is better. Kinds not listed come last.
RANK: dict[str, int] = {
    "invoice": 0,
    "receipt": 1,
    "flight_booking": 2,
    "hotel_booking": 2,
    "car_booking": 2,
    "subscription_renewal": 2,
    PAYMENT: 3,
    "shipping_update": 4,
    "boarding_pass": 4,
}
WORST = 9

_NOT_REF = re.compile(r"[^0-9A-Za-z]")


def group_key(label: dict[str, Any] | None) -> str | None:
    """The grouping key of an email from its quick read, or None."""
    if not label or label.get("kind") in UNGROUPED:
        return None
    reference = label.get("reference")
    if not isinstance(reference, str):
        return None
    key = _NOT_REF.sub("", reference).upper()
    return key[:GROUP_KEY_MAX] if len(key) >= GROUP_MIN else None


# --- groups and their lead ---------------------------------------------------------------------


@dataclass(frozen=True)
class Member:
    """What choosing a group's lead needs of one email."""

    id: uuid.UUID
    group_key: str | None
    kind: str | None
    has_pdf: bool
    sent_at: dt.datetime | None
    position: int

    @classmethod
    def of(cls, row: Any) -> "Member":
        """From a `MailMessage` (or anything with its fields)."""
        attachments: list[dict[str, Any]] = row.attachments or []
        return cls(
            id=row.id,
            group_key=row.group_key,
            kind=(row.ai_label or {}).get("kind"),
            has_pdf=any(a.get("mime_type") == "application/pdf" for a in attachments),
            sent_at=row.sent_at,
            position=row.page_position if row.page_position is not None else 0,
        )


def _best_first(member: Member) -> tuple[int, int, float, int]:
    sent = member.sent_at.timestamp() if member.sent_at else float("-inf")
    rank = RANK.get(member.kind or "", WORST)
    return (rank, 0 if member.has_pdf else 1, -sent, member.position)


def leads(members: Iterable[Member]) -> dict[uuid.UUID, uuid.UUID]:
    """Email id → the lead of its group, for every email in a group of two or more."""
    groups: dict[str, list[Member]] = defaultdict(list)
    for member in members:
        if member.group_key:
            groups[member.group_key].append(member)
    out: dict[uuid.UUID, uuid.UUID] = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        lead = min(group, key=_best_first)
        out.update({m.id: lead.id for m in group})
    return out


# --- invoices the user already has -------------------------------------------------------------


@dataclass(frozen=True)
class KnownInvoice:
    id: uuid.UUID
    date: dt.date
    currency: str
    total: Decimal  # positive, a refund's too
    refund: bool
    names: frozenset[str]  # the merchant's names, normalised


def known_invoices(db: Session, user_id: uuid.UUID, dates: Sequence[dt.date]) -> list[KnownInvoice]:
    """The user's invoices that an email dated in `dates` could match."""
    if not dates:
        return []
    start = min(dates) - dt.timedelta(days=PAYMENT_DAYS)
    end = max(dates) + dt.timedelta(days=BILL_DAYS)
    rows = db.execute(
        select(Invoice, Merchant)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .join(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.date.between(start, end),
            Invoice.currency.is_not(None),
            Invoice.grand_total.is_not(None),
            func.abs(Invoice.grand_total) > 0,
            Document.status.in_(FINISHED),
        )
    ).all()
    out = []
    for invoice, merchant in rows:
        names = frozenset(merchant_names(merchant))
        if invoice.date is None or invoice.currency is None or invoice.grand_total is None:
            continue
        if names:
            out.append(
                KnownInvoice(
                    id=invoice.id,
                    date=invoice.date,
                    currency=invoice.currency,
                    total=abs(invoice.grand_total),
                    refund=invoice.doc_kind == REFUND,
                    names=names,
                )
            )
    return out


def _amount(value: Any) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return amount if amount.is_finite() and amount > 0 else None


def _normalised(name: str) -> str:
    from app.pipeline.save import normalise_merchant_name  # imports the pipeline

    return normalise_merchant_name(name)


def _matches(
    label: dict[str, Any], day: dt.date, invoice: KnownInvoice, *, payment: bool, merchant: str
) -> bool:
    if label.get("currency") != invoice.currency or _amount(label.get("amount")) != invoice.total:
        return False
    gap = (day - invoice.date).days
    if payment:
        if invoice.refund or not -1 <= gap <= PAYMENT_DAYS:
            return False
    elif invoice.refund != (label.get("kind") == REFUND) or abs(gap) > BILL_DAYS:
        return False
    return merchant_similarity(invoice.names, [merchant]) >= MERCHANT_MIN


def invoice_marker(
    label: dict[str, Any] | None, sent_at: dt.datetime | None, invoices: Sequence[KnownInvoice]
) -> str | None:
    """`matches_invoice`, `pays_invoice` or None for one email's quick read."""
    if not label or sent_at is None:
        return None
    kind = label.get("kind")
    payment = kind == PAYMENT
    if not payment and kind not in BILLS:
        return None
    merchant = _normalised(label.get("merchant") or "")
    if not merchant or _amount(label.get("amount")) is None:
        return None
    day = sent_at.astimezone(dt.UTC).date()
    if any(_matches(label, day, i, payment=payment, merchant=merchant) for i in invoices):
        return PAYS_INVOICE if payment else MATCHES_INVOICE
    return None


def already_imported(import_status: str | None) -> bool:
    return import_status == ImportStatus.DONE


def markers(
    label: dict[str, Any] | None,
    sent_at: dt.datetime | None,
    import_status: str | None,
    invoices: Sequence[KnownInvoice],
) -> list[str]:
    out = [ALREADY_IMPORTED] if already_imported(import_status) else []
    found = invoice_marker(label, sent_at, invoices)
    return [*out, found] if found else out

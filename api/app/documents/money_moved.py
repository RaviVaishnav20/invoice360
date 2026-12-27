"""Money that only moved isn't spend: card bill payments and own transfers (S-34.26, §10.1).

Triage (v8) says when a document confirms that a credit card's bill was paid (`card_bill_payment`)
or that money was sent to a person or an account (`transfer`), and copies the recipient's name.

- A **card bill payment** is `not_a_bill`: the purchases on the card are the spending.
- A **transfer to the user's own name** is `not_a_bill`. The name is compared here, in code
  (`app.statements.transfers.own_names`: two words of the display name or of a statement's
  holder); the user's name is never sent to the model.
- A transfer to anyone else, or with no recipient shown, still counts, under "Transfers to others"
  (the `spend_ledger` view, migration 0088).

"Process anyway" makes any of them count after all.

`find` lists the invoices read before triage v8 that look like either, for
`python -m app.documents` (`make leave-out-moved`). It uses saved data only, no AI. One is `sure`
when its wording says a card bill was paid, it names the user as the payee, or a bank row of the
same amount within `ROW_DAYS` days is an own transfer or a card payment. One that only comes from a
remittance app is listed but not sure. `leave_out` makes the chosen ones `not_a_bill`.

Names and descriptions are document content: never log them.
"""

import datetime as dt
import logging
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.documents.kinds import NOT_A_BILL, SPENDING_KINDS
from app.documents.screenshots import FINISHED, PAYMENT_PROOF, user_lock
from app.documents.states import transition
from app.models import (
    Document,
    DocumentStatus,
    ExcludedReason,
    Invoice,
    LineItem,
    Merchant,
    PaymentLink,
    Transaction,
)
from app.models.invoice import REFUND
from app.models.payment_link import PAYING
from app.models.statement import Direction

log = logging.getLogger(__name__)

CARD_BILL = "card_bill_payment"
TRANSFER = "transfer"

CARD_BILL_REASON = "Card bill payment: the card's purchases are counted instead"
OWN_TRANSFER_REASON = "Transfer to your own account"
MAYBE_REASON = "From a money transfer app: may be to your own account"

# Statements, contracts, travel records and refunds have a reading of their own.
_MOVES = (SPENDING_KINDS - {REFUND}) | {NOT_A_BILL}
_MOVED_ROWS = {
    ExcludedReason.CARD_PAYMENT.value: CARD_BILL_REASON,
    ExcludedReason.OWN_TRANSFER.value: OWN_TRANSFER_REASON,
    ExcludedReason.PROBABLE_OWN_TRANSFER.value: OWN_TRANSFER_REASON,
}
ROW_DAYS = 3  # a payment's confirmation and its bank row are dated this close
_CARD_BILL_WORDS = (
    "credit card bill",
    "credit card payment",
    "card bill payment",
    "received on your credit card",
    "received towards your credit card",
    "received for your credit card",
)
_CARD_BILL_MERCHANTS = frozenset({"cred"})


def left_out_reason(db: Session, user_id: uuid.UUID, triage: dict[str, Any]) -> str | None:
    """Why a triage answer is money that only moved, or None when it counts."""
    from app.statements.transfers import names_user, own_names  # it reads the pipeline

    if triage.get("doc_kind") not in _MOVES:
        return None
    if triage.get("money_moved") == CARD_BILL:
        return CARD_BILL_REASON
    to = triage.get("transfer_to")
    if triage.get("money_moved") == TRANSFER and isinstance(to, str):
        return OWN_TRANSFER_REASON if names_user(to, own_names(db, user_id)) else None
    return None


def as_not_a_bill(triage: dict[str, Any], reason: str) -> dict[str, Any]:
    """The triage answer to route by: the same document, as not a bill."""
    return {**triage, "is_bill": False, "doc_kind": NOT_A_BILL, "not_a_bill_reason": reason}


# --- invoices read before triage v8 ---


@dataclass(frozen=True)
class Found:
    document_id: uuid.UUID
    day: dt.date | None
    total: Decimal
    currency: str | None
    merchant: str | None
    reason: str
    sure: bool


def _plain(text: str | None) -> str:
    return " ".join("".join(c if c.isalnum() else " " for c in (text or "").casefold()).split())


def _says(texts: Iterable[str], phrases: Iterable[str]) -> bool:
    """One of the phrases is in one of the texts, as whole words."""
    return any(f" {phrase} " in f" {text} " for text in texts for phrase in phrases)


def find(db: Session, user_id: uuid.UUID) -> list[Found]:
    """The user's counted invoices that look like money that only moved, oldest first. An invoice
    linked to its charge is left alone: the charge would count without it."""
    from app.statements.transfers import load_remittance, names_user, own_names

    names = own_names(db, user_id)
    apps = [" ".join(words) for words in load_remittance(get_settings().schemas_path).apps]
    paid = exists().where(
        PaymentLink.invoice_id == Invoice.id,
        PaymentLink.user_id == Invoice.user_id,
        PaymentLink.status.in_(PAYING),
    )
    rows = db.execute(
        select(Invoice, Document.triage, Merchant.name)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.counts_in_totals.is_(True),
            Invoice.grand_total > 0,
            Document.status.in_(FINISHED),
            ~paid,
        )
        .order_by(Invoice.date, Invoice.id)
    ).all()
    lines: dict[uuid.UUID, list[str]] = {}
    for invoice_id, description in db.execute(
        select(LineItem.invoice_id, LineItem.description_raw).where(LineItem.user_id == user_id)
    ):
        lines.setdefault(invoice_id, []).append(description or "")

    found: list[Found] = []
    for invoice, triage, merchant in rows:
        if invoice.grand_total is None:
            continue
        if invoice.doc_kind is not None and invoice.doc_kind not in _MOVES:
            continue
        if (triage or {}).get("user_says_bill"):
            continue  # "Process anyway": the user already decided
        named = [_plain(merchant), _plain((triage or {}).get("merchant_name"))]
        texts = [t for t in (*named, *(_plain(d) for d in lines.get(invoice.id, []))) if t]
        proof = invoice.doc_kind == PAYMENT_PROOF
        from_app = _says(named, apps)
        reason, sure = None, True
        if _says(texts, _CARD_BILL_WORDS) or not _CARD_BILL_MERCHANTS.isdisjoint(named):
            reason = CARD_BILL_REASON
        elif proof and names_user(merchant, names):
            reason = OWN_TRANSFER_REASON
        elif proof or from_app:
            reason = _moved_row(db, invoice)
            if reason is None and from_app:
                reason, sure = MAYBE_REASON, False
        if reason is not None:
            found.append(
                Found(
                    document_id=invoice.document_id,
                    day=invoice.date,
                    total=invoice.grand_total,
                    currency=invoice.currency,
                    merchant=merchant,
                    reason=reason,
                    sure=sure,
                )
            )
    return found


def _moved_row(db: Session, invoice: Invoice) -> str | None:
    """Why the bank row of exactly the invoice's amount, dated close to it, isn't spend. None
    without such a row, or when one of that amount does count."""
    if invoice.date is None or invoice.currency is None:
        return None
    day = func.coalesce(Transaction.txn_date, Transaction.post_date)
    reasons = db.scalars(
        select(Transaction.excluded_reason).where(
            Transaction.user_id == invoice.user_id,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.currency == invoice.currency,
            Transaction.amount == invoice.grand_total,
            Transaction.duplicate_of_id.is_(None),
            day.between(
                invoice.date - dt.timedelta(days=ROW_DAYS),
                invoice.date + dt.timedelta(days=ROW_DAYS),
            ),
        )
    ).all()
    moved = {_MOVED_ROWS.get(r or "") for r in reasons}
    return moved.pop() if len(moved) == 1 else None


def leave_out(db: Session, user_id: uuid.UUID, chosen: Sequence[Found]) -> int:
    """Make the chosen documents `not_a_bill`, dropping the invoices read from them, then work the
    payment links out again. Returns how many. The caller commits."""
    from app.documents.service import forget_readings  # it imports the pipeline
    from app.matching.engine import refresh_links

    user_lock(db, user_id)
    done = 0
    for item in chosen:
        document = db.scalar(
            select(Document).where(Document.id == item.document_id, Document.user_id == user_id)
        )
        if document is None or document.status not in FINISHED:
            continue
        transition(db, document, DocumentStatus.NOT_A_BILL, {"action": "money_moved"})
        forget_readings(db, document)
        document.doc_kind = NOT_A_BILL
        document.rejection_reason = (
            item.reason if item.reason != MAYBE_REASON else OWN_TRANSFER_REASON
        )
        done += 1
    if done:
        db.flush()
        refresh_links(db, user_id)
        log.info("money moved: user %s: %d document(s) left out", user_id, done)
    return done

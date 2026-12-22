"""Payment confirmations linked to their invoices (S-18.2, architecture §10.1).

A payment proof (`doc_kind = payment_proof`: a UPI, card or bank payment screenshot) holds the
merchant paid, the amount, the date and the method, but no items. It must never count on top of
the invoice it paid. Once a document finishes the pipeline (`processed` or `needs_review`), its
invoice is matched with the user's other finished invoices that count:

- a proof that still counts is linked to the invoice it paid, if there is one;
- an invoice (a real one, or an order screenshot that still counts) takes every proof that still
  counts and paid it.

A proof paid an invoice when they have the same currency, totals within 1% of each other, dates at
most 2 days apart, and similar merchants (`similar_merchants`). Of several invoices, the proof goes
to the closest in date, then in amount, then one no other proof is linked to yet, then the earliest
uploaded. A linked proof stops counting (`counts_in_totals = false`) and points at the invoice
(`linked_invoice_id`); its document keeps its status. A proof with no match counts as spending with
no item details.

When an order screenshot a proof is linked to is replaced by its invoice
(`app.documents.screenshots.replace`), the proof moves to that invoice. Deleting the invoice
counts the proof again (`app.documents.screenshots.restore_for_deleted`).

This runs after the order-screenshot step and before the near-duplicate check
(`app.documents.duplicates`), which leaves invoices that don't count alone. It takes the same lock
per user as the screenshot step, and running it again changes nothing.
"""

import datetime as dt
import difflib
import logging
import uuid
from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.screenshots import FINISHED, PAYMENT_PROOF, user_lock
from app.models import Document, Invoice, Merchant
from app.models.invoice import REFUND

log = logging.getLogger(__name__)

TOTAL_TOLERANCE = Decimal("0.01")  # ±1%
MAX_DAYS_APART = 2
NAME_SIMILARITY = 0.8  # difflib ratio of two normalised merchant names


def similar_merchants(a: Merchant | None, b: Merchant | None) -> bool:
    """Whether two merchants could be the same payee. Compares the normalised names, aliases and
    platform of each: equal, one's words all in the other's (`zuma` and `zuma dubai`), or close in
    spelling. Unknown merchants are never similar."""
    if a is None or b is None:
        return False
    if a.id == b.id:
        return True
    left, right = merchant_names(a), merchant_names(b)
    for x in left:
        for y in right:
            if x == y:
                return True
            wx, wy = set(x.split()), set(y.split())
            if wx <= wy or wy <= wx:
                return True
            if difflib.SequenceMatcher(None, x, y).ratio() >= NAME_SIMILARITY:
                return True
    return False


def merchant_names(merchant: Merchant) -> set[str]:
    """The merchant's normalised name, aliases and platform, normalised again."""
    from app.pipeline.save import normalise_merchant_name  # imports the pipeline

    raw = [merchant.normalised_name, *(merchant.aliases or [])]
    if merchant.platform:
        raw.append(merchant.platform)
    return {n for n in (normalise_merchant_name(r) for r in raw) if n}


def _same_amount(a: Decimal | None, b: Decimal | None) -> bool:
    if a is None or b is None or a <= 0 or b <= 0:
        return False
    return abs(a - b) <= max(a, b) * TOTAL_TOLERANCE


def paid(proof: Invoice, target: Invoice, merchants: dict[uuid.UUID, Merchant]) -> bool:
    """Whether `proof` is a payment of `target`."""
    if proof.currency is None or proof.currency != target.currency:
        return False
    if proof.date is None or target.date is None:
        return False
    if abs((proof.date - target.date).days) > MAX_DAYS_APART:
        return False
    if not _same_amount(proof.grand_total, target.grand_total):
        return False
    return similar_merchants(_merchant(proof, merchants), _merchant(target, merchants))


def _merchant(invoice: Invoice, merchants: dict[uuid.UUID, Merchant]) -> Merchant | None:
    return merchants.get(invoice.merchant_id) if invoice.merchant_id is not None else None


def is_target(invoice: Invoice) -> bool:
    """An invoice a proof can be linked to: anything that counts but another proof or a refund."""
    return invoice.counts_in_totals and invoice.doc_kind not in (PAYMENT_PROOF, REFUND)


def _finished_counting(
    db: Session, user_id: uuid.UUID, exclude: uuid.UUID
) -> Sequence[tuple[Invoice, int]]:
    """The user's other invoices that count and whose documents are finished, with their
    upload order."""
    rows = db.execute(
        select(Invoice, Document.seq)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(
            Invoice.user_id == user_id,
            Invoice.counts_in_totals.is_(True),
            Document.id != exclude,
            Document.status.in_(FINISHED),
        )
        .order_by(Document.seq)
    ).all()
    return [(invoice, seq) for invoice, seq in rows]


def _merchants(db: Session, invoices: list[Invoice]) -> dict[uuid.UUID, Merchant]:
    ids = {i.merchant_id for i in invoices if i.merchant_id is not None}
    if not ids:
        return {}
    return {m.id: m for m in db.scalars(select(Merchant).where(Merchant.id.in_(ids)))}


def _with_proofs(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    """The invoices a proof is already linked to."""
    rows = db.scalars(
        select(Invoice.linked_invoice_id).where(
            Invoice.user_id == user_id,
            Invoice.doc_kind == PAYMENT_PROOF,
            Invoice.linked_invoice_id.is_not(None),
        )
    )
    return {target_id for target_id in rows if target_id is not None}


def _days_apart(a: dt.date | None, b: dt.date | None) -> int:
    return abs((a - b).days) if a is not None and b is not None else MAX_DAYS_APART + 1


def link(proof: Invoice, target: Invoice) -> None:
    """`proof` paid `target`: the proof no longer counts. The caller commits."""
    proof.counts_in_totals = False
    proof.linked_invoice_id = target.id
    log.info("payment proof %s linked to invoice %s", proof.id, target.id)


def link_payments(user_id: uuid.UUID, document_id: uuid.UUID) -> list[uuid.UUID]:
    """Link the finished document's invoice with the payment proofs it matches: the invoice it
    paid if it's a proof, or the proofs that paid it otherwise. Returns the proofs linked. Called
    by the pipeline when a document finishes."""
    with user_session(user_id) as db:
        user_lock(db, user_id)
        document = db.get(Document, document_id)
        if document is None or document.status not in FINISHED:
            return []
        invoice = db.scalar(select(Invoice).where(Invoice.document_id == document.id))
        if invoice is None or not invoice.counts_in_totals:
            return []
        others = _finished_counting(db, user_id, document.id)
        merchants = _merchants(db, [invoice, *(i for i, _ in others)])
        linked: list[uuid.UUID] = []
        if invoice.doc_kind == PAYMENT_PROOF:
            candidates = [
                (other, seq)
                for other, seq in others
                if is_target(other) and paid(invoice, other, merchants)
            ]
            if candidates:
                taken = _with_proofs(db, user_id)
                best, _ = min(
                    candidates,
                    key=lambda c: (
                        _days_apart(invoice.date, c[0].date),
                        abs((invoice.grand_total or 0) - (c[0].grand_total or 0)),
                        c[0].id in taken,
                        c[1],
                    ),
                )
                link(invoice, best)
                linked.append(invoice.id)
        elif is_target(invoice):
            for other, _ in others:
                if other.doc_kind == PAYMENT_PROOF and paid(other, invoice, merchants):
                    link(other, invoice)
                    linked.append(other.id)
        db.commit()
        return linked

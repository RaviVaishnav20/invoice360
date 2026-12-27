"""Near-duplicates: one invoice uploaded twice in different forms (S-17.4, §4.1 stage 8).

An exact re-upload (the same bytes) is caught at ingest (`app.documents.service`). This catches the
same invoice in another form, such as the emailed PDF and a phone photo of it: once a document
finishes the pipeline (`processed` or `needs_review`), its invoice is compared with the user's
other finished invoices. Two invoices are the same when they have the same merchant and

- the same invoice number (compared as `normalise_ref` writes it: `INV-1042` = `inv 1042`), or
- the same date, the same currency, and totals within 1% of each other, unless both show an invoice
  number and the numbers differ (two purchases of the same price on one day).

Of a matching pair, the document uploaded later (`documents.seq`) becomes `duplicate`, pointing at
the earlier one (`duplicate_of`). Its invoice is kept but no longer counted, since spending counts
only `processed` and `needs_review` documents; the Overview shows it as a possible duplicate.

An order screenshot or a payment proof is never the original of a real invoice: it is the
duplicate, whichever came first (S-18.1, S-18.2). An invoice that doesn't count (an order
screenshot already replaced by its invoice, `app.documents.screenshots`, or a payment proof linked
to the invoice it paid, `app.documents.payments`, or a booking's document that another one of
the booking stands for, `app.documents.bookings`) is never compared. A refund is compared only with
refunds (S-22.2): a credit note often prints the number of the invoice it refunds.

A pair is never marked when the user said they aren't duplicates ("Not a duplicate",
`documents.not_duplicate_of` on either side), or when S-17.3 already decided about them as pages of
one invoice (any `merge_suggestions` row for the pair). Two parts cut from one upload (S-34.11) are
separate bills by triage's reading: they are marked only when they show the same invoice number.

**Not a duplicate** puts the document back in the status it had before (`processed` or
`needs_review`) and remembers the pair.

The check takes a lock per user, so two documents finishing at once can't mark each other.
Running it again changes nothing: a `duplicate` document isn't checked or matched again.
"""

import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import and_, exists, or_, select, text
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.refs import normalise_ref
from app.documents.screenshots import LINKED_KINDS, is_real
from app.documents.states import transition
from app.models import Document, DocumentEvent, DocumentStatus, Invoice, MergeSuggestion
from app.models.invoice import REFUND

log = logging.getLogger(__name__)

S = DocumentStatus

FINISHED = (S.PROCESSED.value, S.NEEDS_REVIEW.value)
TOTAL_TOLERANCE = Decimal("0.01")  # ±1%


class NotADuplicate(Exception):
    """The invoice's document isn't a near-duplicate."""


@dataclass(frozen=True)
class Match:
    duplicate: Document
    original: Document
    reason: str  # "invoice_no" or "date_total"


def totals_close(a: Decimal | None, b: Decimal | None) -> bool:
    """Both totals known and within 1% of the larger."""
    if a is None or b is None:
        return False
    return abs(a - b) <= TOTAL_TOLERANCE * max(abs(a), abs(b))


def same_invoice(a: Invoice, b: Invoice) -> str | None:
    """Why `a` and `b` are the same invoice ("invoice_no" or "date_total"), or None."""
    if a.merchant_id is None or a.merchant_id != b.merchant_id:
        return None
    if (a.doc_kind == REFUND) != (b.doc_kind == REFUND):
        return None  # a credit note may print the number of the invoice it refunds
    ref_a, ref_b = normalise_ref(a.invoice_no), normalise_ref(b.invoice_no)
    if ref_a is not None and ref_b is not None:
        return "invoice_no" if ref_a == ref_b else None
    if (
        a.date is not None
        and a.date == b.date
        and a.currency == b.currency
        and totals_close(a.grand_total, b.grand_total)
    ):
        return "date_total"
    return None


def _user_lock(db: Session, user_id: uuid.UUID) -> None:
    """One duplicate decision per user at a time. Released at commit or rollback."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"duplicates:{user_id}"},
    )


def _excluded(db: Session, a: Document, b: Document) -> bool:
    """The user said they aren't duplicates, or they were judged as pages of one invoice."""
    if b.id in (a.not_duplicate_of or []) or a.id in (b.not_duplicate_of or []):
        return True
    return bool(
        db.scalar(
            select(
                exists().where(
                    or_(
                        and_(MergeSuggestion.first_id == a.id, MergeSuggestion.second_id == b.id),
                        and_(MergeSuggestion.first_id == b.id, MergeSuggestion.second_id == a.id),
                    )
                )
            )
        )
    )


def _siblings(a: Document, b: Document) -> bool:
    """Both are parts cut from the same upload (S-34.11)."""
    return a.split_from is not None and a.split_from == b.split_from


def _screenshot_of(a: Invoice, b: Invoice) -> bool:
    """`a` is an order screenshot or a payment proof and `b` a real invoice: `a` is the duplicate,
    whichever came first."""
    return a.doc_kind in LINKED_KINDS and is_real(b)


def find_matches(db: Session, document: Document) -> list[Match]:
    """The pairs `document` makes with the user's other finished invoices, each with its later
    document as the duplicate. Changes nothing."""
    if document.status not in FINISHED:
        return []
    invoice = db.scalar(select(Invoice).where(Invoice.document_id == document.id))
    if invoice is None or invoice.merchant_id is None or not invoice.counts_in_totals:
        return []
    rows = db.execute(
        select(Invoice, Document)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(
            Invoice.user_id == document.user_id,
            Invoice.merchant_id == invoice.merchant_id,
            Invoice.counts_in_totals.is_(True),
            Document.id != document.id,
            Document.status.in_(FINISHED),
        )
        .order_by(Document.seq)
    ).all()
    matches = []
    for other_invoice, other in rows:
        reason = same_invoice(invoice, other_invoice)
        if reason is None or _excluded(db, document, other):
            continue
        if _siblings(document, other) and reason != "invoice_no":
            continue
        if _screenshot_of(invoice, other_invoice):
            matches.append(Match(duplicate=document, original=other, reason=reason))
        elif _screenshot_of(other_invoice, invoice):
            matches.append(Match(duplicate=other, original=document, reason=reason))
        elif other.seq < document.seq:
            matches.append(Match(duplicate=document, original=other, reason=reason))
        else:
            matches.append(Match(duplicate=other, original=document, reason=reason))
    return matches


def mark(db: Session, match: Match) -> None:
    """Make `match.duplicate` a duplicate of `match.original`. The caller commits."""
    transition(
        db,
        match.duplicate,
        S.DUPLICATE,
        {
            "stage": "enrich",
            "check": "near_duplicate",
            "reason": match.reason,
            "duplicate_of": str(match.original.id),
        },
    )
    match.duplicate.duplicate_of = match.original.id
    db.flush()
    log.info(
        "document %s is a near-duplicate of %s (%s)",
        match.duplicate.id,
        match.original.id,
        match.reason,
    )


def check_document(user_id: uuid.UUID, document_id: uuid.UUID) -> list[uuid.UUID]:
    """Mark `document_id` (if it's the later one) or the later invoices it matches as duplicates.
    Returns the documents marked. Called by the pipeline when a document finishes."""
    with user_session(user_id) as db:
        _user_lock(db, user_id)
        document = db.get(Document, document_id)
        if document is None:
            return []
        matches = find_matches(db, document)
        later_self = [m for m in matches if m.duplicate.id == document.id]
        if later_self:
            # A duplicate of the earliest match; the others are matched against that one already.
            mark(db, later_self[0])
            marked = [document.id]
        else:
            # The earliest of its matches: every later one is a duplicate of it.
            for match in matches:
                mark(db, match)
            marked = [m.duplicate.id for m in matches]
        if marked:
            from app.matching.engine import refresh_links  # it imports the pipeline

            # A copy competed for the payment of the invoice it copies: match again without it.
            refresh_links(db, user_id)
        db.commit()
        return marked


def _status_before(db: Session, document: Document) -> str | None:
    """The status the document had before it became `duplicate`."""
    return db.scalar(
        select(DocumentEvent.from_status)
        .where(
            DocumentEvent.document_id == document.id,
            DocumentEvent.to_status == S.DUPLICATE.value,
        )
        .order_by(DocumentEvent.at.desc())
        .limit(1)
    )


def not_a_duplicate(db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID) -> None:
    """The user says this invoice is no duplicate: its document goes back to the status it had,
    and the pair is never marked again. Raises `LookupError` or `NotADuplicate`. The caller
    commits."""
    invoice = db.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.user_id == user_id))
    if invoice is None:
        raise LookupError(f"invoice {invoice_id} not found")
    document = db.scalars(
        select(Document)
        .where(Document.id == invoice.document_id, Document.user_id == user_id)
        .with_for_update()
    ).one()
    if document.status != S.DUPLICATE:
        raise NotADuplicate(document.status)
    before = _status_before(db, document)
    if before not in FINISHED:  # a near-duplicate always came from one of these
        passed = (invoice.validation or {}).get("passed", True)
        before = S.PROCESSED.value if passed else S.NEEDS_REVIEW.value
    original = document.duplicate_of
    if original is not None and original not in (document.not_duplicate_of or []):
        document.not_duplicate_of = [*(document.not_duplicate_of or []), original]
    document.duplicate_of = None
    transition(
        db,
        document,
        S(before),
        {"action": "not_a_duplicate", "original": str(original) if original else None},
    )
    db.flush()
    log.info("document %s marked as not a duplicate", document.id)

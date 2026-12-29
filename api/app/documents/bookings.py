"""One booking counted once, and refunds linked to what they refund (S-22.2, architecture §11).

**Bookings.** A booking often arrives as several documents: a booking site's invoice (MakeMyTrip,
Booking.com) and the airline's e-ticket or the hotel's confirmation. They share a booking
reference or PNR (`invoices.booking_refs`, filled at save from the travel category fields). Once a
document finishes the pipeline (`processed` or `needs_review`), the user's finished invoices that
share a reference with it, directly or through another one, are one booking. The one with the
fuller breakdown counts (`breakdown`: the most lines and breakdown fields; on a tie the earliest
uploaded); the others stop counting (`counts_in_totals = false`) and point at it
(`linked_invoice_id`). Their documents keep their status. The whole booking is decided again each
time, so a later, fuller document takes over and running it again changes nothing.

Order screenshots, payment proofs and refunds are never part of a booking: they have their own
steps (`app.documents.screenshots`, `app.documents.payments`, and refunds below).

**Refunds.** A refund (`doc_kind = refund`, stored negative by `app.pipeline.save`) keeps counting,
so it reduces spending. It is linked to the purchase it refunds (`linked_invoice_id`) when one is
found among the user's finished invoices: one sharing a booking reference or the same order
number; a booking's document that doesn't count stands for the one that does. Of several, the one
whose number the credit note prints as its original invoice (read from the document's text layer,
S-34.34), then the latest on or before the refund's date, then the earliest uploaded. Every refund
is linked again whenever a booking or an invoice changes, so a refund that arrived before its
purchase is linked when the purchase arrives, and follows its booking to the document that counts.

This runs after the payment-proof step and before the near-duplicate check
(`app.documents.duplicates`), with the same lock per user. Deleting a document decides its
bookings again without it (`regroup_for_deleted`).
"""

import datetime as dt
import logging
import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.refs import normalise_ref
from app.documents.screenshots import FINISHED, ORDER_SCREENSHOT, PAYMENT_PROOF, user_lock
from app.models import Document, DocumentPage, Invoice, LineItem
from app.models.invoice import REFUND

log = logging.getLogger(__name__)

# Kinds that are never part of a booking, and never the purchase a refund refunds.
NOT_BOOKING = frozenset({ORDER_SCREENSHOT, PAYMENT_PROOF, REFUND})
# Travel category fields that show how much of the price a document breaks down.
BREAKDOWN_FIELDS = ("base_fare", "taxes_and_fees", "tax_breakdown", "add_ons")
# "Original Invoice Number: AMD2-7368" on a credit note: a PostgreSQL pattern, capturing the number.
ORIGINAL_INVOICE = r"(?i)original\s+invoice\s+(?:number|no)\M[.\s]*:?\s*([^\s:]+)"


@dataclass
class Row:
    invoice: Invoice
    seq: int
    lines: int
    # A refund's printed original invoice number, as `normalise_ref` writes it.
    refunds: str | None = None


def is_member(invoice: Invoice) -> bool:
    """An invoice that can be one of a booking's documents."""
    return invoice.doc_kind not in NOT_BOOKING and bool(invoice.booking_refs)


def breakdown(row: Row) -> int:
    """How fully the invoice breaks its price down: its lines, plus each of subtotal, tax total
    and the travel breakdown fields it has."""
    invoice = row.invoice
    fields = (invoice.extras or {}).get("category_fields") or {}
    filled = sum(1 for value in (invoice.subtotal, invoice.tax_total) if value is not None)
    filled += sum(1 for name in BREAKDOWN_FIELDS if fields.get(name) not in (None, [], {}))
    return row.lines + filled


def _rows(db: Session, user_id: uuid.UUID, exclude: Collection[uuid.UUID] = ()) -> list[Row]:
    """The user's finished invoices that a booking or a refund link can involve (those with a
    booking reference or an order number, and every refund), in upload order, with their line
    counts. Documents in `exclude` are left out."""
    lines = (
        select(LineItem.invoice_id, func.count().label("n"))
        .where(LineItem.user_id == user_id)
        .group_by(LineItem.invoice_id)
        .subquery()
    )
    query = (
        select(Invoice, Document.seq, func.coalesce(lines.c.n, 0))
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(lines, lines.c.invoice_id == Invoice.id)
        .where(
            Invoice.user_id == user_id,
            Document.status.in_(FINISHED),
            or_(
                func.cardinality(Invoice.booking_refs) > 0,
                Invoice.order_no.is_not(None),
                Invoice.doc_kind == REFUND,
            ),
        )
        .order_by(Document.seq)
    )
    if exclude:
        query = query.where(Document.id.not_in(exclude))
    originals = _printed_originals(db, user_id)
    return [
        Row(invoice, seq, n, originals.get(invoice.document_id))
        for invoice, seq, n in db.execute(query).all()
    ]


def _printed_originals(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """The original invoice number each of the user's refunds prints, by document. A photo or a
    scan has no text layer, so it has none."""
    number = func.substring(DocumentPage.text, ORIGINAL_INVOICE)
    query = (
        select(DocumentPage.document_id, number)
        .join(Invoice, Invoice.document_id == DocumentPage.document_id)
        .where(
            DocumentPage.user_id == user_id,
            Invoice.user_id == user_id,
            Invoice.doc_kind == REFUND,
            number.is_not(None),
        )
        .order_by(DocumentPage.document_id, DocumentPage.page_no)
    )
    originals: dict[uuid.UUID, str] = {}
    for document_id, printed in db.execute(query).all():
        ref = normalise_ref(printed)
        if ref is not None:
            originals.setdefault(document_id, ref)
    return originals


def booking_of(seed: Invoice, rows: Sequence[Row]) -> list[Row]:
    """The members among `rows` that share a reference with `seed`, directly or through each
    other, `seed`'s own row included; in upload order."""
    members = [row for row in rows if is_member(row.invoice)]
    refs = set(seed.booking_refs or [])
    group: dict[uuid.UUID, Row] = {}
    grew = True
    while grew:
        grew = False
        for row in members:
            if row.invoice.id not in group and refs & set(row.invoice.booking_refs):
                group[row.invoice.id] = row
                refs |= set(row.invoice.booking_refs)
                grew = True
    return sorted(group.values(), key=lambda row: row.seq)


def settle(group: Sequence[Row]) -> Invoice | None:
    """The document of the booking that counts, and every other one linked to it. Returns the
    one that counts. The caller commits."""
    if not group:
        return None
    best = max(group, key=lambda row: (breakdown(row), -row.seq)).invoice
    for row in group:
        invoice = row.invoice
        counts, linked = (True, None) if invoice is best else (False, best.id)
        if invoice.counts_in_totals != counts or invoice.linked_invoice_id != linked:
            invoice.counts_in_totals, invoice.linked_invoice_id = counts, linked
            if not counts:
                log.info("invoice %s is the same booking as invoice %s", invoice.id, best.id)
    return best


def _refunded(refund: Invoice, candidate: Invoice) -> bool:
    """Whether `candidate` is a purchase `refund` could refund: it shares a booking reference,
    or has the same order number."""
    if candidate.id == refund.id or candidate.doc_kind in NOT_BOOKING:
        return False
    if set(refund.booking_refs or []) & set(candidate.booking_refs or []):
        return True
    order = normalise_ref(refund.order_no)
    return order is not None and order == normalise_ref(candidate.order_no)


def original_of(refund: Invoice, rows: Sequence[Row], printed: str | None = None) -> Invoice | None:
    """The purchase `refund` refunds, or None: the one numbered `printed` first. A booking's
    document that doesn't count stands for the one that does."""
    by_id = {row.invoice.id: row for row in rows}
    candidates: dict[uuid.UUID, Row] = {}
    named: set[uuid.UUID] = set()
    for row in rows:
        if not _refunded(refund, row.invoice):
            continue
        target: Row | None = row
        if not row.invoice.counts_in_totals:
            linked = row.invoice.linked_invoice_id
            target = by_id.get(linked) if linked is not None else None
        if target is not None and target.invoice.counts_in_totals:
            candidates[target.invoice.id] = target
            if printed is not None and normalise_ref(row.invoice.invoice_no) == printed:
                named.add(target.invoice.id)
    if not candidates:
        return None
    on = refund.date or dt.date.max

    def rank(row: Row) -> tuple[bool, bool, int, int]:
        day = row.invoice.date
        before = day is not None and day <= on
        days = (on - day).days if before and day else 0
        return (row.invoice.id not in named, not before, days, row.seq)

    return min(candidates.values(), key=rank).invoice


def relink_refunds(rows: Iterable[Row]) -> list[uuid.UUID]:
    """Link every refund among `rows` to the purchase it refunds (or to none). Returns the
    refunds whose link changed. The caller commits."""
    rows = list(rows)
    changed: list[uuid.UUID] = []
    for row in rows:
        refund = row.invoice
        if refund.doc_kind != REFUND:
            continue
        original = original_of(refund, rows, row.refunds)
        target = original.id if original is not None else None
        if refund.linked_invoice_id != target or not refund.counts_in_totals:
            refund.linked_invoice_id = target
            refund.counts_in_totals = True
            changed.append(refund.id)
            if target is not None:
                log.info("refund %s linked to invoice %s", refund.id, target)
    return changed


def link_bookings(user_id: uuid.UUID, document_id: uuid.UUID) -> list[uuid.UUID]:
    """Decide the booking of the finished document's invoice, then link every refund again.
    Returns the invoices that stopped counting as part of a booking. Called by the pipeline when
    a document finishes."""
    with user_session(user_id) as db:
        user_lock(db, user_id)
        document = db.get(Document, document_id)
        if document is None or document.status not in FINISHED:
            return []
        invoice = db.scalar(select(Invoice).where(Invoice.document_id == document.id))
        if invoice is None:
            return []
        rows = _rows(db, user_id)
        excluded: list[uuid.UUID] = []
        if is_member(invoice):
            group = booking_of(invoice, rows)
            settle(group)
            excluded = [row.invoice.id for row in group if not row.invoice.counts_in_totals]
        relink_refunds(rows)
        db.commit()
        return excluded


def regroup_for_deleted(db: Session, user_id: uuid.UUID, document_ids: list[uuid.UUID]) -> None:
    """The documents are being deleted: the bookings their invoices were part of are decided
    again without them, and refunds linked to them are linked again. The caller deletes the
    documents and commits."""
    deleted = set(
        db.scalars(
            select(Invoice.id).where(
                Invoice.user_id == user_id, Invoice.document_id.in_(document_ids)
            )
        )
    )
    if not deleted:
        return
    rows = _rows(db, user_id, exclude=document_ids)
    seeds = [
        row.invoice
        for row in rows
        if is_member(row.invoice) and row.invoice.linked_invoice_id in deleted
    ]
    settled: set[uuid.UUID] = set()
    for seed in seeds:
        if seed.id in settled:
            continue
        group = booking_of(seed, rows)
        settle(group)
        settled |= {row.invoice.id for row in group}
    relink_refunds(rows)
    db.flush()

"""Editing a saved invoice from its detail page (S-8.2, architecture §4.1, §6.3).

`apply_edit` takes the whole form (header fields and every line item, in order), compares it with
the saved rows, and for every value that changed writes a `corrections` row (field path, old, new):

    grand_total                      a header field
    merchant                         the merchant's printed name
    line_items/2/qty                 one cell of a line, by its position before the edit (0-based)
    line_items/3                     a line added (old is null) or deleted (new is null)

Paths use the extraction's names (`description`, not the `description_raw` column), so later
improvements (S-11.5) can match them to the schema. Then it runs the validators again, marks the
invoice `reviewed` and moves the document to `processed` when they pass, or `needs_review` when
they don't. Saving the same form twice writes no new corrections. Added lines, and lines whose
description changed, are categorised again (S-13.2).

Values are document content: never log them, only field paths.
"""

import datetime as dt
import logging
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.categorise.nature import refresh_invoice_natures
from app.categorise.service import categorise_lines, normalise
from app.documents.states import transition
from app.fx.convert import apply_fx
from app.models import Correction, Document, DocumentStatus, Invoice, LineItem, Merchant
from app.models.invoice import REVIEW_REVIEWED
from app.pipeline.save import find_or_create_merchant
from app.pipeline.validate import revalidate

log = logging.getLogger(__name__)

S = DocumentStatus

# A user can edit an invoice once the pipeline has finished with it.
EDITABLE: frozenset[str] = frozenset({S.PROCESSED.value, S.NEEDS_REVIEW.value})

Money = Annotated[Decimal, Field(max_digits=14, decimal_places=2)]
Fine = Annotated[Decimal, Field(max_digits=16, decimal_places=4)]
Rate = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
PaymentMethod = Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]

MAX_LINES = 500


class NotEditable(Exception):
    """The invoice's document is still being processed, or stopped."""


class BadEdit(ValueError):
    """The form refers to line items that aren't this invoice's."""


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and not value.strip():
        return None
    return value


class LineEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID | None = None  # an existing line; none for a line the user added
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    qty: Fine | None = None
    unit: ShortText | None = None
    unit_price: Fine | None = None
    line_total: Money | None = None
    tax_rate: Rate | None = None
    tax_amount: Money | None = None
    hsn_code: Annotated[str, StringConstraints(pattern=r"^[0-9]{4,8}$")] | None = None

    _blank = field_validator(
        "qty",
        "unit",
        "unit_price",
        "line_total",
        "tax_rate",
        "tax_amount",
        "hsn_code",
        mode="before",
    )(_blank_to_none)


class InvoiceEdit(BaseModel):
    """The detail form: every editable field and every line item, in printed order."""

    model_config = ConfigDict(extra="forbid")

    merchant: Annotated[str, StringConstraints(strip_whitespace=True, max_length=255)] | None = None
    invoice_no: ShortText | None = None
    order_no: ShortText | None = None
    date: dt.date | None = None
    country: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{2}$")] | None = None
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Za-z]{3}$")] | None = None
    subtotal: Money | None = None
    tax_total: Money | None = None
    discount: Money | None = None
    shipping: Money | None = None
    grand_total: Money | None = None
    payment_method: PaymentMethod | None = None
    card_last4: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}$")] | None = None
    line_items: list[LineEdit] = Field(default_factory=list, max_length=MAX_LINES)

    _blank = field_validator(
        "merchant",
        "invoice_no",
        "order_no",
        "date",
        "country",
        "currency",
        "subtotal",
        "tax_total",
        "discount",
        "shipping",
        "grand_total",
        "payment_method",
        "card_last4",
        mode="before",
    )(_blank_to_none)

    @field_validator("country", "currency")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return value.upper() if value is not None else None


# Header fields copied straight to their column.
HEADER_FIELDS = (
    "invoice_no",
    "order_no",
    "date",
    "country",
    "currency",
    "subtotal",
    "tax_total",
    "discount",
    "shipping",
    "grand_total",
    "payment_method",
    "card_last4",
)
# Header fields that decide which transaction paid the invoice (S-28.1, `app.matching`).
MATCH_FIELDS = frozenset(
    {"date", "currency", "grand_total", "payment_method", "card_last4", "merchant"}
)
# Line fields: form name → column.
LINE_FIELDS = {
    "description": "description_raw",
    "qty": "qty",
    "unit": "unit",
    "unit_price": "unit_price",
    "line_total": "line_total",
    "tax_rate": "tax_rate",
    "tax_amount": "tax_amount",
    "hsn_code": "hsn_code",
}


def json_value(value: Any) -> Any:
    """A value as stored in `corrections`: amounts as exact strings, dates as ISO."""
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dt.date):
        return value.isoformat()
    return value


def _same(old: Any, new: Any) -> bool:
    if old is None or new is None:
        return old is None and new is None
    if isinstance(old, Decimal) or isinstance(new, Decimal):
        return Decimal(old) == Decimal(new)
    return bool(old == new)


def _line_json(line: LineItem | LineEdit) -> dict[str, Any]:
    if isinstance(line, LineItem):
        values = {name: getattr(line, column) for name, column in LINE_FIELDS.items()}
    else:
        values = {name: getattr(line, name) for name in LINE_FIELDS}
    return {name: json_value(value) for name, value in values.items()}


class _Corrections:
    def __init__(self, invoice: Invoice) -> None:
        self.invoice = invoice
        self.rows: list[Correction] = []

    def add(self, path: str, old: Any, new: Any) -> None:
        self.rows.append(
            Correction(
                user_id=self.invoice.user_id,
                invoice_id=self.invoice.id,
                field_path=path,
                old_value=old,
                new_value=new,
            )
        )


def _edit_header(db: Session, invoice: Invoice, edit: InvoiceEdit, out: _Corrections) -> None:
    for name in HEADER_FIELDS:
        old, new = getattr(invoice, name), getattr(edit, name)
        if not _same(old, new):
            out.add(name, json_value(old), json_value(new))
            setattr(invoice, name, new)

    merchant = db.get(Merchant, invoice.merchant_id) if invoice.merchant_id else None
    old_name = merchant.name if merchant else None
    if (old_name or None) != edit.merchant:
        out.add("merchant", old_name, edit.merchant)
        invoice.merchant_id = (
            find_or_create_merchant(db, edit.merchant, invoice.country, None)
            if edit.merchant
            else None
        )


def _edit_lines(
    db: Session, invoice: Invoice, edit: InvoiceEdit, out: _Corrections
) -> list[LineItem]:
    """Apply the form's lines; returns the lines added or renamed, which need a category."""
    saved = list(
        db.scalars(
            select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.line_no)
        )
    )
    position = {line.id: i for i, line in enumerate(saved)}
    by_id = {line.id: line for line in saved}
    wanted = [line.id for line in edit.line_items if line.id is not None]
    if len(wanted) != len(set(wanted)):
        raise BadEdit("A line item appears twice.")
    if any(line_id not in by_id for line_id in wanted):
        raise BadEdit("A line item isn't on this invoice.")

    kept = set(wanted)
    for line in saved:
        if line.id not in kept:
            out.add(f"line_items/{position[line.id]}", _line_json(line), None)
            db.delete(line)

    # Move kept lines out of the way first, so renumbering never clashes on (invoice, line_no).
    offset = len(saved) + len(edit.line_items) + 1
    for line_id in wanted:
        by_id[line_id].line_no += offset
    db.flush()

    to_categorise: list[LineItem] = []
    for new_position, form in enumerate(edit.line_items):
        line_no = new_position + 1
        if form.id is None:
            out.add(f"line_items/{new_position}", None, _line_json(form))
            added = LineItem(
                user_id=invoice.user_id,
                invoice_id=invoice.id,
                line_no=line_no,
                **{column: getattr(form, name) for name, column in LINE_FIELDS.items()},
            )
            db.add(added)
            to_categorise.append(added)
            continue
        line = by_id[form.id]
        line.line_no = line_no
        renamed = normalise(line.description_raw) != normalise(form.description)
        for name, column in LINE_FIELDS.items():
            old, new = getattr(line, column), getattr(form, name)
            if not _same(old, new):
                out.add(f"line_items/{position[line.id]}/{name}", json_value(old), json_value(new))
                setattr(line, column, new)
        if renamed:  # a different item now: categorise it again (S-13.2) and find its product
            line.category_id = None
            line.category_source = None
            line.product_id = None  # S-19.1: matched in the background task
            line.pack_size = None
            line.pack_unit = None
            to_categorise.append(line)
    db.flush()
    return to_categorise


@dataclass(frozen=True)
class EditResult:
    corrections: int  # corrections written
    uncategorised: bool  # an added or renamed item still needs the AI pass (S-13.2)
    unmatched: bool = False  # an added or renamed item needs a product (S-19.1)


def apply_edit(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, edit: InvoiceEdit
) -> EditResult:
    """Save the form to the invoice, record its corrections, validate again and set the status.
    Raises `LookupError` (not the user's invoice), `NotEditable` or `BadEdit`. The caller
    commits."""
    invoice = db.scalars(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
        .with_for_update()
    ).one_or_none()
    if invoice is None:
        raise LookupError(f"invoice {invoice_id} not found")
    document = db.scalars(
        select(Document).where(Document.id == invoice.document_id, Document.user_id == user_id)
    ).one()
    if document.status not in EDITABLE:
        raise NotEditable(document.status)

    out = _Corrections(invoice)
    _edit_header(db, invoice, edit, out)
    changed_items = _edit_lines(db, invoice, edit, out)
    # Added and renamed items: overrides, rules and the cache now; the AI pass is queued by the
    # caller after the commit (S-13.2). Other items keep their category, even none.
    categorised = categorise_lines(db, user_id, changed_items, use_ai=False)
    db.add_all(out.rows)
    apply_fx(db, invoice, document.created_at)
    refresh_invoice_natures(db, user_id, invoice.id)  # S-13.3: amounts, rate or categories moved

    result = revalidate(db, document, invoice)
    invoice.review_status = REVIEW_REVIEWED
    invoice.reviewed_at = dt.datetime.now(dt.UTC)
    failed = sorted(result["fields"])
    target = S.PROCESSED if result["passed"] else S.NEEDS_REVIEW
    if document.status != target.value:
        transition(db, document, target, {"stage": "review", "fields": failed})
    db.flush()
    if any(row.field_path in MATCH_FIELDS for row in out.rows):
        from app.matching.engine import refresh_links  # it imports the pipeline

        refresh_links(db, user_id)  # another amount, date or merchant: another payment
    log.info(
        "invoice %s edited: %d corrections at %s; %s",
        invoice.id,
        len(out.rows),
        sorted({row.field_path for row in out.rows}),
        "passed" if result["passed"] else f"needs review on {failed}",
    )
    return EditResult(len(out.rows), categorised.uncategorised > 0, bool(changed_items))

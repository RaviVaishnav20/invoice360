"""The invoices API (S-8.1).

    GET /invoices          list with filters, text search, sorting and pagination
    GET /invoices/facets   the merchants, countries and categories found in the user's invoices
    GET /invoices/{id}     one invoice with its line items, extras and validation (S-8.2)
    PUT /invoices/{id}     save the detail form: corrections, validators again, status (S-8.2)
    POST /invoices/{id}/approve     accept a needs_review invoice as it is (S-8.3)
    POST /invoices/{id}/reprocess   admins: read it again with a chosen provider (S-8.3)
    PUT /invoices/{id}/lines/{line_id}/category   recategorise one item; remembered (S-13.2)

Every query runs in the request's session, scoped to the signed-in user, so row-level security
limits it to their invoices; the explicit `user_id` filters are a second layer.

An invoice's status is its document's status (`processed` or `needs_review` once saved), and its
source is the document's `source_channel`. Its category is `extras.category`, written by the save
stage. Totals come in the original currency, in AED (S-12.2), and in the user's display currency
(S-12.3, worked out when read, never stored).
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, String, and_, func, or_, select
from sqlalchemy.orm import Session

from app.auth.deps import AdminUser, CurrentUser, UserDB
from app.categorise.nature import refresh_invoice_natures
from app.categorise.service import category_labels, set_line_category
from app.categorise.tasks import queue_categorise
from app.config import Provider
from app.fx.convert import DisplayConverter, conversion_date
from app.invoices.editing import EDITABLE, BadEdit, InvoiceEdit, NotEditable, apply_edit
from app.invoices.review import NotInReview, approve, reprocess
from app.models import Category, Correction, Document, DocumentStatus, Invoice, LineItem, Merchant
from app.registry import improve

router = APIRouter(prefix="/invoices", tags=["invoices"], responses={401: {}})

SortKey = Literal["date", "merchant", "country", "category", "total", "status", "source"]

# Sorting by a nullable column puts empty values last in both directions, then the newest saved.
CATEGORY = Invoice.extras["category"].astext
_SORT_COLUMNS: dict[str, Any] = {
    "date": Invoice.date,
    "merchant": func.lower(Merchant.name),
    "country": Invoice.country,
    "category": CATEGORY,
    "total": Invoice.grand_total_aed,  # mixed currencies compare only in AED
    "status": Document.status,
    "source": Document.source_channel,
}


# --- Schemas ---


class InvoiceRow(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    date: dt.date | None
    merchant_id: uuid.UUID | None
    merchant: str | None
    country: str | None
    category: str | None
    currency: str | None
    grand_total: Decimal | None
    grand_total_aed: Decimal | None
    # The total in the user's display currency, for display only (S-12.3); None without a rate.
    grand_total_display: Decimal | None = None
    status: DocumentStatus
    source: str
    invoice_no: str | None


class InvoiceList(BaseModel):
    items: list[InvoiceRow]
    display_currency: str
    total: int
    limit: int
    offset: int
    # Across all the user's invoices, whatever the filters: drives the badge.
    needs_review_count: int


class MerchantFacet(BaseModel):
    id: uuid.UUID
    name: str


class InvoiceFacets(BaseModel):
    merchants: list[MerchantFacet]
    countries: list[str]
    categories: list[str]


class LineItemOut(BaseModel):
    id: uuid.UUID
    line_no: int
    description: str
    qty: Decimal | None
    unit: str | None
    unit_price: Decimal | None
    line_total: Decimal | None
    tax_rate: Decimal | None
    tax_amount: Decimal | None
    hsn_code: str | None
    extras: dict[str, Any]
    # The item's spending category (S-13.2): its id, "Parent > Child" label, and how it was
    # chosen (override, rule, cache, ai, user). All None while uncategorised.
    category_id: uuid.UUID | None
    category: str | None
    category_source: str | None
    # durable, consumable, dining, service, travel or fee (S-13.3); None while uncategorised.
    purchase_nature: str | None


class LineCategory(BaseModel):
    """The category picked for one item; null clears it."""

    category_id: uuid.UUID | None


class InvoiceDetail(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    status: DocumentStatus
    source: str
    review_status: str
    reviewed_at: dt.datetime | None
    doc_kind: str | None
    merchant: str | None
    invoice_no: str | None
    order_no: str | None
    date: dt.date | None
    country: str | None
    currency: str | None
    subtotal: Decimal | None
    tax_total: Decimal | None
    discount: Decimal | None
    shipping: Decimal | None
    grand_total: Decimal | None
    # AED per 1 unit of `currency` on the invoice date, and the total in AED (S-12.2).
    fx_rate: Decimal | None
    grand_total_aed: Decimal | None
    # The user's display currency and the total in it, for display only (S-12.3).
    display_currency: str
    grand_total_display: Decimal | None
    payment_method: str | None
    card_last4: str | None
    extras: dict[str, Any]
    line_items: list[LineItemOut]
    # The validators' results: {"passed", "checks": {name: status}, "fields": {path: [problem]}}.
    validation: dict[str, Any] | None
    corrections_count: int


NOT_FOUND = "Invoice not found."
NOT_EDITABLE = "This invoice can't be edited while its document is being processed."
NOT_IN_REVIEW = "This invoice isn't waiting for review."
LINE_NOT_FOUND = "Line item not found."
CATEGORY_NOT_FOUND = "Category not found."


class ReprocessRequest(BaseModel):
    provider: Provider


# --- Queries ---


def _base(user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    return (
        select(
            Invoice.id,
            Invoice.document_id,
            Invoice.date,
            Invoice.merchant_id,
            Merchant.name.label("merchant"),
            Invoice.country,
            CATEGORY.label("category"),
            Invoice.currency,
            Invoice.grand_total,
            Invoice.grand_total_aed,
            Document.status,
            Document.source_channel.label("source"),
            Invoice.invoice_no,
            Document.created_at.label("uploaded_at"),
        )
        .select_from(Invoice)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(Invoice.user_id == user_id)
    )


def _like(text: str) -> str:
    """`text` as an ILIKE pattern matching it anywhere, with its own wildcards taken literally."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _search(q: str) -> ColumnElement[bool]:
    pattern = _like(q)
    return or_(
        Merchant.name.ilike(pattern, escape="\\"),
        Invoice.invoice_no.ilike(pattern, escape="\\"),
        Invoice.order_no.ilike(pattern, escape="\\"),
    )


def needs_review_count(db: Session, user_id: uuid.UUID) -> int:
    query = (
        select(func.count())
        .select_from(Invoice)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .where(Invoice.user_id == user_id, Document.status == DocumentStatus.NEEDS_REVIEW.value)
    )
    return db.scalar(query) or 0


# --- Routes ---


@router.get("", response_model=InvoiceList)
def list_invoices(
    user: CurrentUser,
    db: UserDB,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    merchant_id: Annotated[list[uuid.UUID] | None, Query()] = None,
    country: Annotated[list[str] | None, Query()] = None,
    category: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    sort: SortKey = "date",
    order: Literal["asc", "desc"] = "desc",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvoiceList:
    """Filters combine with AND; a filter given more than once matches any of its values.
    `q` searches merchant name, invoice number and order number, ignoring case."""
    query = _base(user.id)
    if date_from is not None:
        query = query.where(Invoice.date >= date_from)
    if date_to is not None:
        query = query.where(Invoice.date <= date_to)
    if merchant_id:
        query = query.where(Invoice.merchant_id.in_(merchant_id))
    if country:
        query = query.where(Invoice.country.in_([c.upper() for c in country]))
    if category:
        query = query.where(CATEGORY.in_(category))
    if status:
        query = query.where(Document.status.in_([s.value for s in status]))
    if q and q.strip():
        query = query.where(_search(q.strip()))

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    column = _SORT_COLUMNS[sort]
    ordered = column.asc().nulls_last() if order == "asc" else column.desc().nulls_last()
    rows = db.execute(
        query.order_by(ordered, Invoice.created_at.desc(), Invoice.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    display = DisplayConverter(db, user.display_currency)
    items = []
    for row in rows:
        item = InvoiceRow.model_validate(row, from_attributes=True)
        item.grand_total_display = display.total(
            row.grand_total,
            row.currency,
            row.grand_total_aed,
            conversion_date(row.date, row.uploaded_at),
        )
        items.append(item)
    return InvoiceList(
        items=items,
        display_currency=display.currency,
        total=total,
        limit=limit,
        offset=offset,
        needs_review_count=needs_review_count(db, user.id),
    )


@router.get("/facets", response_model=InvoiceFacets)
def invoice_facets(user: CurrentUser, db: UserDB) -> InvoiceFacets:
    """Values for the filter menus, taken from the user's own invoices only."""
    mine = Invoice.user_id == user.id
    merchants = db.execute(
        select(Merchant.id, Merchant.name)
        .where(Merchant.id.in_(select(Invoice.merchant_id).where(mine)))
        .order_by(func.lower(Merchant.name), Merchant.id)
    ).all()
    countries = db.scalars(
        select(Invoice.country)
        .distinct()
        .where(mine, Invoice.country.is_not(None))
        .order_by(Invoice.country)
    ).all()
    category = CATEGORY.cast(String)
    categories = db.scalars(
        select(category).distinct().where(mine, category.is_not(None)).order_by(category)
    ).all()
    return InvoiceFacets(
        merchants=[MerchantFacet(id=m.id, name=m.name) for m in merchants],
        countries=list(countries),
        categories=list(categories),
    )


def invoice_detail(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, display_currency: str = "AED"
) -> InvoiceDetail:
    row = db.execute(
        select(
            Invoice, Document.status, Document.source_channel, Merchant.name, Document.created_at
        )
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    invoice, doc_status, source, merchant, uploaded_at = row
    lines = db.scalars(
        select(LineItem)
        .where(LineItem.invoice_id == invoice.id, LineItem.user_id == user_id)
        .order_by(LineItem.line_no)
    ).all()
    labels = category_labels(db, (line.category_id for line in lines))
    corrections = db.scalar(
        select(func.count())
        .select_from(Correction)
        .where(Correction.invoice_id == invoice.id, Correction.user_id == user_id)
    )
    return InvoiceDetail(
        id=invoice.id,
        document_id=invoice.document_id,
        status=doc_status,
        source=source,
        review_status=invoice.review_status,
        reviewed_at=invoice.reviewed_at,
        doc_kind=invoice.doc_kind,
        merchant=merchant,
        invoice_no=invoice.invoice_no,
        order_no=invoice.order_no,
        date=invoice.date,
        country=invoice.country,
        currency=invoice.currency,
        subtotal=invoice.subtotal,
        tax_total=invoice.tax_total,
        discount=invoice.discount,
        shipping=invoice.shipping,
        grand_total=invoice.grand_total,
        fx_rate=invoice.fx_rate,
        grand_total_aed=invoice.grand_total_aed,
        display_currency=display_currency,
        grand_total_display=DisplayConverter(db, display_currency).total(
            invoice.grand_total,
            invoice.currency,
            invoice.grand_total_aed,
            conversion_date(invoice.date, uploaded_at),
        ),
        payment_method=invoice.payment_method,
        card_last4=invoice.card_last4,
        extras=invoice.extras or {},
        line_items=[
            LineItemOut(
                id=line.id,
                line_no=line.line_no,
                description=line.description_raw,
                qty=line.qty,
                unit=line.unit,
                unit_price=line.unit_price,
                line_total=line.line_total,
                tax_rate=line.tax_rate,
                tax_amount=line.tax_amount,
                hsn_code=line.hsn_code,
                extras=line.extras or {},
                category_id=line.category_id,
                category=labels.get(line.category_id) if line.category_id else None,
                category_source=line.category_source if line.category_id else None,
                purchase_nature=line.purchase_nature if line.category_id else None,
            )
            for line in lines
        ],
        validation=invoice.validation,
        corrections_count=corrections or 0,
    )


@router.get("/{invoice_id}", response_model=InvoiceDetail, responses={404: {}})
def get_invoice(invoice_id: uuid.UUID, user: CurrentUser, db: UserDB) -> InvoiceDetail:
    return invoice_detail(db, user.id, invoice_id, user.display_currency)


@router.put("/{invoice_id}", response_model=InvoiceDetail, responses={404: {}, 409: {}, 422: {}})
def save_invoice_edit(
    invoice_id: uuid.UUID, edit: InvoiceEdit, user: CurrentUser, db: UserDB
) -> InvoiceDetail:
    """Save the whole form. Every changed value becomes a correction; the validators run again
    and the document moves to `processed` or `needs_review` to match. The invoice is `reviewed`."""
    try:
        result = apply_edit(db, user.id, invoice_id, edit)
    except LookupError:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND) from None
    except NotEditable:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_EDITABLE) from None
    except BadEdit as error:
        db.rollback()
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from None
    db.commit()
    if result.uncategorised:  # added or renamed items get the AI pass in the background (S-13.2)
        queue_categorise(user.id, invoice_id)
    if result.corrections:  # corrections improve the invoice's type over time (S-11.5)
        improve.queue_check(
            db.scalar(select(Invoice.type_version_id).where(Invoice.id == invoice_id))
        )
    return invoice_detail(db, user.id, invoice_id, user.display_currency)


@router.post("/{invoice_id}/approve", response_model=InvoiceDetail, responses={404: {}, 409: {}})
def approve_invoice(invoice_id: uuid.UUID, user: CurrentUser, db: UserDB) -> InvoiceDetail:
    """Approve as is: the invoice is `reviewed` and its document `processed`; no value changes."""
    try:
        approve(db, user.id, invoice_id)
    except LookupError:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND) from None
    except NotInReview:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_IN_REVIEW) from None
    db.commit()
    return invoice_detail(db, user.id, invoice_id, user.display_currency)


@router.put(
    "/{invoice_id}/lines/{line_id}/category",
    response_model=InvoiceDetail,
    responses={404: {}, 409: {}, 422: {}},
)
def set_category(
    invoice_id: uuid.UUID,
    line_id: uuid.UUID,
    body: LineCategory,
    user: CurrentUser,
    db: UserDB,
) -> InvoiceDetail:
    """Put one item in a category. The choice is also saved as the user's override for the
    item's description, so their later items with it get the same category (S-13.2). It isn't a
    correction of the extraction and doesn't change the review status."""
    row = db.execute(
        select(LineItem, Document.status)
        .join(Invoice, and_(Invoice.id == LineItem.invoice_id, Invoice.user_id == user.id))
        .join(Document, and_(Document.id == Invoice.document_id, Document.user_id == user.id))
        .where(
            LineItem.id == line_id,
            LineItem.invoice_id == invoice_id,
            LineItem.user_id == user.id,
        )
        .with_for_update(of=LineItem)
    ).one_or_none()
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, LINE_NOT_FOUND)
    line, doc_status = row
    if doc_status not in EDITABLE:
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_EDITABLE)
    if body.category_id is not None and db.get(Category, body.category_id) is None:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, CATEGORY_NOT_FOUND)
    set_line_category(db, user.id, line, body.category_id)
    refresh_invoice_natures(db, user.id, invoice_id)
    db.commit()
    return invoice_detail(db, user.id, invoice_id, user.display_currency)


@router.post(
    "/{invoice_id}/reprocess",
    status_code=http.HTTP_202_ACCEPTED,
    responses={403: {}, 404: {}, 409: {}},
)
def reprocess_invoice(
    invoice_id: uuid.UUID, body: ReprocessRequest, user: AdminUser, db: UserDB
) -> None:
    """Admins: run extraction again on `provider`, with no fallback. The document leaves the queue
    and comes back as `processed` or `needs_review`; follow it on `GET /events`."""
    try:
        reprocess(db, user.id, invoice_id, body.provider)
    except LookupError:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND) from None
    except NotInReview:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_IN_REVIEW) from None

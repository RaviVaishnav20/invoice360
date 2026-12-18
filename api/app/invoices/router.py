"""The invoices API (S-8.1).

    GET /invoices          list with filters, text search, sorting and pagination
    GET /invoices/facets   the merchants, countries and categories found in the user's invoices

Every query runs in the request's session, scoped to the signed-in user, so row-level security
limits it to their invoices; the explicit `user_id` filters are a second layer.

An invoice's status is its document's status (`processed` or `needs_review` once saved), and its
source is the document's `source_channel`. Its category is `extras.category`, written by the save
stage. Totals are in the original currency; AED arrives in M3.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, Select, String, and_, func, or_, select
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.models import Document, DocumentStatus, Invoice, Merchant

router = APIRouter(prefix="/invoices", tags=["invoices"], responses={401: {}})

SortKey = Literal["date", "merchant", "country", "category", "total", "status", "source"]

# Sorting by a nullable column puts empty values last in both directions, then the newest saved.
CATEGORY = Invoice.extras["category"].astext
_SORT_COLUMNS: dict[str, Any] = {
    "date": Invoice.date,
    "merchant": func.lower(Merchant.name),
    "country": Invoice.country,
    "category": CATEGORY,
    "total": Invoice.grand_total,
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
    status: DocumentStatus
    source: str
    invoice_no: str | None


class InvoiceList(BaseModel):
    items: list[InvoiceRow]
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
            Document.status,
            Document.source_channel.label("source"),
            Invoice.invoice_no,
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
    return InvoiceList(
        items=[InvoiceRow.model_validate(row, from_attributes=True) for row in rows],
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

"""The invoices API (S-8.1).

    GET /invoices          list with filters, text search, sorting and pagination
    GET /invoices/facets   the merchants, countries and categories found in the user's invoices
    GET /invoices/{id}     one invoice with its line items, extras and validation (S-8.2)
    PUT /invoices/{id}     save the detail form: corrections, validators again, status (S-8.2)
    POST /invoices/{id}/approve     accept a needs_review invoice as it is (S-8.3)
    POST /invoices/{id}/reprocess   admins: read it again with a chosen provider (S-8.3)
    POST /invoices/{id}/not-duplicate   a near-duplicate isn't one: counted again (S-17.4), or
                                        a suggested one isn't: never suggested again (S-36.4)
    POST /invoices/{id}/duplicate       a suggested duplicate is one: no longer counted (S-36.4)
    PUT /invoices/{id}/lines/{line_id}/category   recategorise one item; remembered (S-13.2)
    PUT /invoices/{id}/paid-with   the account or card that paid it (S-34.9)

Every query runs in the request's session, scoped to the signed-in user, so row-level security
limits it to their invoices; the explicit `user_id` filters are a second layer.

During an admin's "view as" (S-15.2) the three GET endpoints show the viewed user's invoices, read
from the admin spending views as `app_admin`: spending fields only (no card digits, validation,
extras or corrections), and only invoices whose document is `processed` or `needs_review`. Every
other endpoint here returns 403 then (`app.auth.deps`).

An invoice's status is its document's status (`processed` or `needs_review` once saved), and its
source is the document's `source_channel`. The list also holds the user's documents that stopped
before an invoice was made (failed, password needed, not a bill, unclear image, paused; S-34.6),
as rows of `kind` "document" with only a date, a label and a status; never during "view as".

An invoice's category (S-35.8) is the top-level spending category holding most of its lines'
amount, the name the Overview counts it under; the reader's `extras.category` stays internal.
Totals come in the original currency, in AED (S-12.2), and in the user's display currency
(S-12.3, worked out when read, never stored).
"""

import datetime as dt
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy import (
    ColumnElement,
    Date,
    Select,
    String,
    and_,
    cast,
    exists,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session, aliased
from sqlalchemy.sql import FromClause

from app.admin import views
from app.admin.view_as import view_as_allowed
from app.auth.deps import AdminUser, CurrentUser, Spending, UserDB
from app.categorise.nature import refresh_invoice_natures
from app.categorise.service import category_labels, set_line_category
from app.categorise.tasks import queue_categorise
from app.clock import UserTimeZone
from app.config import Provider
from app.documents.duplicates import (
    FINISHED,
    NoSuggestion,
    NotADuplicate,
    confirm_duplicate,
    not_a_duplicate,
)
from app.documents.source import SourceEmail
from app.fx.convert import DisplayConverter, conversion_date
from app.invoices.editing import EDITABLE, BadEdit, InvoiceEdit, NotEditable, apply_edit
from app.invoices.review import NotInReview, approve, reprocess
from app.matching.paid_with import PaidWith, paid_with
from app.models import (
    Account,
    Category,
    Correction,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Merchant,
    PurchaseNature,
    Statement,
)
from app.overview.router import BehindRow, OverviewFilters, behind_row
from app.registry import improve
from app.sorting import OrderParam, SortParam, ordered, sort_choice

router = APIRouter(prefix="/invoices", tags=["invoices"], responses={401: {}})

SORT_KEYS = ("date", "merchant", "country", "category", "total", "status", "source")
RowKind = Literal["invoice", "document"]

# Statuses a document stops at before an invoice exists, which the user can fix or delete
# (S-34.6). In-progress documents and merged ones stay on the Upload tab only.
STOPPED = (
    DocumentStatus.FAILED,
    DocumentStatus.PASSWORD_NEEDED,
    DocumentStatus.NOT_A_BILL,
    DocumentStatus.UNCLEAR_IMAGE,
    DocumentStatus.PAUSED,
)


def _category_roots(categories: FromClause) -> Any:
    """Every category with the name of its top-level ancestor (S-35.8): the names the Overview
    shows at its top level. Walks down from the top, so a broken parent chain can't loop."""
    c = categories.c
    roots = (
        select(c.id.label("id"), c.name.label("root"))
        .where(c.parent_id.is_(None))
        .cte("category_roots", recursive=True)
    )
    child = categories.alias("category_child")
    return roots.union_all(select(child.c.id, roots.c.root).where(child.c.parent_id == roots.c.id))


@dataclass(frozen=True)
class _Categories:
    """An invoice's spending category (S-35.8), from its lines and the category tree, so the
    Invoices list names the categories the Overview counts: the top-level category holding the
    largest share of its lines' amount. Read from the user's tables or the admin views."""

    lines: FromClause
    roots: Any

    def top(self, invoice_id: Any, user_id: Any) -> Any:
        line = self.lines.c
        return (
            select(self.roots.c.root)
            .select_from(self.lines.join(self.roots, self.roots.c.id == line.category_id))
            .where(line.invoice_id == invoice_id, line.user_id == user_id)
            .group_by(self.roots.c.root)
            .order_by(
                func.sum(func.abs(func.coalesce(line.line_total, 0))).desc(), self.roots.c.root
            )
            .limit(1)
            .correlate_except(self.lines, self.roots)
            .scalar_subquery()
        )

    def has_any(self, invoice_id: Any, user_id: Any, names: list[str]) -> ColumnElement[bool]:
        """The invoice has a line under one of the top-level categories `names`: the Overview
        counts each line where it sits, so a mixed invoice is found under each of them."""
        line = self.lines.c
        return (
            exists()
            .select_from(self.lines.join(self.roots, self.roots.c.id == line.category_id))
            .where(
                line.invoice_id == invoice_id,
                line.user_id == user_id,
                self.roots.c.root.in_(names),
            )
        )

    def used(self, user_id: uuid.UUID) -> Select[Any]:
        """The top-level categories the user's lines sit under, by name."""
        line = self.lines.c
        return (
            select(self.roots.c.root)
            .distinct()
            .select_from(self.lines.join(self.roots, self.roots.c.id == line.category_id))
            .where(line.user_id == user_id)
            .order_by(self.roots.c.root)
        )


# One of each, so a query that reads the category twice (list and filter) names one CTE.
_USER_CATEGORIES = _Categories(LineItem.__table__, _category_roots(Category.__table__))
_VIEW_CATEGORIES = _Categories(views.LINE_ITEMS, _category_roots(views.CATEGORIES))


def _categories(read_only: bool) -> _Categories:
    return _VIEW_CATEGORIES if read_only else _USER_CATEGORIES


# --- Schemas ---


class InvoiceRow(BaseModel):
    # "document": a document that stopped before an invoice was made (S-34.6). Its `id` is the
    # document's id, it has a `label` (the email's sender, or the filename) and no amounts.
    kind: RowKind = "invoice"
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
    doc_kind: str | None = None
    # False for an order screenshot replaced by its invoice (S-18.1) or a payment proof linked to
    # the invoice it paid (S-18.2): not counted in spending.
    counts_in_totals: bool = True
    # Stopped documents only: who sent it (or its filename), and the email's subject.
    label: str | None = None
    label_note: str | None = None


class InvoiceList(BaseModel):
    items: list[InvoiceRow]
    display_currency: str
    total: int
    limit: int
    offset: int
    # Across all the user's invoices, whatever the filters: drives the badge.
    needs_review_count: int
    # With `behind` (S-34.9): the name of what the Overview row names by id (a category, a
    # merchant, an account; None for unknown, uncategorised and countries), and how many bank
    # and card rows the row also adds up (None during "view as", which has no Transactions tab).
    behind_name: str | None = None
    bank_rows: int | None = None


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
    # durable, consumable, dining, service, travel or fee (S-13.3); None while uncategorised,
    # except on a travel booking, whose lines are all travel (S-22.1).
    purchase_nature: str | None


def shown_nature(category_id: uuid.UUID | None, nature: str | None) -> str | None:
    """A line's purchase type, or None while it has no category (a removed category leaves the
    old value behind). A travel booking's lines are travel without a category (S-22.1)."""
    if category_id is not None or nature == PurchaseNature.TRAVEL.value:
        return nature
    return None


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
    # Its spending category (S-35.8): the top-level one holding most of its lines' amount.
    category: str | None = None
    line_items: list[LineItemOut]
    # The validators' results: {"passed", "checks": {name: status}, "fields": {path: [problem]}}.
    validation: dict[str, Any] | None
    corrections_count: int
    # A near-duplicate (status `duplicate`, S-17.4): the invoice it is a duplicate of, if it's
    # still there.
    duplicate_of: uuid.UUID | None = None
    # Counted, but maybe the same as this earlier invoice (S-36.4): its page asks.
    possible_duplicate_of: uuid.UUID | None = None
    # False for an order screenshot replaced by its invoice (S-18.1) or a payment proof linked to
    # the invoice it paid (S-18.2), which `linked_invoice_id` points at while it is still there.
    counts_in_totals: bool = True
    linked_invoice_id: uuid.UUID | None = None
    # What paid for it (S-28.3): the accounts of its paying links, oldest first. Its line items
    # were paid the same way. Empty during "view as", which shows `payment_type` instead.
    paid_with: list[PaidWith] = []
    # The account the user said paid it (S-34.9), used while no statement row is linked. Never
    # during "view as".
    paid_account_id: uuid.UUID | None = None
    # card, bank, wallet or cash: all the admin may see of a payment (§13). "View as" only.
    payment_type: str | None = None
    # The email it was imported from (S-32.1): sender, subject and date. Never during "view as".
    source_email: SourceEmail | None = None


NOT_FOUND = "Invoice not found."
NOT_EDITABLE = "This invoice can't be edited while its document is being processed."
NOT_IN_REVIEW = "This invoice isn't waiting for review."
NOT_DUPLICATE = "This invoice isn't marked as a duplicate."
NO_SUGGESTION = "This invoice isn't suggested as a duplicate."
LINE_NOT_FOUND = "Line item not found."
BAD_MERCHANT = "That merchant isn't valid."
ACCOUNT_NOT_FOUND = "Account not found."
UNKNOWN = "unknown"  # a missing merchant or country, in the list's filters (S-34.9)
CATEGORY_NOT_FOUND = "Category not found."


class PaidWithAccount(BaseModel):
    """The account or card that paid an invoice (S-34.9); null clears it."""

    account_id: uuid.UUID | None


class ReprocessRequest(BaseModel):
    provider: Provider


# --- Queries ---


@dataclass(frozen=True)
class _Columns:
    """The invoice columns the list, facets and detail read, from the user's tables or from the
    admin spending views (S-15.2)."""

    source: FromClause  # invoices joined to their document and merchant
    id: Any
    user_id: Any
    document_id: Any
    date: Any
    merchant_id: Any
    merchant: Any
    country: Any
    category: Any
    currency: Any
    grand_total: Any
    grand_total_aed: Any
    status: Any
    source_channel: Any
    invoice_no: Any
    order_no: Any
    uploaded_at: Any
    created_at: Any
    doc_kind: Any
    counts_in_totals: Any


def _user_columns() -> _Columns:
    joined = Invoice.__table__.join(
        Document.__table__,
        and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
    ).outerjoin(Merchant.__table__, Merchant.id == Invoice.merchant_id)
    return _Columns(
        source=joined,
        id=Invoice.id,
        user_id=Invoice.user_id,
        document_id=Invoice.document_id,
        date=Invoice.date,
        merchant_id=Invoice.merchant_id,
        merchant=Merchant.name,
        country=Invoice.country,
        category=_categories(False).top(Invoice.id, Invoice.user_id),
        currency=Invoice.currency,
        grand_total=Invoice.grand_total,
        grand_total_aed=Invoice.grand_total_aed,
        status=Document.status,
        source_channel=Document.source_channel,
        invoice_no=Invoice.invoice_no,
        order_no=Invoice.order_no,
        uploaded_at=Document.created_at,
        created_at=Invoice.created_at,
        doc_kind=Invoice.doc_kind,
        counts_in_totals=Invoice.counts_in_totals,
    )


def _view_columns() -> _Columns:
    v = views.INVOICES.c
    m = views.MERCHANTS
    return _Columns(
        source=views.INVOICES.outerjoin(m, m.c.id == v.merchant_id),
        id=v.id,
        user_id=v.user_id,
        document_id=v.document_id,
        date=v.date,
        merchant_id=v.merchant_id,
        merchant=m.c.name,
        country=v.country,
        category=_categories(True).top(v.id, v.user_id),
        currency=v.currency,
        grand_total=v.grand_total,
        grand_total_aed=v.grand_total_aed,
        status=v.document_status,
        source_channel=v.source,
        invoice_no=v.invoice_no,
        order_no=v.order_no,
        uploaded_at=v.uploaded_at,
        created_at=v.created_at,
        doc_kind=v.doc_kind,
        counts_in_totals=v.counts_in_totals,
    )


def _columns(read_only: bool) -> _Columns:
    return _view_columns() if read_only else _user_columns()


def _listed(cols: _Columns, user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    """The invoice rows with every column the list filters, sorts and shows."""
    return (
        select(
            cols.id.label("id"),
            cols.document_id.label("document_id"),
            cols.date.label("date"),
            cols.merchant_id.label("merchant_id"),
            cols.merchant.label("merchant"),
            cols.country.label("country"),
            cols.category.label("category"),
            cols.currency.label("currency"),
            cols.grand_total.label("grand_total"),
            cols.grand_total_aed.label("grand_total_aed"),
            cols.status.label("status"),
            cols.source_channel.label("source"),
            cols.invoice_no.label("invoice_no"),
            cols.uploaded_at.label("uploaded_at"),
            cols.doc_kind.label("doc_kind"),
            cols.counts_in_totals.label("counts_in_totals"),
            literal("invoice", String).label("kind"),
            cols.order_no.label("order_no"),
            cols.created_at.label("created_at"),
            null().cast(String).label("label"),
            null().cast(String).label("label_note"),
        )
        .select_from(cols.source)
        .where(cols.user_id == user_id)
    )


def _suggested(read_only: bool, user_id: uuid.UUID) -> Select[Any]:
    """The documents of the user's invoices that may be duplicates (S-36.4): counted, and asking.
    In "view as", from the admin's documents view (its `near_duplicate` covers them too)."""
    if read_only:
        d = views.DOCUMENTS.c
        return select(d.id).where(
            d.user_id == user_id, d.near_duplicate.is_(True), d.status.in_(FINISHED)
        )
    return select(Document.id).where(
        Document.user_id == user_id,
        Document.possible_duplicate_of.is_not(None),
        Document.status.in_(FINISHED),
    )


def _like(text: str) -> str:
    """`text` as an ILIKE pattern matching it anywhere, with its own wildcards taken literally."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _search(listing: Any, q: str) -> ColumnElement[bool]:
    pattern = _like(q)
    return or_(
        listing.c.merchant.ilike(pattern, escape="\\"),
        listing.c.invoice_no.ilike(pattern, escape="\\"),
        listing.c.order_no.ilike(pattern, escape="\\"),
        listing.c.label.ilike(pattern, escape="\\"),
        listing.c.label_note.ilike(pattern, escape="\\"),
    )


def _stopped_documents(user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    """The user's documents that stopped before an invoice was made (S-34.6), in the columns of
    `_listed`. A statement's document is left out: the Statements tab shows it."""
    email = Document.source_email
    sender = func.coalesce(
        func.nullif(email["from_name"].astext, ""), func.nullif(email["from_email"].astext, "")
    )
    no_invoice = ~exists().where(
        Invoice.document_id == Document.id, Invoice.user_id == Document.user_id
    )
    no_statement = ~exists().where(
        Statement.document_id == Document.id, Statement.user_id == Document.user_id
    )
    return select(
        Document.id.label("id"),
        Document.id.label("document_id"),
        cast(func.timezone("UTC", Document.created_at), Date).label("date"),
        null().cast(Merchant.id.type).label("merchant_id"),
        null().cast(String).label("merchant"),
        null().cast(Invoice.country.type).label("country"),
        null().cast(String).label("category"),
        null().cast(Invoice.currency.type).label("currency"),
        null().cast(Invoice.grand_total.type).label("grand_total"),
        null().cast(Invoice.grand_total_aed.type).label("grand_total_aed"),
        Document.status.label("status"),
        Document.source_channel.label("source"),
        null().cast(Invoice.invoice_no.type).label("invoice_no"),
        Document.created_at.label("uploaded_at"),
        Document.doc_kind.label("doc_kind"),
        literal(True).label("counts_in_totals"),
        literal("document", String).label("kind"),
        null().cast(Invoice.order_no.type).label("order_no"),
        Document.created_at.label("created_at"),
        func.coalesce(sender, Document.original_filename).label("label"),
        email["subject"].astext.label("label_note"),
    ).where(
        Document.user_id == user_id,
        Document.status.in_([s.value for s in STOPPED]),
        no_invoice,
        no_statement,
    )


def needs_review_count(db: Session, user_id: uuid.UUID, read_only: bool = False) -> int:
    cols = _columns(read_only)
    query = (
        select(func.count())
        .select_from(cols.source)
        .where(cols.user_id == user_id, cols.status == DocumentStatus.NEEDS_REVIEW.value)
    )
    return db.scalar(query) or 0


# --- Routes ---


@router.get("", response_model=InvoiceList)
@view_as_allowed
def list_invoices(
    scope: Spending,
    db: UserDB,
    filters: OverviewFilters,
    tz: UserTimeZone,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    merchant_id: Annotated[list[str] | None, Query()] = None,
    country: Annotated[list[str] | None, Query()] = None,
    category: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    behind: Annotated[str | None, Query(max_length=300)] = None,
    sort: SortParam = None,
    order: OrderParam = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> InvoiceList:
    """Filters combine with AND; a filter given more than once matches any of its values.
    `q` searches merchant name, invoice number and order number, ignoring case. `merchant_id`
    and `country` also take `unknown`: no merchant, no country (S-34.9).

    `behind` (S-34.9, `app.overview.behind`) lists the invoices behind an Overview row, exactly
    as the Overview counted them: `date_from`, `date_to` and `country` are then the Overview's
    range (spend days, by default the last 12 months) and countries, and its `exclude_*` filters
    apply. Stopped documents aren't listed then, and `bank_rows` says how many bank and card rows
    the row also adds up (shown in the Transactions tab).

    `sort` is one of `SORT_KEYS` (S-34.13), by default `date` newest first; `total` sorts by the
    AED amount, since mixed currencies compare only in AED. Blanks go last either way, and an
    unknown column or order is a 400."""
    sort_key, sort_order = sort_choice(sort, order, SORT_KEYS, ("date", "desc"))
    cols = _columns(scope.read_only)
    rows_query: Any = _listed(cols, scope.user_id)
    if not scope.read_only and not behind:  # "view as" shows spending only (§13)
        rows_query = union_all(rows_query, _stopped_documents(scope.user_id))
    listing = rows_query.subquery("listing")
    c = listing.c
    query = select(listing)
    if not behind:
        if date_from is not None:
            query = query.where(c.date >= date_from)
        if date_to is not None:
            query = query.where(c.date <= date_to)
        if country:
            query = query.where(_one_of(c.country, [x.upper() for x in country]))
    if merchant_id:
        query = query.where(_one_of(c.merchant_id, [_merchant_value(m) for m in merchant_id]))
    if category:
        query = query.where(_categories(scope.read_only).has_any(c.id, scope.user_id, category))
    if status:
        chosen = c.status.in_([s.value for s in status])
        if DocumentStatus.DUPLICATE in status:  # with the suggested ones (S-36.4)
            chosen = or_(chosen, c.document_id.in_(_suggested(scope.read_only, scope.user_id)))
        query = query.where(chosen)
    if q and q.strip():
        query = query.where(_search(listing, q.strip()))

    column = {
        "date": c.date,
        "merchant": func.lower(func.coalesce(c.merchant, c.label)),
        "country": c.country,
        "category": c.category,
        "total": c.grand_total_aed,  # mixed currencies compare only in AED
        "status": c.status,
        "source": c.source,
    }[sort_key]
    in_order = ordered(column, sort_order)
    row: BehindRow | None = None
    with scope.reading(db):
        if behind:
            row = behind_row(
                db,
                scope.source,
                scope.user_id,
                behind,
                filters,
                date_from,
                date_to,
                [x.upper() for x in country or ()],
                tz,
            )
            query = query.where(c.id.in_(row.found.invoice_ids))
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        rows = db.execute(
            query.order_by(in_order, c.created_at.desc(), c.id.desc()).limit(limit).offset(offset)
        ).all()
        display = DisplayConverter(db, scope.display_currency, scope.source.fx_rates)
        items = []
        for found in rows:
            item = InvoiceRow.model_validate(found, from_attributes=True)
            item.grand_total_display = display.total(
                found.grand_total,
                found.currency,
                found.grand_total_aed,
                conversion_date(found.date, found.uploaded_at),
            )
            items.append(item)
        reviews = needs_review_count(db, scope.user_id, scope.read_only)
    return InvoiceList(
        items=items,
        display_currency=display.currency,
        total=total,
        limit=limit,
        offset=offset,
        needs_review_count=reviews,
        behind_name=row.name if row else None,
        bank_rows=len(row.found.txn_ids) if row and not scope.read_only else None,
    )


def _merchant_value(value: str) -> uuid.UUID | None:
    """A `merchant_id` value: a merchant's id, or None for `unknown` (no merchant)."""
    if value.strip() == UNKNOWN:
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, BAD_MERCHANT) from None


def _one_of(column: Any, values: list[Any]) -> ColumnElement[bool]:
    """`column` is one of `values`, where None (or `UNKNOWN`) matches a null column."""
    missing = None in values or UNKNOWN.upper() in values
    known = [v for v in values if v is not None and v != UNKNOWN.upper()]
    conditions: list[ColumnElement[bool]] = []
    if known:
        conditions.append(column.in_(known))
    if missing:
        conditions.append(column.is_(None))
    return or_(*conditions)


@router.get("/facets", response_model=InvoiceFacets)
@view_as_allowed
def invoice_facets(scope: Spending, db: UserDB) -> InvoiceFacets:
    """Values for the filter menus, taken from the user's own invoices only."""
    invoices: Any
    merchant: Any
    if scope.read_only:
        invoices, merchant = views.INVOICES.c, views.MERCHANTS.c
    else:
        invoices, merchant = Invoice.__table__.c, Merchant.__table__.c
    mine = invoices.user_id == scope.user_id
    with scope.reading(db):
        merchants = db.execute(
            select(merchant.id, merchant.name)
            .where(merchant.id.in_(select(invoices.merchant_id).where(mine)))
            .order_by(func.lower(merchant.name), merchant.id)
        ).all()
        countries = db.scalars(
            select(invoices.country)
            .distinct()
            .where(mine, invoices.country.is_not(None))
            .order_by(invoices.country)
        ).all()
        categories = db.scalars(_categories(scope.read_only).used(scope.user_id)).all()
    return InvoiceFacets(
        merchants=[MerchantFacet(id=m.id, name=m.name) for m in merchants],
        countries=list(countries),
        categories=list(categories),
    )


def invoice_detail(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, display_currency: str = "AED"
) -> InvoiceDetail:
    original = aliased(Invoice)
    suggested = aliased(Invoice)
    row = db.execute(
        select(
            Invoice,
            Document.status,
            Document.source_channel,
            Merchant.name,
            Document.created_at,
            original.id,
            Document.source_email,
            suggested.id,
        )
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .outerjoin(
            original,
            and_(
                original.document_id == Document.duplicate_of,
                original.user_id == Invoice.user_id,
            ),
        )
        .outerjoin(
            suggested,
            and_(
                suggested.document_id == Document.possible_duplicate_of,
                suggested.user_id == Invoice.user_id,
                Document.status.in_(FINISHED),
            ),
        )
        .where(Invoice.id == invoice_id, Invoice.user_id == user_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    (invoice, doc_status, source, merchant, uploaded_at, duplicate_of, source_email, possible) = row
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
        category=db.scalar(select(_categories(False).top(invoice.id, user_id))),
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
                purchase_nature=shown_nature(line.category_id, line.purchase_nature),
            )
            for line in lines
        ],
        validation=invoice.validation,
        corrections_count=corrections or 0,
        duplicate_of=duplicate_of,
        possible_duplicate_of=possible,
        counts_in_totals=invoice.counts_in_totals,
        linked_invoice_id=invoice.linked_invoice_id,
        paid_with=paid_with(db, user_id, [invoice.id]).get(invoice.id, []),
        paid_account_id=invoice.paid_account_id,
        source_email=SourceEmail.model_validate(source_email) if source_email else None,
    )


def spending_detail(
    db: Session, user_id: uuid.UUID, invoice_id: uuid.UUID, display_currency: str
) -> InvoiceDetail:
    """The invoice as the admin may see it during "view as" (S-15.2), read from the admin
    spending views: no card digits, validation, extras, HSN codes or corrections."""
    v = views.INVOICES.c
    m = views.MERCHANTS
    row = db.execute(
        select(views.INVOICES, m.c.name.label("merchant"))
        .select_from(views.INVOICES.outerjoin(m, m.c.id == v.merchant_id))
        .where(v.id == invoice_id, v.user_id == user_id)
    ).one_or_none()
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    li = views.LINE_ITEMS.c
    lines = db.execute(
        select(views.LINE_ITEMS)
        .where(li.invoice_id == invoice_id, li.user_id == user_id)
        .order_by(li.line_no)
    ).all()
    labels = category_labels(db, (line.category_id for line in lines), views.CATEGORIES)
    display = DisplayConverter(db, display_currency, views.FX_RATES)
    return InvoiceDetail(
        id=row.id,
        document_id=row.document_id,
        status=row.document_status,
        source=row.source,
        review_status=row.review_status,
        reviewed_at=row.reviewed_at,
        doc_kind=row.doc_kind,
        merchant=row.merchant,
        invoice_no=row.invoice_no,
        order_no=row.order_no,
        date=row.date,
        country=row.country,
        currency=row.currency,
        subtotal=row.subtotal,
        tax_total=row.tax_total,
        discount=row.discount,
        shipping=row.shipping,
        grand_total=row.grand_total,
        fx_rate=row.fx_rate,
        grand_total_aed=row.grand_total_aed,
        display_currency=display_currency,
        grand_total_display=display.total(
            row.grand_total,
            row.currency,
            row.grand_total_aed,
            conversion_date(row.date, row.uploaded_at),
        ),
        payment_method=row.payment_method,
        card_last4=None,
        extras={},
        category=db.scalar(select(_categories(True).top(row.id, user_id))),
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
                hsn_code=None,
                extras={},
                category_id=line.category_id,
                category=labels.get(line.category_id) if line.category_id else None,
                category_source=None,
                purchase_nature=shown_nature(line.category_id, line.purchase_nature),
            )
            for line in lines
        ],
        validation=None,
        corrections_count=0,
        counts_in_totals=row.counts_in_totals,
        linked_invoice_id=row.linked_invoice_id,
        payment_type=row.payment_type,
    )


@router.get("/{invoice_id}", response_model=InvoiceDetail, responses={404: {}})
@view_as_allowed
def get_invoice(invoice_id: uuid.UUID, scope: Spending, db: UserDB) -> InvoiceDetail:
    if not scope.read_only:
        return invoice_detail(db, scope.user_id, invoice_id, scope.display_currency)
    with scope.reading(db):
        return spending_detail(db, scope.user_id, invoice_id, scope.display_currency)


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
    # Added or renamed items get the AI pass (S-13.2) and a product (S-19.1) in the background.
    if result.uncategorised or result.unmatched:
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


@router.post(
    "/{invoice_id}/not-duplicate", response_model=InvoiceDetail, responses={404: {}, 409: {}}
)
def mark_not_duplicate(invoice_id: uuid.UUID, user: CurrentUser, db: UserDB) -> InvoiceDetail:
    """Not a duplicate: the invoice is counted again, in the status it had, and this pair is never
    marked as duplicates again (S-17.4). On a suggestion (S-36.4) it is never suggested again."""
    try:
        not_a_duplicate(db, user.id, invoice_id)
    except LookupError:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND) from None
    except NotADuplicate:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_DUPLICATE) from None
    db.commit()
    return invoice_detail(db, user.id, invoice_id, user.display_currency)


@router.post("/{invoice_id}/duplicate", response_model=InvoiceDetail, responses={404: {}, 409: {}})
def mark_duplicate(invoice_id: uuid.UUID, user: CurrentUser, db: UserDB) -> InvoiceDetail:
    """It's a duplicate: a suggested duplicate (S-36.4) becomes one, and is no longer counted."""
    try:
        confirm_duplicate(db, user.id, invoice_id)
    except LookupError:
        db.rollback()
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND) from None
    except NoSuggestion:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NO_SUGGESTION) from None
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


@router.put(
    "/{invoice_id}/paid-with",
    response_model=InvoiceDetail,
    responses={404: {}, 422: {}},
)
def set_paid_with(
    invoice_id: uuid.UUID, body: PaidWithAccount, user: CurrentUser, db: UserDB
) -> InvoiceDetail:
    """Say which of the user's accounts or cards paid the invoice (S-34.9); null clears it.
    "Paid from" then counts what no statement row is linked to under that account, and payment
    matching looks for its row in that account's statements only, so it runs again now."""
    from app.matching.engine import refresh_links  # it imports the pipeline

    invoice = db.scalar(
        select(Invoice)
        .where(Invoice.id == invoice_id, Invoice.user_id == user.id)
        .with_for_update()
    )
    if invoice is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    if body.account_id is not None:
        owned = db.scalar(
            select(Account.id).where(Account.id == body.account_id, Account.user_id == user.id)
        )
        if owned is None:
            raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, ACCOUNT_NOT_FOUND)
    if invoice.paid_account_id != body.account_id:
        invoice.paid_account_id = body.account_id
        db.flush()
        refresh_links(db, user.id)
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

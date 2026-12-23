"""The spend ledger: every dirham counted once (S-29.1, architecture §10.1).

The rules live in the `spend_ledger` view (migration 0062): one row per line of spend, of a
`Kind`. Every dashboard reads spend through `lines`, which gives the same columns from the
user's ledger or, for an admin's "view as", from the `admin_spending_ledger` view (S-29.4): the
same lines, but a transfer's cost is an `fx_fee` with no invoice, so the admin never sees that a
transfer exists.

Columns of `lines`:

- `kind`, and `line_id` (the invoice, transaction or transfer pair the line comes from);
- `id`: the invoice of an `invoice` line, else null, so a join to line items only ever splits an
  invoice's own amount; `invoice_id` is also set on its `fx_fee` line, `txn_id` on lines that come
  from a transaction;
- `day` (spend day), `aed` (not rounded), `currency` and `grand_total` (the original amount, signed
  as the line), `country`, `created_at`;
- `merchant_id` (invoice lines) and `merchant` (the name a statement row gives);
- `category_id`: the category of a line with no line items (statement, fee, cash), else null;
- from an invoice line's invoice: `fx_rate`, `category` (its category label), a restaurant's
  `tip` and `service_charge`, `tax_total` and the GST parts it prints.
"""

import enum
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import (
    CTE,
    Column,
    ColumnElement,
    Date,
    DateTime,
    MetaData,
    Numeric,
    Select,
    String,
    Subquery,
    Table,
    Uuid,
    and_,
    case,
    func,
    select,
)

from app.admin import views
from app.admin.views import Source
from app.insights.dining import RESTAURANT
from app.insights.gst import GST_PARTS
from app.models import DocumentStatus, Invoice


class Kind(enum.StrEnum):
    INVOICE = "invoice"  # an invoice that counts, at the reference rate
    FX_FEE = "fx_fee"  # what a linked charge cost beyond its invoice: "FX and bank fees"
    STATEMENT = "statement"  # statement-only spend (or a refund), less what invoices explain
    CASH = "cash"  # cash withdrawn and not matched by cash receipts: "Cash (unaccounted)"
    TRANSFER_COST = "transfer_cost"  # the cost of a cross-currency own transfer


# Lines that stand for a purchase (or its refund): counted as purchases, listed as recent spend.
PURCHASES = (Kind.INVOICE.value, Kind.STATEMENT.value)
INCLUDED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)

_views = MetaData()
SPEND_LEDGER = Table(
    "spend_ledger",
    _views,
    Column("kind", String),
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("invoice_id", Uuid),
    Column("txn_id", Uuid),
    Column("day", Date),
    Column("aed", Numeric),
    Column("currency", String),
    Column("amount", Numeric),
    Column("merchant_id", Uuid),
    Column("merchant", String),
    Column("category_id", Uuid),
    Column("country", String),
    Column("created_at", DateTime(timezone=True)),
)


def lines(source: Source, user_id: uuid.UUID, countries: Sequence[str] = ()) -> CTE:
    """The user's ledger lines (see the module), in the chosen countries (all when empty)."""
    query: Select[*tuple[Any, ...]] = _from_view(user_id) if source.views else _from_ledger(user_id)
    if countries:
        query = query.where(query.selected_columns.country.in_(countries))
    included: CTE = query.cte("included")
    return included


def charged(base: CTE) -> tuple[Subquery, ColumnElement[Any]]:
    """What was charged for each line: its AED amount, with an invoice line's FX and bank fees
    added. For readers that count purchases one by one (Insights, subscriptions). Returns the
    fees per invoice, to outer join on `fees.c.invoice_id == base.c.id`, and the amount."""
    fees = (
        select(base.c.invoice_id, func.sum(base.c.aed).label("fee"))
        .where(base.c.kind == Kind.FX_FEE.value)
        .group_by(base.c.invoice_id)
        .subquery("fees")
    )
    return fees, base.c.aed + func.coalesce(fees.c.fee, 0)


def _from_ledger(user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    ledger = SPEND_LEDGER.c
    category = Invoice.extras["category"].astext

    def restaurant(name: str) -> Any:
        """A restaurant bill's printed charge, as the admin view gives it (migration 0044)."""
        return case((category == RESTAURANT, Invoice.extras["category_fields"][name].astext))

    is_invoice = ledger.kind == Kind.INVOICE.value
    return (
        select(
            ledger.kind,
            ledger.id.label("line_id"),
            case((is_invoice, ledger.id)).label("id"),
            ledger.invoice_id,
            ledger.txn_id,
            ledger.merchant_id,
            ledger.merchant,
            ledger.country,
            ledger.currency,
            ledger.amount.label("grand_total"),
            ledger.aed,
            ledger.day,
            ledger.created_at,
            ledger.category_id,
            Invoice.fx_rate,
            category.label("category"),
            restaurant("tip").label("tip"),
            restaurant("service_charge").label("service_charge"),
            Invoice.tax_total,
            *(
                Invoice.extras["type_fields"][name].astext.label(f"gst_{name}")
                for name in GST_PARTS
            ),
        )
        .select_from(SPEND_LEDGER)
        .outerjoin(
            Invoice,
            and_(is_invoice, Invoice.id == ledger.id, Invoice.user_id == ledger.user_id),
        )
        .where(ledger.user_id == user_id)
    )


def _from_view(user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    """The lines from `admin_spending_ledger` (S-29.4), with an invoice line's fields from
    `admin_spending_invoices`. The view shows a transfer's cost as an `fx_fee` with no invoice."""
    ledger = views.LEDGER.c
    v = views.INVOICES.c
    is_invoice = ledger.kind == Kind.INVOICE.value
    from_txn = ledger.kind.in_((Kind.STATEMENT.value, Kind.CASH.value))
    return (
        select(
            ledger.kind,
            ledger.id.label("line_id"),
            case((is_invoice, ledger.id)).label("id"),
            ledger.invoice_id,
            case((from_txn, ledger.id)).label("txn_id"),
            ledger.merchant_id,
            ledger.merchant,
            ledger.country,
            ledger.currency,
            ledger.amount.label("grand_total"),
            ledger.aed,
            ledger.day,
            ledger.created_at,
            ledger.category_id,
            v.fx_rate,
            v.category,
            v.restaurant_tip.label("tip"),
            v.restaurant_service_charge.label("service_charge"),
            v.tax_total,
            *(v[f"gst_{name}"] for name in GST_PARTS),
        )
        .select_from(views.LEDGER)
        .outerjoin(views.INVOICES, and_(is_invoice, v.id == ledger.id, v.user_id == ledger.user_id))
        .where(ledger.user_id == user_id)
    )

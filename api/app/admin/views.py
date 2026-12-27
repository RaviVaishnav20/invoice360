"""Where spending reads come from: the user's own tables, or the admin spending views (S-15.2).

A user's request reads their own tables, limited to their rows by row-level security. An admin's
"view as" request reads the same data through the `admin_spending_*` views as `app_admin`
(migrations 0026 and 0027; statement spend through `admin_spending_ledger`, migration 0065), and
that role can't read anything else. `Source` names the relations a
spending read uses, so the Overview, Invoices and Recurring code runs on either.

The views keep their base tables' column names, and add a few: `spend_day`, `document_status`,
`uploaded_at` and `source` from the document, and the invoice's `category` label.
"""

from dataclasses import dataclass

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Uuid,
)
from sqlalchemy.sql import FromClause

from app.models import (
    Category,
    Contract,
    FxRate,
    LineItem,
    Merchant,
    Product,
    RecurringProduct,
    Trip,
    TripItem,
)

# Only for building queries: these tables are never created here (the views come from migrations).
_views = MetaData()

INVOICES = Table(
    "admin_spending_invoices",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("document_id", Uuid),
    Column("merchant_id", Uuid),
    Column("spend_day", Date),
    Column("date", Date),
    Column("doc_kind", String),
    Column("country", String),
    Column("currency", String),
    Column("subtotal", Numeric),
    Column("tax_total", Numeric),
    Column("discount", Numeric),
    Column("shipping", Numeric),
    Column("grand_total", Numeric),
    Column("fx_rate", Numeric),
    Column("grand_total_aed", Numeric),
    Column("payment_method", String),
    Column("document_status", String),
    Column("uploaded_at", DateTime(timezone=True)),
    Column("review_status", String),
    Column("created_at", DateTime(timezone=True)),
    Column("invoice_no", String),
    Column("order_no", String),
    Column("category", String),
    Column("source", String),
    Column("reviewed_at", DateTime(timezone=True)),
    Column("counts_in_totals", Boolean),
    Column("linked_invoice_id", Uuid),
    # Subscription bills only (S-21.3, migration 0040); null for every other category.
    Column("subscription_service", String),
    Column("subscription_plan", String),
    Column("subscription_period", String),
    Column("subscription_renewal_date", String),
    Column("restaurant_tip", String),  # S-23.1, restaurant bills only
    Column("restaurant_service_charge", String),  # S-23.1, restaurant bills only
    # GST parts an Indian tax invoice prints (S-23.2, migration 0045), as printed text.
    Column("gst_cgst", String),
    Column("gst_sgst", String),
    Column("gst_igst", String),
    Column("gst_cess", String),
    # card, bank, wallet or cash (S-28.3, migration 0061): never the account or its digits.
    Column("payment_type", String),
)
LINE_ITEMS = Table(
    "admin_spending_line_items",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("invoice_id", Uuid),
    Column("line_no", Integer),
    Column("description_raw", String),
    Column("qty", Numeric),
    Column("unit", String),
    Column("unit_price", Numeric),
    Column("line_total", Numeric),
    Column("tax_rate", Numeric),
    Column("tax_amount", Numeric),
    Column("category_id", Uuid),
    Column("purchase_nature", String),
    Column("created_at", DateTime(timezone=True)),
    Column("product_id", Uuid),  # S-21.1
    Column("pack_size", Numeric),  # S-21.2
    Column("pack_unit", String),  # S-21.2
)
DOCUMENTS = Table(
    "admin_spending_documents",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("status", String),
    Column("created_at", DateTime(timezone=True)),
    Column("near_duplicate", Boolean),  # S-17.4
)
MERCHANTS = Table(
    "admin_spending_merchants",
    _views,
    Column("id", Uuid),
    Column("name", String),
    Column("country", String),
    Column("platform", String),  # S-23.1
)
CATEGORIES = Table(
    "admin_spending_categories",
    _views,
    Column("id", Uuid),
    Column("parent_id", Uuid),
    Column("name", String),
    Column("position", Integer),
    Column("default_purchase_nature", String),  # S-29.4: is a statement row a meal
)
PRODUCTS = Table(  # S-21.1
    "admin_spending_products",
    _views,
    Column("id", Uuid),
    Column("name", String),
    Column("unit", String),
)
RECURRING_PRODUCTS = Table(  # S-21.1
    "admin_spending_recurring_products",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("product_id", Uuid),
    Column("purchases", Integer),
    Column("avg_gap_days", Numeric),
    Column("gap_cv", Numeric),
    Column("first_bought_on", Date),
    Column("last_bought_on", Date),
)
CONTRACTS = Table(  # S-21.4: processed contracts' provider, plan, fee and dates only
    "admin_spending_contracts",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("merchant_id", Uuid),
    Column("provider", String),
    Column("service", String),
    Column("plan", String),
    Column("fee", Numeric),
    Column("currency", String),
    Column("fee_aed", Numeric),
    Column("fee_period", String),
    Column("start_date", Date),
    Column("end_date", Date),
)
TRIPS = Table(  # S-22.3
    "admin_spending_trips",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("name", String),
    Column("destination", String),
    Column("destination_country", String),
    Column("start_date", Date),
    Column("end_date", Date),
)
TRIP_ITEMS = Table(  # S-22.3: items the user took out are left out
    "admin_spending_trip_items",
    _views,
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("trip_id", Uuid),
    Column("invoice_id", Uuid),
    Column("role", String),
    Column("line_id", Uuid),  # S-29.4: a statement-only item's ledger line (no invoice)
)
# S-29.4: spend ledger lines, payment type only (never the account), and none of the money sent to
# others (S-34.27, migration 0089).
LEDGER = Table(
    "admin_spending_ledger",
    _views,
    Column("kind", String),  # a transfer's cost shows as `fx_fee`, with no invoice
    Column("id", Uuid),
    Column("user_id", Uuid),
    Column("invoice_id", Uuid),
    Column("day", Date),
    Column("aed", Numeric),
    Column("currency", String),
    Column("amount", Numeric),
    Column("merchant_id", Uuid),
    Column("merchant", String),
    Column("category_id", Uuid),
    Column("country", String),
    Column("created_at", DateTime(timezone=True)),
    Column("payment_type", String),  # card, bank, wallet or cash
)
FX_RATES = Table(
    "admin_spending_fx_rates",
    _views,
    Column("rate_date", Date),
    Column("currency", String),
    Column("source", String),
    Column("rate", Numeric),
)


@dataclass(frozen=True)
class Source:
    """The relations a spending read uses. `views` is True for the admin spending views."""

    views: bool
    line_items: FromClause
    merchants: FromClause
    categories: FromClause
    fx_rates: FromClause
    products: FromClause
    recurring_products: FromClause
    contracts: FromClause  # S-21.4; the user's table also holds unfinished ones
    trips: FromClause  # S-22.3
    trip_items: FromClause  # S-22.3; the user's table also holds items taken out (`excluded`)


USER_TABLES = Source(
    views=False,
    line_items=LineItem.__table__,
    merchants=Merchant.__table__,
    categories=Category.__table__,
    fx_rates=FxRate.__table__,
    products=Product.__table__,
    recurring_products=RecurringProduct.__table__,
    contracts=Contract.__table__,
    trips=Trip.__table__,
    trip_items=TripItem.__table__,
)
ADMIN_VIEWS = Source(
    views=True,
    line_items=LINE_ITEMS,
    merchants=MERCHANTS,
    categories=CATEGORIES,
    fx_rates=FX_RATES,
    products=PRODUCTS,
    recurring_products=RECURRING_PRODUCTS,
    contracts=CONTRACTS,
    trips=TRIPS,
    trip_items=TRIP_ITEMS,
)

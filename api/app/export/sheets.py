"""What an export holds: one `Sheet` per kind of record (S-33.4).

Every read goes through the request's `SpendingScope`: a user's own tables (row-level security),
or the admin spending views during "view as". The spend comes from the spend ledger
(`app.ledger.lines`), the same lines every dashboard counts, so the Summary's months match the
Overview's: each month is the sum of its lines' AED amounts, rounded to the fils once.

Amounts are `Decimal`, dates `date`. Account numbers never leave as more than their last 4
digits, and long digit runs in a statement row's description (a card or account number a bank
printed) are cut to their last 4 the same way, in its merchant name too.
"""

import datetime as dt
import re
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import Select, and_, func, select
from sqlalchemy.orm import Session, aliased

from app.admin import views
from app.admin.views import Source
from app.ledger import PURCHASES, Kind, lines
from app.models import (
    Account,
    Category,
    Document,
    Invoice,
    LineItem,
    Merchant,
    Transaction,
    Warranty,
)
from app.trips.service import trip_list

FILS = Decimal("0.01")
MASK = "••••"

Cell = str | int | Decimal | dt.date | None


@dataclass
class Sheet:
    name: str  # also the CSV file's name, lower-cased and dashed
    columns: list[str]
    # How to show each column in Excel: "money", "rate", "date", "month" or None for plain.
    formats: list[str | None]
    rows: list[list[Cell]] = field(default_factory=list)


def _sheet(name: str, columns: Sequence[tuple[str, str | None]]) -> Sheet:
    return Sheet(name, [c for c, _ in columns], [f for _, f in columns])


KIND_LABELS = {
    Kind.INVOICE.value: "Invoice",
    Kind.FX_FEE.value: "FX and bank fees",
    Kind.STATEMENT.value: "Statement",
    Kind.CASH.value: "Cash (unaccounted)",
    Kind.TRANSFER_COST.value: "Transfer cost",
}

# 12 or more digits, maybe split by spaces or dashes: a card or account number. IBANs too.
_LONG_NUMBER = re.compile(r"(?<![0-9A-Za-z])\d(?:[ -]?\d){11,}(?![0-9])")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b")


def mask_numbers(text: str | None) -> str | None:
    """`text` with every card, account or IBAN-like number cut to its last 4 digits."""
    if not text:
        return text

    def last4(match: re.Match[str]) -> str:
        digits = re.sub(r"[^0-9]", "", match.group(0))
        return f"{MASK}{digits[-4:]}"

    return _LONG_NUMBER.sub(last4, _IBAN.sub(last4, text))


def masked_last4(last4: str | None) -> str | None:
    return f"{MASK}{last4}" if last4 else None


def _fils(amount: Decimal | None) -> Decimal | None:
    return None if amount is None else amount.quantize(FILS, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Scope:
    """Whose data, read from where: `source.views` is True for an admin's "view as"."""

    user_id: uuid.UUID
    display_currency: str
    source: Source


def build(db: Session, scope: Scope) -> list[Sheet]:
    """Every sheet of the export, in the order they are written. The admin's export holds
    spending only: no transactions and no warranties."""
    ledger = _ledger(db, scope)
    summary = _summary(ledger)
    _label(ledger)
    sheets = [summary, _invoices(db, scope), _line_items(db, scope)]
    if not scope.source.views:
        sheets.append(_transactions(db, scope.user_id))
    sheets.append(ledger)
    if not scope.source.views:
        sheets.append(_warranties(db, scope.user_id))
    sheets.append(_trips(db, scope))
    return sheets


# --- Spend ledger and Summary ---

_LEDGER_KIND, _LEDGER_AED = 1, 7  # positions in the ledger sheet's rows the Summary reads


def _ledger(db: Session, scope: Scope) -> Sheet:
    """Every line of spend, as the dashboards count it (`app.ledger`)."""
    columns: list[tuple[str, str | None]] = [
        ("Day", "date"),
        ("Kind", None),
        ("Merchant", None),
        ("Category", None),
        ("Bill type", None),
        ("Country", None),
        ("Currency", None),
        ("Amount (AED)", "money"),
        ("Amount", "money"),
        ("Invoice ID", None),
    ]
    if scope.source.views:
        columns.append(("Payment type", None))
    sheet = _sheet("Spend ledger", columns)
    base = lines(scope.source, scope.user_id)
    merchants = scope.source.merchants.c
    categories = scope.source.categories.c
    query = (
        select(
            base.c.day,
            base.c.kind,
            func.coalesce(merchants.name, base.c.merchant),
            categories.name,
            base.c.category,
            base.c.country,
            base.c.currency,
            base.c.aed,
            base.c.grand_total,
            base.c.invoice_id,
        )
        .select_from(base)
        .outerjoin(scope.source.merchants, merchants.id == base.c.merchant_id)
        .outerjoin(scope.source.categories, categories.id == base.c.category_id)
        .order_by(base.c.day, base.c.created_at, base.c.line_id)
    )
    if scope.source.views:
        # The payment type of each line, from the view the ledger lines came from.
        ledger_view = views.LEDGER.c
        query = query.add_columns(ledger_view.payment_type).outerjoin(
            views.LEDGER,
            and_(
                ledger_view.id == base.c.line_id,
                ledger_view.kind == base.c.kind,
                ledger_view.user_id == scope.user_id,
            ),
        )
    for row in db.execute(query):
        day, kind, merchant, category, bill_type, country, currency, aed, amount, invoice_id = row[
            :10
        ]
        values: list[Cell] = [
            day,
            kind,
            mask_numbers(merchant),
            category,
            bill_type,
            country,
            currency,
            aed,  # exact until the Summary has summed it (`_label`)
            amount,
            str(invoice_id) if invoice_id else None,
        ]
        if scope.source.views:
            values.append(row[10])
        sheet.rows.append(values)
    return sheet


def _summary(ledger: Sheet) -> Sheet:
    """Spend per calendar month in AED, and the number of purchases, from the ledger's lines: the
    same sums as the Overview's trend and totals."""
    sheet = _sheet("Summary", [("Month", "month"), ("Spend (AED)", "money"), ("Purchases", None)])
    spend: dict[dt.date, Decimal] = defaultdict(Decimal)
    purchases: dict[dt.date, int] = defaultdict(int)
    for row in ledger.rows:
        day = row[0]
        if not isinstance(day, dt.date):  # no spend day: no month, as in the Overview
            continue
        month = day.replace(day=1)
        aed = row[_LEDGER_AED]
        spend[month] += aed if isinstance(aed, Decimal) else Decimal(0)
        purchases[month] += row[_LEDGER_KIND] in PURCHASES
    for month in sorted(spend):
        sheet.rows.append([month, _fils(spend[month]), purchases[month]])
    sheet.rows.append(["Total", _fils(sum(spend.values(), Decimal(0))), sum(purchases.values())])
    return sheet


def _label(ledger: Sheet) -> None:
    """Once the Summary has counted the lines: each kind by its label, AED to the fils."""
    for row in ledger.rows:
        row[_LEDGER_KIND] = KIND_LABELS.get(str(row[_LEDGER_KIND]), row[_LEDGER_KIND])
        aed = row[_LEDGER_AED]
        row[_LEDGER_AED] = _fils(aed) if isinstance(aed, Decimal) else None


# --- Invoices and line items ---

_INVOICE_COLUMNS: list[tuple[str, str | None]] = [
    ("Invoice ID", None),
    ("Date", "date"),
    ("Merchant", None),
    ("Country", None),
    ("Invoice no", None),
    ("Order no", None),
    ("Bill type", None),
    ("Currency", None),
    ("Subtotal", "money"),
    ("Tax", "money"),
    ("Discount", "money"),
    ("Shipping", "money"),
    ("Total", "money"),
    ("FX rate", "rate"),
    ("Total (AED)", "money"),
    ("Payment type", None),
    ("Status", None),
    ("Review", None),
]


def _invoices(db: Session, scope: Scope) -> Sheet:
    if scope.source.views:
        v = views.INVOICES.c
        m = views.MERCHANTS.c
        query: Select[*tuple[Any, ...]] = (
            select(
                v.id,
                v.date,
                m.name,
                v.country,
                v.invoice_no,
                v.order_no,
                v.category,
                v.currency,
                v.subtotal,
                v.tax_total,
                v.discount,
                v.shipping,
                v.grand_total,
                v.fx_rate,
                v.grand_total_aed,
                v.payment_type,
                v.document_status,
                v.review_status,
            )
            .select_from(views.INVOICES)
            .outerjoin(views.MERCHANTS, m.id == v.merchant_id)
            .where(v.user_id == scope.user_id)
            .order_by(v.date.nulls_last(), v.created_at, v.id)
        )
        sheet = _sheet("Invoices", _INVOICE_COLUMNS)
    else:
        query = (
            select(
                Invoice.id,
                Invoice.date,
                Merchant.name,
                Invoice.country,
                Invoice.invoice_no,
                Invoice.order_no,
                Invoice.extras["category"].astext,
                Invoice.currency,
                Invoice.subtotal,
                Invoice.tax_total,
                Invoice.discount,
                Invoice.shipping,
                Invoice.grand_total,
                Invoice.fx_rate,
                Invoice.grand_total_aed,
                Invoice.paid_by_type,
                Document.status,
                Invoice.review_status,
                Invoice.card_last4,
                Document.original_filename,
            )
            .join(Document, Document.id == Invoice.document_id)
            .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
            .where(Invoice.user_id == scope.user_id)
            .order_by(Invoice.date.nulls_last(), Invoice.created_at, Invoice.id)
        )
        sheet = _sheet("Invoices", [*_INVOICE_COLUMNS, ("Card", None), ("File", None)])
    for row in db.execute(query):
        values: list[Cell] = [str(row[0]), *row[1:]]
        if not scope.source.views:
            card = values[18]
            values[18] = masked_last4(card if isinstance(card, str) else None)
        sheet.rows.append(values)
    return sheet


def _line_items(db: Session, scope: Scope) -> Sheet:
    sheet = _sheet(
        "Line items",
        [
            ("Invoice ID", None),
            ("Line", None),
            ("Description", None),
            ("Quantity", "rate"),
            ("Unit", None),
            ("Unit price", "rate"),
            ("Line total", "money"),
            ("Tax rate (%)", "rate"),
            ("Tax", "money"),
            ("Category", None),
            ("Purchase nature", None),
        ],
    )
    li = scope.source.line_items.c
    categories = scope.source.categories.c
    query = (
        select(
            li.invoice_id,
            li.line_no,
            li.description_raw,
            li.qty,
            li.unit,
            li.unit_price,
            li.line_total,
            li.tax_rate,
            li.tax_amount,
            categories.name,
            li.purchase_nature,
        )
        .select_from(scope.source.line_items)
        .outerjoin(scope.source.categories, categories.id == li.category_id)
        .where(li.user_id == scope.user_id)
        .order_by(li.invoice_id, li.line_no)
    )
    for row in db.execute(query):
        sheet.rows.append([str(row[0]), *row[1:]])
    return sheet


# --- The user's own records only ---


def account_label(bank: str, type_: str, nickname: str | None, last4: str | None) -> str:
    """How an account shows: its nickname or bank and type, and its last 4 digits only."""
    name = nickname or f"{bank} {type_.replace('_', ' ')}"
    return f"{name} {masked_last4(last4)}" if last4 else name


def _transactions(db: Session, user_id: uuid.UUID) -> Sheet:
    sheet = _sheet(
        "Transactions",
        [
            ("Date", "date"),
            ("Posted", "date"),
            ("Account", None),
            ("Description", None),
            ("Merchant", None),
            ("Type", None),
            ("Direction", None),
            ("Currency", None),
            ("Amount", "money"),
            ("FX rate", "rate"),
            ("Amount (AED)", "money"),
            ("Balance after", "money"),
            ("Reference", None),
            ("Category", None),
            ("Spend status", None),
        ],
    )
    query = (
        select(
            Transaction.txn_date,
            Transaction.post_date,
            Account.bank,
            Account.type,
            Account.nickname,
            Account.last4,
            Transaction.description_raw,
            Transaction.merchant,
            Transaction.txn_type,
            Transaction.direction,
            Transaction.currency,
            Transaction.amount,
            Transaction.fx_rate,
            Transaction.amount_aed,
            Transaction.balance_after,
            Transaction.reference,
            Category.name,
            Transaction.spend_status,
        )
        .outerjoin(Account, Account.id == Transaction.account_id)
        .outerjoin(Category, Category.id == Transaction.category_id)
        .where(Transaction.user_id == user_id)
        .order_by(
            Transaction.txn_date.nulls_last(),
            Transaction.statement_id,
            Transaction.row_no,
        )
    )
    for row in db.execute(query):
        (txn_date, post_date, bank, type_, nickname, last4, description, *rest) = row
        account = account_label(bank, type_, nickname, last4) if bank else None
        reference = rest[8]
        sheet.rows.append(
            [
                txn_date,
                post_date,
                account,
                mask_numbers(description),
                mask_numbers(rest[0]),
                *rest[1:8],
                mask_numbers(reference),
                *rest[9:],
            ]
        )
    return sheet


def _warranties(db: Session, user_id: uuid.UUID) -> Sheet:
    sheet = _sheet(
        "Warranties",
        [
            ("Item", None),
            ("Merchant", None),
            ("Invoice ID", None),
            ("Bought on", "date"),
            ("Kind", None),
            ("Months", None),
            ("Starts", "date"),
            ("Ends", "date"),
            ("Return by", "date"),
            ("Provider", None),
            ("Serial no", None),
        ],
    )
    item = aliased(LineItem)
    query = (
        select(
            item.description_raw,
            Merchant.name,
            Warranty.invoice_id,
            Invoice.date,
            Warranty.kind,
            Warranty.period_months,
            Warranty.starts_on,
            Warranty.ends_on,
            Warranty.return_by,
            Warranty.provider,
            Warranty.serial_no,
        )
        .join(item, item.id == Warranty.line_item_id)
        .join(Invoice, Invoice.id == Warranty.invoice_id)
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(Warranty.user_id == user_id)
        .order_by(Warranty.ends_on, Warranty.id)
    )
    for row in db.execute(query):
        values: list[Cell] = [*row[:2], str(row[2]), *row[3:]]
        sheet.rows.append(values)
    return sheet


# --- Trips ---


def _trips(db: Session, scope: Scope) -> Sheet:
    """The trips the Insights tab lists, with their totals in AED as it shows them."""
    sheet = _sheet(
        "Trips",
        [
            ("Trip", None),
            ("Destination", None),
            ("Country", None),
            ("Start", "date"),
            ("End", "date"),
            ("Items", None),
            ("Total (AED)", "money"),
            ("Flights (AED)", "money"),
            ("Hotel (AED)", "money"),
            ("Local (AED)", "money"),
        ],
    )
    trips = trip_list(db, scope.user_id, scope.display_currency, scope.source)
    for trip in sorted(trips, key=lambda t: (t.start_date, t.end_date, str(t.id))):
        sheet.rows.append(
            [
                trip.name,
                trip.destination,
                trip.destination_country,
                trip.start_date,
                trip.end_date,
                trip.items,
                trip.total.rounded().aed,
                trip.flights.rounded().aed,
                trip.hotel.rounded().aed,
                trip.local.rounded().aed,
            ]
        )
    return sheet

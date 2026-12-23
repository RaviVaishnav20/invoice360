"""A demo card statement for each demo user (S-28.1, architecture §10.4, §17).

`make seed-demo` adds, after a demo user's invoices:

- a credit card account, "Demo Visa ••4242", in the user's home currency (the card the demo's
  card-paid invoices print);
- that card's statement for the last full calendar month before the seeding day, with:
  - one charge for each card-paid invoice of the month, 0 to 3 days after it, worded as a bank
    prints it (`DESCRIPTORS`), with the merchant name S-26.1's rules would give it;
  - an invoice in another currency charged in the card's currency at the reference rate plus a 2%
    markup, with the foreign amount printed, except the month's first one, which prints only the
    card's amount (matched by the AED amounts);
  - an invoice seeded with a wrong total (`app.demo`) charged its real total, so it shows as a
    miss;
  - statement-only spend (rent, fuel without a receipt), the bank's fee and interest charged, and
    the "payment received" credit;
  - the card fields a bank prints (S-29.2): statement date (the month's last day), payment due
    date (`DUE_AFTER_DAYS` later), previous balance (the payment received), total due, minimum
    due (5%, at least `MINIMUM_DUE_FLOOR`) and credit limit;
- a current account, "Demo Current ••1111" (S-29.2), and its statement for the same month, with
  a running balance: the salary, a cash withdrawal, the card bill payment (paired with the card's
  "payment received" in `transfer_pairs`, as S-27.1 would) and a monthly fee.

Rows get the category the classifier would give them (S-26.2): a charge its invoice's (the
top-level category of most of its lines), statement-only spend the one named in `EXTRAS`, so the
spend ledger (S-29.1) shows them under it.

Rows are typed, named and given their spend status as the rules would; no AI is called. Each
charge of an invoice carries the invoice's number in `reference`: the ground truth that
`python -m app.matching report` checks the links against. The engine never reads it.
"""

import datetime as dt
import hashlib
import io
import random
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.documents.keys import original_key
from app.fx.convert import FILS
from app.models import (
    Account,
    AccountType,
    Category,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Statement,
    Transaction,
    TransferPair,
)
from app.models.statement import (
    Channel,
    Direction,
    ExcludedReason,
    MerchantSource,
    SpendStatus,
    TransferKind,
    TxnType,
    TxnTypeSource,
)
from app.storage import Storage

DEMO_CARD_LAST4 = "4242"
DEMO_STATEMENT_FILENAME = "demo-card-statement.pdf"
DEMO_BANK_LAST4 = "1111"
DEMO_BANK_STATEMENT_FILENAME = "demo-bank-statement.pdf"
DUE_AFTER_DAYS = 25  # the card's payment is due this many days after the statement date
MINIMUM_DUE_RATE = Decimal("0.05")
MINIMUM_DUE_FLOOR = {"AED": Decimal("100.00"), "INR": Decimal("1000.00")}
CREDIT_LIMIT = {"AED": Decimal("30000.00"), "INR": Decimal("300000.00")}
CARD_MARKUP = Decimal("1.02")  # the card's FX markup on a charge in another currency
MAX_LAG_DAYS = 3

# Shop name → (the merchant S-26.1's rules name, how the bank prints it). Others print their name
# in capitals with the city.
DESCRIPTORS: dict[str, tuple[str, str]] = {
    "Carrefour Hypermarket": ("Carrefour", "MAF CARREFOUR MOE DUBAI AE"),
    "Lulu Hypermarket": ("Lulu Hypermarket", "LULU HYPERMARKET LLC ABU DHABI AE"),
    "Spinneys": ("Spinneys", "SPINNEYS DUBAI LLC DUBAI AE"),
    "Amazon.ae": ("Amazon", "AMAZON.AE AMZN.COM/BILL AE"),
    "Amazon.in": ("Amazon", "AMAZON PAY INDIA PRIVA BANGALORE IN"),
    "Etisalat": ("Etisalat", "ETISALAT E& RECHARGE ABU DHABI AE"),
    "DEWA": ("DEWA", "DEWA SMART PAY DUBAI AE"),
    "du": ("du", "DU EITC BILL PAYMENT DUBAI AE"),
    "Starbucks": ("Starbucks", "STARBUCKS COFFEE"),
    "ENOC": ("ENOC", "ENOC 1043 AL BARSHA DUBAI AE"),
    "ADNOC": ("ADNOC", "ADNOC DISTRIBUTION 512 DUBAI AE"),
    "Indian Oil": ("Indian Oil", "INDIAN OIL CORP LTD MUMBAI IN"),
    "Uber": ("Uber", "UBER *TRIP HELP.UBER.COM"),
    "Netflix": ("Netflix", "NETFLIX.COM LOS GATOS US"),
    "Dropbox": ("Dropbox", "DROPBOX*7HG2K SAN FRANCISCO US"),
}
CITY = {"AE": "DUBAI AE", "IN": "MUMBAI IN"}
HOME_CURRENCY = {"AE": "AED", "IN": "INR"}


@dataclass(frozen=True)
class CardPurchase:
    """A card-paid demo invoice and what the card was really charged, in its currency."""

    invoice: Invoice
    shop_name: str
    shop_country: str
    charged: Decimal  # the real total, in the invoice's currency


@dataclass(frozen=True)
class Extra:
    """A statement row with no invoice."""

    day: int
    description: str
    merchant: str | None
    amount: Decimal
    txn_type: TxnType
    direction: Direction = Direction.DEBIT
    category: str | None = None  # a top-level category's name


HOME, FUEL, FEES = "Home", "Fuel and transport", "Bank and transfer fees"
EXTRAS: dict[str, tuple[Extra, ...]] = {
    "AE": (
        Extra(
            2,
            "DUBAI HOLDING RESIDENTIAL RENT DUBAI AE",
            "Dubai Holding",
            Decimal("7500.00"),
            TxnType.PURCHASE,
            category=HOME,
        ),
        Extra(
            17,
            "EMARAT 207 JUMEIRAH DUBAI AE",
            "Emarat",
            Decimal("118.40"),
            TxnType.PURCHASE,
            category=FUEL,
        ),
        Extra(20, "ANNUAL FEE", None, Decimal("52.50"), TxnType.FEE, category=FEES),
        Extra(28, "FINANCE CHARGES", None, Decimal("37.85"), TxnType.INTEREST, category=FEES),
        Extra(
            25,
            "PAYMENT RECEIVED - THANK YOU",
            None,
            Decimal("4000.00"),
            TxnType.CARD_PAYMENT,
            Direction.CREDIT,
        ),
    ),
    "IN": (
        Extra(
            3,
            "NOBROKER RENT PAY BANGALORE IN",
            "NoBroker",
            Decimal("32000.00"),
            TxnType.PURCHASE,
            category=HOME,
        ),
        Extra(
            14,
            "BHARAT PETROLEUM 0412 PUNE IN",
            "Bharat Petroleum",
            Decimal("2140.00"),
            TxnType.PURCHASE,
            category=FUEL,
        ),
        Extra(20, "ANNUAL FEE", None, Decimal("590.00"), TxnType.FEE, category=FEES),
        Extra(28, "FINANCE CHARGES", None, Decimal("412.30"), TxnType.INTEREST, category=FEES),
        Extra(
            26,
            "PAYMENT RECEIVED BBPS",
            None,
            Decimal("40000.00"),
            TxnType.CARD_PAYMENT,
            Direction.CREDIT,
        ),
    ),
}


# The current account's month: (opening balance, rows). The card payment is paired with the card's
# "payment received" credit of the same amount.
CASH = "Cash"
BANK_EXTRAS: dict[str, tuple[Decimal, tuple[Extra, ...]]] = {
    "AE": (
        Decimal("12000.00"),
        (
            Extra(
                1,
                "SALARY CREDIT DEMO TRADING LLC",
                None,
                Decimal("22000.00"),
                TxnType.SALARY,
                Direction.CREDIT,
            ),
            Extra(
                6,
                "ATM WDL MALL OF THE EMIRATES DUBAI AE",
                None,
                Decimal("500.00"),
                TxnType.CASH_WITHDRAWAL,
                category=CASH,
            ),
            Extra(
                25,
                "CREDIT CARD PAYMENT DEMO VISA 4242",
                None,
                Decimal("4000.00"),
                TxnType.CARD_PAYMENT,
            ),
            Extra(28, "MONTHLY ACCOUNT FEE", None, Decimal("26.25"), TxnType.FEE, category=FEES),
        ),
    ),
    "IN": (
        Decimal("85000.00"),
        (
            Extra(
                1,
                "NEFT CR SALARY DEMO TECHNOLOGIES PVT LTD",
                None,
                Decimal("180000.00"),
                TxnType.SALARY,
                Direction.CREDIT,
            ),
            Extra(
                6,
                "ATM WDL HDFC ATM PUNE IN",
                None,
                Decimal("5000.00"),
                TxnType.CASH_WITHDRAWAL,
                category=CASH,
            ),
            Extra(
                26,
                "BBPS CREDIT CARD PAYMENT DEMO VISA 4242",
                None,
                Decimal("40000.00"),
                TxnType.CARD_PAYMENT,
            ),
            Extra(
                28,
                "ACCOUNT MAINTENANCE CHARGES",
                None,
                Decimal("295.00"),
                TxnType.FEE,
                category=FEES,
            ),
        ),
    ),
}


def minimum_due(total: Decimal, currency: str) -> Decimal:
    """5% of the total due, at least the floor, never more than the total."""
    if total <= 0:
        return Decimal("0.00")
    return min(total, max(_money(total * MINIMUM_DUE_RATE), MINIMUM_DUE_FLOOR[currency]))


def last_full_month(today: dt.date) -> tuple[dt.date, dt.date]:
    end = today.replace(day=1) - dt.timedelta(days=1)
    return end.replace(day=1), end


def _money(value: Decimal) -> Decimal:
    return value.quantize(FILS, rounding=ROUND_HALF_UP)


def descriptor(shop_name: str, shop_country: str) -> tuple[str, str]:
    """The merchant name and the bank's description of a charge at `shop_name`."""
    if shop_name in DESCRIPTORS:
        return DESCRIPTORS[shop_name]
    city = CITY.get(shop_country, shop_country)
    return shop_name, f"{shop_name.upper()} {city}"


def _pdf(rows: list[Transaction], card: str, start: dt.date, end: dt.date) -> bytes:
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=595, height=842)
        y = 60.0
        page.insert_text((50, y), "DEMO DATA - not a real statement", fontsize=9)
        y += 30
        page.insert_text((50, y), f"{card} statement", fontsize=16, fontname="hebo")
        y += 22
        page.insert_text((50, y), f"{start:%d/%m/%Y} to {end:%d/%m/%Y}", fontsize=10)
        y += 26
        for row in rows:
            if y > 790:
                break
            sign = "-" if row.direction == Direction.CREDIT.value else ""
            day = row.txn_date or start
            page.insert_text((50, y), f"{day:%d/%m}", fontsize=8)
            page.insert_text((90, y), (row.description_raw or "")[:60], fontsize=8)
            page.insert_text((470, y), f"{sign}{row.amount:,.2f}", fontsize=8)
            y += 13
        out = io.BytesIO()
        pdf.save(out, garbage=3, deflate=True)
        return out.getvalue()


def seed_card_statement(
    db: Session,
    user_id: uuid.UUID,
    home: str,
    seed: int,
    today: dt.date,
    purchases: list[CardPurchase],
    aed_rate: Callable[[str, dt.date], Decimal],
    storage: Storage,
) -> int:
    """Add the demo card, its statement for the last full month and its rows. Returns the number
    of rows. The caller commits."""
    rng = random.Random(f"{seed}:{today.isoformat()}:statement")  # noqa: S311 - demo data
    start, end = last_full_month(today)
    currency = HOME_CURRENCY[home]
    account = Account(
        user_id=user_id,
        bank="Demo Bank",
        country=home,
        type=AccountType.CREDIT_CARD.value,
        last4=DEMO_CARD_LAST4,
        currency=currency,
        nickname="Demo Visa",
    )
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename=DEMO_STATEMENT_FILENAME,
        mime="application/pdf",
        size_bytes=0,
        sha256=hashlib.sha256(f"demo-statement:{user_id}:{start}".encode()).hexdigest(),
        status=DocumentStatus.PROCESSED,
        doc_kind="card_statement",
        page_count=1,
        created_at=dt.datetime.combine(end, dt.time(12), tzinfo=dt.UTC),
    )
    db.add_all([account, document])
    db.flush()
    statement = Statement(
        user_id=user_id,
        document_id=document.id,
        account_id=account.id,
        account_type="credit_card",
        currency=currency,
        period_start=start,
        period_end=end,
        statement_date=end,
        page_count=1,
    )
    db.add(statement)
    db.flush()

    home_rate = aed_rate(currency, end)
    rows: list[Transaction] = []
    in_month = sorted(
        (p for p in purchases if p.invoice.date and start <= p.invoice.date <= end),
        key=lambda p: (p.invoice.date, p.invoice.invoice_no or ""),
    )
    tops = _top_categories(db)
    by_invoice = _invoice_categories(db, [p.invoice.id for p in in_month], tops)
    printed_foreign = False
    for purchase in in_month:
        invoice = purchase.invoice
        if invoice.date is None or invoice.currency is None:
            continue  # every demo invoice has both
        day = invoice.date + dt.timedelta(days=rng.randint(0, MAX_LAG_DAYS))
        merchant, description = descriptor(purchase.shop_name, purchase.shop_country)
        row = _row(user_id, statement, account, day, description, merchant)
        row.reference = invoice.invoice_no  # ground truth for the report only
        row.merchant_country = purchase.shop_country
        row.channel = Channel.POS.value
        row.category_id = by_invoice.get(invoice.id)
        if invoice.currency == currency:
            row.amount = purchase.charged
        else:
            in_aed = purchase.charged * aed_rate(invoice.currency, invoice.date)
            row.amount = _money(in_aed * CARD_MARKUP / home_rate)
            if printed_foreign:
                row.foreign_amount = purchase.charged
                row.foreign_currency = invoice.currency
                row.bank_fx_rate = (row.amount / purchase.charged).quantize(Decimal("0.000001"))
            printed_foreign = True  # the month's first one prints only the card's amount
        rows.append(row)
    for extra in EXTRAS[home]:
        day = start + dt.timedelta(days=extra.day - 1)
        row = _row(user_id, statement, account, day, extra.description, extra.merchant)
        row.amount = extra.amount
        row.direction = extra.direction.value
        row.txn_type = extra.txn_type.value
        if extra.category:
            row.category_id = next((i for i, n in tops.items() if n == extra.category), None)
        _set_status(row, extra.txn_type)
        rows.append(row)

    rows.sort(key=lambda r: (r.txn_date or start, r.description_raw or ""))
    for row_no, row in enumerate(rows, start=1):
        row.row_no = row_no
        row.currency = currency
        row.fx_rate = home_rate
        row.amount_aed = _money(row.amount * home_rate)
    db.add_all(rows)
    db.flush()
    statement.total_debits = sum(
        (r.amount for r in rows if r.direction == Direction.DEBIT.value), Decimal(0)
    )
    statement.total_credits = sum(
        (r.amount for r in rows if r.direction == Direction.CREDIT.value), Decimal(0)
    )
    fees = (TxnType.FEE.value, TxnType.INTEREST.value)
    statement.fees_and_interest = sum((r.amount for r in rows if r.txn_type in fees), Decimal(0))
    statement.purchases = statement.total_debits - statement.fees_and_interest
    statement.payments = statement.total_credits
    payment = next(r for r in rows if r.txn_type == TxnType.CARD_PAYMENT.value)
    statement.previous_balance = payment.amount
    statement.total_due = (
        statement.previous_balance + statement.total_debits - statement.total_credits
    )
    statement.minimum_due = minimum_due(statement.total_due, currency)
    statement.credit_limit = CREDIT_LIMIT[currency]
    statement.due_date = end + dt.timedelta(days=DUE_AFTER_DAYS)
    _store_pdf(storage, document, rows, "Demo Visa ••4242", start, end)
    bank_rows = _seed_bank_statement(db, user_id, home, start, end, home_rate, payment, storage)
    return len(rows) + bank_rows


def _set_status(row: Transaction, txn_type: TxnType) -> None:
    """The spend status the rules give a demo row's type (§10.1)."""
    if txn_type == TxnType.CARD_PAYMENT:
        row.spend_status = SpendStatus.EXCLUDED.value
        row.excluded_reason = ExcludedReason.CARD_PAYMENT.value
        row.merchant_source = MerchantSource.NONE.value
        row.category_id = None
    elif txn_type == TxnType.SALARY:
        row.spend_status = SpendStatus.INCOME.value
        row.merchant_source = MerchantSource.NONE.value
        row.category_id = None
    elif txn_type == TxnType.CASH_WITHDRAWAL:
        row.channel = Channel.ATM.value
        row.merchant_source = MerchantSource.RULE.value
    elif txn_type in (TxnType.FEE, TxnType.INTEREST):
        row.merchant_source = MerchantSource.NONE.value


def _store_pdf(
    storage: Storage,
    document: Document,
    rows: list[Transaction],
    title: str,
    start: dt.date,
    end: dt.date,
) -> None:
    key = original_key(document.user_id, document.id, "pdf")
    stored = storage.save(key, io.BytesIO(_pdf(rows, title, start, end)))
    document.original_key = key
    document.size_bytes = stored.size


def _seed_bank_statement(
    db: Session,
    user_id: uuid.UUID,
    home: str,
    start: dt.date,
    end: dt.date,
    home_rate: Decimal,
    card_payment: Transaction,
    storage: Storage,
) -> int:
    """The demo current account and its month, its card payment paired with the card's credit.
    Returns the number of rows."""
    currency = HOME_CURRENCY[home]
    opening, extras = BANK_EXTRAS[home]
    account = Account(
        user_id=user_id,
        bank="Demo Bank",
        country=home,
        type=AccountType.CURRENT.value,
        last4=DEMO_BANK_LAST4,
        currency=currency,
        nickname="Demo Current",
    )
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename=DEMO_BANK_STATEMENT_FILENAME,
        mime="application/pdf",
        size_bytes=0,
        sha256=hashlib.sha256(f"demo-bank-statement:{user_id}:{start}".encode()).hexdigest(),
        status=DocumentStatus.PROCESSED,
        doc_kind="bank_statement",
        page_count=1,
        created_at=dt.datetime.combine(end, dt.time(12, 5), tzinfo=dt.UTC),
    )
    db.add_all([account, document])
    db.flush()
    statement = Statement(
        user_id=user_id,
        document_id=document.id,
        account_id=account.id,
        account_type="bank_account",
        currency=currency,
        period_start=start,
        period_end=end,
        opening_balance=opening,
        page_count=1,
    )
    db.add(statement)
    db.flush()
    tops = _top_categories(db)
    rows: list[Transaction] = []
    for extra in extras:
        day = start + dt.timedelta(days=extra.day - 1)
        row = _row(user_id, statement, account, day, extra.description, extra.merchant)
        row.amount = extra.amount
        row.direction = extra.direction.value
        row.txn_type = extra.txn_type.value
        if extra.category:
            row.category_id = next((i for i, n in tops.items() if n == extra.category), None)
        _set_status(row, extra.txn_type)
        rows.append(row)
    balance = opening
    for row_no, row in enumerate(sorted(rows, key=lambda r: r.txn_date or start), start=1):
        row.row_no = row_no
        row.currency = currency
        row.fx_rate = home_rate
        row.amount_aed = _money(row.amount * home_rate)
        balance += row.amount if row.direction == Direction.CREDIT.value else -row.amount
        row.balance_after = balance
    db.add_all(rows)
    db.flush()
    statement.total_debits = sum(
        (r.amount for r in rows if r.direction == Direction.DEBIT.value), Decimal(0)
    )
    statement.total_credits = sum(
        (r.amount for r in rows if r.direction == Direction.CREDIT.value), Decimal(0)
    )
    statement.closing_balance = balance
    debit = next(r for r in rows if r.txn_type == TxnType.CARD_PAYMENT.value)
    for side in (debit, card_payment):
        side.txn_type_source = TxnTypeSource.PAIR.value
    db.add(
        TransferPair(
            user_id=user_id,
            debit_txn_id=debit.id,
            credit_txn_id=card_payment.id,
            kind=TransferKind.CARD_PAYMENT.value,
        )
    )
    _store_pdf(storage, document, rows, "Demo Current ••1111", start, end)
    return len(rows)


def _top_categories(db: Session) -> dict[uuid.UUID, str]:
    """Top-level category id → name."""
    rows = db.execute(select(Category.id, Category.name).where(Category.parent_id.is_(None)))
    return {row.id: row.name for row in rows}


def _invoice_categories(
    db: Session, invoice_ids: list[uuid.UUID], tops: dict[uuid.UUID, str]
) -> dict[uuid.UUID, uuid.UUID]:
    """Each invoice's top-level category: the one most of its line totals are under."""
    parents: dict[uuid.UUID, uuid.UUID | None] = {
        row.id: row.parent_id for row in db.execute(select(Category.id, Category.parent_id))
    }

    def top(category_id: uuid.UUID) -> uuid.UUID:
        seen: set[uuid.UUID] = set()
        while category_id not in tops and category_id in parents and category_id not in seen:
            seen.add(category_id)
            parent = parents[category_id]
            if parent is None:
                break
            category_id = parent
        return category_id

    weights: dict[uuid.UUID, dict[uuid.UUID, Decimal]] = {}
    if invoice_ids:
        for invoice_id, category_id, total in db.execute(
            select(LineItem.invoice_id, LineItem.category_id, LineItem.line_total).where(
                LineItem.invoice_id.in_(invoice_ids), LineItem.category_id.is_not(None)
            )
        ):
            if category_id is None:  # not reached: filtered above
                continue
            share = weights.setdefault(invoice_id, {})
            key = top(category_id)
            share[key] = share.get(key, Decimal(0)) + abs(total or Decimal(0))
    return {i: max(w, key=lambda k: (w[k], str(k))) for i, w in weights.items() if w}


def _row(
    user_id: uuid.UUID,
    statement: Statement,
    account: Account,
    day: dt.date,
    description: str,
    merchant: str | None,
) -> Transaction:
    return Transaction(
        user_id=user_id,
        statement_id=statement.id,
        account_id=account.id,
        page_no=1,
        amount_page_no=1,
        txn_date=day,
        post_date=day + dt.timedelta(days=1),
        description_raw=description,
        direction=Direction.DEBIT.value,
        merchant=merchant,
        merchant_source=MerchantSource.RULE.value if merchant else MerchantSource.NONE.value,
        txn_type=TxnType.PURCHASE.value,
        txn_type_source=TxnTypeSource.RULE.value,
        spend_status=SpendStatus.SPEND.value,
    )

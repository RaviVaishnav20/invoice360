"""Save a read statement and its transactions (S-25.2, architecture §9.3, §16).

The statement row is created once per document and part (a PDF joining several statements has
one row per statement, `part_no` 1, 2, … in page order, S-34.7) and updated when the document is
read again; its transactions are then deleted and written again, so running the stage twice never
leaves duplicate rows. Parts an earlier reading had beyond the new count are deleted
(`drop_parts_after`). Everything happens in the stage's own transaction. Rows an earlier
statement of the account already printed are then marked (`app.statements.overlap`, S-25.5),
and instalments and reversals linked (`app.statements.special`, S-25.6).

A row charged in another currency keeps the original amount, currency, the bank's rate and the fee
printed with it (an original "currency" that is the statement's own is not foreign, and is
dropped). A fee the bank prints on its own row right after such a purchase is also noted as the
purchase's `fx_fee`; the fee row itself is saved as usual.

Each transaction is in the statement's currency (else its account's) and is converted to AED at
the rate for its own date (`app.fx.convert.to_aed`; a row without a date uses the statement's end
date). With no rate yet, the AED amount and rate stay null, as for invoices.
"""

import datetime as dt
import uuid
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.fx.convert import FILS, Conversion, to_aed
from app.models import Account, Document, Statement, Transaction
from app.statements.merge import MergedStatement
from app.statements.special import fee_rows, refresh_accounts


def drop_statement(db: Session, document: Document) -> None:
    """Delete the statement (and its transactions) an earlier reading of this document saved, if
    any: it is being read as something else now, or its type can't be told any more. Rows of other
    statements that repeated its rows count again (S-25.5)."""
    drop_parts_after(db, document, 0)


def drop_parts_after(db: Session, document: Document, count: int) -> None:
    """Delete the document's statements numbered above `count` (all of them for 0), with their
    transactions: an earlier reading found more statements in it than this one."""
    gone = db.scalars(
        delete(Statement)
        .where(Statement.document_id == document.id, Statement.part_no > count)
        .returning(Statement.account_id)
    ).all()
    if gone:
        refresh_accounts(db, document.user_id, list(set(gone)))


def statement_account(db: Session, document_id: uuid.UUID) -> uuid.UUID | None:
    """The account of the statements saved for `document_id`, if any (every part of a document
    has the same one)."""
    return db.scalars(
        select(Statement.account_id)
        .where(Statement.document_id == document_id)
        .order_by(Statement.part_no)
    ).first()


# The account-type fields with a column of their own on `statements`.
CARD_COLUMNS = (
    "statement_date",
    "due_date",
    "previous_balance",
    "total_due",
    "minimum_due",
    "credit_limit",
    "purchases",
    "payments",
    "fees_and_interest",
)
TOTAL_COLUMNS = ("total_debits", "total_credits")


def save_statement(
    db: Session,
    document: Document,
    merged: MergedStatement,
    *,
    account: Account | None,
    account_type: str,
    type_key: str | None,
    type_version_id: uuid.UUID | None,
    part_no: int = 1,
) -> Statement:
    """Write `merged` as `document`'s statement number `part_no` and its transactions, replacing
    any earlier ones."""
    statement = db.scalar(
        select(Statement).where(Statement.document_id == document.id, Statement.part_no == part_no)
    )
    earlier_account = statement.account_id if statement is not None else None
    if statement is None:
        statement = Statement(user_id=document.user_id, document_id=document.id, part_no=part_no)
        db.add(statement)
    header = merged.header
    fields = merged.account_fields
    currency = header["currency"] or (account.currency if account is not None else None)

    statement.account_id = account.id if account is not None else None
    statement.account_type = account_type
    statement.currency = currency
    statement.period_start = header["period_start"]
    statement.period_end = header["period_end"]
    statement.opening_balance = header["opening_balance"]
    statement.closing_balance = header["closing_balance"]
    for name in (*CARD_COLUMNS, *TOTAL_COLUMNS):
        setattr(statement, name, getattr(fields, name))
    statement.account_fields = {
        **{k: v for k, v in (fields.model_extra or {}).items() if v not in (None, [], {})},
        **({"extras": merged.extras} if merged.extras else {}),
    }
    statement.page_count = len(merged.pages)
    statement.pages = [page.as_dict() for page in merged.pages]
    statement.type_key = type_key
    statement.type_version_id = type_version_id
    statement.check_status = None  # the balance checks (S-25.3) run on the new rows
    db.flush()

    db.execute(delete(Transaction).where(Transaction.statement_id == statement.id))
    rates: dict[dt.date, Conversion] = {}
    fallback_date = header["period_end"] or document.created_at.astimezone(dt.UTC).date()
    fees = {purchase: merged.rows[fee].amount for fee, purchase in fee_rows(merged.rows).items()}
    for index, row in enumerate(merged.rows):
        row_no = index + 1
        on = row.date or fallback_date
        amount = row.amount
        conversion = convert_amount(db, rates, amount, currency, on)
        foreign = row.foreign_amount is not None and row.foreign_currency != currency
        db.add(
            Transaction(
                user_id=document.user_id,
                statement_id=statement.id,
                account_id=statement.account_id,
                row_no=row_no,
                page_no=row.page_no,
                amount_page_no=row.amount_page,
                txn_date=row.date,
                post_date=row.post_date,
                description_raw=row.description,
                amount=amount,
                direction=row.direction.value,
                currency=currency,
                fx_rate=conversion.fx_rate,
                amount_aed=conversion.grand_total_aed,
                balance_after=row.balance,
                reference=row.reference,
                foreign_amount=row.foreign_amount if foreign else None,
                foreign_currency=row.foreign_currency if foreign else None,
                bank_fx_rate=row.fx_rate if foreign else None,
                fx_fee=row.fx_fee if row.fx_fee is not None else fees.get(index),
                instalment_no=row.instalment_no,
                instalments_total=row.instalments_total,
            )
        )
    db.flush()
    refresh_accounts(db, document.user_id, [earlier_account, statement.account_id])
    return statement


def convert_amount(
    db: Session,
    rates: dict[dt.date, Conversion],
    amount: Decimal,
    currency: str | None,
    on: dt.date,
) -> Conversion:
    """`amount` in AED, looking the rate up once per day; rounded like `to_aed`."""
    if on not in rates:
        rates[on] = to_aed(db, Decimal(1), currency, on)
    rate = rates[on].fx_rate
    if rate is None:
        return rates[on]
    return Conversion(rate, (amount * rate).quantize(FILS, rounding=ROUND_HALF_UP))

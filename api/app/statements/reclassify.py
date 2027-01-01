"""The transactions list and how the user fixes what a transaction is (S-29.3, architecture §10.1,
§12).

- `list_transactions`: the user's statement transactions, newest first, filtered by account, date,
  category, spend status, match status and a search text (merchant or description, or an exact
  amount).
- `match_status`: how a row counts against invoices. In this order: `excluded` (left out of
  spend), `linked` (pays an invoice: an `auto` or `user` link), `suggested` (the engine suggests
  an invoice), `statement_only` (spend or a refund no invoice explains). Income and rows not typed
  yet have none.
- `reclassify`: the user gives a row a type (its spend status follows, §10.1) and, for a row that
  may add to spend, a category. Both are the user's from then on (`txn_type_source` and
  `category_source` `user`): classifying again keeps them, and the row never pairs. The row's
  spend status, the user's transfer pairs and so the ledger are worked out again at once.
- `treat_merchant_as`: "Always treat this merchant as…". Creates or updates the user's merchant
  rule (`merchant_rules`) and gives it to every one of their rows of that merchant now; rows
  classified later read it too (`app.statements.classify`).
- `treat_payee_as`: the same for money sent to someone: creates or updates the payee the row was
  sent to (`payees`), with its kind and whether it counts as spend.
- `answer_card_payment`: the user's answer to "Did this pay card ••4821?" (S-36.5,
  `app.statements.transfers`): yes pairs the purchase with the card's payment, no keeps it a
  purchase. Either way the pairs are worked out again at once.
- `Waiting` (S-36.5): the rows the Overview says are waiting for something: a card payment
  question to answer (`card_payment`), or a type (`type`: the AI couldn't type them yet, so they
  don't count).

Read and written in the user's row-level-security scope; never during an admin's "view as" (§13).
Merchants, descriptions, VPAs and payee names are personal data: never log them.
"""

import datetime as dt
import enum
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import ColumnElement, Select, case, exists, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.categorise.service import load_tree
from app.models import (
    Account,
    CardPaymentQuestion,
    Category,
    MerchantRule,
    Payee,
    PayeeKind,
    PaymentLink,
    QuestionStatus,
    SpendStatus,
    Transaction,
    TransferPair,
    TxnType,
)
from app.models.payment_link import PAYING, LinkStatus
from app.models.statement import USER_TYPES, Statement, TxnTypeSource
from app.sorting import SortOrder, ordered
from app.statements.classify import (
    USER_CATEGORY,
    classify_rows,
    facts_of,
    has_category,
    lock_transactions,
    merchant_pattern,
)
from app.statements.payees import (
    NAME_MAX,
    PayeeError,
    PayeeFields,
    create_payee,
    list_payees,
    pattern_of,
    payee_of,
    update_payee,
)

USER = TxnTypeSource.USER.value
SENT_TO_OTHERS = TxnType.SENT_TO_OTHERS.value
INSTALMENT = TxnType.INSTALMENT.value

NOT_FOUND = "Transaction not found."
BAD_TYPE = "Pick what this transaction is."
BAD_CATEGORY = "Category not found."
NO_CATEGORY = "This kind of transaction has no category."
NO_MERCHANT = "This transaction names no merchant to make a rule for."
NOTHING = "Pick a type or a category for the rule."
NOT_SENT = "Mark it as sent to others first."
NO_PAYEE = "This transaction names nobody to make a payee for."
NOTHING_ASKED = "There's no question about this transaction."


class Match(enum.StrEnum):
    LINKED = "linked"
    SUGGESTED = "suggested"
    STATEMENT_ONLY = "statement_only"
    EXCLUDED = "excluded"


class Waiting(enum.StrEnum):
    CARD_PAYMENT = "card_payment"  # an open card payment question (S-36.5)
    TYPE = "type"  # not typed yet, so not counted (S-36.5)


class ReclassifyError(Exception):
    """A request the user can fix; the message is safe to show."""


class NotFound(Exception):
    pass


# --- the list ----------------------------------------------------------------------------------


def _day() -> ColumnElement[Any]:
    return func.coalesce(Transaction.txn_date, Transaction.post_date)


def _has_link(statuses: Sequence[str]) -> ColumnElement[bool]:
    return exists().where(PaymentLink.txn_id == Transaction.id, PaymentLink.status.in_(statuses))


def match_column() -> ColumnElement[Any]:
    """SQL for `match_status` (see the module)."""
    return case(
        (Transaction.spend_status == SpendStatus.EXCLUDED.value, Match.EXCLUDED.value),
        (_has_link(PAYING), Match.LINKED.value),
        (_has_link((LinkStatus.SUGGESTED.value,)), Match.SUGGESTED.value),
        (
            Transaction.spend_status.in_((SpendStatus.SPEND.value, SpendStatus.REFUND.value)),
            Match.STATEMENT_ONLY.value,
        ),
        else_=None,
    )


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _amount(text: str) -> Decimal | None:
    try:
        value = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


@dataclass(frozen=True)
class Filters:
    account_id: uuid.UUID | None = None
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    category_id: uuid.UUID | None = None
    spend_status: SpendStatus | None = None
    match: Match | None = None
    q: str | None = None
    # Only these rows: the bank and card rows behind an Overview row (S-34.9).
    txn_ids: frozenset[uuid.UUID] | None = None
    waiting: Waiting | None = None


def asked_about() -> ColumnElement[bool]:
    """The row is the purchase of an open card payment question."""
    return exists().where(
        CardPaymentQuestion.user_id == Transaction.user_id,
        CardPaymentQuestion.debit_txn_id == Transaction.id,
        CardPaymentQuestion.status == QuestionStatus.OPEN.value,
    )


def untyped() -> ColumnElement[bool]:
    """Not typed yet, and so neither counted nor left out for a reason (`app.statements.spend`)."""
    return Transaction.txn_type.is_(None) & Transaction.spend_status.is_(None)


def _filtered(
    user_id: uuid.UUID, filters: Filters, match: ColumnElement[Any]
) -> Select[Transaction, Any]:
    query = select(Transaction, match.label("match")).where(Transaction.user_id == user_id)
    day = _day()
    if filters.txn_ids is not None:
        query = query.where(Transaction.id.in_(filters.txn_ids))
    if filters.account_id is not None:
        query = query.where(Transaction.account_id == filters.account_id)
    if filters.date_from is not None:
        query = query.where(day >= filters.date_from)
    if filters.date_to is not None:
        query = query.where(day <= filters.date_to)
    if filters.category_id is not None:
        query = query.where(Transaction.category_id == filters.category_id)
    if filters.spend_status is not None:
        query = query.where(Transaction.spend_status == filters.spend_status.value)
    if filters.match is not None:
        query = query.where(match == filters.match.value)
    if filters.waiting == Waiting.CARD_PAYMENT:
        query = query.where(asked_about())
    elif filters.waiting == Waiting.TYPE:
        query = query.where(untyped())
    text = (filters.q or "").strip()
    if text:
        found: list[ColumnElement[bool]] = [
            Transaction.merchant.ilike(_like(text), escape="\\"),
            Transaction.description_raw.ilike(_like(text), escape="\\"),
        ]
        if (amount := _amount(text)) is not None:
            found += [Transaction.amount == amount, Transaction.amount_aed == amount]
        query = query.where(or_(*found))
    return query


TXN_SORT_KEYS = ("date", "merchant", "account", "type", "category", "amount", "invoice")


def _sort_column(key: str) -> tuple[Any, list[Any]]:
    """The SQL a transaction column sorts by (S-34.13), and the outer joins it needs. Text sorts
    case-blind; the account and category sort by the names the table shows."""
    if key == "merchant":
        return func.lower(func.coalesce(Transaction.merchant, Transaction.description_raw)), []
    if key == "account":
        name = func.lower(func.coalesce(Account.nickname, Account.bank))
        return name, [(Account, Account.id == Transaction.account_id)]
    if key == "type":
        return Transaction.txn_type, []
    if key == "category":
        child, parent = aliased(Category), aliased(Category)
        # concat_ws gives "" for no category: make it a blank so it sorts last.
        label = func.nullif(func.lower(func.concat_ws(" > ", parent.name, child.name)), "")
        return label, [
            (child, child.id == Transaction.category_id),
            (parent, parent.id == child.parent_id),
        ]
    if key == "amount":
        # Mixed currencies compare only in AED; an AED row may not have its AED amount filled in.
        aed = case((func.coalesce(Transaction.currency, "AED") == "AED", Transaction.amount))
        return func.coalesce(Transaction.amount_aed, aed), []
    if key == "invoice":
        return match_column(), []
    return _day(), []


def list_transactions(
    db: Session,
    user_id: uuid.UUID,
    filters: Filters,
    *,
    limit: int,
    offset: int,
    sort: str = "date",
    order: SortOrder = "desc",
) -> tuple[list[tuple[Transaction, str | None]], int]:
    """A page of the user's transactions, newest first unless `sort` (one of `TXN_SORT_KEYS`)
    says otherwise, with each one's match status, and how many there are in all. Blanks sort last
    either way; ties keep the newest-first order, so paging is stable."""
    query = _filtered(user_id, filters, match_column())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    column, joins = _sort_column(sort)
    for target, on in joins:
        query = query.outerjoin(target, on)
    rows = db.execute(
        query.order_by(
            ordered(column, order),
            _day().desc().nulls_last(),
            Transaction.statement_id,
            Transaction.row_no.desc(),
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return [(row, match) for row, match in rows], total


def accounts_of(db: Session, rows: Sequence[Transaction]) -> dict[uuid.UUID, Account]:
    ids = {row.account_id for row in rows if row.account_id}
    return {a.id: a for a in db.scalars(select(Account).where(Account.id.in_(ids)))}


# --- one transaction ---------------------------------------------------------------------------


def get_row(db: Session, user_id: uuid.UUID, txn_id: uuid.UUID) -> Transaction:
    row = db.scalar(
        select(Transaction).where(Transaction.id == txn_id, Transaction.user_id == user_id)
    )
    if row is None:
        raise NotFound(NOT_FOUND)
    return row


def match_of(db: Session, row: Transaction) -> str | None:
    value = db.scalar(select(match_column()).where(Transaction.id == row.id))
    return str(value) if value is not None else None


@dataclass(frozen=True)
class Pair:
    pair: TransferPair
    other: Transaction


def pair_of(db: Session, row: Transaction) -> Pair | None:
    """The transfer pair the row is a side of, with its other side."""
    pair = db.scalar(
        select(TransferPair).where(
            or_(TransferPair.debit_txn_id == row.id, TransferPair.credit_txn_id == row.id)
        )
    )
    if pair is None:
        return None
    other_id = pair.credit_txn_id if pair.debit_txn_id == row.id else pair.debit_txn_id
    return Pair(pair=pair, other=db.get_one(Transaction, other_id))


def account_type_of(db: Session, row: Transaction) -> str | None:
    return db.scalar(select(Statement.account_type).where(Statement.id == row.statement_id))


def pattern_for(db: Session, row: Transaction) -> str:
    """The row's merchant as a rule finds it ("" when the row names none)."""
    return merchant_pattern(facts_of(row, account_type_of(db, row)))


def rule_of(db: Session, user_id: uuid.UUID, row: Transaction) -> MerchantRule | None:
    pattern = pattern_for(db, row)
    if not pattern:
        return None
    return db.scalar(
        select(MerchantRule).where(MerchantRule.user_id == user_id, MerchantRule.pattern == pattern)
    )


def question_of(db: Session, row: Transaction) -> CardPaymentQuestion | None:
    """The open card payment question the row is a side of (S-36.5)."""
    return db.scalar(
        select(CardPaymentQuestion)
        .where(
            CardPaymentQuestion.user_id == row.user_id,
            CardPaymentQuestion.status == QuestionStatus.OPEN.value,
            or_(
                CardPaymentQuestion.debit_txn_id == row.id,
                CardPaymentQuestion.credit_txn_id == row.id,
            ),
        )
        .order_by(CardPaymentQuestion.created_at, CardPaymentQuestion.id)
        .limit(1)
    )


def payee_for(db: Session, user_id: uuid.UUID, row: Transaction) -> Payee | None:
    return payee_of(row, list_payees(db, user_id))


# --- fixing it ---------------------------------------------------------------------------------


def _checked(db: Session, txn_type: str | None, category_id: uuid.UUID | None) -> None:
    if txn_type is not None and txn_type not in USER_TYPES:
        raise ReclassifyError(BAD_TYPE)
    if category_id is not None and load_tree(db).label_of(category_id) is None:
        raise ReclassifyError(BAD_CATEGORY)


def _settle(db: Session, user_id: uuid.UUID, rows: Sequence[Transaction]) -> None:
    """Work out the rows' categories, spend status and the user's transfer pairs again. A row
    that leaves a pair is typed again by the rules (never the AI here)."""
    db.flush()
    classify_rows(db, user_id, rows, use_ai=False)


def reclassify(
    db: Session,
    user_id: uuid.UUID,
    row: Transaction,
    txn_type: str,
    category_id: uuid.UUID | None,
) -> Transaction:
    """Give `row` the user's type and, when it may add to spend, category (None: the one it has,
    or what the rules give it). Commits."""
    lock_transactions(db, user_id)  # before the row changes: see `lock_transactions`
    _checked(db, txn_type, category_id)
    if category_id is not None and not has_category(txn_type, row.direction):
        raise ReclassifyError(NO_CATEGORY)
    row.txn_type, row.txn_type_source = txn_type, USER
    if category_id is not None:
        row.category_id, row.category_source = category_id, USER_CATEGORY
    _settle(db, user_id, [row])
    db.commit()
    db.refresh(row)
    return row


def treat_merchant_as(
    db: Session,
    user_id: uuid.UUID,
    row: Transaction,
    txn_type: str | None,
    category_id: uuid.UUID | None,
) -> tuple[MerchantRule, int]:
    """Create or update the user's rule for the row's merchant, and give it to all of their rows
    of that merchant; an instalment keeps its type (only its category follows the rule). Returns
    the rule and how many rows it now covers. Commits."""
    if txn_type is None and category_id is None:
        raise ReclassifyError(NOTHING)
    lock_transactions(db, user_id)
    _checked(db, txn_type, category_id)
    pattern = pattern_for(db, row)
    if not pattern:
        raise ReclassifyError(NO_MERCHANT)
    rule = rule_of(db, user_id, row)
    if rule is None:
        rule = MerchantRule(user_id=user_id, pattern=pattern)
        db.add(rule)
    rule.name = " ".join((row.merchant or pattern).split())[:255]
    rule.txn_type, rule.category_id = txn_type, category_id
    db.flush()

    rows = _rows_of_merchant(db, user_id, pattern)
    for each in rows:
        # An instalment stays one: its purchase already counts the whole amount (S-36.5, M5).
        if txn_type is not None and each.txn_type != INSTALMENT:
            each.txn_type, each.txn_type_source = txn_type, USER
        if category_id is not None:
            # The rule gives it from now on: a category picked on one row gives way to it.
            each.category_source = None
    _settle(db, user_id, rows)
    db.commit()
    db.refresh(rule)
    return rule, len(rows)


def answer_card_payment(db: Session, user_id: uuid.UUID, row: Transaction, paid: bool) -> None:
    """The user's answer to the row's card payment question: `paid` pairs the purchase with the
    card's payment (both leave spend), otherwise it stays a purchase and isn't asked again. The
    pairs, and so the ledger, are worked out again. Commits."""
    from app.statements.transfers import refresh_pairs  # it imports the classifier this uses

    lock_transactions(db, user_id)
    question = question_of(db, row)
    if question is None:
        raise ReclassifyError(NOTHING_ASKED)
    question.status = (QuestionStatus.YES if paid else QuestionStatus.NO).value
    db.flush()
    refresh_pairs(db, user_id)
    db.commit()


def _rows_of_merchant(db: Session, user_id: uuid.UUID, pattern: str) -> list[Transaction]:
    """The user's rows whose merchant a rule with `pattern` finds."""
    found = db.execute(
        select(Transaction, Statement.account_type)
        .join(Statement, Statement.id == Transaction.statement_id)
        .where(
            Transaction.user_id == user_id,
            Transaction.merchant.is_not(None),
        )
    ).all()
    return [row for row, kind in found if merchant_pattern(facts_of(row, kind)) == pattern]


def treat_payee_as(
    db: Session,
    user_id: uuid.UUID,
    row: Transaction,
    kind: PayeeKind,
    counts_as_spend: bool | None,
) -> Payee:
    """Create or update the payee the row was sent to, with `kind` and whether money sent to them
    counts as spend (None: the kind's default). Their transfers' spend status follows. Commits."""
    if row.txn_type != SENT_TO_OTHERS:
        raise ReclassifyError(NOT_SENT)
    lock_transactions(db, user_id)  # their transfers' spend status is worked out again
    payee = payee_for(db, user_id, row)
    try:
        if payee is not None:
            return update_payee(
                db,
                payee,
                PayeeFields(
                    name=payee.name,
                    pattern=payee.pattern,
                    kind=kind,
                    counts_as_spend=counts_as_spend,
                ),
            )
        name = " ".join((row.merchant or "").split())[:NAME_MAX]
        pattern = pattern_of(row.upi_vpa) if row.upi_vpa else pattern_of(name)
        if not pattern:
            raise ReclassifyError(NO_PAYEE)
        return create_payee(
            db,
            user_id,
            PayeeFields(
                name=name or pattern, pattern=pattern, kind=kind, counts_as_spend=counts_as_spend
            ),
        )
    except PayeeError as exc:
        raise ReclassifyError(str(exc)) from None

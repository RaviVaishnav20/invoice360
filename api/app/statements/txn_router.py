"""Transactions: browse them and fix how they were understood (S-29.3, architecture §12).

    GET  /transactions              the user's statement transactions, newest first, filtered;
                                    `behind` lists those behind an Overview row (S-34.9),
                                    `waiting` those the Overview says wait for the user (S-36.5)
    GET  /transactions/{id}         one: descriptions, links, its transfer pair, card payment
                                    question, payee and rule
    PUT  /transactions/{id}         reclassify: what it is (its spend status follows) and category
    POST /transactions/{id}/card-payment  the answer to "Did this pay card ••4821?" (S-36.5)
    POST /transactions/{id}/rule    "Always treat this merchant (or payee) as…"

The user's own data only: none of these answers while an admin views as a user (§13). The work is
in `app.statements.reclassify`.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.admin.views import USER_TABLES
from app.auth.deps import CurrentUser, UserDB
from app.categorise.service import category_labels
from app.clock import UserTimeZone
from app.matching import views as payment_views
from app.matching.paid_with import account_name
from app.models import PayeeKind, SpendStatus, Transaction
from app.overview.router import OverviewFilters, behind_row
from app.sorting import OrderParam, SortParam, sort_choice
from app.statements import reclassify as service
from app.statements.classify import has_category
from app.statements.reclassify import Filters, Match, Waiting

router = APIRouter(prefix="/transactions", tags=["transactions"], responses={401: {}})


class TxnRow(BaseModel):
    id: uuid.UUID
    statement_id: uuid.UUID
    account_id: uuid.UUID | None
    account: str | None  # "Nickname ••4821", else "Emirates NBD credit card ••4821"
    date: dt.date | None
    merchant: str | None
    description: str | None  # the raw description as printed
    amount: Decimal
    direction: str
    currency: str | None
    amount_aed: Decimal | None
    txn_type: str | None
    txn_type_source: str | None
    spend_status: SpendStatus | None
    excluded_reason: str | None
    category_id: uuid.UUID | None
    category: str | None  # "Parent > Child"
    match: Match | None


class TxnList(BaseModel):
    items: list[TxnRow]
    total: int
    limit: int
    offset: int
    # With `behind` (S-34.9): the name of what the Overview row names by id, as `GET /invoices`.
    behind_name: str | None = None


class PairSide(BaseModel):
    id: uuid.UUID
    date: dt.date | None
    account: str | None
    amount: Decimal
    currency: str | None
    direction: str


class PairOut(BaseModel):
    kind: str  # own_transfer, card_payment, cross_currency
    cost_aed: Decimal | None
    other: PairSide


class QuestionOut(BaseModel):
    """An open card payment question (S-36.5): did the purchase pay the other side's card (or
    move money to that account, `own_transfer`)? `other` is the row on the other side."""

    kind: str  # card_payment or own_transfer: what the two rows become on "yes"
    debit: bool  # this row is the purchase asked about
    other: PairSide


class AnswerIn(BaseModel):
    paid: bool  # yes: it paid the card; no: it's a purchase


class PayeeBrief(BaseModel):
    id: uuid.UUID
    name: str
    kind: PayeeKind
    counts_as_spend: bool


class RuleBrief(BaseModel):
    id: uuid.UUID
    name: str
    txn_type: str | None
    category_id: uuid.UUID | None
    category: str | None


class TxnDetail(TxnRow):
    post_date: dt.date | None
    category_source: str | None
    channel: str | None
    merchant_location: str | None
    merchant_city: str | None
    merchant_country: str | None
    upi_vpa: str | None
    reference: str | None
    foreign_amount: Decimal | None
    foreign_currency: str | None
    fx_fee: Decimal | None
    # Whether a category can be picked for its type (it may add to spend).
    can_have_category: bool
    # Whether "Always treat this merchant as…" can be offered: the row names a merchant.
    has_merchant: bool
    payments: payment_views.TxnPayments
    pair: PairOut | None
    card_payment_question: QuestionOut | None
    payee: PayeeBrief | None
    rule: RuleBrief | None


class ReclassifyIn(BaseModel):
    txn_type: str
    category_id: uuid.UUID | None = None


class RuleIn(BaseModel):
    """`merchant`: a type and/or category for every row of the merchant. `payee`: who the money
    was sent to, and whether it counts as spend (only for a row sent to others)."""

    target: Literal["merchant", "payee"]
    txn_type: str | None = None
    category_id: uuid.UUID | None = None
    payee_kind: PayeeKind | None = None
    counts_as_spend: bool | None = None


class RuleOut(BaseModel):
    rows: int  # rows the rule now covers (merchant rules)
    transaction: TxnDetail


def _rows_out(db: Session, rows: list[tuple[Transaction, str | None]]) -> list[TxnRow]:
    accounts = service.accounts_of(db, [row for row, _ in rows])
    labels = category_labels(db, [row.category_id for row, _ in rows])
    return [
        TxnRow(
            id=row.id,
            statement_id=row.statement_id,
            account_id=row.account_id,
            account=account_name(accounts.get(row.account_id)) if row.account_id else None,
            date=row.txn_date or row.post_date,
            merchant=row.merchant,
            description=row.description_raw,
            amount=row.amount,
            direction=row.direction,
            currency=row.currency,
            amount_aed=row.amount_aed,
            txn_type=row.txn_type,
            txn_type_source=row.txn_type_source,
            spend_status=SpendStatus(row.spend_status) if row.spend_status else None,
            excluded_reason=row.excluded_reason,
            category_id=row.category_id,
            category=labels.get(row.category_id) if row.category_id else None,
            match=Match(match) if match else None,
        )
        for row, match in rows
    ]


def _side(db: Session, other: Transaction) -> PairSide:
    account = service.accounts_of(db, [other]).get(other.account_id) if other.account_id else None
    return PairSide(
        id=other.id,
        date=other.txn_date or other.post_date,
        account=account_name(account),
        amount=other.amount,
        currency=other.currency,
        direction=other.direction,
    )


def _question(db: Session, row: Transaction) -> QuestionOut | None:
    question = service.question_of(db, row)
    if question is None:
        return None
    debit = question.debit_txn_id == row.id
    other = db.get_one(Transaction, question.credit_txn_id if debit else question.debit_txn_id)
    return QuestionOut(kind=question.kind, debit=debit, other=_side(db, other))


def _detail(db: Session, user_id: uuid.UUID, row: Transaction) -> TxnDetail:
    (base,) = _rows_out(db, [(row, service.match_of(db, row))])
    found = service.pair_of(db, row)
    pair = None
    if found is not None:
        pair = PairOut(
            kind=found.pair.kind, cost_aed=found.pair.cost_aed, other=_side(db, found.other)
        )
    payee = service.payee_for(db, user_id, row)
    rule = service.rule_of(db, user_id, row)
    rule_label = (
        category_labels(db, [rule.category_id]).get(rule.category_id)
        if rule is not None and rule.category_id
        else None
    )
    return TxnDetail(
        **base.model_dump(),
        post_date=row.post_date,
        category_source=row.category_source,
        channel=row.channel,
        merchant_location=row.merchant_location,
        merchant_city=row.merchant_city,
        merchant_country=row.merchant_country,
        upi_vpa=row.upi_vpa,
        reference=row.reference,
        foreign_amount=row.foreign_amount,
        foreign_currency=row.foreign_currency,
        fx_fee=row.fx_fee,
        can_have_category=has_category(row.txn_type, row.direction),
        has_merchant=bool(service.pattern_for(db, row)),
        payments=payment_views.txn_payments(db, user_id, row.id),
        pair=pair,
        card_payment_question=_question(db, row),
        payee=(
            PayeeBrief(
                id=payee.id,
                name=payee.name,
                kind=PayeeKind(payee.kind),
                counts_as_spend=payee.counts_as_spend,
            )
            if payee is not None
            else None
        ),
        rule=(
            RuleBrief(
                id=rule.id,
                name=rule.name,
                txn_type=rule.txn_type,
                category_id=rule.category_id,
                category=rule_label,
            )
            if rule is not None
            else None
        ),
    )


def _found(db: Session, user_id: uuid.UUID, txn_id: uuid.UUID) -> Transaction:
    try:
        return service.get_row(db, user_id, txn_id)
    except service.NotFound:
        raise HTTPException(http.HTTP_404_NOT_FOUND, service.NOT_FOUND) from None


@router.get("", response_model=TxnList)
def list_transactions(
    user: CurrentUser,
    db: UserDB,
    filters: OverviewFilters,
    tz: UserTimeZone,
    account_id: uuid.UUID | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    category_id: uuid.UUID | None = None,
    spend_status: SpendStatus | None = None,
    match: Match | None = None,
    waiting: Waiting | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    behind: Annotated[str | None, Query(max_length=300)] = None,
    country: Annotated[list[str] | None, Query()] = None,
    sort: SortParam = None,
    order: OrderParam = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TxnList:
    """Filters combine with AND. `q` searches the merchant and the description, ignoring case,
    or matches an amount exactly (as printed, or in AED).

    `behind` (S-34.9, `app.overview.behind`) lists the bank and card rows behind an Overview row,
    exactly as the Overview counted them: `date_from`, `date_to` and `country` are then the
    Overview's range and countries, and its `exclude_*` filters apply.

    `sort` is one of `TXN_SORT_KEYS` (S-34.13), by default `date` newest first; `amount` sorts by
    the AED amount. Blanks go last either way, and an unknown column or order is a 400."""
    sort_key, sort_order = sort_choice(sort, order, service.TXN_SORT_KEYS, ("date", "desc"))
    row = None
    if behind:
        row = behind_row(
            db,
            USER_TABLES,
            user.id,
            behind,
            filters,
            date_from,
            date_to,
            [c.upper() for c in country or ()],
            tz,
        )
    found = Filters(
        account_id=account_id,
        date_from=None if row else date_from,
        date_to=None if row else date_to,
        category_id=category_id,
        spend_status=spend_status,
        match=match,
        waiting=waiting,
        q=q,
        txn_ids=frozenset(row.found.txn_ids) if row else None,
    )
    rows, total = service.list_transactions(
        db, user.id, found, limit=limit, offset=offset, sort=sort_key, order=sort_order
    )
    return TxnList(
        items=_rows_out(db, rows),
        total=total,
        limit=limit,
        offset=offset,
        behind_name=row.name if row else None,
    )


@router.get("/{txn_id}", response_model=TxnDetail, responses={404: {}})
def get_transaction(txn_id: uuid.UUID, user: CurrentUser, db: UserDB) -> TxnDetail:
    return _detail(db, user.id, _found(db, user.id, txn_id))


@router.put("/{txn_id}", response_model=TxnDetail, responses={400: {}, 404: {}})
def reclassify_transaction(
    txn_id: uuid.UUID, body: ReclassifyIn, user: CurrentUser, db: UserDB
) -> TxnDetail:
    """Set what the transaction is and, for one that may add to spend, its category. The spend
    ledger and every dashboard read the change at once."""
    row = _found(db, user.id, txn_id)
    try:
        row = service.reclassify(db, user.id, row, body.txn_type, body.category_id)
    except service.ReclassifyError as exc:
        db.rollback()
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    return _detail(db, user.id, row)


@router.post("/{txn_id}/card-payment", response_model=TxnDetail, responses={400: {}, 404: {}})
def answer_card_payment(
    txn_id: uuid.UUID, body: AnswerIn, user: CurrentUser, db: UserDB
) -> TxnDetail:
    """The answer to the row's card payment question (S-36.5): `paid` pairs the purchase with
    the card's payment, otherwise it stays a purchase and isn't asked again."""
    row = _found(db, user.id, txn_id)
    try:
        service.answer_card_payment(db, user.id, row, body.paid)
    except service.ReclassifyError as exc:
        db.rollback()
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    db.refresh(row)
    return _detail(db, user.id, row)


@router.post("/{txn_id}/rule", response_model=RuleOut, responses={400: {}, 404: {}})
def treat_as(txn_id: uuid.UUID, body: RuleIn, user: CurrentUser, db: UserDB) -> RuleOut:
    """ "Always treat this merchant (or payee) as…": creates or updates the rule and applies it
    to the user's matching transactions now."""
    row = _found(db, user.id, txn_id)
    covered = 0
    try:
        if body.target == "merchant":
            _rule, covered = service.treat_merchant_as(
                db, user.id, row, body.txn_type, body.category_id
            )
        else:
            if body.payee_kind is None:
                raise service.ReclassifyError("Pick who this payee is.")
            service.treat_payee_as(db, user.id, row, body.payee_kind, body.counts_as_spend)
    except service.ReclassifyError as exc:
        db.rollback()
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    db.refresh(row)
    return RuleOut(rows=covered, transaction=_detail(db, user.id, row))

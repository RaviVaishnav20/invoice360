"""The statement review API (S-25.3, architecture §9.3).

    GET /statements/{id}                      the statement: totals, checks, every row and its check
    PUT /statements/{id}                      save the totals; the checks run again
    PUT /statements/{id}/transactions/{tid}   save one row; the checks run again
    POST /statements/{id}/transactions/{tid}/not-repeat
                                              "Not a repeat": a row taken for a repeat of an
                                              earlier statement's counts again (S-36.4)
    POST /statements/{id}/transfer-prompts/{pid}/add-account
                                              "Yes": add the account a probable own transfer
                                              went to (S-27.3)
    POST /statements/{id}/transfer-prompts/{pid}/account
                                              "Which account?": the user's account it went to
                                              (S-34.8)
    POST /statements/{id}/transfer-prompts/{pid}/not-mine
                                              "Not mine": it was sent to someone else

The signed-in user's own statements only, read in their row-level-security scope. An admin's
"view as" never opens a statement (§13). Every changed value becomes a correction
(`app.statements.review`), and the document moves to `needs_review` or `processed` to match the
checks.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi import status as http
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import CurrentUser, UserDB
from app.categorise.service import category_labels
from app.matching.views import payment_states
from app.models import (
    Account,
    Document,
    MerchantSource,
    SpendStatus,
    Statement,
    Transaction,
    TransferPair,
    TransferPrompt,
    TxnType,
)
from app.models.statement import Direction
from app.statements.accounts import account_label
from app.statements.classify import needs_work
from app.statements.probable import (
    NoSuchAccount,
    PromptError,
    add_account,
    answer_with,
    not_mine,
    prompt_of,
)
from app.statements.review import (
    EDITABLE,
    HeaderEdit,
    NotARepeat,
    NotEditable,
    RowEdit,
    apply_header_edit,
    apply_row_edit,
    not_a_repeat,
    transactions_of,
)
from app.statements.tasks import queue_merchants

router = APIRouter(prefix="/statements", tags=["statements"], responses={401: {}})

NOT_FOUND = "Statement not found."
ROW_NOT_FOUND = "Transaction not found."
NOT_EDITABLE = "This statement is being read again. Try again in a moment."
PROMPT_NOT_FOUND = "This transfer was already sorted out."
NOT_REPEAT = "This row isn't marked as a repeat."


class CheckOut(BaseModel):
    name: str
    printed: Decimal | None
    expected: Decimal | None
    ok: bool


class PageOut(BaseModel):
    page_no: int
    check: str  # ok, mismatch or none
    totals: dict[str, Decimal | None]
    read_from: str = "image"  # text, image or text_then_image (S-34.24)


class TransactionOut(BaseModel):
    id: uuid.UUID
    row_no: int
    page_no: int
    amount_page_no: int
    date: dt.date | None
    description: str | None
    debit: Decimal | None
    credit: Decimal | None
    balance: Decimal | None
    expected_balance: Decimal | None
    amount_aed: Decimal | None
    check: str | None  # ok, failed or none
    # Already on an earlier statement of the account (S-25.5): shown, but never counted.
    duplicate: bool
    # Card quirks (S-25.6). `instalment`: linked (its purchase counts instead), not_found (its
    # purchase isn't in any statement yet, so it counts) or booking (the credit moving a purchase
    # into a plan). `reversal`: reverses (this credit cancels a charge) or reversed (this charge is
    # cancelled). Charged in another currency: the original amount, currency, bank rate and fee.
    instalment: str | None = None
    instalment_no: int | None = None
    instalments_total: int | None = None
    reversal: str | None = None
    foreign_amount: Decimal | None = None
    foreign_currency: str | None = None
    bank_fx_rate: Decimal | None = None
    fx_fee: Decimal | None = None
    # Whether it counts (as spending, a refund or income): its spend status isn't excluded (S-26.2),
    # or, before it has one, `app.statements.special.counts`.
    counted: bool = True
    # The merchant read from the description (S-26.1): how it was paid, the name, its branch or
    # mall, city and country. Null until worked out, or when it names no merchant.
    channel: str | None = None
    merchant: str | None = None
    merchant_location: str | None = None
    merchant_city: str | None = None
    merchant_country: str | None = None
    # What it is and how it counts (S-26.2): the type (`TxnType`), the category's "Parent > Child"
    # label, the spend status (spend, refund, income, excluded) and, when excluded, why. Null
    # until worked out.
    txn_type: str | None = None
    category: str | None = None
    spend_status: str | None = None
    excluded_reason: str | None = None
    # One side of a pair of the user's own accounts (S-27.1, S-27.2): its kind (own_transfer,
    # card_payment, cross_currency, exchange_house) and, across currencies, what the move cost in
    # AED (spend under "Bank and transfer fees").
    transfer_kind: str | None = None
    transfer_cost_aed: Decimal | None = None
    # Invoices it pays (S-28.2): linked (a link pays from it) or suggested (the engine suggests
    # an invoice for it). Null otherwise.
    payment: str | None = None


class TransferPromptOut(BaseModel):
    """A probable own transfer on this statement (S-27.3). `state`: ask ("Add it?") or waiting
    (the account is in the app; its statement isn't yet). `account_label` names the user's
    account in the waiting state."""

    id: uuid.UUID
    transaction_id: uuid.UUID
    bank: str | None
    last4: str | None
    state: str
    account_id: uuid.UUID | None  # the user's account it went to, in the waiting state
    account_label: str | None


class PromptAccountIn(BaseModel):
    account_id: uuid.UUID


class StatementOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    document_status: str
    editable: bool
    account_id: uuid.UUID | None  # the account the statement is of
    account_label: str | None
    account_type: str  # bank_account or credit_card
    currency: str | None
    period_start: dt.date | None
    period_end: dt.date | None
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    previous_balance: Decimal | None
    total_due: Decimal | None
    purchases: Decimal | None
    payments: Decimal | None
    fees_and_interest: Decimal | None
    total_debits: Decimal | None
    total_credits: Decimal | None
    check_status: str | None  # ok, failed or none
    checks: list[CheckOut]
    pages: list[PageOut]
    transactions: list[TransactionOut]
    transfer_prompts: list[TransferPromptOut] = []


def _instalment(row: Transaction, payment: str | None = None) -> str | None:
    """`linked` also when it pays off an invoice (S-34.26): the invoice counts instead."""
    if row.txn_type != TxnType.INSTALMENT.value:
        return None
    if row.direction == Direction.CREDIT.value:
        return "booking"
    return "linked" if row.instalment_of_id is not None or payment == "linked" else "not_found"


def _transaction_out(
    row: Transaction,
    reversed_ids: set[uuid.UUID],
    labels: dict[uuid.UUID, str],
    transfers: dict[uuid.UUID, TransferPair],
    payments: dict[uuid.UUID, str],
) -> TransactionOut:
    debit = row.direction == Direction.DEBIT.value
    instalment = _instalment(row, payments.get(row.id))
    reversal = (
        "reverses"
        if row.reversal_of_id is not None
        else "reversed"
        if row.id in reversed_ids
        else None
    )
    return TransactionOut(
        id=row.id,
        row_no=row.row_no,
        page_no=row.page_no,
        amount_page_no=row.amount_page_no,
        date=row.txn_date,
        description=row.description_raw,
        debit=row.amount if debit else None,
        credit=None if debit else row.amount,
        balance=row.balance_after,
        expected_balance=row.expected_balance,
        amount_aed=row.amount_aed,
        check=row.check,
        duplicate=row.duplicate_of_id is not None,
        instalment=instalment,
        instalment_no=row.instalment_no,
        instalments_total=row.instalments_total,
        reversal=reversal,
        foreign_amount=row.foreign_amount,
        foreign_currency=row.foreign_currency,
        bank_fx_rate=row.bank_fx_rate,
        fx_fee=row.fx_fee,
        counted=row.spend_status != SpendStatus.EXCLUDED.value
        if row.spend_status is not None
        else row.duplicate_of_id is None
        and reversal is None
        and instalment not in ("linked", "booking"),
        channel=row.channel,
        merchant=row.merchant,
        merchant_location=row.merchant_location,
        merchant_city=row.merchant_city,
        merchant_country=row.merchant_country,
        txn_type=row.txn_type,
        category=labels.get(row.category_id) if row.category_id else None,
        spend_status=row.spend_status,
        excluded_reason=row.excluded_reason,
        transfer_kind=transfers[row.id].kind if row.id in transfers else None,
        transfer_cost_aed=transfers[row.id].cost_aed if row.id in transfers else None,
        payment=payments.get(row.id),
    )


def _page_out(page: dict[str, Any]) -> PageOut:
    return PageOut(
        page_no=page["page_no"],
        check=page.get("check", "none"),
        totals=page.get("totals") or {},
        read_from=page.get("read_from") or "image",
    )


def statement_out(db: Session, statement: Statement) -> StatementOut:
    status: str = db.scalars(
        select(Document.status).where(
            Document.id == statement.document_id, Document.user_id == statement.user_id
        )
    ).one()
    account = db.get(Account, statement.account_id) if statement.account_id else None
    rows = transactions_of(db, statement)
    reversed_ids = {
        r
        for r in db.scalars(
            select(Transaction.reversal_of_id).where(
                Transaction.user_id == statement.user_id,
                Transaction.reversal_of_id.in_([r.id for r in rows]),
            )
        )
        if r is not None
    }
    labels = category_labels(db, (r.category_id for r in rows))
    ids = [r.id for r in rows]
    transfers = {
        side: pair
        for pair in db.scalars(
            select(TransferPair).where(
                TransferPair.user_id == statement.user_id,
                TransferPair.debit_txn_id.in_(ids) | TransferPair.credit_txn_id.in_(ids),
            )
        )
        for side in (pair.debit_txn_id, pair.credit_txn_id)
    }
    prompts = db.scalars(
        select(TransferPrompt).where(
            TransferPrompt.user_id == statement.user_id, TransferPrompt.txn_id.in_(ids)
        )
    ).all()
    payments = payment_states(db, ids)
    order = {r.id: r.row_no for r in rows}
    prompt_accounts = {
        a.id: a
        for a in db.scalars(
            select(Account).where(
                Account.user_id == statement.user_id,
                Account.id.in_([p.account_id for p in prompts if p.account_id]),
            )
        )
    }
    return StatementOut(
        id=statement.id,
        document_id=statement.document_id,
        document_status=status,
        editable=status in EDITABLE,
        account_id=statement.account_id,
        account_label=account_label(account) if account else None,
        account_type=statement.account_type,
        currency=statement.currency,
        period_start=statement.period_start,
        period_end=statement.period_end,
        opening_balance=statement.opening_balance,
        closing_balance=statement.closing_balance,
        previous_balance=statement.previous_balance,
        total_due=statement.total_due,
        purchases=statement.purchases,
        payments=statement.payments,
        fees_and_interest=statement.fees_and_interest,
        total_debits=statement.total_debits,
        total_credits=statement.total_credits,
        check_status=statement.check_status,
        checks=[CheckOut.model_validate(c) for c in statement.checks],
        pages=[_page_out(p) for p in statement.pages],
        transactions=[_transaction_out(r, reversed_ids, labels, transfers, payments) for r in rows],
        transfer_prompts=[
            _prompt_out(p, prompt_accounts.get(p.account_id) if p.account_id else None)
            for p in sorted(prompts, key=lambda p: order[p.txn_id])
        ],
    )


def _prompt_out(prompt: TransferPrompt, account: Account | None) -> TransferPromptOut:
    return TransferPromptOut(
        id=prompt.id,
        transaction_id=prompt.txn_id,
        bank=prompt.bank,
        last4=prompt.last4,
        state="waiting" if account is not None else "ask",
        account_id=account.id if account is not None else None,
        account_label=account_label(account) if account is not None else None,
    )


def _found(db: Session, user_id: uuid.UUID, statement_id: uuid.UUID) -> Statement:
    statement = db.scalar(
        select(Statement).where(Statement.id == statement_id, Statement.user_id == user_id)
    )
    if statement is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return statement


def _row(
    db: Session, user_id: uuid.UUID, statement: Statement, transaction_id: uuid.UUID
) -> Transaction:
    row = db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id,
            Transaction.statement_id == statement.id,
            Transaction.user_id == user_id,
        )
    )
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, ROW_NOT_FOUND)
    return row


@router.get("/{statement_id}", response_model=StatementOut, responses={404: {}})
def read_statement(statement_id: uuid.UUID, user: CurrentUser, db: UserDB) -> StatementOut:
    return statement_out(db, _found(db, user.id, statement_id))


@router.put("/{statement_id}", response_model=StatementOut, responses={404: {}, 409: {}, 422: {}})
def save_statement_totals(
    statement_id: uuid.UUID, edit: HeaderEdit, user: CurrentUser, db: UserDB
) -> StatementOut:
    """Save the totals form. Every changed value becomes a correction; the checks run again."""
    statement = _found(db, user.id, statement_id)
    try:
        apply_header_edit(db, statement, edit)
    except NotEditable:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_EDITABLE) from None
    db.commit()
    db.refresh(statement)
    return statement_out(db, statement)


@router.put(
    "/{statement_id}/transactions/{transaction_id}",
    response_model=StatementOut,
    responses={404: {}, 409: {}, 422: {}},
)
def save_statement_row(
    statement_id: uuid.UUID,
    transaction_id: uuid.UUID,
    edit: RowEdit,
    user: CurrentUser,
    db: UserDB,
) -> StatementOut:
    """Save one row. Every changed value becomes a correction; the checks run again."""
    statement = _found(db, user.id, statement_id)
    row = _row(db, user.id, statement, transaction_id)
    try:
        changed = apply_row_edit(db, statement, row, edit)
    except NotEditable:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_EDITABLE) from None
    db.commit()
    if any(p.endswith((".description", ".direction")) for p in changed) and (
        row.merchant_source == MerchantSource.TEXT.value or needs_work(row)
    ):
        queue_merchants(user.id, statement.id)
    db.refresh(statement)
    return statement_out(db, statement)


@router.post(
    "/{statement_id}/transactions/{transaction_id}/not-repeat",
    response_model=StatementOut,
    responses={404: {}, 409: {}},
)
def mark_not_repeat(
    statement_id: uuid.UUID, transaction_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> StatementOut:
    """Not a repeat: the row is a transaction of its own and counts, and stays so (S-36.4)."""
    statement = _found(db, user.id, statement_id)
    row = _row(db, user.id, statement, transaction_id)
    try:
        not_a_repeat(db, statement, row)
    except NotARepeat:
        db.rollback()
        raise HTTPException(http.HTTP_409_CONFLICT, NOT_REPEAT) from None
    db.commit()
    db.refresh(statement)
    return statement_out(db, statement)


def _prompt(
    db: Session, user_id: uuid.UUID, statement: Statement, prompt_id: uuid.UUID
) -> TransferPrompt:
    prompt = prompt_of(db, user_id, prompt_id)
    row = db.get(Transaction, prompt.txn_id) if prompt is not None else None
    if prompt is None or row is None or row.statement_id != statement.id:
        raise HTTPException(http.HTTP_404_NOT_FOUND, PROMPT_NOT_FOUND)
    return prompt


@router.post(
    "/{statement_id}/transfer-prompts/{prompt_id}/add-account",
    response_model=StatementOut,
    responses={400: {}, 404: {}},
)
def add_prompt_account(
    statement_id: uuid.UUID, prompt_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> StatementOut:
    """Answer "Yes": add the account. The row stays left out until its statement arrives."""
    statement = _found(db, user.id, statement_id)
    try:
        add_account(db, user.id, _prompt(db, user.id, statement, prompt_id))
    except PromptError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    db.refresh(statement)
    return statement_out(db, statement)


@router.post(
    "/{statement_id}/transfer-prompts/{prompt_id}/account",
    response_model=StatementOut,
    responses={400: {}, 404: {}},
)
def prompt_account(
    statement_id: uuid.UUID,
    prompt_id: uuid.UUID,
    body: PromptAccountIn,
    user: CurrentUser,
    db: UserDB,
) -> StatementOut:
    """Answer "Which account?" with one of the user's accounts (S-34.8). The row stays left out
    until that account's statement arrives."""
    statement = _found(db, user.id, statement_id)
    try:
        answer_with(db, user.id, _prompt(db, user.id, statement, prompt_id), body.account_id)
    except NoSuchAccount as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except PromptError as exc:
        raise HTTPException(http.HTTP_400_BAD_REQUEST, str(exc)) from None
    db.refresh(statement)
    return statement_out(db, statement)


@router.post(
    "/{statement_id}/transfer-prompts/{prompt_id}/not-mine",
    response_model=StatementOut,
    responses={404: {}},
)
def prompt_not_mine(
    statement_id: uuid.UUID, prompt_id: uuid.UUID, user: CurrentUser, db: UserDB
) -> StatementOut:
    """Answer "Not mine": sent to someone else, counted under "Transfers to others"."""
    statement = _found(db, user.id, statement_id)
    not_mine(db, user.id, _prompt(db, user.id, statement, prompt_id))
    db.refresh(statement)
    return statement_out(db, statement)

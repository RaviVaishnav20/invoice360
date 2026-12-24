"""Two overlapping statements of one account saved at the same time (REVIEW.md H8).

Each statement is saved in its own transaction, as two `llm` workers would. The first stays
uncommitted while the second works out its overlaps; the shared row must still count once.
"""

import datetime as dt
import threading
import time
import uuid
from decimal import Decimal

from sqlalchemy import Engine, case, func, select, text
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Account, Statement, Transaction, User
from app.statements.special import counts, refresh_accounts
from tests.helpers import make_user
from tests.pipeline_helpers import make_document

D = Decimal


def add_statement(db: Session, user_id: uuid.UUID, account_id: uuid.UUID) -> uuid.UUID:
    """One statement with the shared AED 8,000 row; flushed, not committed."""
    document = make_document(user_id)
    statement = Statement(
        user_id=user_id,
        document_id=document.id,
        account_id=account_id,
        account_type="bank_account",
        page_count=1,
    )
    db.add(statement)
    db.flush()
    row = Transaction(
        user_id=user_id,
        statement_id=statement.id,
        account_id=account_id,
        row_no=1,
        page_no=1,
        txn_date=dt.date(2026, 1, 10),
        description_raw="RENT PAYMENT JANUARY",
        amount=D("8000.00"),
        direction="debit",
        currency="AED",
        amount_aed=D("8000.00"),
    )
    db.add(row)
    db.flush()
    return row.id


def waiting_on_a_lock(owner_engine: Engine) -> bool:
    with owner_engine.connect() as conn:
        return bool(
            conn.scalar(text("SELECT count(*) FROM pg_locks WHERE NOT granted AND pid <> 0"))
        )


def counted(user_id: uuid.UUID) -> Decimal:
    signed = case((Transaction.direction == "debit", Transaction.amount), else_=-Transaction.amount)
    with user_session(user_id) as db:
        return db.scalar(select(func.coalesce(func.sum(signed), 0)).where(counts())) or D(0)


def test_two_overlapping_statements_saved_at_once_count_the_shared_row_once(
    db: Session, owner_engine: Engine
) -> None:
    asha: User = make_user(db, email="asha@example.com", name="Asha")
    with user_session(asha.id) as setup:
        account = Account(
            user_id=asha.id, bank="FAB", country="AE", type="savings", last4="1234", currency="AED"
        )
        setup.add(account)
        setup.commit()
        account_id = account.id

    errors: list[Exception] = []

    def second_worker() -> None:
        try:
            with user_session(asha.id) as other:
                add_statement(other, asha.id, account_id)
                refresh_accounts(other, asha.id, [account_id])
                other.commit()
        except Exception as exc:  # noqa: BLE001 - surfaced by the main thread
            errors.append(exc)

    with user_session(asha.id) as first:
        add_statement(first, asha.id, account_id)
        refresh_accounts(first, asha.id, [account_id])
        # The first worker is still busy (its AI calls) when the second one saves.
        worker = threading.Thread(target=second_worker)
        worker.start()
        deadline = time.monotonic() + 10
        while not waiting_on_a_lock(owner_engine):
            assert time.monotonic() < deadline, "the second worker never waited for the first"
            assert worker.is_alive(), errors
            time.sleep(0.05)
        first.commit()
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert not errors, errors

    assert counted(asha.id) == D("8000.00")

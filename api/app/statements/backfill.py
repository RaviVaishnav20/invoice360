"""Naming the merchants of transactions already in the database (S-26.1, `make name-merchants`),
and typing them (S-26.2, `make classify-transactions`).

New and re-read statements get merchant names in the pipeline; this fills in the rows saved before,
and asks again about rows that were left with their tidied text (an AI call that failed). It goes
one user (and one statement) at a time, and only through statements with such rows, so running it
again only redoes rows still unnamed. Texts the rules and the cache don't know make real `merchant`
AI calls.

`classify` does the same for types, categories and spend statuses (`app.statements.classify`): it
names any merchant still missing first, then goes through statements with a row that has no type,
no status, or a merchant's type without a category. Rows the rules and the caches don't know make
real `txn_type` AI calls. Then it works out each user's transfer pairs (S-27.1), so rows saved
before pairing existed are paired too.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import or_, select

from app.db import get_sessionmaker, user_session
from app.models import MerchantSource, Statement, Transaction, User
from app.statements.classify import classify_statement, needs_work_sql
from app.statements.merchants import name_statement
from app.statements.transfers import refresh_pairs

log = logging.getLogger(__name__)


@dataclass
class BackfillResult:
    users: int = 0
    statements: int = 0
    by_source: dict[str, int] = field(default_factory=dict)
    asked: int = 0
    pairs: int = 0


def backfill(*, use_ai: bool = True) -> BackfillResult:
    """Name the merchants of every user's transactions that have none yet."""
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    out = BackfillResult(users=len(user_ids))
    for user_id in user_ids:
        _backfill_user(user_id, out, use_ai=use_ai)
    log.info(
        "merchants: backfilled %d statement(s) for %d user(s): %s, %d asked",
        out.statements,
        out.users,
        out.by_source,
        out.asked,
    )
    return out


def _backfill_user(user_id: uuid.UUID, out: BackfillResult, *, use_ai: bool) -> None:
    with user_session(user_id) as db:
        unnamed = select(Transaction.statement_id).where(
            Transaction.user_id == user_id,
            or_(
                Transaction.merchant_source.is_(None),
                Transaction.merchant_source == MerchantSource.TEXT.value,
            ),
        )
        statements = db.scalars(
            select(Statement).where(Statement.id.in_(unnamed)).order_by(Statement.created_at)
        ).all()
        for statement in statements:
            result = name_statement(db, statement, use_ai=use_ai, only_missing=True)
            db.commit()  # one statement at a time: an interrupted run keeps what it did
            out.statements += 1
            out.asked += result.asked
            for source, n in result.by_source.items():
                out.by_source[source] = out.by_source.get(source, 0) + n


def classify(*, use_ai: bool = True) -> BackfillResult:
    """Type, categorise and set the spend status of every user's transactions that need it."""
    named = backfill(use_ai=use_ai)  # the types read the merchant names
    out = BackfillResult(users=named.users)
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    for user_id in user_ids:
        _classify_user(user_id, out, use_ai=use_ai)
    log.info(
        "classify: backfilled %d statement(s) for %d user(s): %s, %d asked, %d transfer pair(s)",
        out.statements,
        out.users,
        out.by_source,
        out.asked,
        out.pairs,
    )
    return out


def _classify_user(user_id: uuid.UUID, out: BackfillResult, *, use_ai: bool) -> None:
    with user_session(user_id) as db:
        todo = select(Transaction.statement_id).where(
            Transaction.user_id == user_id, needs_work_sql()
        )
        statements = db.scalars(
            select(Statement).where(Statement.id.in_(todo)).order_by(Statement.created_at)
        ).all()
        for statement in statements:
            result = classify_statement(db, statement, use_ai=use_ai, only_missing=True)
            db.commit()
            out.statements += 1
            out.asked += result.asked
            for source, n in result.by_source.items():
                out.by_source[source] = out.by_source.get(source, 0) + n
        out.pairs += refresh_pairs(db, user_id, use_ai=use_ai).pairs
        db.commit()

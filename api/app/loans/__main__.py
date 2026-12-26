"""Loans from the command line (S-34.19, `make detect-loans`).

python -m app.loans detect   type every user's statement rows again with the rules (no AI), so
                             loan payments and disbursals saved before loans existed are found,
                             then group them into loans
"""

import argparse
import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import select

from app.db import get_sessionmaker, user_session
from app.loans.detect import detect_loans
from app.models import Statement, Transaction, User
from app.statements.classify import classify_rows


@dataclass
class Totals:
    users: int = 0
    loans: int = 0
    closed: int = 0
    created: int = 0


def detect_user(user_id: uuid.UUID, totals: Totals) -> None:
    """Classify the user's rows again, one statement at a time, without AI (the v2 rules type
    loan rows; the user's own types and pairs are kept), then work out their loans."""
    with user_session(user_id) as db:
        statement_ids = list(
            db.scalars(
                select(Statement.id)
                .where(Statement.user_id == user_id)
                .order_by(Statement.created_at, Statement.id)
            )
        )
        for statement_id in statement_ids:
            rows = db.scalars(
                select(Transaction)
                .where(Transaction.user_id == user_id, Transaction.statement_id == statement_id)
                .order_by(Transaction.row_no)
            ).all()
            classify_rows(db, user_id, rows, use_ai=False, pair=False)
            db.commit()  # one statement at a time: an interrupted run keeps what it did
        from app.statements.transfers import refresh_pairs

        refresh_pairs(db, user_id, use_ai=False)
        result = detect_loans(db, user_id)
        db.commit()
    totals.loans += result.loans
    totals.closed += result.closed
    totals.created += result.created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.loans", description="Loans")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("detect", help="find loans in every user's bank statements (no AI)")
    parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    with get_sessionmaker()() as db:
        user_ids = list(db.scalars(select(User.id).order_by(User.created_at)))
    totals = Totals(users=len(user_ids))
    for user_id in user_ids:
        detect_user(user_id, totals)
    print(
        f"Found {totals.loans} loan(s) for {totals.users} user(s): {totals.closed} closed, "
        f"{totals.created} new."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

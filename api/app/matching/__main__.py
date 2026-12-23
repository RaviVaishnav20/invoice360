"""Matching invoices and transactions from the command line (S-28.1).

python -m app.matching refresh [--email E]   work out every user's links again (or one user's)
python -m app.matching report [--email E]    per user, the card-paid invoices of the latest
                                             statement's month: linked, suggested, missed, and
                                             links that are wrong (demo data only)
"""

import argparse
import logging

from sqlalchemy import select

from app.db import get_sessionmaker, user_session
from app.matching.engine import refresh_links
from app.matching.report import render, report
from app.models import User


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.matching", description="Matching")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("refresh", "link invoices to the transactions that paid them again"),
        ("report", "how the latest statement month's card-paid invoices matched"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--email", help="only this user")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    with get_sessionmaker()() as db:
        query = select(User.id, User.email).order_by(User.created_at)
        if args.email:
            query = query.where(User.email == args.email.strip().lower())
        users = db.execute(query).all()
    if not users:
        print("No such user.")
        return 1
    for user_id, email in users:
        with user_session(user_id) as db:
            if args.command == "refresh":
                done = refresh_links(db, user_id)
                db.commit()
                print(f"{email}: {done.linked} linked, {done.suggested} suggested.")
            else:
                print(render(email, report(db, user_id)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

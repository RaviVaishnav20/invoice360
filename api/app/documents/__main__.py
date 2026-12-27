"""Documents from the command line (S-34.26).

python -m app.documents leave-out-moved --email E                 list a user's invoices that look
                                                                  like card bill payments or own
                                                                  transfers; changes nothing
python -m app.documents leave-out-moved --email E --apply         leave the sure ones out
python -m app.documents leave-out-moved --email E --ids A B       leave exactly these ones out

Uses saved data only, no AI. "Process anyway" on a document counts it again.
"""

import argparse
import logging

from sqlalchemy import select

from app.db import get_sessionmaker, user_session
from app.documents.money_moved import Found, find, leave_out
from app.models import User


def _line(item: Found) -> str:
    day = item.day.isoformat() if item.day else "no date"
    mark = "sure " if item.sure else "check"
    return (
        f"{str(item.document_id)[:8]}  {mark}  {day:10}  {item.currency or '':3} "
        f"{item.total:>12}  {item.merchant or '-'}  ({item.reason})"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.documents", description="Documents")
    commands = parser.add_subparsers(dest="command", required=True)
    moved = commands.add_parser("leave-out-moved", help="card bill payments and own transfers")
    moved.add_argument("--email", required=True)
    choice = moved.add_mutually_exclusive_group()
    choice.add_argument("--apply", action="store_true", help="leave the sure ones out")
    choice.add_argument("--ids", nargs="+", default=[], help="leave these out (IDs as listed)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    with get_sessionmaker()() as db:
        user_id = db.scalar(select(User.id).where(User.email == args.email.strip().lower()))
    if user_id is None:
        print("No such user.")
        return 1
    with user_session(user_id) as db:
        found = find(db, user_id)
        chosen = [f for f in found if f.sure] if args.apply else []
        for wanted in args.ids:
            matches = [f for f in found if str(f.document_id).startswith(wanted.lower())]
            if len(matches) != 1:
                print(f"{wanted}: not one of the documents listed. Nothing changed.")
                return 1
            chosen += [m for m in matches if m not in chosen]
        for item in found:
            print(_line(item))
        if not (args.apply or args.ids):
            sure = sum(f.sure for f in found)
            print(f"{len(found)} found, {sure} sure. Nothing changed.")
            return 0
        done = leave_out(db, user_id, chosen)
        db.commit()
    print(f"{done} left out.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

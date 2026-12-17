"""Send a user an in-app notification (S-2.4).

    python -m app.scripts.notify --email you@example.com "Hello" [--body "…"] [--link /invoices]

It runs as app_user, like the API, and saves the notification through a session scoped to that
user, so row-level security applies.
"""

import argparse
import sys

from sqlalchemy import select

from app.auth.router import normalize_email
from app.db import get_sessionmaker, user_session
from app.models import User
from app.notifications.service import NotificationError, notify


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.scripts.notify")
    parser.add_argument("--email", required=True, help="who to notify")
    parser.add_argument("title", help="short title, e.g. Hello")
    parser.add_argument("--body", help="optional longer text")
    parser.add_argument("--link", help="optional in-app path, e.g. /invoices")
    args = parser.parse_args(argv)

    email = normalize_email(args.email)
    with get_sessionmaker()() as db:
        user_id = db.scalar(select(User.id).where(User.email == email))
    if user_id is None:
        print(f"Error: no user with email {email}.", file=sys.stderr)
        return 1
    try:
        with user_session(user_id) as db:
            notify(db, user_id, args.title, body=args.body, link=args.link)
            db.commit()
    except NotificationError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Sent a notification to {email}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Google from the command line (S-30.3, S-31.1, S-32.3).

python -m app.google check
    refresh every connected account's token now, as the hourly job does
python -m app.google search --email E [--account A] [--preset P] [--range R] [--query Q] [--pages N]
    search a user's connected Gmail account and load N pages of 50, as the review screen does,
    each with its AI quick read and default ticks (S-31.2; a real AI call)
python -m app.google next --email E --session S
    load the next page of a search
python -m app.google sync
    queue a Gmail sync of every connected account now, as the 5-minute job does; the workers
    read, label and notify as usual

Prints counts only: never a sender, subject or body.
"""

import argparse
import datetime as dt
import logging
import uuid
from collections import Counter

from sqlalchemy import func, select

from app.db import get_sessionmaker, user_session
from app.google.label import label_page
from app.google.oauth import UrllibHttp
from app.google.review import NotReady, fetch_page, request_next_page, start_session
from app.google.search import SearchError, presets
from app.google.service import check_all
from app.google.sync import accounts_to_sync
from app.google.tasks import queue_import, sync_all_task
from app.models import ConnectedAccount, MailMessage, MailReviewSession, User
from app.redis_client import get_redis


def _user_id(email: str) -> uuid.UUID:
    with get_sessionmaker()() as db:
        found = db.scalar(select(User.id).where(func.lower(User.email) == email.lower()))
    if found is None:
        raise SystemExit(f"No user {email}.")
    return found


def _report(user_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Print the session's last page; True when more pages can be loaded."""
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id)
        if session is None:
            raise SystemExit("The search is gone.")
        rows = list(
            db.scalars(
                select(MailMessage).where(
                    MailMessage.session_id == session.id, MailMessage.page_no == session.page_no
                )
            )
        )
        if session.error:
            print(f"Page {session.page_no + 1} failed: {session.error}")
            return False
        attachments = [a for row in rows for a in row.attachments]
        pdfs = [a for a in attachments if a.get("encrypted") is not None]
        print(
            f"Page {session.page_no}: {len(rows)} emails, {len(attachments)} attachments, "
            f"{sum(1 for a in pdfs if a['encrypted'])} of {len(pdfs)} PDFs checked are encrypted. "
            f"Gmail's estimate: {session.estimate}. More pages: {session.has_more}."
        )
        kinds = Counter(str(row.ai_label["kind"]) for row in rows if row.ai_label)
        # Most first, ties by name: the rows' order isn't fixed, so the line is stable.
        listed = ", ".join(
            f"{kind} {count}" for kind, count in sorted(kinds.items(), key=lambda k: (-k[1], k[0]))
        )
        print(
            f"Quick read {session.label_status}: {sum(kinds.values())} labelled "
            f"({listed or 'none'}), {sum(1 for row in rows if row.ticked)} ticked."
        )
        groups = Counter(row.group_key for row in rows if row.group_key)
        grouped = [count for count in groups.values() if count > 1]
        marked = Counter(marker for row in rows for marker in row.markers)
        print(
            f"Groups: {len(grouped)} ({sum(grouped)} emails). Markers: "
            + (", ".join(f"{m} {c}" for m, c in sorted(marked.items())) or "none")
            + "."
        )
        return session.has_more


def _load(user_id: uuid.UUID, session_id: uuid.UUID) -> None:
    """Fetch the next page, then its quick read, as the two tasks do."""
    page = fetch_page(user_id, session_id, UrllibHttp(), get_redis())
    if page is not None:
        queue_import(user_id, label_page(user_id, session_id, page))  # S-32.2


def _search(args: argparse.Namespace) -> int:
    user_id = _user_id(args.email)
    with user_session(user_id) as db:
        accounts = list(
            db.scalars(select(ConnectedAccount).where(ConnectedAccount.user_id == user_id))
        )
        if args.account:
            accounts = [a for a in accounts if a.email.lower() == args.account.lower()]
        if not accounts:
            raise SystemExit("No connected Gmail account for this user.")
        try:
            session = start_session(
                db,
                accounts[0],
                preset=args.preset,
                date_range=args.range,
                custom_query=args.query,
                today=dt.datetime.now(dt.UTC).date(),
                date_from=args.date_from,
                date_to=args.date_to,
            )
        except SearchError as exc:
            raise SystemExit(str(exc)) from None
        db.commit()
        session_id = session.id
    print(f"Session {session_id}")
    for page in range(args.pages):
        if page:
            with user_session(user_id) as db:
                row = db.get(MailReviewSession, session_id)
                if row is None:
                    raise SystemExit("The search is gone.")
                request_next_page(db, row, dt.datetime.now(dt.UTC))
                db.commit()
        _load(user_id, session_id)
        if not _report(user_id, session_id):
            break
    return 0


def _next(args: argparse.Namespace) -> int:
    user_id = _user_id(args.email)
    session_id = uuid.UUID(args.session)
    with user_session(user_id) as db:
        row = db.get(MailReviewSession, session_id)
        if row is None:
            raise SystemExit("No such search for this user.")
        try:
            request_next_page(db, row, dt.datetime.now(dt.UTC))
        except NotReady as exc:
            raise SystemExit(str(exc)) from None
        db.commit()
    _load(user_id, session_id)
    _report(user_id, session_id)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.google", description="Google")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check every connected account's token now")
    commands.add_parser("sync", help="queue a Gmail sync of every connected account now")
    found = presets()
    search = commands.add_parser("search", help="search a user's Gmail, 50 emails a page")
    search.add_argument("--email", required=True, help="the user")
    search.add_argument("--account", help="the Gmail address, when the user has several")
    search.add_argument("--preset", default="all_bills", choices=list(found.presets))
    search.add_argument("--range", default="12m", choices=list(found.date_ranges))
    search.add_argument("--query", help="the Gmail search, for --preset custom")
    search.add_argument(
        "--from", dest="date_from", type=dt.date.fromisoformat, help="YYYY-MM-DD, --range custom"
    )
    search.add_argument(
        "--to", dest="date_to", type=dt.date.fromisoformat, help="YYYY-MM-DD, --range custom"
    )
    search.add_argument("--pages", type=int, default=1, help="pages of 50 to load")
    following = commands.add_parser("next", help="load the next page of a search")
    following.add_argument("--email", required=True, help="the user")
    following.add_argument("--session", required=True, help="the search's id")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    if args.command == "search":
        return _search(args)
    if args.command == "next":
        return _next(args)
    if args.command == "sync":
        count = len(accounts_to_sync())
        sync_all_task()
        print(f"Queued a Gmail sync of {count} account(s). The workers do the rest.")
        return 0
    out = check_all(UrllibHttp())
    print(
        f"Checked {out.checked} Google account(s): {out.needs_reconnect} need reconnecting, "
        f"{out.failed} couldn't be checked."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Searching a Gmail account 50 emails at a time (S-31.1, architecture §8.3).

1. `start_session` saves a search of one connected account (preset, date range, Gmail's query)
   as `loading`; the caller commits and queues `google.fetch_page`.
2. `fetch_page` reads the next page: `messages.list` from the saved page token, then each of the
   50 messages in full, and each PDF attachment up to `MAX_PDF_CHECK_BYTES` to tell whether it's
   encrypted. The Gmail calls run with no database transaction open. The emails are then upserted
   (one row per account and Gmail id) and the session moves to the page, with the next token and
   Gmail's estimate, as `ready`, with its AI quick read `pending` (S-31.2, `app.google.label`,
   queued by the task). Any failure leaves the session `failed` with a message to show and
   the page where it was, so asking for it again retries the same page.
3. `request_next_page` moves a `ready` (or `failed`) session with more pages back to `loading`;
   the caller commits and queues the fetch again.

Re-running a page never duplicates emails: a task delivered twice finds the page already done and
stops. An email the user already decided about keeps its decision and has no body cached again.
"""

import datetime as dt
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import pymupdf
import redis
from sqlalchemy import case, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import user_session
from app.google.gmail import (
    GmailClient,
    GmailRateLimited,
    Message,
    QuotaBudget,
    Sleep,
    parse_message,
)
from app.google.oauth import GoogleError, Http
from app.google.search import build_query
from app.google.service import NeedsReconnect, access_token, google_client
from app.models import (
    ConnectedAccount,
    ConnectionStatus,
    LabelStatus,
    MailMessage,
    MailReviewSession,
    ReviewStatus,
)

log = logging.getLogger(__name__)

MAX_PDF_CHECK_BYTES = 10 * 1024 * 1024
FETCH_THREADS = 4
# A page still `loading` after this long lost its worker; it may be asked for again.
STALE_AFTER = dt.timedelta(minutes=10)

NOT_CONFIGURED = "Google isn't set up yet. Ask your admin to follow docs/setup/google.md."
RECONNECT = "Google stopped giving access to this account. Reconnect it in Settings."
RATE_LIMITED = "Gmail is busy for your account right now. Try again in a minute."
GMAIL_FAILED = "Gmail couldn't be read. Try again."
FAILED = "Something went wrong reading Gmail. Try again."


def _sleep(seconds: float) -> None:
    """How a page fetch waits (quota, back-off). Tests replace it, with `_clock`."""
    time.sleep(seconds)


def _clock() -> float:
    return time.time()


class NotReady(Exception):
    """A page is still loading, or there are no more pages."""


def start_session(
    db: Session,
    account: ConnectedAccount,
    *,
    preset: str,
    date_range: str,
    custom_query: str | None,
    today: dt.date,
) -> MailReviewSession:
    """A new search of `account`, `loading` its first page. Raises `SearchError` for an unknown
    preset or range. The caller commits, then queues the fetch."""
    query = build_query(preset, date_range, custom_query, today)
    row = MailReviewSession(
        user_id=account.user_id,
        connected_account_id=account.id,
        preset=preset,
        date_range=date_range,
        query=query,
        page_no=0,
        status=ReviewStatus.LOADING,
    )
    db.add(row)
    db.flush()
    db.refresh(row)
    return row


def is_stale(session: MailReviewSession, now: dt.datetime) -> bool:
    return session.status == ReviewStatus.LOADING and now - session.updated_at > STALE_AFTER


def request_next_page(db: Session, session: MailReviewSession, now: dt.datetime) -> None:
    """Ask for the next page (or the failed one again). Raises `NotReady` while a page is loading
    or when there are no more. The caller commits, then queues the fetch."""
    if session.status == ReviewStatus.LOADING and not is_stale(session, now):
        raise NotReady("A page is still loading.")
    if not session.has_more:
        raise NotReady("There are no more emails for this search.")
    session.status = ReviewStatus.LOADING
    session.error = None
    session.updated_at = now
    db.flush()


@dataclass(frozen=True)
class _Work:
    """What a page fetch needs, read before any Gmail call."""

    account_id: uuid.UUID
    query: str
    page: int
    page_token: str | None = field(repr=False)
    token: str = field(repr=False)  # never shown, even in a traceback


def _fail(user_id: uuid.UUID, session_id: uuid.UUID, page: int, message: str) -> None:
    with user_session(user_id) as db:
        row = db.get(MailReviewSession, session_id, with_for_update=True)
        if row is not None and row.status == ReviewStatus.LOADING and row.page_no == page - 1:
            row.status = ReviewStatus.FAILED
            row.error = message
            db.commit()


def _prepare(user_id: uuid.UUID, session_id: uuid.UUID, http: Http) -> _Work | None:
    """The work for the session's next page, or None when there is nothing to do: the session is
    gone or already done (an earlier delivery), or it can't be read now, which is saved on it."""
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id, with_for_update=True)
        if session is None or session.status != ReviewStatus.LOADING:
            return None
        page = session.page_no + 1
        if page > 1 and session.next_page_token is None:  # no more pages: nothing to load
            session.status = ReviewStatus.READY
            db.commit()
            return None
        problem: str | None = None
        account = db.get(ConnectedAccount, session.connected_account_id)
        google = google_client(http)
        token = ""
        if account is None or account.status == ConnectionStatus.NEEDS_RECONNECT:
            problem = RECONNECT
        elif google is None:
            problem = NOT_CONFIGURED
        else:
            try:
                token = access_token(db, account, google)
            except NeedsReconnect:  # the account is marked and its user notified
                problem = RECONNECT
            except GoogleError as exc:
                log.warning("Gmail page: token refresh failed: session=%s: %s", session_id, exc)
                problem = GMAIL_FAILED
        if problem is not None or account is None:
            session.status = ReviewStatus.FAILED
            session.error = problem
            db.commit()
            return None
        work = _Work(account.id, session.query, page, session.next_page_token, token)
        db.commit()
        return work


def _encrypted(data: bytes) -> bool | None:
    try:
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            return bool(pdf.needs_pass)
    except Exception:  # noqa: BLE001 - a broken PDF is "unknown", not a failed page
        return None


def _read(gmail: GmailClient, message_id: str) -> Message:
    message = parse_message(gmail.get_message(message_id))
    for attachment in message.attachments:
        if not attachment.is_pdf or attachment.size > MAX_PDF_CHECK_BYTES:
            continue
        data = attachment.data
        if data is None and attachment.attachment_id is not None:
            data = gmail.get_attachment(message.gmail_message_id, attachment.attachment_id)
        if data is not None:
            attachment.encrypted = _encrypted(data)
        attachment.data = None
    return message


def _save(
    db: Session, user_id: uuid.UUID, work: _Work, session_id: uuid.UUID, messages: list[Message]
) -> None:
    for position, message in enumerate(messages):
        values = {
            "user_id": user_id,
            "connected_account_id": work.account_id,
            "session_id": session_id,
            "page_no": work.page,
            "page_position": position,
            "gmail_message_id": message.gmail_message_id,
            "thread_id": message.thread_id,
            "from_name": message.from_name,
            "from_email": message.from_email,
            "subject": message.subject,
            "sent_at": message.sent_at,
            "snippet": message.snippet,
            "attachments": [a.as_json() for a in message.attachments],
            "body_text": message.body_text,
        }
        statement = insert(MailMessage).values(**values)
        excluded = statement.excluded
        updates = {
            name: getattr(excluded, name)
            for name in values
            if name not in ("user_id", "connected_account_id", "gmail_message_id", "body_text")
        }
        # A decided email's body isn't cached again (S-31.5 clears it on deciding).
        updates["body_text"] = case(
            (MailMessage.decision.is_(None), excluded.body_text), else_=None
        )
        updates["updated_at"] = dt.datetime.now(dt.UTC)
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["user_id", "connected_account_id", "gmail_message_id"],
                set_=updates,
            )
        )


def fetch_page(
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    http: Http,
    redis_client: redis.Redis,
    *,
    sleep: Sleep | None = None,
) -> int | None:
    """Fetch and save the session's next page. Never raises: a failure is saved on the session.
    Returns the page number saved, whose AI quick read is then `pending` (S-31.2), or None."""
    work = _prepare(user_id, session_id, http)
    if work is None:
        return None
    sleep = sleep or _sleep
    try:
        budget = QuotaBudget(redis_client, work.account_id, sleep=sleep, clock=_clock)
        gmail = GmailClient(http, work.token, budget, sleep=sleep)
        listing = gmail.list_messages(work.query, work.page_token)
        ids = [
            str(item["id"])
            for item in listing.get("messages") or []
            if isinstance(item, dict) and item.get("id")
        ]
        with ThreadPoolExecutor(max_workers=FETCH_THREADS) as pool:
            messages = list(pool.map(lambda message_id: _read(gmail, message_id), ids))
    except GmailRateLimited as exc:
        log.warning("Gmail page failed: session=%s page=%d: %s", session_id, work.page, exc)
        _fail(user_id, session_id, work.page, RATE_LIMITED)
        return None
    except GoogleError as exc:
        log.warning("Gmail page failed: session=%s page=%d: %s", session_id, work.page, exc)
        _fail(user_id, session_id, work.page, GMAIL_FAILED)
        return None
    except Exception as exc:  # the session must not stay `loading`
        log.exception(
            "Gmail page failed: session=%s page=%d: %s", session_id, work.page, type(exc).__name__
        )
        _fail(user_id, session_id, work.page, FAILED)
        return None

    next_token = listing.get("nextPageToken")
    estimate = listing.get("resultSizeEstimate")
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id, with_for_update=True)
        if (
            session is None
            or session.status != ReviewStatus.LOADING
            or session.page_no != work.page - 1
        ):
            return None  # another delivery of this task saved the page first
        _save(db, user_id, work, session_id, messages)
        session.page_no = work.page
        session.next_page_token = next_token if isinstance(next_token, str) and next_token else None
        session.estimate = estimate if isinstance(estimate, int) else session.estimate
        session.status = ReviewStatus.READY
        session.error = None
        session.label_status = LabelStatus.PENDING
        db.commit()
    log.info(
        "Gmail page saved: session=%s page=%d messages=%d more=%s",
        session_id,
        work.page,
        len(messages),
        next_token is not None,
    )
    return work.page


def page_messages(db: Session, session: MailReviewSession, page: int) -> list[MailMessage]:
    return list(
        db.scalars(
            select(MailMessage)
            .where(
                MailMessage.user_id == session.user_id,
                MailMessage.session_id == session.id,
                MailMessage.page_no == page,
            )
            .order_by(MailMessage.page_position)
        )
    )

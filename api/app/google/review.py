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
4. Loading ahead (S-31.5): once the page in view (`current_page`) is the newest and its quick read
   is finished, `keep_ahead` asks for the next page, so "Next 50" (`advance`) shows it at once.
   It waits for the quick read because a page's labels are saved only while it is the newest.
   Going back (S-34.15): `retreat` shows the page before, from the emails already saved, with no
   Gmail call; "Next 50" then moves through the saved pages before asking Gmail for a new one.
5. Deciding (S-31.5): `decide` marks emails `processed` or `skipped` (or undoes a skip). A decided
   email's text is dropped. Sender rules (`app.google.sender_rules`) are applied as a page is saved.

One email that can't be read or saved never fails its page (S-36.2): it is kept as a stub (its Gmail
id and "couldn't be read"), so the page, and Gmail sync's position, move past it. Failures that
aren't about one email (rate limits, access, Google's servers) still fail the page.

Re-running a page never duplicates emails: a task delivered twice finds the page already done and
stops. An email the user already decided about keeps its decision and has no body cached again.
"""

import datetime as dt
import logging
import time
import uuid
from collections.abc import Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Literal

import pymupdf
import redis
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import user_session
from app.google import importing, sender_rules
from app.google.gmail import (
    GmailClient,
    GmailRateLimited,
    Message,
    QuotaBudget,
    Sleep,
    parse_message,
)
from app.google.grouping import Member, leads
from app.google.oauth import GoogleError, Http
from app.google.search import build_query
from app.google.service import NeedsReconnect, access_token, google_client
from app.models import (
    ConnectedAccount,
    ConnectionStatus,
    DecidedBy,
    Decision,
    ImportStatus,
    LabelStatus,
    MailMessage,
    MailReviewSession,
    ReviewStatus,
    SessionKind,
)

log = logging.getLogger(__name__)

MAX_PDF_CHECK_BYTES = 10 * 1024 * 1024
FETCH_THREADS = 4
# A failed Gmail call with one of these statuses is about the one message, not the account.
MESSAGE_STATUSES = frozenset({400, 404})
STUB_SNIPPET = "This email couldn't be read. Open it in Gmail to see it."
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
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
) -> MailReviewSession:
    """A new search of `account`, `loading` its first page. Raises `SearchError` for an unknown
    preset or range, or bad custom dates. The caller commits, then queues the fetch."""
    query = build_query(
        preset, date_range, custom_query, today, date_from=date_from, date_to=date_to
    )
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


def read_message(gmail: GmailClient, message_id: str) -> Message:
    """One message in full, with each PDF attachment checked for a password."""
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


def stub_message(message_id: str) -> Message:
    """What is kept of an email that couldn't be read or saved: its id, so it isn't asked for
    again, and a line saying so."""
    return Message(
        gmail_message_id=message_id,
        thread_id=message_id,
        from_name=None,
        from_email=None,
        subject=None,
        sent_at=None,
        snippet=STUB_SNIPPET,
        body_text=None,
    )


def read_message_or_stub(gmail: GmailClient, message_id: str) -> Message:
    """`read_message`, or a stub when only this message fails: Gmail's answer for it is broken,
    too big or gone. Rate limits and failures of the account or of Google still raise."""
    try:
        return read_message(gmail, message_id)
    except GmailRateLimited:
        raise
    except GoogleError as exc:
        if exc.status is not None and exc.status not in MESSAGE_STATUSES:
            raise
        log.warning("Gmail message unreadable, kept as a stub: %s", exc)
    except Exception as exc:  # noqa: BLE001 - one odd email mustn't stop the page
        log.warning("Gmail message unreadable, kept as a stub: %s", type(exc).__name__)
    return stub_message(message_id)


def _message_row(
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    session_id: uuid.UUID,
    page: int,
    position: int,
    message: Message,
) -> dict[str, object]:
    return {
        "user_id": user_id,
        "connected_account_id": account_id,
        "session_id": session_id,
        "page_no": page,
        "page_position": position,
        "gmail_message_id": message.gmail_message_id,
        "thread_id": message.thread_id,
        "from_name": message.from_name,
        "from_email": message.from_email,
        "sender_verified": message.sender_verified,
        "subject": message.subject,
        "sent_at": message.sent_at,
        "snippet": message.snippet,
        "attachments": [a.as_json() for a in message.attachments],
        "body_text": message.body_text,
    }


def _upsert_message(db: Session, values: dict[str, object]) -> None:
    statement = insert(MailMessage).values(**values)
    excluded = statement.excluded
    updates = {
        name: getattr(excluded, name)
        for name in values
        if name not in ("user_id", "connected_account_id", "gmail_message_id", "body_text")
    }
    # A decided email's body isn't cached again (S-31.5 clears it on deciding).
    updates["body_text"] = case((MailMessage.decision.is_(None), excluded.body_text), else_=None)
    updates["updated_at"] = dt.datetime.now(dt.UTC)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=["user_id", "connected_account_id", "gmail_message_id"],
            set_=updates,
        )
    )


def save_messages(
    db: Session,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    session_id: uuid.UUID,
    page: int,
    messages: list[Message],
) -> None:
    """Upsert `messages` as page `page` of the session (one row per account and Gmail id). Each
    email is saved in a savepoint; one the database refuses is saved as a stub instead."""
    for position, message in enumerate(messages):
        try:
            with db.begin_nested():
                _upsert_message(
                    db, _message_row(user_id, account_id, session_id, page, position, message)
                )
        except Exception as exc:  # noqa: BLE001 - one odd email mustn't stop the page
            log.warning("Gmail message not saved, kept as a stub: %s", type(exc).__name__)
            stub = stub_message(message.gmail_message_id)
            with db.begin_nested():
                _upsert_message(
                    db, _message_row(user_id, account_id, session_id, page, position, stub)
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
            messages = list(
                pool.map(lambda message_id: read_message_or_stub(gmail, message_id), ids)
            )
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
        save_messages(db, user_id, work.account_id, session_id, work.page, messages)
        sender_rules.apply_to_page(
            db, user_id, page_messages(db, session, work.page), dt.datetime.now(dt.UTC)
        )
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


# --- The review screen (S-31.4) ------------------------------------------------------------------

MAX_TICK_CHANGES = 100
# What the preview shows: page 1 of a PDF, or an image. The type is read from the bytes, not
# from the email, so nothing else (HTML, SVG, scripts) is ever served back to the browser.
_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


class TickRefused(Exception):
    """A tick change the screen may not make: a group member that isn't the lead, or an email
    already decided about."""


class NotInSearch(Exception):
    """An email id that isn't on this search."""


def latest_session(db: Session, user_id: uuid.UUID) -> MailReviewSession | None:
    """The user's newest search; sync's own sessions (S-32.3) don't count."""
    return db.scalar(
        select(MailReviewSession)
        .where(
            MailReviewSession.user_id == user_id,
            MailReviewSession.kind == SessionKind.SEARCH,
        )
        .order_by(MailReviewSession.created_at.desc(), MailReviewSession.id.desc())
        .limit(1)
    )


def _locked_rows(
    db: Session, user_id: uuid.UUID, session_ids: Collection[uuid.UUID], ids: set[uuid.UUID]
) -> dict[uuid.UUID, MailMessage]:
    """The emails `ids` of the sessions, locked. Raises `NotInSearch` when one isn't there."""
    rows = {
        row.id: row
        for row in db.scalars(
            select(MailMessage)
            .where(
                MailMessage.user_id == user_id,
                MailMessage.session_id.in_(list(session_ids)),
                MailMessage.id.in_(ids),
            )
            .with_for_update()
        )
    }
    if set(rows) != ids:
        raise NotInSearch("Some of these emails aren't in this search.")
    return rows


def _check_leads(db: Session, user_id: uuid.UUID, rows: Iterable[MailMessage], what: str) -> None:
    """Raise `TickRefused` when one of `rows` is a group member that isn't its group's lead. Groups
    are made per page of a session."""
    pages: dict[tuple[uuid.UUID, int], list[uuid.UUID]] = {}
    for row in rows:
        if row.session_id is not None and row.page_no is not None:
            pages.setdefault((row.session_id, row.page_no), []).append(row.id)
    for (session_id, page), ids in pages.items():
        members = db.scalars(
            select(MailMessage).where(
                MailMessage.user_id == user_id,
                MailMessage.session_id == session_id,
                MailMessage.page_no == page,
            )
        )
        group_leads = leads(Member.of(m) for m in members)
        if any(group_leads.get(i, i) != i for i in ids):
            raise TickRefused(f"Only the first email of a group can be {what}.")


def set_ticks(
    db: Session,
    session: MailReviewSession,
    ticked: set[uuid.UUID],
    unticked: set[uuid.UUID],
) -> list[uuid.UUID]:
    """Tick and untick emails of `session`; see `set_ticks_in`."""
    return set_ticks_in(db, session.user_id, [session.id], ticked, unticked)


def set_ticks_in(
    db: Session,
    user_id: uuid.UUID,
    session_ids: Collection[uuid.UUID],
    ticked: set[uuid.UUID],
    unticked: set[uuid.UUID],
) -> list[uuid.UUID]:
    """Tick and untick emails of the sessions; returns the ids whose tick changed. Raises
    `NotInSearch` for an id not on them and `TickRefused` for a decided email or for ticking
    a group member that isn't its group's lead. Nothing changes when it raises."""
    if ticked & unticked:
        raise TickRefused("An email can't be ticked and unticked at once.")
    wanted = ticked | unticked
    if not wanted:
        return []
    rows = _locked_rows(db, user_id, session_ids, wanted)
    if any(row.decision is not None for row in rows.values()):
        raise TickRefused("An email you already decided about can't be changed here.")
    _check_leads(db, user_id, (rows[i] for i in ticked), "ticked")
    changed = [i for i in sorted(wanted) if rows[i].ticked != (i in ticked)]
    for i in changed:
        rows[i].ticked = i in ticked
    db.flush()
    return changed


class AttachmentRefused(Exception):
    """An attachment the preview can't show. `reason` is `missing`, `type`, `locked`, `size` or
    `reconnect`."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def sniff(data: bytes) -> str | None:
    """The media type of a PDF or image, read from its first bytes; None for anything else."""
    if b"%PDF-" in data[:1024]:  # readers allow a little junk before the header
        return "application/pdf"
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


@dataclass(frozen=True)
class _AttachmentWork:
    account_id: uuid.UUID
    gmail_message_id: str
    attachment_id: str | None
    index: int
    token: str = field(repr=False)


def prepare_attachment(
    db: Session, message: MailMessage, index: int, http: Http
) -> _AttachmentWork:
    """Check that attachment `index` of `message` may be previewed and get a token to read it.
    Raises `AttachmentRefused`. The caller commits (a refused token marks the account), then
    calls `read_attachment` with no transaction open."""
    attachments = message.attachments or []
    if index < 0 or index >= len(attachments):
        raise AttachmentRefused("missing", "This attachment doesn't exist.")
    meta = attachments[index]
    if meta.get("encrypted"):
        raise AttachmentRefused("locked", "This PDF is password protected.")
    if int(meta.get("size") or 0) > MAX_PDF_CHECK_BYTES:
        raise AttachmentRefused("size", "This attachment is too large to preview.")
    account = db.get(ConnectedAccount, message.connected_account_id)
    google = google_client(http)
    if account is None or account.status == ConnectionStatus.NEEDS_RECONNECT:
        raise AttachmentRefused("reconnect", RECONNECT)
    if google is None:
        raise AttachmentRefused("reconnect", NOT_CONFIGURED)
    try:
        token = access_token(db, account, google)
    except NeedsReconnect:
        raise AttachmentRefused("reconnect", RECONNECT) from None
    return _AttachmentWork(
        account.id, message.gmail_message_id, meta.get("attachment_id"), index, token
    )


def read_attachment(work: _AttachmentWork, http: Http, redis_client: redis.Redis) -> bytes:
    """The attachment's bytes from Gmail (an inline one comes with its message). Raises
    `AttachmentRefused` for a type the preview doesn't show, `GoogleError` when Gmail fails."""
    budget = QuotaBudget(redis_client, work.account_id, sleep=_sleep, clock=_clock)
    gmail = GmailClient(http, work.token, budget, sleep=_sleep)
    if work.attachment_id is not None:
        data: bytes | None = gmail.get_attachment(work.gmail_message_id, work.attachment_id)
    else:
        parsed = parse_message(gmail.get_message(work.gmail_message_id)).attachments
        data = parsed[work.index].data if work.index < len(parsed) else None
    if data is None:
        raise AttachmentRefused("missing", "This attachment doesn't exist.")
    if len(data) > MAX_PDF_CHECK_BYTES:
        raise AttachmentRefused("size", "This attachment is too large to preview.")
    if sniff(data) is None:
        raise AttachmentRefused("type", "Only PDFs and images can be previewed.")
    if sniff(data) == "application/pdf" and _encrypted(data):
        raise AttachmentRefused("locked", "This PDF is password protected.")
    log.info("Gmail attachment previewed: account=%s bytes=%d", work.account_id, len(data))
    return data


# --- Decisions and the page in view (S-31.5) -----------------------------------------------------

Action = Literal["process", "skip", "unskip"]


def has_next_page(session: MailReviewSession) -> bool:
    return session.page_no > 0 and session.next_page_token is not None


def keep_ahead(user_id: uuid.UUID, session_id: uuid.UUID) -> bool:
    """Ask for the page after the one in view when the page in view is the newest, its quick read
    is finished and there are more. True when the caller should queue the fetch."""
    with user_session(user_id) as db:
        session = db.get(MailReviewSession, session_id, with_for_update=True)
        if (
            session is None
            or session.status != ReviewStatus.READY
            or session.page_no != session.current_page
            or session.label_status == LabelStatus.PENDING
            or not has_next_page(session)
        ):
            return False
        request_next_page(db, session, dt.datetime.now(dt.UTC))
        db.commit()
    log.info("Gmail page loading ahead: session=%s", session_id)
    return True


def advance(db: Session, session: MailReviewSession) -> None:
    """Show the next page, already loaded. Raises `NotReady` when it isn't. The caller commits,
    then calls `keep_ahead`."""
    if session.current_page >= session.page_no:
        raise NotReady("The next page isn't loaded yet.")
    session.current_page += 1
    db.flush()


def retreat(db: Session, session: MailReviewSession) -> None:
    """Show the page before the one in view, from the emails already saved (S-34.15). Raises
    `NotReady` on the first page. The caller commits; nothing is asked of Gmail, and loading
    ahead waits until the newest page is in view again."""
    if session.current_page <= 1:
        raise NotReady("This is the first page.")
    session.current_page = min(session.current_page, session.page_no) - 1
    db.flush()


def reviewed(db: Session, session: MailReviewSession, page: int) -> int:
    """How many emails pages 1 to `page` of the search hold."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(MailMessage)
            .where(
                MailMessage.user_id == session.user_id,
                MailMessage.session_id == session.id,
                MailMessage.page_no <= page,
            )
        )
        or 0
    )


def page_label_status(session: MailReviewSession, page: int) -> str | None:
    """The quick read of `page`: the session's for its newest page; an older one's is finished."""
    if page == session.page_no:
        return session.label_status
    return LabelStatus.FAILED if page in session.failed_label_pages else LabelStatus.DONE


def decide(
    db: Session, session: MailReviewSession, action: Action, ids: set[uuid.UUID]
) -> list[uuid.UUID]:
    """Process or skip emails of `session`, or undo a skip; see `decide_in`."""
    changed = decide_in(db, session.user_id, [session.id], action, ids)
    if changed:
        log.info(
            "Gmail emails decided: session=%s action=%s count=%d", session.id, action, len(ids)
        )
    return changed


def _import_failed(row: MailMessage) -> bool:
    return row.decision == Decision.PROCESSED and row.import_status == ImportStatus.FAILED


def decide_in(
    db: Session,
    user_id: uuid.UUID,
    session_ids: Collection[uuid.UUID],
    action: Action,
    ids: set[uuid.UUID],
) -> list[uuid.UUID]:
    """Process or skip emails of the sessions, or undo a skip; returns the ids that changed. Raises
    `NotInSearch` for an id not on them, and `TickRefused` for an email already decided (or,
    to undo, one not skipped) and for processing a group member that isn't its lead. Processing
    an email whose import failed tries it again (REVIEW H3). Nothing changes when it raises."""
    if not ids:
        return []
    rows = _locked_rows(db, user_id, session_ids, ids)
    now = dt.datetime.now(dt.UTC)
    if action == "unskip":
        if any(row.decision != Decision.SKIPPED for row in rows.values()):
            raise TickRefused("Only a skipped email can be brought back.")
        for row in rows.values():
            sender_rules.undo_skip(row)
        db.flush()
        return sorted(ids)
    retry = [row for row in rows.values() if action == "process" and _import_failed(row)]
    if any(row.decision is not None and row not in retry for row in rows.values()):
        raise TickRefused("An email you already decided about can't be changed here.")
    if action == "process":
        new = [row for row in rows.values() if row.decision is None]
        _check_leads(db, user_id, new, "processed")
        for row in new:
            row.decision = Decision.PROCESSED
            row.decided_by = DecidedBy.USER
            row.decided_at = now
            row.ticked = True
            row.body_text = None
        importing.mark_queued(rows.values())
    else:
        for row in rows.values():
            sender_rules.skip(row, now, DecidedBy.USER)
    db.flush()
    return sorted(ids)

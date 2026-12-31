"""Ongoing Gmail sync: new bill emails show up without searching again (S-32.3, architecture §8.4).

Every 5 minutes `google.sync` (beat, `maintenance` queue) queues `google.sync_account` for every
connected account of every active user (`accounts_to_sync`), and each runs `sync_account`:

1. **Position.** An account never synced has no `history_id`: its first sync saves Gmail's current
   position (`profile`) and reads nothing older, as searching covers the past.
2. **What's new.** `history.list` from `history_id`, every page: the ids of the messages added
   (not drafts, spam, trash, chats or sent mail, unless sent to oneself). When Gmail says the
   position has expired (404), a date search from the last sync (less `MARGIN`) is used instead,
   and a fresh position read before it.
3. **Bill-like only.** The "All bills" search (`search.build_query`) from the same date tells which
   of the new ids are bills; only those are read in full. Emails the app already has (listed by a
   search, or an earlier sync) are left out.
4. **Saving.** At most `PAGE_SIZE` emails, oldest first, are saved as the next page of the
   account's sync session (`mail_review_sessions.kind = sync`, one per account), with sender
   rules applied, and the page's quick read is queued (`app.google.label`): it labels and ticks
   them, decides an always-process sender's emails `processed` and queues their import, and
   notifies the user. The review screen lists them under "New from Gmail" (`new_emails`).
5. **Moving on.** The position (`history_id`) and `last_sync_at` move on only once every new email
   is saved; with more than `PAGE_SIZE`, the next run reads from the same position again and takes
   the next ones, as those saved are left out. While a sync page's quick read is still pending, the
   account waits for it (a new page would replace it), unless it is stale.
6. **AI budget.** While the user's monthly AI budget is reached (S-33.2, `app.budget`), no new
   emails are read, so no quick read is made: the run is skipped (`budget`) and the position stays,
   so the emails come in once the user is under budget again.

`sync_status` (`ok` or `failed`) and `sync_error` say how the last sync went (Settings shows them);
any failure, saving included, is recorded there. One email that can't be read or saved is kept as
a stub (`review.stub_message`), so it never holds the position back (S-36.2).
Runs never overlap for one account (a lock in Redis), and running twice changes nothing: emails are
unique per account and Gmail id. The Gmail calls run with no database transaction open.

Nothing here logs a subject, an address, a body or a token.
"""

import datetime as dt
import logging
import secrets
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field

import redis
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.budget import service as ai_budget
from app.db import get_sessionmaker, user_session
from app.google import grouping, review, sender_rules
from app.google.gmail import GmailClient, GmailRateLimited, Message, QuotaBudget, Sleep
from app.google.oauth import GoogleError, Http
from app.google.review import (
    FETCH_THREADS,
    NOT_CONFIGURED,
    RECONNECT,
    STALE_AFTER,
    page_messages,
    read_message_or_stub,
    save_messages,
)
from app.google.search import build_query
from app.google.service import NeedsReconnect, access_token, google_client
from app.models import (
    ConnectedAccount,
    ConnectionStatus,
    LabelStatus,
    MailMessage,
    MailReviewSession,
    ReviewStatus,
    SessionKind,
    SyncStatus,
    User,
    UserStatus,
)

log = logging.getLogger(__name__)

PAGE_SIZE = 50  # emails saved per sync run: one quick-read page
MARGIN = dt.timedelta(days=1)  # the date search reaches back this far before the last sync
BILLS_PRESET = "all_bills"
MAX_HISTORY_PAGES = 20
MAX_LIST_PAGES = 20
LIST_PAGE_SIZE = 100
SKIPPED_LABELS = frozenset({"DRAFT", "SPAM", "TRASH", "CHAT"})
LOCK_SECONDS = 10 * 60
SYNC_PRESET = "sync"
SYNC_RANGE = "new"
# The New view lists undecided emails, and decided ones for this long, so a row the user just
# processed or skipped doesn't vanish under them.
DECIDED_SHOWN_FOR = dt.timedelta(days=3)
MAX_NEW_SHOWN = 200
# What Settings shows when a sync failed; sync tries again by itself.
GMAIL_FAILED = "Gmail couldn't be read. Sync tries again in a few minutes."
RATE_LIMITED = "Gmail is busy for this account. Sync tries again in a few minutes."
FAILED = "Something went wrong syncing Gmail. Sync tries again in a few minutes."


class PositionExpired(Exception):
    """Gmail can no longer read history from the saved position."""


@dataclass
class SyncResult:
    """What one run did. `page` is the sync page saved (its quick read to queue), else None."""

    session_id: uuid.UUID | None = None
    page: int | None = None
    saved: int = 0
    caught_up: bool = False
    # Why nothing was read: `locked`, `labelling`, `gone`, `failed`, `budget` (S-33.2).
    skipped: str | None = None


@dataclass(frozen=True)
class _Work:
    account_id: uuid.UUID
    session_id: uuid.UUID
    history_id: str | None
    since: dt.datetime
    token: str = field(repr=False)


def accounts_to_sync() -> list[tuple[uuid.UUID, uuid.UUID]]:
    """(user id, account id) of every connected account of every active user."""
    with get_sessionmaker()() as db:
        users = list(
            db.scalars(select(User.id).where(User.status == UserStatus.ACTIVE).order_by(User.id))
        )
    out: list[tuple[uuid.UUID, uuid.UUID]] = []
    for user_id in users:
        with user_session(user_id) as db:
            out += [
                (user_id, account_id)
                for account_id in db.scalars(
                    select(ConnectedAccount.id)
                    .where(
                        ConnectedAccount.user_id == user_id,
                        ConnectedAccount.status == ConnectionStatus.CONNECTED,
                    )
                    .order_by(ConnectedAccount.connected_at)
                )
            ]
    return out


@contextmanager
def _lock(client: redis.Redis, account_id: uuid.UUID) -> Iterator[bool]:
    """Hold the account's sync lock; yields False when another run holds it."""
    key = f"gmail:sync:{account_id}"
    token = secrets.token_hex(8)
    held = bool(client.set(key, token, nx=True, ex=LOCK_SECONDS))
    try:
        yield held
    finally:
        if held and client.get(key) == token:
            client.delete(key)


def sync_session(db: Session, account: ConnectedAccount) -> MailReviewSession:
    """The account's sync session, made the first time."""
    row = db.scalar(
        select(MailReviewSession)
        .where(
            MailReviewSession.user_id == account.user_id,
            MailReviewSession.connected_account_id == account.id,
            MailReviewSession.kind == SessionKind.SYNC,
        )
        .with_for_update()
    )
    if row is None:
        row = MailReviewSession(
            user_id=account.user_id,
            connected_account_id=account.id,
            kind=SessionKind.SYNC,
            preset=SYNC_PRESET,
            date_range=SYNC_RANGE,
            query=bills_query(),
            page_no=0,
            status=ReviewStatus.READY,
        )
        db.add(row)
        db.flush()
        db.refresh(row)
    return row


def bills_query(since: dt.datetime | None = None) -> str:
    """The "All bills" search, from `since` when given (Gmail's `after:` takes epoch seconds)."""
    what = build_query(BILLS_PRESET, "all", None, dt.datetime.now(dt.UTC).date())
    return f"{what} after:{int(since.timestamp())}" if since else what


def _set_status(
    user_id: uuid.UUID, account_id: uuid.UUID, status: SyncStatus, error: str | None
) -> None:
    with user_session(user_id) as db:
        account = db.get(ConnectedAccount, account_id, with_for_update=True)
        if account is not None:
            account.sync_status = status
            account.sync_error = error
            db.commit()


def _prepare(
    user_id: uuid.UUID, account_id: uuid.UUID, http: Http, now: dt.datetime
) -> tuple[_Work | None, str | None]:
    """The work for one run, or None and why not. A refused token or Google not set up is saved as
    the account's sync status."""
    with user_session(user_id) as db:
        account = db.get(ConnectedAccount, account_id, with_for_update=True)
        if account is None or account.status != ConnectionStatus.CONNECTED:
            return None, "gone"
        if ai_budget.budget_reached(db, user_id):
            db.commit()
            return None, "budget"
        session = sync_session(db, account)
        if session.label_status == LabelStatus.PENDING:
            if now - session.updated_at <= STALE_AFTER:
                db.commit()
                return None, "labelling"
            # The quick read was lost: the page stays usable without labels.
            session.label_status = LabelStatus.FAILED
            session.failed_label_pages = sorted({*session.failed_label_pages, session.page_no})
        problem: str | None = None
        token = ""
        google = google_client(http)
        if google is None:
            problem = NOT_CONFIGURED
        else:
            try:
                token = access_token(db, account, google)
            except NeedsReconnect:  # the account is marked and its user notified
                problem = RECONNECT
            except GoogleError as exc:
                log.warning("Gmail sync: token refresh failed: account=%s: %s", account_id, exc)
                problem = GMAIL_FAILED
        if problem is not None:
            account.sync_status = SyncStatus.FAILED
            account.sync_error = problem
            db.commit()
            return None, "failed"
        since = (account.last_sync_at or now) - MARGIN
        work = _Work(account.id, session.id, account.history_id, since, token)
        db.commit()
        return work, None


def _added_ids(gmail: GmailClient, start: str) -> tuple[list[str], str | None]:
    """Ids of the messages added since `start`, oldest first, and Gmail's current position.
    Raises `PositionExpired` when Gmail can't read from `start`."""
    ids: dict[str, None] = {}
    position: str | None = None
    token: str | None = None
    for _ in range(MAX_HISTORY_PAGES):
        try:
            answer = gmail.list_history(start, token)
        except GoogleError as exc:
            if exc.status == 404:
                raise PositionExpired from None
            raise
        for record in answer.get("history") or []:
            for added in (record.get("messagesAdded") or []) if isinstance(record, dict) else []:
                message = added.get("message") if isinstance(added, dict) else None
                if not isinstance(message, dict) or not isinstance(message.get("id"), str):
                    continue
                labels = set(message.get("labelIds") or [])
                # Sent mail is skipped, unless it also reached the inbox (sent to oneself, such
                # as a bill forwarded to one's own address).
                if labels & SKIPPED_LABELS or ("SENT" in labels and "INBOX" not in labels):
                    continue
                ids[message["id"]] = None
        found = answer.get("historyId")
        position = str(found) if found else position
        token = answer.get("nextPageToken")
        if not token:
            break
    return list(ids), position


def _bills_since(gmail: GmailClient, since: dt.datetime) -> list[str]:
    """Ids of the bill-like emails since `since`, oldest first."""
    query = bills_query(since)
    ids: list[str] = []
    token: str | None = None
    for _ in range(MAX_LIST_PAGES):
        answer = gmail.list_messages(query, token, LIST_PAGE_SIZE)
        ids += [
            str(item["id"])
            for item in answer.get("messages") or []
            if isinstance(item, dict) and item.get("id")
        ]
        token = answer.get("nextPageToken")
        if not token:
            break
    ids.reverse()  # Gmail lists the newest first
    return list(dict.fromkeys(ids))


def _profile_position(gmail: GmailClient) -> str:
    found = gmail.profile().get("historyId")
    if not found:
        raise GoogleError("Gmail's profile has no history id")
    return str(found)


def _known(user_id: uuid.UUID, account_id: uuid.UUID, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    with user_session(user_id) as db:
        return set(
            db.scalars(
                select(MailMessage.gmail_message_id).where(
                    MailMessage.user_id == user_id,
                    MailMessage.connected_account_id == account_id,
                    MailMessage.gmail_message_id.in_(ids),
                )
            )
        )


@dataclass
class _Found:
    position: str | None
    messages: list[Message]
    caught_up: bool


def _read_new(user_id: uuid.UUID, work: _Work, gmail: GmailClient) -> _Found:
    """What's new since the saved position (Gmail calls only, no transaction open)."""
    if work.history_id is None:
        return _Found(_profile_position(gmail), [], True)
    try:
        added, position = _added_ids(gmail, work.history_id)
        if not added:
            return _Found(position or work.history_id, [], True)
        wanted = set(added)
        bills = [i for i in _bills_since(gmail, work.since) if i in wanted]
    except PositionExpired:
        log.info("Gmail sync: position expired, searching by date: account=%s", work.account_id)
        position = _profile_position(gmail)  # before the search, so nothing falls in between
        bills = _bills_since(gmail, work.since)
    known = _known(user_id, work.account_id, bills)
    fresh = [i for i in bills if i not in known]
    take = fresh[:PAGE_SIZE]
    with ThreadPoolExecutor(max_workers=FETCH_THREADS) as pool:
        messages = list(pool.map(lambda message_id: read_message_or_stub(gmail, message_id), take))
    return _Found(position, messages, len(fresh) <= PAGE_SIZE)


def _save(user_id: uuid.UUID, work: _Work, found: _Found, now: dt.datetime) -> SyncResult:
    result = SyncResult(session_id=work.session_id, caught_up=found.caught_up)
    with user_session(user_id) as db:
        account = db.get(ConnectedAccount, work.account_id, with_for_update=True)
        session = db.get(MailReviewSession, work.session_id, with_for_update=True)
        if account is None or session is None:
            result.skipped = "gone"
            return result
        if found.messages:
            page = session.page_no + 1
            save_messages(db, user_id, account.id, session.id, page, found.messages)
            sender_rules.apply_to_page(db, user_id, page_messages(db, session, page), now)
            session.page_no = page
            session.current_page = page
            session.status = ReviewStatus.READY
            session.label_status = LabelStatus.PENDING
            session.updated_at = now
            result.page = page
            result.saved = len(found.messages)
        if found.caught_up:
            account.history_id = found.position
            account.last_sync_at = now
        account.sync_status = SyncStatus.OK
        account.sync_error = None
        db.commit()
    return result


def sync_account(
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    http: Http,
    redis_client: redis.Redis,
    *,
    sleep: Sleep | None = None,
    now: dt.datetime | None = None,
) -> SyncResult:
    """One sync of one account. Never raises: a failure is saved as the account's sync status.
    The caller queues the quick read of `SyncResult.page`."""
    now = now or dt.datetime.now(dt.UTC)
    sleep = sleep or review._sleep
    with _lock(redis_client, account_id) as held:
        if not held:
            return SyncResult(skipped="locked")
        work, why = _prepare(user_id, account_id, http, now)
        if why == "budget":
            log.info("Gmail sync: account=%s waits for the AI budget", account_id)
            try:
                ai_budget.notify_reached(user_id)
            except Exception as exc:  # noqa: BLE001 - never raises; telling is best effort
                log.error("could not send the AI budget notice (%s)", type(exc).__name__)
        if work is None:
            return SyncResult(skipped=why)
        try:
            budget = QuotaBudget(redis_client, work.account_id, sleep=sleep, clock=review._clock)
            gmail = GmailClient(http, work.token, budget, sleep=sleep)
            found = _read_new(user_id, work, gmail)
            result = _save(user_id, work, found, now)
        except GmailRateLimited as exc:
            log.warning("Gmail sync failed: account=%s: %s", account_id, exc)
            _set_status(user_id, account_id, SyncStatus.FAILED, RATE_LIMITED)
            return SyncResult(session_id=work.session_id, skipped="failed")
        except GoogleError as exc:
            log.warning("Gmail sync failed: account=%s: %s", account_id, exc)
            _set_status(user_id, account_id, SyncStatus.FAILED, GMAIL_FAILED)
            return SyncResult(session_id=work.session_id, skipped="failed")
        except Exception as exc:  # the status must say it failed
            log.exception("Gmail sync failed: account=%s: %s", account_id, type(exc).__name__)
            _set_status(user_id, account_id, SyncStatus.FAILED, FAILED)
            return SyncResult(session_id=work.session_id, skipped="failed")
    log.info(
        "Gmail sync: account=%s saved=%d caught_up=%s",
        account_id,
        result.saved,
        result.caught_up,
    )
    return result


# --- The "New from Gmail" view ---


def sync_session_ids(db: Session, user_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(MailReviewSession.id).where(
                MailReviewSession.user_id == user_id,
                MailReviewSession.kind == SessionKind.SYNC,
            )
        )
    )


def new_emails(
    db: Session, user_id: uuid.UUID, now: dt.datetime
) -> tuple[list[MailMessage], dict[uuid.UUID, uuid.UUID], bool]:
    """What the New view lists: the sync sessions' undecided emails, and those decided in the last
    `DECIDED_SHOWN_FOR`, newest first (at most `MAX_NEW_SHOWN`); each email's group lead (groups
    are made per sync page); and whether a quick read is still pending."""
    session_ids = sync_session_ids(db, user_id)
    if not session_ids:
        return [], {}, False
    rows = list(
        db.scalars(
            select(MailMessage)
            .where(
                MailMessage.user_id == user_id,
                MailMessage.session_id.in_(session_ids),
                or_(
                    MailMessage.decision.is_(None),
                    MailMessage.decided_at >= now - DECIDED_SHOWN_FOR,
                ),
            )
            .order_by(
                MailMessage.sent_at.desc().nulls_last(),
                MailMessage.page_no.desc(),
                MailMessage.page_position,
            )
            .limit(MAX_NEW_SHOWN)
        )
    )
    leads: dict[uuid.UUID, uuid.UUID] = {}
    pages = {(r.session_id, r.page_no) for r in rows if r.session_id and r.page_no}
    for session_id, page in pages:
        members = db.scalars(
            select(MailMessage).where(
                MailMessage.user_id == user_id,
                MailMessage.session_id == session_id,
                MailMessage.page_no == page,
            )
        )
        leads |= grouping.leads(grouping.Member.of(m) for m in members)
    pending = (
        db.scalar(
            select(MailReviewSession.id)
            .where(
                MailReviewSession.id.in_(session_ids),
                MailReviewSession.label_status == LabelStatus.PENDING,
            )
            .limit(1)
        )
        is not None
    )
    return rows, leads, pending

"""Searching Gmail for bills, 50 emails at a time (S-31.1, architecture §8.3).

    GET  /mail/presets                      the searches and date ranges to pick from
    POST /mail/sessions                     start a search of a connected account (202); its
                                            first page loads in the background
    GET  /mail/sessions/{id}                the search: status, pages loaded, estimate, more or not
    POST /mail/sessions/{id}/next           load the next page, or the failed one again (202)
    GET  /mail/sessions/{id}/pages/{page}   the page's emails, in Gmail's order, with their quick
                                            read, tick, group (S-31.3) and markers
    GET  /mail/sessions/latest              the newest search, to reopen the screen (S-31.4)
    PUT  /mail/sessions/{id}/ticks          tick and untick emails of the search (S-31.4)
    GET  /mail/messages/{id}/body           an email's text, for the preview (S-31.4)
    GET  /mail/messages/{id}/attachments/{n}  a PDF or image attachment, read from Gmail when the
                                            preview opens and never stored (S-31.4)
    POST /mail/sessions/{id}/decisions      process or skip emails, or undo a skip (S-31.5)
    POST /mail/sessions/{id}/advance        show the next page, loaded ahead (S-31.5)
    POST /mail/sessions/{id}/back           show the page before, already saved (S-34.15)
    GET  /mail/sender-rules                 the senders always skipped or processed (S-31.5)
    PUT  /mail/sender-rules                 always skip or always process a sender (S-31.5)
    DELETE /mail/sender-rules/{id}          remove a rule; an "Always skip" brings its emails back
    GET  /mail/sync/new                     the emails ongoing sync found (S-32.3): undecided ones,
                                            and those decided in the last 3 days, newest first
    PUT  /mail/sync/ticks                   tick and untick emails sync found (S-32.3)
    POST /mail/sync/decisions               process or skip emails sync found, or undo a skip

The user's own data only: none of these answers while an admin views as a user (§13). No answer
carries a token, and only the preview's own calls carry an email's text or attachment.
"""

import datetime as dt
import uuid
from typing import Annotated, Any, Literal

import redis
from fastapi import APIRouter, Depends, HTTPException, Path, Response
from fastapi import status as http
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.deps import CurrentUser, UserDB
from app.google import sender_rules, sync, tasks
from app.google.grouping import ALREADY_IMPORTED, MARKERS, Member, already_imported, leads
from app.google.oauth import GoogleError
from app.google.review import (
    MAX_TICK_CHANGES,
    Action,
    AttachmentRefused,
    NotInSearch,
    NotReady,
    TickRefused,
    advance,
    decide,
    decide_in,
    latest_session,
    page_label_status,
    page_messages,
    prepare_attachment,
    read_attachment,
    request_next_page,
    retreat,
    reviewed,
    set_ticks,
    set_ticks_in,
    sniff,
    start_session,
)
from app.google.search import MAX_CUSTOM_QUERY, SearchError, presets
from app.google.service import get_connection
from app.google.tasks import queue_fetch_page
from app.models import (
    ConnectionStatus,
    MailMessage,
    MailReviewSession,
    SenderRule,
    SenderRuleKind,
)
from app.redis_client import get_redis

router = APIRouter(prefix="/mail", tags=["mail"], responses={401: {}})

NOT_FOUND = "This search doesn't exist."
ACCOUNT_NOT_FOUND = "This account isn't connected."
RECONNECT_FIRST = "Reconnect this account in Settings first."
GMAIL_UNAVAILABLE = "Gmail couldn't send this attachment. Try again."


def today() -> dt.date:
    """Today in UTC, for the date range. Tests replace it."""
    return dt.datetime.now(dt.UTC).date()


class Choice(BaseModel):
    key: str
    label: str
    since: dt.date | None = None  # a preset with a start date of its own: the range is ignored


class PresetsOut(BaseModel):
    presets: list[Choice]
    date_ranges: list[Choice]


class SessionIn(BaseModel):
    account_id: uuid.UUID
    preset: str = Field(max_length=32)
    date_range: str = Field(max_length=16)
    query: str | None = Field(default=None, max_length=MAX_CUSTOM_QUERY)
    date_from: dt.date | None = None  # with date_range "custom" (S-34.30)
    date_to: dt.date | None = None


class SessionOut(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    preset: str
    date_range: str
    query: str
    status: Literal["loading", "ready", "failed"]
    page_no: int
    current_page: int  # the page the user is looking at; `page_no` can be one ahead (S-31.5)
    estimate: int | None
    has_more: bool
    error: str | None
    label_status: Literal["pending", "done", "failed"] | None
    created_at: dt.datetime

    @classmethod
    def of(cls, row: MailReviewSession) -> "SessionOut":
        return cls(
            id=row.id,
            account_id=row.connected_account_id,
            preset=row.preset,
            date_range=row.date_range,
            query=row.query,
            status=row.status,
            page_no=row.page_no,
            current_page=row.current_page,
            estimate=row.estimate,
            has_more=row.has_more,
            error=row.error,
            label_status=row.label_status,
            created_at=row.created_at,
        )


class AttachmentOut(BaseModel):
    filename: str
    mime_type: str
    size: int
    encrypted: bool | None


class LabelOut(BaseModel):
    """The AI quick read of one email (S-31.2). `amount` is a decimal string."""

    kind: str
    merchant: str | None
    amount: str | None
    currency: str | None
    key_detail: str | None
    reference: str | None = None  # v2 (S-31.3); absent from a v1 label
    reason: str
    confidence: Literal["high", "medium", "low"]


class MessageOut(BaseModel):
    id: uuid.UUID
    gmail_message_id: str
    thread_id: str
    from_name: str | None
    from_email: str | None
    subject: str | None
    sent_at: dt.datetime | None
    snippet: str | None
    attachments: list[AttachmentOut]
    page_no: int | None
    page_position: int | None
    label: LabelOut | None
    ticked: bool
    decision: Literal["processed", "skipped"] | None
    decided_by: Literal["user", "sender_rule"] | None
    # S-31.3: emails with the same order number or PNR on this page are one row, shown as their
    # lead (the best email); `group_lead_id` is None for an email in no such group.
    group_key: str | None
    group_lead_id: uuid.UUID | None
    markers: list[Literal["already_imported", "matches_invoice", "pays_invoice"]]
    # REVIEW H3: a processed email's import, and why it failed ("Try again" processes it again).
    import_status: Literal["queued", "done", "failed"] | None
    import_error: str | None

    @classmethod
    def of(cls, row: MailMessage, group_lead_id: uuid.UUID | None = None) -> "MessageOut":
        attachments: list[dict[str, Any]] = row.attachments or []
        return cls(
            id=row.id,
            gmail_message_id=row.gmail_message_id,
            thread_id=row.thread_id,
            from_name=row.from_name,
            from_email=row.from_email,
            subject=row.subject,
            sent_at=row.sent_at,
            snippet=row.snippet,
            attachments=[AttachmentOut.model_validate(a) for a in attachments],
            page_no=row.page_no,
            page_position=row.page_position,
            label=LabelOut.model_validate(row.ai_label) if row.ai_label else None,
            ticked=row.ticked,
            decision=row.decision,
            decided_by=row.decided_by,
            group_key=row.group_key,
            group_lead_id=group_lead_id,
            markers=_markers(row),
            import_status=row.import_status,
            import_error=row.import_error,
        )


def _markers(row: MailMessage) -> list[Any]:
    """The saved markers, with `already_imported` as the import stands now (it may have finished
    or failed since the page was saved)."""
    rest = [m for m in row.markers or [] if m in MARKERS and m != ALREADY_IMPORTED]
    return [ALREADY_IMPORTED, *rest] if already_imported(row.import_status) else rest


class PageOut(BaseModel):
    session: SessionOut
    page: int
    # The page's own quick read (the session's `label_status` is its newest page's) (S-31.5).
    label_status: Literal["pending", "done", "failed"] | None
    # How many emails pages 1 to `page` hold, for "Page 3 · 150 of ~1,240 reviewed" (S-31.5).
    reviewed: int
    messages: list[MessageOut]


def _session(db: UserDB, user_id: uuid.UUID, session_id: uuid.UUID) -> MailReviewSession:
    row = db.get(MailReviewSession, session_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(http.HTTP_404_NOT_FOUND, NOT_FOUND)
    return row


@router.get("/presets", response_model=PresetsOut)
def get_presets(user: CurrentUser) -> PresetsOut:
    found = presets()
    return PresetsOut(
        presets=[Choice(key=p.key, label=p.label, since=p.after) for p in found.presets.values()],
        date_ranges=[Choice(key=r.key, label=r.label) for r in found.date_ranges.values()],
    )


@router.post(
    "/sessions",
    response_model=SessionOut,
    status_code=http.HTTP_202_ACCEPTED,
    responses={404: {}, 409: {}, 422: {}},
)
def create_session(body: SessionIn, user: CurrentUser, db: UserDB) -> SessionOut:
    account = get_connection(db, user.id, body.account_id)
    if account is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, ACCOUNT_NOT_FOUND)
    if account.status == ConnectionStatus.NEEDS_RECONNECT:
        raise HTTPException(http.HTTP_409_CONFLICT, RECONNECT_FIRST)
    try:
        row = start_session(
            db,
            account,
            preset=body.preset,
            date_range=body.date_range,
            custom_query=body.query,
            today=today(),
            date_from=body.date_from,
            date_to=body.date_to,
        )
    except SearchError as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    db.commit()
    queue_fetch_page(user.id, row.id)
    db.refresh(row)
    return SessionOut.of(row)


@router.get("/sessions/latest", response_model=SessionOut, responses={404: {}})
def get_latest_session(user: CurrentUser, db: UserDB) -> SessionOut:
    row = latest_session(db, user.id)
    if row is None:
        raise HTTPException(http.HTTP_404_NOT_FOUND, "You haven't searched Gmail yet.")
    return SessionOut.of(row)


@router.get("/sessions/{session_id}", response_model=SessionOut, responses={404: {}})
def get_session(session_id: uuid.UUID, user: CurrentUser, db: UserDB) -> SessionOut:
    return SessionOut.of(_session(db, user.id, session_id))


@router.post(
    "/sessions/{session_id}/next",
    response_model=SessionOut,
    status_code=http.HTTP_202_ACCEPTED,
    responses={404: {}, 409: {}},
)
def next_page(session_id: uuid.UUID, user: CurrentUser, db: UserDB) -> SessionOut:
    row = _session(db, user.id, session_id)
    try:
        request_next_page(db, row, dt.datetime.now(dt.UTC))
    except NotReady as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    queue_fetch_page(user.id, row.id)
    db.refresh(row)
    return SessionOut.of(row)


@router.get("/sessions/{session_id}/pages/{page}", response_model=PageOut, responses={404: {}})
def get_page(
    session_id: uuid.UUID,
    page: Annotated[int, Path(ge=1)],
    user: CurrentUser,
    db: UserDB,
) -> PageOut:
    row = _session(db, user.id, session_id)
    if page > row.page_no:
        raise HTTPException(http.HTTP_404_NOT_FOUND, "This page hasn't been loaded.")
    messages = page_messages(db, row, page)
    group_leads = leads(Member.of(m) for m in messages)
    return PageOut(
        session=SessionOut.of(row),
        page=page,
        label_status=page_label_status(row, page),
        reviewed=reviewed(db, row, page),
        messages=[MessageOut.of(m, group_leads.get(m.id)) for m in messages],
    )


# --- The review screen (S-31.4) ---


class TicksIn(BaseModel):
    ticked: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_TICK_CHANGES)
    unticked: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_TICK_CHANGES)


class TicksOut(BaseModel):
    changed: list[uuid.UUID]


class BodyOut(BaseModel):
    id: uuid.UUID
    from_name: str | None
    from_email: str | None
    subject: str | None
    sent_at: dt.datetime | None
    # Plain text (HTML was turned into text when the email was read); None once it's dropped.
    body_text: str | None


def _message(db: UserDB, user_id: uuid.UUID, message_id: uuid.UUID) -> MailMessage:
    row = db.get(MailMessage, message_id)
    if row is None or row.user_id != user_id:
        raise HTTPException(http.HTTP_404_NOT_FOUND, "This email doesn't exist.")
    return row


@router.put(
    "/sessions/{session_id}/ticks",
    response_model=TicksOut,
    responses={404: {}, 409: {}, 422: {}},
)
def put_ticks(session_id: uuid.UUID, body: TicksIn, user: CurrentUser, db: UserDB) -> TicksOut:
    row = _session(db, user.id, session_id)
    if len(body.ticked) + len(body.unticked) > MAX_TICK_CHANGES:
        raise HTTPException(
            http.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Change at most {MAX_TICK_CHANGES} emails at once.",
        )
    try:
        changed = set_ticks(db, row, set(body.ticked), set(body.unticked))
    except NotInSearch as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except TickRefused as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    return TicksOut(changed=changed)


@router.get("/messages/{message_id}/body", response_model=BodyOut, responses={404: {}})
def get_body(message_id: uuid.UUID, user: CurrentUser, db: UserDB) -> BodyOut:
    row = _message(db, user.id, message_id)
    return BodyOut(
        id=row.id,
        from_name=row.from_name,
        from_email=row.from_email,
        subject=row.subject,
        sent_at=row.sent_at,
        body_text=row.body_text,
    )


_REFUSED_STATUS = {
    "missing": http.HTTP_404_NOT_FOUND,
    "type": http.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
    "locked": http.HTTP_409_CONFLICT,
    "size": http.HTTP_413_CONTENT_TOO_LARGE,
    "reconnect": http.HTTP_409_CONFLICT,
}


@router.get(
    "/messages/{message_id}/attachments/{index}",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}, "image/*": {}}},
        404: {},
        409: {},
        413: {},
        415: {},
        502: {},
    },
)
def get_attachment(
    message_id: uuid.UUID,
    index: Annotated[int, Path(ge=0, le=99)],
    user: CurrentUser,
    db: UserDB,
    redis_client: Annotated[redis.Redis, Depends(get_redis)],
) -> Response:
    row = _message(db, user.id, message_id)
    google_http = tasks.make_http()
    try:
        work = prepare_attachment(db, row, index, google_http)
    except AttachmentRefused as exc:
        db.commit()  # a refused token marks the account as needing a reconnect
        raise HTTPException(_REFUSED_STATUS[exc.reason], str(exc)) from None
    except GoogleError:
        raise HTTPException(http.HTTP_502_BAD_GATEWAY, GMAIL_UNAVAILABLE) from None
    db.commit()  # no transaction stays open while Gmail answers
    try:
        data = read_attachment(work, google_http, redis_client)
    except AttachmentRefused as exc:
        raise HTTPException(_REFUSED_STATUS[exc.reason], str(exc)) from None
    except GoogleError:
        raise HTTPException(http.HTTP_502_BAD_GATEWAY, GMAIL_UNAVAILABLE) from None
    return Response(
        content=data,
        media_type=sniff(data),
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


# --- Decisions, the next page and sender rules (S-31.5) ---


class DecisionsIn(BaseModel):
    action: Action
    ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_TICK_CHANGES)


class DecisionsOut(BaseModel):
    changed: list[uuid.UUID]


class SenderRuleIn(BaseModel):
    sender: str = Field(max_length=sender_rules.MAX_SENDER)
    rule: SenderRuleKind


class SenderRuleOut(BaseModel):
    id: uuid.UUID
    sender: str
    rule: SenderRuleKind
    created_at: dt.datetime

    @classmethod
    def of(cls, row: SenderRule) -> "SenderRuleOut":
        return cls(
            id=row.id,
            sender=row.sender,
            rule=SenderRuleKind(row.rule),
            created_at=row.created_at,
        )


class SenderRuleSetOut(BaseModel):
    rule: SenderRuleOut
    changed: list[uuid.UUID]  # the undecided emails it skipped or ticked right away


class SenderRuleRemovedOut(BaseModel):
    brought_back: list[uuid.UUID]  # the emails an "Always skip" had skipped


@router.post(
    "/sessions/{session_id}/decisions",
    response_model=DecisionsOut,
    responses={404: {}, 409: {}, 422: {}},
)
def post_decisions(
    session_id: uuid.UUID, body: DecisionsIn, user: CurrentUser, db: UserDB
) -> DecisionsOut:
    row = _session(db, user.id, session_id)
    try:
        changed = decide(db, row, body.action, set(body.ids))
    except NotInSearch as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except TickRefused as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    if body.action == "process":
        tasks.queue_import(user.id, changed)  # S-32.1: the emails become documents
    return DecisionsOut(changed=changed)


@router.post(
    "/sessions/{session_id}/advance",
    response_model=SessionOut,
    responses={404: {}, 409: {}},
)
def post_advance(session_id: uuid.UUID, user: CurrentUser, db: UserDB) -> SessionOut:
    row = _session(db, user.id, session_id)
    try:
        advance(db, row)
    except NotReady as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    tasks.load_ahead(user.id, row.id)
    db.refresh(row)
    return SessionOut.of(row)


@router.post(
    "/sessions/{session_id}/back",
    response_model=SessionOut,
    responses={404: {}, 409: {}},
)
def post_back(session_id: uuid.UUID, user: CurrentUser, db: UserDB) -> SessionOut:
    """Show the page before, from the emails already saved: no Gmail call (S-34.15)."""
    row = _session(db, user.id, session_id)
    try:
        retreat(db, row)
    except NotReady as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    db.refresh(row)
    return SessionOut.of(row)


@router.get("/sender-rules", response_model=list[SenderRuleOut])
def get_sender_rules(user: CurrentUser, db: UserDB) -> list[SenderRuleOut]:
    found = db.scalars(
        select(SenderRule).where(SenderRule.user_id == user.id).order_by(SenderRule.sender)
    )
    return [SenderRuleOut.of(r) for r in found]


@router.put("/sender-rules", response_model=SenderRuleSetOut, responses={422: {}})
def put_sender_rule(body: SenderRuleIn, user: CurrentUser, db: UserDB) -> SenderRuleSetOut:
    try:
        sender = sender_rules.clean_sender(body.sender)
    except sender_rules.BadSender as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    rule, changed = sender_rules.set_rule(db, user.id, sender, body.rule, dt.datetime.now(dt.UTC))
    db.commit()
    db.refresh(rule)
    return SenderRuleSetOut(rule=SenderRuleOut.of(rule), changed=changed)


@router.delete("/sender-rules/{rule_id}", response_model=SenderRuleRemovedOut, responses={404: {}})
def delete_sender_rule(rule_id: uuid.UUID, user: CurrentUser, db: UserDB) -> SenderRuleRemovedOut:
    rule = db.get(SenderRule, rule_id)
    if rule is None or rule.user_id != user.id:
        raise HTTPException(http.HTTP_404_NOT_FOUND, "This rule doesn't exist.")
    brought_back = sender_rules.remove_rule(db, rule)
    db.commit()
    return SenderRuleRemovedOut(brought_back=brought_back)


# --- Ongoing sync (S-32.3) ---


class NewOut(BaseModel):
    # Every email listed, with its group lead (groups are made per sync run).
    messages: list[MessageOut]
    # A quick read of newly synced emails is still running: check again shortly.
    label_pending: bool


@router.get("/sync/new", response_model=NewOut)
def get_new(user: CurrentUser, db: UserDB) -> NewOut:
    rows, group_leads, pending = sync.new_emails(db, user.id, dt.datetime.now(dt.UTC))
    return NewOut(
        messages=[MessageOut.of(m, group_leads.get(m.id)) for m in rows],
        label_pending=pending,
    )


@router.put("/sync/ticks", response_model=TicksOut, responses={404: {}, 409: {}, 422: {}})
def put_new_ticks(body: TicksIn, user: CurrentUser, db: UserDB) -> TicksOut:
    if len(body.ticked) + len(body.unticked) > MAX_TICK_CHANGES:
        raise HTTPException(
            http.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Change at most {MAX_TICK_CHANGES} emails at once.",
        )
    sessions = sync.sync_session_ids(db, user.id)
    try:
        changed = set_ticks_in(db, user.id, sessions, set(body.ticked), set(body.unticked))
    except NotInSearch as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except TickRefused as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    return TicksOut(changed=changed)


@router.post("/sync/decisions", response_model=DecisionsOut, responses={404: {}, 409: {}, 422: {}})
def post_new_decisions(body: DecisionsIn, user: CurrentUser, db: UserDB) -> DecisionsOut:
    sessions = sync.sync_session_ids(db, user.id)
    try:
        changed = decide_in(db, user.id, sessions, body.action, set(body.ids))
    except NotInSearch as exc:
        raise HTTPException(http.HTTP_404_NOT_FOUND, str(exc)) from None
    except TickRefused as exc:
        raise HTTPException(http.HTTP_409_CONFLICT, str(exc)) from None
    db.commit()
    if body.action == "process":
        tasks.queue_import(user.id, changed)
    return DecisionsOut(changed=changed)

"""Searching Gmail for bills, 50 emails at a time (S-31.1, architecture §8.3).

    GET  /mail/presets                      the searches and date ranges to pick from
    POST /mail/sessions                     start a search of a connected account (202); its
                                            first page loads in the background
    GET  /mail/sessions/{id}                the search: status, pages loaded, estimate, more or not
    POST /mail/sessions/{id}/next           load the next page, or the failed one again (202)
    GET  /mail/sessions/{id}/pages/{page}   the page's emails, in Gmail's order, with their quick
                                            read, tick, group (S-31.3) and markers

The user's own data only: none of these answers while an admin views as a user (§13). No answer
carries an email's body or a token.
"""

import datetime as dt
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Path
from fastapi import status as http
from pydantic import BaseModel, Field

from app.auth.deps import CurrentUser, UserDB
from app.google.grouping import MARKERS, Member, leads
from app.google.review import NotReady, page_messages, request_next_page, start_session
from app.google.search import MAX_CUSTOM_QUERY, SearchError, presets
from app.google.service import get_connection
from app.google.tasks import queue_fetch_page
from app.models import ConnectionStatus, MailMessage, MailReviewSession

router = APIRouter(prefix="/mail", tags=["mail"], responses={401: {}})

NOT_FOUND = "This search doesn't exist."
ACCOUNT_NOT_FOUND = "This account isn't connected."
RECONNECT_FIRST = "Reconnect this account in Settings first."


def today() -> dt.date:
    """Today in UTC, for the date range. Tests replace it."""
    return dt.datetime.now(dt.UTC).date()


class Choice(BaseModel):
    key: str
    label: str


class PresetsOut(BaseModel):
    presets: list[Choice]
    date_ranges: list[Choice]


class SessionIn(BaseModel):
    account_id: uuid.UUID
    preset: str = Field(max_length=32)
    date_range: str = Field(max_length=16)
    query: str | None = Field(default=None, max_length=MAX_CUSTOM_QUERY)


class SessionOut(BaseModel):
    id: uuid.UUID
    account_id: uuid.UUID
    preset: str
    date_range: str
    query: str
    status: Literal["loading", "ready", "failed"]
    page_no: int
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
    decision: str | None
    # S-31.3: emails with the same order number or PNR on this page are one row, shown as their
    # lead (the best email); `group_lead_id` is None for an email in no such group.
    group_key: str | None
    group_lead_id: uuid.UUID | None
    markers: list[Literal["already_imported", "matches_invoice", "pays_invoice"]]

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
            group_key=row.group_key,
            group_lead_id=group_lead_id,
            markers=[m for m in row.markers or [] if m in MARKERS],
        )


class PageOut(BaseModel):
    session: SessionOut
    page: int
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
        presets=[Choice(key=p.key, label=p.label) for p in found.presets.values()],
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
        )
    except SearchError as exc:
        raise HTTPException(http.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    db.commit()
    queue_fetch_page(user.id, row.id)
    db.refresh(row)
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
        messages=[MessageOut.of(m, group_leads.get(m.id)) for m in messages],
    )

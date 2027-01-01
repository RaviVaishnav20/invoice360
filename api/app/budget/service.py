"""The monthly AI budget of a user (S-33.2, architecture §14).

An admin may give a user a monthly AI budget in AED (`users.ai_budget_aed`). A user's AI cost for a
month is the sum of `llm_calls.cost_aed` of their calls that month, the same figure the admin's AI
cost page shows. Months follow the UAE calendar (`BUDGET_TZ`).

Once the month's cost reaches the budget:

- **Bulk and Gmail work pauses.** A document of a bulk upload (an upload batch that stored two or
  more documents) or a Gmail import waits before its next AI stage, `triage` or `extract`: the
  pipeline moves it to `paused` (`pause`) instead of running the stage. Gmail sync (S-32.3)
  doesn't read new emails either (`app.google.sync`), so no quick read is made; it reads them
  from where it stopped once the user is under budget again.
- **Single uploads continue**: a one-file upload, a scan, a share or a Shortcut.
- **The user and the admins are notified**, once a month (`notify_reached`).
- **A Gmail search's quick read** isn't made (`app.google.label`, S-36.7): the page is listed
  without AI sorting, for the user to tick.

A budget needs every cost to be known (S-36.7): a call to a deployment without a price in
`LLM_PRICES` is logged with no cost and would never add up to the budget, so no budget can be set
while a configured deployment has none (`unpriced_models`).

Paused documents go on from the stage they waited before (`resume_user`) when the user is under
budget again: the admin raised or removed the budget, or a new month began. `budget.resume_paused`
checks every 10 minutes, and a budget change checks at once. A document already in an AI stage
finishes it, so the cost can pass the budget by the calls under way.

Nothing here logs document contents or names; only ids and counts.
"""

import datetime as dt
import logging
import uuid
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker, user_session
from app.documents.states import transition
from app.models import (
    Document,
    DocumentStatus,
    LLMCall,
    SourceChannel,
    User,
    UserStatus,
)
from app.notifications.service import notify, notify_admins

log = logging.getLogger(__name__)

BUDGET_TZ = ZoneInfo("Asia/Dubai")
# The AI stages a bulk or Gmail document may wait before, and the status each one starts from.
PAUSABLE_STAGES: dict[str, DocumentStatus] = {
    "triage": DocumentStatus.QUALITY,
    "extract": DocumentStatus.TRIAGE,
}
NOTIFICATION_TYPE = "ai_budget"
USER_TITLE = "AI budget reached"
USER_BODY = (
    "Bulk and Gmail imports are paused until next month, or until your admin raises your budget. "
    "Single uploads still work."
)
ADMIN_LINK = "/admin#ai-cost"
UPLOAD_LINK = "/upload"


def now() -> dt.datetime:
    """The current time; tests replace it."""
    return dt.datetime.now(dt.UTC)


def month_of(at: dt.datetime) -> dt.date:
    """The first day of the budget month `at` falls in."""
    return at.astimezone(BUDGET_TZ).date().replace(day=1)


def next_month(month: dt.date) -> dt.date:
    return (month.replace(day=28) + dt.timedelta(days=4)).replace(day=1)


def month_bounds(month: dt.date) -> tuple[dt.datetime, dt.datetime]:
    """The budget month starting on `month`, as [start, end) instants."""
    start = dt.datetime.combine(month, dt.time(), BUDGET_TZ)
    end = dt.datetime.combine(next_month(month), dt.time(), BUDGET_TZ)
    return start, end


def unpriced_models() -> list[str]:
    """The configured deployments with no price in `LLM_PRICES`, sorted."""
    settings = get_settings()
    return sorted(settings.configured_deployments() - settings.llm_prices.keys())


def month_cost(db: Session, user_id: uuid.UUID, month: dt.date | None = None) -> Decimal:
    """The user's AI cost in AED for a budget month (this one by default). `db` must be scoped to
    the user: row-level security shows it only their calls."""
    start, end = month_bounds(month or month_of(now()))
    total = db.scalar(
        select(func.coalesce(func.sum(LLMCall.cost_aed), 0)).where(
            LLMCall.user_id == user_id, LLMCall.created_at >= start, LLMCall.created_at < end
        )
    )
    return Decimal(total or 0)


def budget_reached(db: Session, user_id: uuid.UUID) -> bool:
    """Whether the user has a budget and this month's AI cost has reached it."""
    budget = db.scalar(select(User.ai_budget_aed).where(User.id == user_id))
    return budget is not None and month_cost(db, user_id) >= budget


def is_bulk_or_gmail(db: Session, document: Document) -> bool:
    """A Gmail import, or one of two or more documents stored by one upload."""
    if document.source_channel == SourceChannel.GMAIL:
        return True
    if document.source_channel != SourceChannel.UPLOAD or document.batch_id is None:
        return False
    in_batch = db.scalar(
        select(func.count())
        .select_from(Document)
        .where(Document.user_id == document.user_id, Document.batch_id == document.batch_id)
    )
    return (in_batch or 0) >= 2


def should_pause(db: Session, document: Document, stage: str) -> bool:
    """Whether `document` waits instead of running the AI stage `stage` now."""
    return (
        stage in PAUSABLE_STAGES
        and document.status == PAUSABLE_STAGES[stage]
        and is_bulk_or_gmail(db, document)
        and budget_reached(db, document.user_id)
    )


def pause(db: Session, document: Document, stage: str) -> None:
    """Move `document` to `paused` before `stage` (saved with the caller's commit)."""
    transition(db, document, DocumentStatus.PAUSED, {"stage": stage, "reason": "ai_budget"})
    document.paused_stage = stage


def notify_reached(user_id: uuid.UUID) -> bool:
    """Tell the user and the admins the user's budget is reached, unless they were told this
    month already. Returns whether they were told now."""
    month = month_of(now())
    with get_sessionmaker()() as db:
        row = db.execute(
            update(User)
            .where(User.id == user_id, User.ai_budget_notified_month.is_distinct_from(month))
            .values(ai_budget_notified_month=month)
            .returning(User.display_name, User.ai_budget_aed)
        ).first()
        db.commit()
    if row is None:
        return False
    with user_session(user_id) as db:
        notify(db, user_id, USER_TITLE, body=USER_BODY, link=UPLOAD_LINK, type=NOTIFICATION_TYPE)
        db.commit()
    budget = f"AED {row.ai_budget_aed:,.2f}" if row.ai_budget_aed is not None else "Its budget"
    notify_admins(
        f"{row.display_name} reached their AI budget",
        body=f"{budget} this month. Their bulk and Gmail imports are paused.",
        link=ADMIN_LINK,
        type=NOTIFICATION_TYPE,
    )
    log.info("AI budget reached: user=%s", user_id)
    return True


def resume_user(user_id: uuid.UUID) -> int:
    """Queue the user's paused documents again, oldest first, if they're under budget now.
    Returns how many went on."""
    from app.pipeline.tasks import queue_stage  # the pipeline imports this module

    resumed: list[tuple[uuid.UUID, str]] = []
    with user_session(user_id) as db:
        if budget_reached(db, user_id):
            return 0
        documents = db.scalars(
            select(Document)
            .where(Document.user_id == user_id, Document.status == DocumentStatus.PAUSED)
            .order_by(Document.seq)
            .with_for_update(skip_locked=True)
        ).all()
        for document in documents:
            stage = document.paused_stage or "triage"
            transition(db, document, PAUSABLE_STAGES[stage], {"resumed": stage})
            document.paused_stage = None
            resumed.append((document.id, stage))
        db.commit()
    for document_id, stage in resumed:
        try:
            queue_stage(stage, str(user_id), str(document_id))
        except Exception:  # it stays in the status before its stage; logged, never fatal
            log.exception("could not queue resumed document %s", document_id)
    if resumed:
        log.info("AI budget: resumed %d paused documents of user %s", len(resumed), user_id)
    return len(resumed)


def resume_all() -> int:
    """`resume_user` for every active user with paused documents."""
    with get_sessionmaker()() as db:
        users = list(
            db.scalars(select(User.id).where(User.status == UserStatus.ACTIVE).order_by(User.id))
        )
    total = 0
    for user_id in users:
        with user_session(user_id) as db:
            paused = db.scalar(
                select(Document.id)
                .where(Document.user_id == user_id, Document.status == DocumentStatus.PAUSED)
                .limit(1)
            )
        if paused is not None:
            total += resume_user(user_id)
    return total

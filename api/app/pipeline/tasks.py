"""Pipeline stage tasks (S-5.1, architecture §4.1).

Upload calls `start_pipeline`, which queues the first stage; each stage queues the next:

    preprocess → quality → triage → extract → validate → processed | needs_review

A stage moves the document into its own status, does its work (`STAGE_WORK`; stages without
real work yet run a stub), commits, and queues the next stage. Work that moves the document itself
(to `failed` for a refused image, `password_needed`, `unclear_image` and others) ends the pipeline
there.

Every task runs as the document's user: its database session is scoped to that user
(`user_session`), so row-level security shows it only that user's rows.

A stage only acts on a document in the status it expects (the previous stage's, or its own when a
message is delivered again after a crash), so a repeated message never moves a document twice. When
the last stage finishes, a document read with a generic fallback is read again if a type of its own
switched on meanwhile (S-11.3, `app.registry.shadow.catch_up`); otherwise it is compared with its
neighbours in its batch, and merged with one that holds more pages of the same invoice (S-17.3,
`app.documents.merging`). A service contract's terms are read by the extract stage instead of an
invoice, and it ends there as `processed` (S-21.4, `app.pipeline.contract`); so do a travel record's
flights (a boarding pass or itinerary, S-34.20, `app.pipeline.travel_record`). A bank or card
statement is matched to its account and type by the extract stage, and ends there as `processed` too
(S-25.1, `app.pipeline.statement`). A document whose pages hold several bills is cut into parts by
triage and ends there as `split`; after the commit each part is queued for triage on its own
(S-34.11, `app.documents.splitting`). A CSV or Excel statement makes no triage call: triage finds
its column layout instead (S-25.4, `app.statements.tables`). If it is still finished after that, an
order screenshot and the real invoice of the same order are linked (S-18.1,
`app.documents.screenshots`), and it is checked for being the same invoice as one uploaded before in
another form (S-17.4, `app.documents.duplicates`). Before that, its booking is counted once (S-22.2)
and the user's trips are grouped again (S-22.3, `app.trips.grouping`), and so are their flights
(S-34.20, `app.flights.sync`).

A stage whose AI call hits a rate limit (a 429 from the provider after its own retries, or our
limiter having no room, S-17.2), or a statement some of whose pages the model refused (S-34.23,
`PagesNotRead`), is put back on the queue with a growing, jittered delay, up to
`LLM_REQUEUE_MAX` times; the document keeps its status meanwhile. A statement that still has
refused pages after `STATEMENT_REFUSED_REQUEUE_MAX` requeues is saved without them, for the user to
retry or leave them out (S-34.31); one none of whose pages were read fails saying which ("Page 7
couldn't be read by the AI model"). Database and
Redis connection errors are retried with backoff. A bulk or Gmail document whose user's monthly AI
budget is reached waits as `paused` instead of running `triage` or `extract` (S-33.2,
`app.budget`); it goes on from that stage later. When a stage gives up, the document
becomes `failed` with the stage and the error's class name (never its message, which may quote
document content).
"""

import logging
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from celery import Task
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.budget import service as budget
from app.config import get_settings
from app.db import user_session
from app.documents.kinds import STATEMENT_KINDS
from app.documents.splitting import parts_of, queue_parts
from app.documents.states import InvalidTransition, transition
from app.flights.sync import TRAVEL_RECORD
from app.llm.base import LLMProviderError
from app.models import Document, DocumentStatus
from app.pipeline.contract import CONTRACT, extract_contract
from app.pipeline.extract import extract_document
from app.pipeline.preprocess import preprocess_document
from app.pipeline.quality import quality_document
from app.pipeline.statement import route_statement
from app.pipeline.travel_record import extract_travel_record
from app.pipeline.triage import triage_document
from app.pipeline.validate import validate_document
from app.statements.extract import LAST_TRY, PagesNotRead
from app.statements.tables import is_table, triage_table
from app.worker import celery_app

log = logging.getLogger(__name__)

S = DocumentStatus

# How long each stub stage pretends to work, so the status chip visibly moves. Tests set it to 0.
STUB_STAGE_SECONDS = 1.0

# The near-duplicate check (S-17.4). Tests turn it off unless they test it: their fake extraction
# reads every upload as the same invoice.
CHECK_DUPLICATES = True

RETRY_ON = (OperationalError, RedisConnectionError)

# Delay before a rate-limited stage runs again: random between half of and BASE * 2^n, capped
# (S-17.2).
REQUEUE_BASE_SECONDS = 15.0
REQUEUE_MAX_SECONDS = 300.0


def requeue_delay(requeues: int, retry_after: float | None) -> float:
    """Seconds before requeue number `requeues` (0-based) runs: jittered, so a batch that hit
    the limit together doesn't come back together. A longer wait asked for by the server or our
    limiter wins, still capped."""
    ceiling = min(REQUEUE_MAX_SECONDS, REQUEUE_BASE_SECONDS * (2**requeues))
    delay = random.uniform(ceiling / 2, ceiling)  # noqa: S311 - jitter, not security
    if retry_after is not None:
        delay = max(delay, retry_after)
    return min(delay, REQUEUE_MAX_SECONDS)


def is_rate_limited(exc: BaseException) -> bool:
    return isinstance(exc, LLMProviderError) and exc.status_code == 429


def is_requeued(exc: BaseException) -> bool:
    """Errors that put the stage back on the queue: a rate limit, or statement pages the model
    refused (S-34.23), which often go through on a later try."""
    return is_rate_limited(exc) or isinstance(exc, PagesNotRead)


def failure_reason(exc: BaseException) -> str | None:
    """What a failed document shows the user, when the error says more than "something went
    wrong"."""
    return exc.user_reason if isinstance(exc, PagesNotRead) else None


@dataclass(frozen=True)
class Stage:
    name: str
    queue: str
    after: DocumentStatus  # the status the previous stage leaves the document in
    status: DocumentStatus  # the stage's own status
    next: str | None  # the next stage's name, or None for the last stage


STAGES: dict[str, Stage] = {
    s.name: s
    for s in (
        Stage("preprocess", "pipeline", S.QUEUED, S.PREPROCESSING, "quality"),
        Stage("quality", "pipeline", S.PREPROCESSING, S.QUALITY, "triage"),
        Stage("triage", "llm", S.QUALITY, S.TRIAGE, "extract"),
        Stage("extract", "llm", S.TRIAGE, S.EXTRACTING, "validate"),
        Stage("validate", "pipeline", S.EXTRACTING, S.VALIDATING, None),
    )
}


class UserDocumentTask(Task[Any, Any]):
    """Base for tasks about one document, called with `(user_id, document_id)` as strings."""

    autoretry_for = RETRY_ON
    retry_backoff = True
    retry_backoff_max = 60
    max_retries = 3
    stage: str = ""

    def on_failure(
        self,
        exc: Exception,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        """The stage gave up: mark the document `failed` (if it can still move there)."""
        user_id, document_id = args[0], args[1]
        log.error(
            "stage %s failed: document=%s error=%s", self.stage, document_id, type(exc).__name__
        )
        try:
            with user_session(uuid.UUID(user_id)) as db:
                document = _load(db, uuid.UUID(document_id))
                if document is None:
                    return
                transition(
                    db, document, S.FAILED, {"stage": self.stage, "error": type(exc).__name__}
                )
                reason = failure_reason(exc)
                if reason is not None:
                    document.rejection_reason = reason
                db.commit()
        except InvalidTransition:
            pass  # already finished or failed; logged by transition()
        except Exception:  # never hide the original failure
            log.exception("could not mark document %s as failed", document_id)


def _load(db: Session, document_id: uuid.UUID) -> Document | None:
    return db.scalar(select(Document).where(Document.id == document_id))


def _stub_work(db: Session, stage: Stage, document: Document) -> None:
    """Placeholder for a stage without real work yet."""
    if STUB_STAGE_SECONDS:
        time.sleep(STUB_STAGE_SECONDS)


StageWork = Callable[[Session, Stage, Document], None]


def _extract(db: Session, document: Document) -> None:
    """The extract stage: a contract's terms (S-21.4), a travel record's flights (S-34.20), a
    statement's account and type (S-25.1), or an invoice."""
    if document.doc_kind == CONTRACT:
        extract_contract(db, document)
    elif document.doc_kind == TRAVEL_RECORD:
        extract_travel_record(db, document)
    elif document.doc_kind in STATEMENT_KINDS:
        route_statement(db, document)
    else:
        extract_document(db, document)


def _triage(db: Session, document: Document) -> None:
    """The triage stage: a spreadsheet's layout (S-25.4), or a triage call."""
    if is_table(document):
        triage_table(db, document)
    else:
        triage_document(db, document)


# Each stage's real work, filled in story by story. Looked up when the stage runs.
STAGE_WORK: dict[str, StageWork] = {
    "preprocess": lambda db, stage, document: preprocess_document(db, document),
    "quality": lambda db, stage, document: quality_document(db, document),
    "triage": lambda db, stage, document: _triage(db, document),
    "extract": lambda db, stage, document: _extract(db, document),
    "validate": lambda db, stage, document: validate_document(db, document),
}


def run_stage(stage: Stage, user_id: str, document_id: str, work: StageWork | None = None) -> bool:
    """Run one stage for one document as its user. Returns False when the document isn't in a
    status this stage acts on (not found, or already past it), and does nothing then."""
    with user_session(uuid.UUID(user_id)) as db:
        document = _load(db, uuid.UUID(document_id))
        if document is None:
            log.warning("stage %s: document %s not found for its user", stage.name, document_id)
            return False
        if document.status not in (stage.after, stage.status):
            log.info(
                "stage %s: skipping document %s in status %s",
                stage.name,
                document_id,
                document.status,
            )
            return False
        if document.status == stage.after and budget.should_pause(db, document, stage.name):
            budget.pause(db, document, stage.name)
            db.commit()
            log.info("stage %s: document %s paused by the AI budget", stage.name, document_id)
            _budget_notice(user_id)
            return True
        if document.status == stage.after:
            transition(db, document, stage.status)
            db.commit()
        (work or STAGE_WORK.get(stage.name) or _stub_work)(db, stage, document)
        db.commit()
        if document.status == S.SPLIT:  # cut into parts (S-34.11): each goes on on its own
            queue_parts(document.user_id, [p.id for p in parts_of(db, document.id)])
            return True
        if document.status != stage.status:  # the work ended the pipeline (failed, …)
            if stage.next is None:
                _finished(user_id, document_id)
            return True
        if stage.next is None:
            transition(db, document, S.PROCESSED)
            db.commit()
            _finished(user_id, document_id)
            return True
    queue_stage(stage.next, user_id, document_id)
    return True


def _budget_notice(user_id: str) -> None:
    """Tell the user and the admins the budget is reached (once a month). Never fails the stage:
    the pause is already saved."""
    try:
        budget.notify_reached(uuid.UUID(user_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error("could not send the AI budget notice (%s)", type(exc).__name__)


def _finished(user_id: str, document_id: str) -> None:
    """A document finished the pipeline: read it again if a type of its own switched on while it
    was in the pipeline (S-11.3); otherwise merge it with a neighbour in its batch that holds more
    pages of the same invoice, or suggest it (S-17.3); then let it replace, or be replaced by, an
    order screenshot of the same order (S-18.1); then link it with the payment proofs it matches
    (S-18.2); then count its booking once and link refunds to their purchases (S-22.2); then link
    the user's invoices with the transactions that paid them (S-28.1); then group the user's trips
    again (S-22.3) and their flights (S-34.20); then work out the products the user buys often
    again (S-34.16); then check it
    for near-duplicates (S-17.4).
    Never fails the stage, which is already committed."""
    from app.documents.bookings import link_bookings
    from app.documents.duplicates import check_document
    from app.documents.merging import merge_neighbours  # both import the pipeline
    from app.documents.payments import link_payments
    from app.documents.screenshots import replace_screenshots
    from app.flights.sync import resync
    from app.matching.engine import link_transactions
    from app.products.recurring import detect_user
    from app.registry.shadow import catch_up
    from app.trips.grouping import regroup

    try:
        if catch_up(uuid.UUID(user_id), uuid.UUID(document_id)):
            return  # read again; checked for merges when that finishes
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not check document %s for a new type (%s)", document_id, type(exc).__name__
        )
    try:
        merge_neighbours(uuid.UUID(user_id), uuid.UUID(document_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error("could not check document %s for merges (%s)", document_id, type(exc).__name__)
    try:
        replace_screenshots(uuid.UUID(user_id), uuid.UUID(document_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not check document %s for order screenshots (%s)",
            document_id,
            type(exc).__name__,
        )
    try:
        link_payments(uuid.UUID(user_id), uuid.UUID(document_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not check document %s for payment proofs (%s)", document_id, type(exc).__name__
        )
    try:
        link_bookings(uuid.UUID(user_id), uuid.UUID(document_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not check document %s for bookings and refunds (%s)",
            document_id,
            type(exc).__name__,
        )
    try:
        link_transactions(uuid.UUID(user_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not match document %s with transactions (%s)", document_id, type(exc).__name__
        )
    try:
        regroup(uuid.UUID(user_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error("could not group trips after document %s (%s)", document_id, type(exc).__name__)
    try:
        resync(uuid.UUID(user_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not update flights after document %s (%s)", document_id, type(exc).__name__
        )
    try:
        detect_user(uuid.UUID(user_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not update recurring products after document %s (%s)",
            document_id,
            type(exc).__name__,
        )
    if not CHECK_DUPLICATES:
        return
    try:
        check_document(uuid.UUID(user_id), uuid.UUID(document_id))
    except Exception as exc:  # noqa: BLE001 - logged by class name only
        log.error(
            "could not check document %s for duplicates (%s)", document_id, type(exc).__name__
        )


def _make_task(stage: Stage) -> Task[Any, Any]:
    def run(self: UserDocumentTask, user_id: str, document_id: str) -> bool:
        settings = get_settings()
        # Refused statement pages are left out on this try, not requeued again (S-34.31).
        last_try = self.request.retries >= min(
            settings.statement_refused_requeue_max, settings.llm_requeue_max
        )
        token = LAST_TRY.set(last_try)
        try:
            return run_stage(stage, user_id, document_id)
        except LLMProviderError as exc:
            if not is_requeued(exc):
                raise
            if isinstance(exc, PagesNotRead) and last_try:
                raise  # no page of the statement could be read: it fails now
            delay = requeue_delay(self.request.retries, exc.retry_after)
            log.warning(
                "stage %s: %s for document %s; back on the queue in %.0fs",
                stage.name,
                "rate limited" if is_rate_limited(exc) else "pages refused",
                document_id,
                delay,
            )
            # Past LLM_REQUEUE_MAX this raises `exc`, and on_failure marks the document failed.
            raise self.retry(
                exc=exc, countdown=delay, max_retries=settings.llm_requeue_max
            ) from None
        finally:
            LAST_TRY.reset(token)

    run.__name__ = stage.name
    return celery_app.task(
        bind=True,
        base=UserDocumentTask,
        name=f"pipeline.{stage.name}",
        stage=stage.name,
    )(run)


TASKS: dict[str, Task[Any, Any]] = {name: _make_task(stage) for name, stage in STAGES.items()}


def queue_stage(name: str, user_id: str, document_id: str) -> None:
    TASKS[name].apply_async(args=(user_id, document_id), queue=STAGES[name].queue)


def start_pipeline(user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    """Queue the first stage for a document that was just committed as `queued`. Called after
    the commit, so it never fails the request: if the broker can't be reached, the error is logged
    and the document stays `queued`."""
    try:
        queue_stage("preprocess", str(user_id), str(document_id))
    except Exception:  # the document is saved; it can be queued again later
        log.exception("could not queue document %s", document_id)

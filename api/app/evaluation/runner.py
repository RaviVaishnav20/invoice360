"""Running the real pipeline on eval samples (S-9.1).

Each sample is stored as a document of one eval user with `upload_documents`, as an upload would
be (several images become one combined document). The stages are then run here, in this process
and in order, with `app.pipeline.tasks.run_stage`, instead of being queued for the worker:
`stage_driver()` turns queueing off for the run. The run stops when a stage ends the pipeline
(not a bill, unclear image, failed…) or after the last stage asked for.

A stage that raises doesn't stop the run: the sample is recorded with the error's class name only
(an error's message may quote the document) and status `failed`.

What each document cost comes from its `llm_calls` rows.
"""

import logging
import os
import secrets
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from typing import Literal, get_args
from unittest import mock

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.config import Provider, get_settings
from app.db import get_sessionmaker, user_session
from app.documents.service import IncomingFile, upload_documents
from app.evaluation.metrics import Outcome, StageUsage
from app.evaluation.samples import Sample
from app.models import (
    Document,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    LLMCall,
    LLMCallStatus,
    User,
    UserRole,
    UserStatus,
)
from app.pipeline import tasks
from app.storage import Storage, get_storage

log = logging.getLogger(__name__)

StageChoice = Literal["triage", "extract", "all"]
STAGE_CHOICES: tuple[StageChoice, ...] = get_args(StageChoice)
STAGE_PLANS: dict[StageChoice, tuple[str, ...]] = {
    "triage": ("preprocess", "quality", "triage"),
    "extract": ("preprocess", "quality", "triage", "extract"),
    "all": ("preprocess", "quality", "triage", "extract", "validate"),
}
# The AI stages an eval run uses; PROVIDER pins all of them.
AI_STAGES = ("triage", "extract")
PROVIDER_ALIASES: dict[str, Provider] = {"claude": "claude", "gpt": "gpt", "openai": "gpt"}
FAILED = "failed"


def all_providers() -> tuple[Provider, ...]:
    """Every provider, in a fixed order: what `make eval-compare` runs."""
    return get_args(Provider)


def parse_provider(value: str | None) -> Provider | None:
    """`claude`, `gpt` or `openai` (the vendor's name for gpt); empty or `all` means configured."""
    if value is None or value.strip().lower() in ("", "all", "configured"):
        return None
    try:
        return PROVIDER_ALIASES[value.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown provider {value!r}: use claude or gpt") from None


def use_provider(provider: Provider | None) -> None:
    """Pin every AI stage of the run to one provider, with no fallback, so the scores are that
    provider's. None keeps the configured routing, fallbacks included."""
    if provider is None:
        return
    for stage in AI_STAGES:
        os.environ[f"LLM_{stage.upper()}_PROVIDER"] = provider
        os.environ[f"LLM_{stage.upper()}_FALLBACK_PROVIDER"] = ""  # empty counts as unset
    get_settings.cache_clear()


@contextmanager
def stage_driver() -> Iterator[None]:
    """While open, uploads and stages queue nothing: the runner calls each stage itself."""
    with ExitStack() as stack:
        stack.enter_context(mock.patch("app.documents.service.start_pipeline", lambda *a: None))
        stack.enter_context(mock.patch.object(tasks, "queue_stage", lambda *a: None))
        yield


def create_eval_user(db: Session) -> uuid.UUID:
    """A user that owns the run's documents; it can't sign in (random password, never shown)."""
    user = User(
        email=f"eval-{uuid.uuid4().hex[:12]}@example.com",
        display_name="Eval runner",
        password_hash=hash_password(secrets.token_urlsafe(32)),
        role=UserRole.USER,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user.id


def store_sample(sample: Sample, user_id: uuid.UUID, storage: Storage) -> uuid.UUID:
    """Store the sample's files as one document; returns its ID."""
    with ExitStack() as stack:
        files = [
            IncomingFile(path.name, stack.enter_context(path.open("rb"))) for path in sample.files
        ]
        with user_session(user_id) as db:
            result = upload_documents(db, storage, user_id, files, combine=len(files) > 1)
    statuses = {r.status for r in result.results}
    if "rejected" in statuses:
        raise RejectedSample(f"{sample.id} was refused at upload")
    if "duplicate" in statuses:
        raise DuplicateSample(f"{sample.id} has the same bytes as an earlier sample")
    stored = {r.document_id for r in result.results if r.document_id is not None}
    if len(stored) != 1:
        raise RuntimeError(f"{sample.id} was stored as {len(stored)} documents, expected one")
    return stored.pop()


class DuplicateSample(RuntimeError):
    pass


class RejectedSample(RuntimeError):
    pass


def _status(user_id: uuid.UUID, document_id: uuid.UUID) -> str | None:
    with user_session(user_id) as db:
        return db.scalar(select(Document.status).where(Document.id == document_id))


def run_stages(user_id: uuid.UUID, document_id: uuid.UUID, stages: Sequence[str]) -> None:
    """Run `stages` in order on one stored document, until one ends the pipeline."""
    for name in stages:
        stage = tasks.STAGES[name]
        if not tasks.run_stage(stage, str(user_id), str(document_id)):
            return
        if _status(user_id, document_id) != stage.status:
            return  # ended here: not a bill, unclear image, needs review, processed…


def _collect(outcome: Outcome, user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    """Copy the document's results and its calls' cost into `outcome`."""
    with user_session(user_id) as db:
        document = db.scalar(select(Document).where(Document.id == document_id))
        if document is not None:
            if outcome.error is None:
                outcome.status = document.status
            outcome.triage = document.triage
            outcome.extraction = (document.extraction or {}).get("data")
            typed = db.execute(
                select(InvoiceType.key, InvoiceTypeVersion.version)
                .join(InvoiceTypeVersion, InvoiceTypeVersion.type_id == InvoiceType.id)
                .join(Invoice, Invoice.type_version_id == InvoiceTypeVersion.id)
                .where(Invoice.document_id == document_id)
            ).first()
            if typed is not None:
                outcome.type_key, outcome.type_version = typed
        calls = list(db.scalars(select(LLMCall).where(LLMCall.document_id == document_id)))
    outcome.calls = len(calls)
    outcome.priced_calls = sum(1 for c in calls if c.cost_usd is not None)
    outcome.cost_usd = sum((c.cost_usd or Decimal(0) for c in calls), Decimal(0))
    outcome.cost_aed = sum((c.cost_aed or Decimal(0) for c in calls), Decimal(0))
    outcome.latency_ms = sum(c.latency_ms for c in calls)
    outcome.input_tokens = sum(c.input_tokens or 0 for c in calls)
    outcome.output_tokens = sum(c.output_tokens or 0 for c in calls)
    outcome.models = frozenset(
        f"{c.stage}: {c.provider} {c.model}" for c in calls if c.status == LLMCallStatus.OK
    )
    outcome.prompt_versions = frozenset(c.prompt_version for c in calls if c.prompt_version)
    outcome.stage_usage = {}
    for call in calls:
        usage = outcome.stage_usage.setdefault(call.stage, StageUsage())
        usage.calls += 1
        usage.priced_calls += call.cost_usd is not None
        usage.cost_usd += call.cost_usd or Decimal(0)
        usage.latency_ms += call.latency_ms


def run_sample(
    sample: Sample, user_id: uuid.UUID, stages: Sequence[str], storage: Storage
) -> Outcome:
    """Store one sample and run the stages on it. Never raises for a stage's error."""
    outcome = Outcome(sample.id, sample.set, tuple(stages))
    started = time.monotonic()
    document_id: uuid.UUID | None = None
    try:
        document_id = store_sample(sample, user_id, storage)
        run_stages(user_id, document_id, stages)
    except Exception as exc:  # noqa: BLE001 - recorded per sample; the run goes on
        outcome.error = type(exc).__name__
        outcome.status = FAILED
        log.warning("eval: %s failed (%s)", sample.id, outcome.error)
    if document_id is not None:
        _collect(outcome, user_id, document_id)
    outcome.seconds = time.monotonic() - started
    return outcome


def run_samples(
    samples: Sequence[Sample],
    stages: Sequence[str],
    *,
    user_id: uuid.UUID | None = None,
    storage: Storage | None = None,
    progress: bool = False,
) -> list[Outcome]:
    """Run every sample against the database the app is configured with (the temporary one, in
    `make eval`). Creates the eval user unless one is given."""
    storage = storage or get_storage()
    if user_id is None:
        with get_sessionmaker()() as db:
            user_id = create_eval_user(db)
    outcomes: list[Outcome] = []
    with stage_driver():
        for number, sample in enumerate(samples, start=1):
            outcome = run_sample(sample, user_id, stages, storage)
            outcomes.append(outcome)
            if progress:
                print(
                    f"  [{number}/{len(samples)}] {sample.id}: {outcome.status or '-'}"
                    f"{f' ({outcome.error})' if outcome.error else ''} in {outcome.seconds:.1f}s",
                    flush=True,
                )
    return outcomes

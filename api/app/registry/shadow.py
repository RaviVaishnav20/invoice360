"""Background test and automatic switch-on of a generated type (S-11.3, architecture §5.4).

The type generator (S-11.2) saves a draft version switched off, moves its proposal to `testing`
and queues `run_background_test` on the `llm` queue. The task:

1. **Runs the draft on every sample** of the proposal. Each sample is read in its owner's own
   session (`type_proposal_sample_owners`), exactly as the extract stage would read it with the
   draft (`plan_for`, `read_with_plan`). The answer is saved as the invoice and validated inside a
   transaction that is then rolled back, so nothing the user sees changes. A sample with no invoice
   yet (still in the pipeline, or failed) is skipped. The model calls are logged in `llm_calls`
   under the sample's owner and document, with the draft's `prompt_version`.
2. **Applies the gates** (`evaluate_gates`), which need at least one tested sample and, on every
   sample:
   - **validators:** every validator passes on the draft's answer;
   - **base fields:** the draft's base fields (`BASE_FIELDS`, plus the line count and the sum of
     line totals) equal the baseline, or each difference fixes a validator failure the baseline
     had (`explained`). The baseline is the saved invoice: the generic extraction with any user
     corrections, and its stored validation.
3. **Stores the results** in `invoice_type_versions.shadow_results`: per sample, the field names
   and paths that failed or differed, never their values.
4. **Pass, with samples from two or more users** (`enough_owners`, S-36.7): in one transaction,
   the version becomes active (`activation = auto`), the proposal
   `active`, and a system audit entry is written; then the admins are notified ("New invoice type
   active: Spinneys · UAE (v1)", linking to the type's page with its Rollback button, S-11.4).
   Then the provisional samples are read again with it (`reextract`): each goes back to `triage`
   and its `extract` stage is queued. An invoice the user has reviewed or corrected is
   left alone, so their edits are never overwritten. A sample still in the pipeline then (often
   the one whose extraction queued the generator, or one that arrived during the test) is caught
   when it finishes: the pipeline calls `catch_up`, which re-extracts a provisional document once
   a type of its own resolves.
   **Pass, with every sample from one user:** the version stays a draft, the proposal waits in
   `approval` and the admins are asked to check it ("Invoice type waiting for approval"). An admin
   who switches it on from the type's page runs the usual regression test first (S-10.2).
5. **Fail:** one attempt is counted (`count_failure`): back to `collecting`, so a new sample
   generates a new draft, or `failed` after `TYPE_MAX_ATTEMPTS`, which notifies the admins.

A message delivered again finds the proposal no longer `testing`, or the version already tested,
and does nothing. Any error counts as a failed test; only its class name is logged.
"""

import datetime as dt
import logging
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.audit import record
from app.config import Stage, get_settings
from app.db import user_session
from app.documents.states import transition
from app.llm.router import CallContext, get_provider
from app.models import (
    Activation,
    AuditAction,
    Correction,
    Document,
    DocumentStatus,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    LineItem,
    ProposalStatus,
    TypeProposal,
)
from app.models.invoice import REVIEW_UNREVIEWED
from app.notifications.service import notify_admins
from app.pipeline import extract
from app.pipeline.pages import load_pages
from app.pipeline.save import save_invoice
from app.pipeline.validate import revalidate
from app.registry.admin import activate, system_session
from app.registry.generator import sample_owners
from app.registry.proposals import count_failure, enough_owners, type_label
from app.registry.resolve import Resolution, resolution_of, resolve_type
from app.storage import Storage, get_storage
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "llm"
RESULTS_VERSION = 1

# The invoice's base fields the draft must agree on with the baseline.
BASE_FIELDS = (
    "merchant_id",
    "invoice_no",
    "order_no",
    "date",
    "currency",
    "subtotal",
    "tax_total",
    "discount",
    "shipping",
    "grand_total",
    "payment_method",
    "card_last4",
)
LINES = "line_items"  # the line count and the sum of line totals, compared as one field

# The amounts the totals checks tie together: a failure on any of them explains a change in any.
ARITHMETIC = frozenset({"subtotal", "tax_total", "discount", "shipping", "grand_total", LINES})

# Gate failure reasons, stored in `shadow_results.reasons`.
NO_SAMPLES = "no_samples"
SAMPLE_ERROR = "sample_error"
VALIDATORS = "validators"
BASE_FIELDS_CHANGED = "base_fields"

S = DocumentStatus
REEXTRACT_FROM = (S.PROCESSED, S.NEEDS_REVIEW)


@dataclass(frozen=True)
class SampleResult:
    """The draft on one sample. Field names and paths only: never document content."""

    document_id: uuid.UUID
    validation_passed: bool = False
    failed_fields: list[str] = field(default_factory=list)  # the draft's validator failures
    changed: list[str] = field(default_factory=list)  # base fields that differ from the baseline
    unexplained: list[str] = field(default_factory=list)  # changes that fix no baseline failure
    repaired: bool = False
    error: str | None = None  # the error's class name, when the sample couldn't be read

    def to_json(self) -> dict[str, Any]:
        return {**asdict(self), "document_id": str(self.document_id)}


@dataclass(frozen=True)
class GateOutcome:
    passed: bool
    reasons: list[str]


# --- The gates (pure functions) ---


def explained(name: str, baseline_failures: Iterable[str]) -> bool:
    """True when the baseline failed a validator on `name`, so a different value may fix it.
    Failure paths are like `grand_total`, `line_items/2` or `extras/type_fields/trn`."""
    roots = {path.split("/")[0] for path in baseline_failures}
    if name in roots:
        return True
    return name in ARITHMETIC and bool(roots & ARITHMETIC)


def compare(
    baseline: dict[str, Any], draft: dict[str, Any], baseline_failures: Iterable[str]
) -> tuple[list[str], list[str]]:
    """(changed, unexplained): base fields where the draft differs from the baseline, and those of
    them that fix no validator failure of the baseline."""
    failures = list(baseline_failures)
    changed = [name for name in (*BASE_FIELDS, LINES) if baseline.get(name) != draft.get(name)]
    return changed, [name for name in changed if not explained(name, failures)]


def evaluate_gates(results: list[SampleResult]) -> GateOutcome:
    """Pass only with at least one tested sample, and every sample read, passing every validator,
    and changing no base field it can't justify (§5.4 step 3)."""
    reasons: list[str] = []
    if not results:
        reasons.append(NO_SAMPLES)
    if any(r.error is not None for r in results):
        reasons.append(SAMPLE_ERROR)
    if any(r.error is None and not r.validation_passed for r in results):
        reasons.append(VALIDATORS)
    if any(r.unexplained for r in results):
        reasons.append(BASE_FIELDS_CHANGED)
    return GateOutcome(passed=not reasons, reasons=reasons)


# --- Running the draft on one sample ---


def _value(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return str(value)


def comparable(invoice: Invoice, lines: list[LineItem]) -> dict[str, str | None]:
    """The invoice's base fields as text, plus the line count and sum of line totals."""
    values = {name: _value(getattr(invoice, name)) for name in BASE_FIELDS}
    total = sum((line.line_total or Decimal(0) for line in lines), Decimal(0))
    values[LINES] = f"{len(lines)}|{_value(total)}"
    return values


def _lines(db: Session, invoice_id: uuid.UUID) -> list[LineItem]:
    return list(
        db.scalars(
            select(LineItem)
            .where(LineItem.invoice_id == invoice_id)
            .order_by(LineItem.line_no)
            .execution_options(populate_existing=True)
        )
    )


def _invoice(db: Session, document_id: uuid.UUID) -> Invoice | None:
    return db.scalars(
        select(Invoice)
        .where(Invoice.document_id == document_id)
        .execution_options(populate_existing=True)
    ).one_or_none()


@dataclass(frozen=True)
class TrialRead:
    """One document read with a version, without saving: its saved invoice (the baseline) and
    what the version read, as `comparable` values. Never logged or stored: these are values."""

    saved: dict[str, str | None]
    saved_failures: list[str]  # the saved invoice's validator failure paths
    read: dict[str, str | None] | None = None  # None when the model call failed
    validation_passed: bool = False
    failed_fields: list[str] = field(default_factory=list)
    repaired: bool = False
    error: str | None = None  # the error's class name


def trial_read(
    owner_id: uuid.UUID,
    document_id: uuid.UUID,
    resolution: Resolution,
    storage: Storage,
) -> TrialRead | None:
    """Read one document with `resolution`'s version, save and validate it as the pipeline would,
    then undo every write. None when the document has no invoice to compare with. Writes nothing
    but `llm_calls`, logged under the document's owner. Also used by improvements (S-11.5)."""
    schemas_path = get_settings().schemas_path
    prompt = extract.load_prompt(schemas_path)
    with user_session(owner_id) as db:
        document = db.get(Document, document_id)
        invoice = _invoice(db, document_id) if document is not None else None
        if document is None or invoice is None or not document.extraction:
            log.info("shadow: sample %s has no invoice yet; skipped", document_id)
            return None
        saved = comparable(invoice, _lines(db, invoice.id))
        saved_failures = list((invoice.validation or {}).get("fields") or {})
        plan = extract.plan_for(schemas_path, prompt, dict(document.triage or {}), resolution)
        messages, images = extract.build_request(prompt, load_pages(db, document), storage)
        db.commit()  # nothing was written: end the read transaction before the model call

        try:
            router = get_provider(Stage.EXTRACT)
            context = CallContext(
                user_id=owner_id, document_id=document_id, prompt_version=plan.prompt_version
            )
            data, repaired = extract.read_with_plan(router, prompt, plan, messages, images, context)
        except Exception as exc:  # noqa: BLE001 - the read fails; class name only
            log.info("shadow: sample %s could not be read (%s)", document_id, type(exc).__name__)
            return TrialRead(saved, saved_failures, error=type(exc).__name__)

        # Save and validate as the pipeline would, then undo every write.
        try:
            document.extraction = {
                **document.extraction,
                "data": data,
                "type_version_id": str(resolution.version_id),
                "provisional": False,
            }
            db.flush()
            save_invoice(db, document)
            read_invoice = db.scalars(
                select(Invoice)
                .where(Invoice.document_id == document_id)
                .execution_options(populate_existing=True)
            ).one()  # save_invoice just wrote it
            validation = revalidate(db, document, read_invoice)
            read = comparable(read_invoice, _lines(db, read_invoice.id))
        finally:
            db.rollback()

    return TrialRead(
        saved=saved,
        saved_failures=saved_failures,
        read=read,
        validation_passed=bool(validation["passed"]),
        failed_fields=sorted(validation.get("fields") or {}),
        repaired=repaired,
    )


def run_sample(
    owner_id: uuid.UUID,
    document_id: uuid.UUID,
    resolution: Resolution,
    storage: Storage,
) -> SampleResult | None:
    """Read one sample with the draft and compare it with its saved invoice. None when the sample
    has no invoice to compare with. Writes nothing but `llm_calls`."""
    trial = trial_read(owner_id, document_id, resolution, storage)
    if trial is None:
        return None
    if trial.read is None:
        return SampleResult(document_id=document_id, error=trial.error)
    changed, unexplained = compare(trial.saved, trial.read, trial.saved_failures)
    return SampleResult(
        document_id=document_id,
        validation_passed=trial.validation_passed,
        failed_fields=trial.failed_fields,
        changed=changed,
        unexplained=unexplained,
        repaired=trial.repaired,
    )


# --- The task ---


def run(
    proposal_id: uuid.UUID, version_id: uuid.UUID, storage: Storage | None = None
) -> GateOutcome | None:
    """Test the draft `version_id` of a `testing` proposal, then switch it on or count a failure.
    None when there is nothing to test (a message delivered again)."""
    with system_session() as db:
        proposal = db.get(TypeProposal, proposal_id)
        version = db.get(InvoiceTypeVersion, version_id)
        if (
            proposal is None
            or proposal.status != ProposalStatus.TESTING.value
            or version is None
            or version.is_active
            or version.shadow_results is not None
        ):
            log.info("shadow: proposal %s has no draft waiting for its test", proposal_id)
            return None
        type_ = db.get_one(InvoiceType, version.type_id)
        resolution = resolution_of(type_, version)
        owners = sample_owners(db, proposal_id)

    storage = storage or get_storage()
    results = [
        result
        for document_id, owner_id in owners
        if (result := run_sample(owner_id, document_id, resolution, storage)) is not None
    ]
    outcome = evaluate_gates(results)
    saved = save_outcome(proposal_id, version_id, outcome, results, [o for _, o in owners])
    if saved is None:
        return None
    log.info(
        "shadow: %s v%d %s on %d sample(s)%s",
        resolution.key,
        resolution.version,
        "passed" if outcome.passed else "failed",
        len(results),
        "" if outcome.passed else f" ({', '.join(outcome.reasons)})",
    )
    if saved == ProposalStatus.ACTIVE:
        reextract(owners)
    elif not outcome.passed:
        count_failure(proposal_id, ProposalStatus.TESTING)
    return outcome


def save_outcome(
    proposal_id: uuid.UUID,
    version_id: uuid.UUID,
    outcome: GateOutcome,
    results: list[SampleResult],
    owner_ids: Iterable[uuid.UUID],
) -> ProposalStatus | None:
    """Store the results on the version and, on a pass, switch it on and make the proposal
    `active` if the samples' owners (`owner_ids`) are enough, else make it wait in `approval`; in
    one transaction. Returns the proposal's new status (`testing` when the test failed: the caller
    counts the failure), or None when the proposal stopped `testing` meanwhile."""
    with system_session() as db:
        proposal = db.scalars(
            select(TypeProposal).where(TypeProposal.id == proposal_id).with_for_update()
        ).one_or_none()
        if proposal is None or proposal.status != ProposalStatus.TESTING.value:
            return None
        version = db.get_one(InvoiceTypeVersion, version_id)
        version.shadow_results = {
            "version": RESULTS_VERSION,
            "passed": outcome.passed,
            "reasons": outcome.reasons,
            "tested_at": dt.datetime.now(dt.UTC).isoformat(),
            "samples": [r.to_json() for r in results],
        }
        status = ProposalStatus.TESTING
        type_ = db.get_one(InvoiceType, version.type_id)
        key, number = type_.key, version.version
        name = type_label(proposal.merchant or type_.display_name, type_.country)
        if outcome.passed and not enough_owners(owner_ids):
            status = ProposalStatus.APPROVAL
            proposal.status = status.value
        elif outcome.passed:
            status = ProposalStatus.ACTIVE
            switch = activate(db, type_.key, version.version, Activation.AUTO)
            proposal.status = ProposalStatus.ACTIVE.value
            record(
                db,
                None,
                AuditAction.TYPE_AUTO_ACTIVATE,
                details={
                    "key": type_.key,
                    "from_version": switch.previous,
                    "to_version": switch.current,
                },
            )
        db.commit()
    if status == ProposalStatus.ACTIVE:
        notify_switch_on(key, name, number)
    elif status == ProposalStatus.APPROVAL:
        notify_approval(key, name, number)
    return status


def notify_switch_on(key: str, name: str, number: int) -> None:
    """Tell the admins a type switched on, linking to its page, which has the Rollback button.
    Best effort: the switch-on is already saved."""
    try:
        notify_admins(
            f"New invoice type active: {name} (v{number})"[:200],
            body="It passed its background test. Open it to roll it back.",
            link=type_link(key),
            type="info",
        )
    except Exception as exc:  # noqa: BLE001 - the version is active; the notice is best effort
        log.error("shadow: could not notify admins about %s (%s)", key, type(exc).__name__)


def notify_approval(key: str, name: str, number: int) -> None:
    """Ask the admins to check a draft that passed but whose samples all came from one user.
    Best effort: the outcome is already saved."""
    try:
        notify_admins(
            f"Invoice type waiting for approval: {name} (v{number})"[:200],
            body=(
                "It passed its background test, but all its samples came from one user. "
                "Check it and switch it on from its page."
            ),
            link=type_link(key),
            type="info",
        )
    except Exception as exc:  # noqa: BLE001 - the outcome is saved; the notice is best effort
        log.error("shadow: could not notify admins about %s (%s)", key, type(exc).__name__)


def type_link(key: str) -> str:
    """The type's page in the Invoice types tab."""
    return f"/invoice-types/{quote(key, safe='')}"


def reextract(owners: list[tuple[uuid.UUID, uuid.UUID]]) -> int:
    """Read each provisional sample again with the type now active. Returns how many were queued.
    A sample still in the pipeline is caught when it finishes (`catch_up`)."""
    return sum(_reextract(owner_id, document_id) for document_id, owner_id in owners)


def catch_up(user_id: uuid.UUID, document_id: uuid.UUID) -> bool:
    """Called when a document finishes the pipeline: if it was read with a generic fallback but a
    type of its own has switched on meanwhile (its test ran while the document was still in the
    pipeline), read it again with that type. True if it was queued."""
    return _reextract(user_id, document_id, only_if_resolved=True)


def _reextract(user_id: uuid.UUID, document_id: uuid.UUID, only_if_resolved: bool = False) -> bool:
    """Move a finished, provisional, untouched document back to `triage` and queue `extract`.
    Invoices the user reviewed or corrected are left alone, so their edits are kept."""
    from app.pipeline.tasks import queue_stage  # the pipeline imports the registry

    with user_session(user_id) as db:
        document = db.scalars(
            select(Document).where(Document.id == document_id).with_for_update()
        ).one_or_none()
        invoice = _invoice(db, document_id) if document is not None else None
        if (
            document is None
            or invoice is None
            or document.status not in REEXTRACT_FROM
            or not invoice.provisional
            or invoice.review_status != REVIEW_UNREVIEWED
            or db.scalar(select(exists().where(Correction.invoice_id == invoice.id)))
        ):
            if not only_if_resolved:
                log.info("shadow: sample %s is not re-extracted", document_id)
            return False
        if only_if_resolved:
            resolution = resolve_type(db, dict(document.triage or {}))
            if resolution is None or resolution.provisional:
                return False
        transition(db, document, S.TRIAGE, {"action": "reextract", "stage": "extract"})
        db.commit()
    log.info("shadow: document %s is read again with its new type", document_id)
    try:
        queue_stage("extract", str(user_id), str(document_id))
    except Exception:  # saved as triage; it can be queued again later
        log.exception("shadow: could not queue document %s", document_id)
        return False
    return True


@celery_app.task(name="registry.test_type")
def run_background_test(proposal_id: str, version_id: str) -> None:
    """The background test for one draft. Any error counts as a failed test."""
    pid = uuid.UUID(proposal_id)
    try:
        run(pid, uuid.UUID(version_id))
    except Exception as exc:  # noqa: BLE001 - recorded by class name only (may quote content)
        log.warning("shadow: proposal %s test failed (%s)", proposal_id, type(exc).__name__)
        count_failure(pid, ProposalStatus.TESTING)


def queue_test(proposal_id: uuid.UUID, version_id: uuid.UUID) -> bool:
    """Queue the background test. If the broker can't be reached, the proposal goes back to
    `collecting` without counting an attempt, so the next sample tries again."""
    try:
        run_background_test.apply_async(args=(str(proposal_id), str(version_id)), queue=QUEUE)
    except Exception as exc:  # noqa: BLE001 - the draft is saved; it can be generated again
        log.error("shadow: could not queue proposal %s (%s)", proposal_id, type(exc).__name__)
        with system_session() as db:
            proposal = db.get(TypeProposal, proposal_id)
            if proposal is not None and proposal.status == ProposalStatus.TESTING.value:
                proposal.status = ProposalStatus.COLLECTING.value
                db.commit()
        return False
    return True

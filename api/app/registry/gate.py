"""Evaluation regression gate (S-33.1, architecture §5.2, §17).

When the admin switches a version on by hand, it isn't switched on straight away. It is tested
first, so a prompt or model change that lowers accuracy is caught before it goes live:

1. **Request** (`request_activation`, from the API): a `type_version_gates` row is added as
   `testing`, naming the candidate and the version active now (the baseline), and `run_gate` is
   queued on `llm`. One gate per type tests at a time; one left `testing` by a worker that died is
   marked `failed` after `STALE` and a new request goes ahead.
2. **The eval set:** the type's invoices that users reviewed or corrected, newest first, up to
   `TYPE_GATE_MAX_DOCS` (`type_eval_documents`, a SECURITY DEFINER function: the system sees no
   user's invoices). The saved invoice is the right answer: the user checked it.
3. **Reads** each document with the candidate and with the baseline (`shadow.trial_read`: nothing
   is saved; the calls are logged in `llm_calls` under the document's owner). A document with no
   invoice to compare with is skipped.
4. **Scores** each version (`measure`) on three key metrics:
   - `field_accuracy`: the invoice's base fields (`shadow.BASE_FIELDS`) read right;
   - `line_items`: documents whose line count and sum of line totals are right;
   - `validators`: documents whose read passes every validator.
   The candidate is refused when any of them drops by more than `TYPE_GATE_TOLERANCE` below the
   baseline (`judge`). With no baseline (no active version) nothing can drop.
5. **Finishes** (`finish`) in one transaction: passed, the version is switched on (`manual`) with
   an audit entry under the admin who asked. Refused, nothing changes and the failing metrics are
   stored. If the active version changed while the test ran, the result is `cancelled`.
   Admins are notified either way, since a test can take minutes.

A type with fewer than `TYPE_GATE_MIN_DOCS` documents to compare on, or a statement type (the gate
reads invoices only), is switched on `untested`, with the reason stored: otherwise a new type could
never be switched on without an override.

**Override** (`override`): a version whose gate was refused or failed can be switched on with a
reason, written to the audit log (`type.activate_override`) with the failing metric names.

Scores hold ratios, counts and field names only, never values from documents. An error is recorded
by its class name only.
"""

import datetime as dt
import logging
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.audit import record
from app.config import get_settings
from app.models import (
    Activation,
    AuditAction,
    GateStatus,
    InvoiceType,
    InvoiceTypeVersion,
    TypeFamily,
    TypeVersionGate,
    User,
)
from app.notifications.service import notify_admins
from app.registry import shadow
from app.registry.admin import (
    Conflict,
    NotFound,
    Switch,
    activate,
    get_type,
    system_session,
    versions_of,
)
from app.registry.proposals import type_label
from app.registry.resolve import Resolution, resolution_of
from app.registry.shadow import LINES, TrialRead, type_link
from app.storage import Storage, get_storage
from app.worker import celery_app

log = logging.getLogger(__name__)

QUEUE = "llm"
SCORES_VERSION = 1
STALE = dt.timedelta(hours=1)

METRICS = ("field_accuracy", "line_items", "validators")
METRIC_LABELS = {
    "field_accuracy": "Field accuracy",
    "line_items": "Line items",
    "validators": "Validators passed",
}

# Why a version was switched on without a comparison (`scores.untested_reason`).
TOO_FEW_DOCUMENTS = "too_few_documents"
NOT_AN_INVOICE_TYPE = "not_an_invoice_type"

RUNNING = "This type is already being tested. Wait for the result, then try again."
NO_OVERRIDE = "Only a version that failed its test can be switched on with a reason."
STALE_ERROR = "Stale"


# --- Scoring (pure) ---


@dataclass(frozen=True)
class Metrics:
    """How one version read the eval set: ratios, counts and field names only."""

    documents: int = 0
    field_accuracy: float = 0.0
    line_items: float = 0.0
    validators: float = 0.0
    errors: int = 0  # documents the model call failed on
    wrong: dict[str, int] = field(default_factory=dict)  # field name → documents it was wrong on

    def value(self, name: str) -> float:
        result: float = getattr(self, name)
        return result

    def to_json(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            **{name: round(self.value(name), 4) for name in METRICS},
            "errors": self.errors,
            "wrong": dict(sorted(self.wrong.items())),
        }


def _wrong(trial: TrialRead) -> list[str]:
    """The scored fields the read got wrong against the saved invoice (all, if unread)."""
    names = (*shadow.BASE_FIELDS, LINES)
    if trial.read is None:
        return list(names)
    read = trial.read
    return [name for name in names if trial.saved.get(name) != read.get(name)]


def measure(trials: list[TrialRead]) -> Metrics:
    """Score a version's reads against the saved (reviewed) invoices."""
    if not trials:
        return Metrics()
    wrong: dict[str, int] = {}
    header_wrong = lines_right = validators = 0
    for trial in trials:
        names = _wrong(trial)
        for name in names:
            wrong[name] = wrong.get(name, 0) + 1
        header_wrong += sum(1 for name in names if name != LINES)
        lines_right += LINES not in names
        validators += trial.read is not None and trial.validation_passed
    count = len(trials)
    header_total = len(shadow.BASE_FIELDS) * count
    return Metrics(
        documents=count,
        field_accuracy=(header_total - header_wrong) / header_total,
        line_items=lines_right / count,
        validators=validators / count,
        errors=sum(1 for t in trials if t.read is None),
        wrong=wrong,
    )


@dataclass(frozen=True)
class Check:
    """One key metric, the candidate against the baseline."""

    name: str
    baseline: float | None
    candidate: float
    drop: float | None  # baseline - candidate; positive is worse
    failed: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": METRIC_LABELS[self.name],
            "baseline": self.baseline,
            "candidate": self.candidate,
            "drop": self.drop,
            "failed": self.failed,
        }


def judge(baseline: Metrics | None, candidate: Metrics, tolerance: float) -> list[Check]:
    """Each key metric fails when it drops by more than `tolerance` below the baseline. Ratios are
    rounded to 4 places first, so a drop of exactly the tolerance passes."""
    checks = []
    for name in METRICS:
        now = round(candidate.value(name), 4)
        if baseline is None:
            checks.append(Check(name, None, now, None, False))
            continue
        before = round(baseline.value(name), 4)
        drop = round(before - now, 4)
        checks.append(Check(name, before, now, drop, drop > tolerance))
    return checks


# --- Requesting and overriding (called by the API, in a system session) ---


def latest_gates(db: Session, version_ids: list[uuid.UUID]) -> dict[uuid.UUID, TypeVersionGate]:
    """The newest gate of each version that has one."""
    if not version_ids:
        return {}
    rows = db.scalars(
        select(TypeVersionGate)
        .where(TypeVersionGate.version_id.in_(version_ids))
        .order_by(TypeVersionGate.created_at.desc(), TypeVersionGate.id)
    )
    latest: dict[uuid.UUID, TypeVersionGate] = {}
    for gate in rows:
        latest.setdefault(gate.version_id, gate)
    return latest


def _testing(db: Session, type_id: uuid.UUID) -> TypeVersionGate | None:
    return db.scalars(
        select(TypeVersionGate).where(
            TypeVersionGate.type_id == type_id,
            TypeVersionGate.status == GateStatus.TESTING.value,
        )
    ).one_or_none()


def request_activation(db: Session, admin: User, key: str, number: int) -> TypeVersionGate:
    """Add a `testing` gate for version `number`. The caller commits, then queues `run_gate`."""
    type_ = get_type(db, key, lock=True)
    versions = versions_of(db, type_)
    target = next((v for v in versions if v.version == number), None)
    if target is None:
        raise NotFound(f"{key} has no version {number}.")
    if target.is_active:
        raise Conflict(f"Version {number} is already active.")
    now: dt.datetime = db.execute(select(func.now())).scalar_one()
    running = _testing(db, type_.id)
    if running is not None:
        if running.created_at > now - STALE:
            raise Conflict(RUNNING)
        running.status = GateStatus.FAILED.value  # its worker died
        running.error = STALE_ERROR
        running.finished_at = now
        db.flush()
    active = next((v for v in versions if v.is_active), None)
    gate = TypeVersionGate(
        type_id=type_.id,
        version_id=target.id,
        baseline_version_id=active.id if active else None,
        tolerance=Decimal(str(get_settings().type_gate_tolerance)).quantize(Decimal("0.0001")),
        requested_by=admin.id,
    )
    db.add(gate)
    db.flush()
    return gate


def mark_unqueued(gate_id: uuid.UUID, error: str) -> None:
    """The gate couldn't be queued: record it as failed, so the type isn't left `testing`."""
    with system_session() as db:
        gate = db.get(TypeVersionGate, gate_id)
        if gate is not None and gate.status == GateStatus.TESTING.value:
            gate.status = GateStatus.FAILED.value
            gate.error = error
            gate.finished_at = db.scalar(select(func.now()))
            db.commit()


def failing_metrics(gate: TypeVersionGate) -> list[str]:
    return list((gate.scores or {}).get("failing") or [])


def override(db: Session, admin: User, key: str, number: int, reason: str) -> Switch:
    """Switch on a version whose newest gate was refused or failed, recording the admin's reason
    on the gate and in the audit log. The caller commits."""
    type_ = get_type(db, key, lock=True)
    target = next((v for v in versions_of(db, type_) if v.version == number), None)
    if target is None:
        raise NotFound(f"{key} has no version {number}.")
    gate = latest_gates(db, [target.id]).get(target.id)
    if gate is None or gate.status not in (GateStatus.REFUSED.value, GateStatus.FAILED.value):
        raise Conflict(NO_OVERRIDE)
    if _testing(db, type_.id) is not None:
        raise Conflict(RUNNING)
    switch = activate(db, key, number, Activation.MANUAL)
    gate_status = gate.status
    gate.status = GateStatus.OVERRIDDEN.value
    gate.override_reason = reason
    gate.overridden_by = admin.id
    gate.overridden_at = db.scalar(select(func.now()))
    record(
        db,
        admin,
        AuditAction.TYPE_ACTIVATE_OVERRIDE,
        details={
            "key": key,
            "from_version": switch.previous,
            "to_version": switch.current,
            "reason": reason,
            "gate_status": gate_status,
            "failing": failing_metrics(gate),
            "error": gate.error,
        },
    )
    db.flush()
    return switch


# --- Running the gate (worker) ---


Owners = list[tuple[uuid.UUID, uuid.UUID]]


def eval_documents(db: Session, type_id: uuid.UUID, limit: int) -> Owners:
    """(document id, owner id) of the type's reviewed or corrected invoices, newest first."""
    rows = db.execute(
        text("SELECT document_id, user_id FROM type_eval_documents(:type, :max)"),
        {"type": type_id, "max": limit},
    )
    return [(row.document_id, row.user_id) for row in rows]


@dataclass(frozen=True)
class Result:
    """What the test found, ready to store. Scores only: no values."""

    status: GateStatus
    scores: dict[str, Any]
    error: str | None = None


@dataclass(frozen=True)
class _Plan:
    key: str
    name: str
    family: str
    type_id: uuid.UUID
    candidate: Resolution
    baseline: Resolution | None


def _plan(db: Session, gate: TypeVersionGate) -> _Plan:
    type_ = db.get_one(InvoiceType, gate.type_id)
    candidate = db.get_one(InvoiceTypeVersion, gate.version_id)
    baseline = (
        db.get(InvoiceTypeVersion, gate.baseline_version_id) if gate.baseline_version_id else None
    )
    return _Plan(
        key=type_.key,
        name=type_label(type_.display_name, type_.country),
        family=type_.family,
        type_id=type_.id,
        candidate=resolution_of(type_, candidate),
        baseline=resolution_of(type_, baseline) if baseline is not None else None,
    )


def _untested(reason: str, documents: int, tolerance: float) -> Result:
    return Result(
        GateStatus.UNTESTED,
        {
            "version": SCORES_VERSION,
            "untested_reason": reason,
            "documents": documents,
            "min_documents": get_settings().type_gate_min_docs,
            "tolerance": tolerance,
        },
    )


def evaluate(plan: _Plan, owners: Owners, tolerance: float, storage: Storage) -> Result:
    """Read every document with both versions and judge the candidate."""
    min_docs = get_settings().type_gate_min_docs
    if plan.family != TypeFamily.INVOICE.value:
        return _untested(NOT_AN_INVOICE_TYPE, 0, tolerance)
    if len(owners) < min_docs:
        return _untested(TOO_FEW_DOCUMENTS, len(owners), tolerance)
    candidate_trials: list[TrialRead] = []
    baseline_trials: list[TrialRead] = []
    skipped = 0
    for document_id, user_id in owners:
        after = shadow.trial_read(user_id, document_id, plan.candidate, storage)
        before = (
            shadow.trial_read(user_id, document_id, plan.baseline, storage)
            if plan.baseline is not None and after is not None
            else None
        )
        if after is None or (plan.baseline is not None and before is None):
            skipped += 1
            continue
        candidate_trials.append(after)
        if before is not None:
            baseline_trials.append(before)
    if len(candidate_trials) < min_docs:
        return _untested(TOO_FEW_DOCUMENTS, len(candidate_trials), tolerance)
    candidate = measure(candidate_trials)
    baseline = measure(baseline_trials) if plan.baseline is not None else None
    checks = judge(baseline, candidate, tolerance)
    failing = [c.name for c in checks if c.failed]
    scores = {
        "version": SCORES_VERSION,
        "documents": candidate.documents,
        "skipped": skipped,
        "tolerance": tolerance,
        "baseline_version": plan.baseline.version if plan.baseline else None,
        "candidate": candidate.to_json(),
        "baseline": baseline.to_json() if baseline is not None else None,
        "checks": [c.to_json() for c in checks],
        "failing": failing,
    }
    return Result(GateStatus.REFUSED if failing else GateStatus.PASSED, scores)


@dataclass(frozen=True)
class Finished:
    status: GateStatus
    key: str
    name: str
    version: int
    failing: list[str]


def finish(gate_id: uuid.UUID, result: Result) -> Finished | None:
    """Store the result and, if it passed (or was untested), switch the version on with an audit
    entry under the admin who asked. One transaction. None when the gate was already finished."""
    with system_session() as db:
        gate = db.get(TypeVersionGate, gate_id)
        if gate is None:
            return None
        type_ = db.scalars(
            select(InvoiceType).where(InvoiceType.id == gate.type_id).with_for_update()
        ).one()
        db.refresh(gate)
        if gate.status != GateStatus.TESTING.value:
            return None
        version = db.get_one(InvoiceTypeVersion, gate.version_id)
        active = db.scalars(
            select(InvoiceTypeVersion).where(
                InvoiceTypeVersion.type_id == type_.id, InvoiceTypeVersion.is_active
            )
        ).one_or_none()
        status = result.status
        switch_on = status in (GateStatus.PASSED, GateStatus.UNTESTED)
        if switch_on and (
            (active.id if active else None) != gate.baseline_version_id or version.is_active
        ):
            status = GateStatus.CANCELLED  # the admin changed the active version meanwhile
        if status in (GateStatus.PASSED, GateStatus.UNTESTED):
            switch = activate(db, type_.key, version.version, Activation.MANUAL)
            requester = db.get(User, gate.requested_by) if gate.requested_by else None
            record(
                db,
                requester,
                AuditAction.TYPE_ACTIVATE,
                details={
                    "key": type_.key,
                    "from_version": switch.previous,
                    "to_version": switch.current,
                    "gate": status.value,
                },
            )
        gate.status = status.value
        gate.scores = result.scores
        gate.error = result.error
        gate.finished_at = db.scalar(select(func.now()))
        db.commit()
        return Finished(
            status=status,
            key=type_.key,
            name=type_label(type_.display_name, type_.country),
            version=version.version,
            failing=list(result.scores.get("failing") or []),
        )


_NOTICES: dict[GateStatus, tuple[str, str, str]] = {
    GateStatus.PASSED: ("info", "{name} v{version} is now active", "It passed its test."),
    GateStatus.UNTESTED: (
        "info",
        "{name} v{version} is now active",
        "It wasn't tested: too few reviewed invoices to compare on.",
    ),
    GateStatus.REFUSED: (
        "warning",
        "{name} v{version} was not switched on",
        "It scored lower on: {failing}.",
    ),
    GateStatus.FAILED: (
        "warning",
        "{name} v{version} was not switched on",
        "Its test couldn't finish.",
    ),
    GateStatus.CANCELLED: (
        "info",
        "{name} v{version} was not switched on",
        "The active version changed while it was tested.",
    ),
}


def notify(done: Finished) -> None:
    kind, title, body = _NOTICES[done.status]
    failing = ", ".join(METRIC_LABELS[name].lower() for name in done.failing)
    notify_admins(
        title.format(name=done.name, version=done.version),
        body.format(failing=failing),
        type_link(done.key),
        type=kind,
    )


def run(gate_id: uuid.UUID, *, storage: Storage | None = None) -> Finished | None:
    """Test the gate's candidate and finish it. None when the gate isn't `testing` (a message
    delivered again). Never raises: a failure finishes the gate as `failed`."""
    with system_session() as db:
        gate = db.get(TypeVersionGate, gate_id)
        if gate is None or gate.status != GateStatus.TESTING.value:
            return None
        tolerance = float(gate.tolerance)
        plan = _plan(db, gate)
        owners = (
            eval_documents(db, plan.type_id, get_settings().type_gate_max_docs)
            if plan.family == TypeFamily.INVOICE.value
            else []
        )
        db.commit()
    try:
        result = evaluate(plan, owners, tolerance, storage or get_storage())
    except Exception as exc:  # noqa: BLE001 - recorded by class name only (may quote content)
        name = type(exc).__name__
        log.warning("gate: %s v%d failed (%s)", plan.key, plan.candidate.version, name)
        result = Result(
            GateStatus.FAILED,
            {"version": SCORES_VERSION, "tolerance": tolerance},
            error=name,
        )
    done = finish(gate_id, result)
    if done is not None:
        log.info("gate: %s v%d %s", done.key, done.version, done.status.value)
        notify(done)
    return done


@celery_app.task(name="registry.activation_gate")
def run_gate(gate_id: str) -> None:
    run(uuid.UUID(gate_id))

"""Improvements from corrections (S-11.5, architecture §5.4 step 7).

A generated type gets better from what users correct. When an invoice edit (S-8.2) writes
corrections, the edit endpoint queues `check_improvement` (on `maintenance`) with the invoice's
type version, once its transaction commits. The check:

1. **Counts** the type's corrected documents: invoices read with any of its versions that a user
   corrected after `invoice_types.corrections_seen_at` (`type_corrected_documents`, a SECURITY
   DEFINER function: the system sees no user's invoices). Only types the generator made, that are
   switched on and have an active version, are improved. Seeded types are kept by hand in
   `schemas/types/`, and generic fallbacks are never improved.
2. **Claims** the type once there are `TYPE_IMPROVE_MIN_CORRECTIONS` (5): one conditional update
   sets `improving_at` and moves `corrections_seen_at` to the newest correction counted, so those
   corrections are used once, whatever the outcome. Then `improve_type` is queued on `llm`.

The task:

3. **Drafts version n+1** with the type generator (`draft_version`), from the type's newest
   corrected documents (up to `generator.MAX_SAMPLES`). Each example is the document's extraction
   with its base fields and line items replaced by the saved, corrected invoice, then redacted.
   The prompt adds `schemas/generator/improve/v1/improve.md`: the current version's merchant rules
   and which fields users corrected (paths only, no values). The version is saved switched off.
4. **Compares** it with the current version on the type's corrected documents (the newest
   `MAX_EVAL`): each document is read with both (`shadow.trial_read`: nothing is saved) and every
   base field, plus the line count and sum of line totals, is compared with the corrected invoice.
5. **Switches it on only if it is better** (`is_better`): more fields right than the current
   version, and validators passing on at least as many documents, and only if its corrected
   documents come from two or more users (`enough_owners`, S-36.7). It is switched on as `auto`, so
   the watchdog (S-11.4) guards it. Otherwise it stays a draft the admin can still switch on. The
   scores go in `eval_scores`: counts and field names only, never values.
6. **Notifies the admins** either way, and when the draft couldn't be made.

The claim is released at the end, whatever happened. A claim left by a worker that died is taken
over after `STALE_CLAIM`. Documents already read are not read again: corrected invoices keep the
user's values.
"""

import datetime as dt
import logging
import uuid
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select, text, update
from sqlalchemy.orm import Session

from app.audit import record
from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMConfigError
from app.llm.router import StageRouter
from app.models import (
    Activation,
    AuditAction,
    Correction,
    Document,
    Invoice,
    InvoiceType,
    InvoiceTypeVersion,
    LineItem,
    Merchant,
    TypeOrigin,
    TypeProposal,
    TypeStatus,
)
from app.notifications.service import notify_admins
from app.registry import generator, shadow
from app.registry.admin import activate, system_session
from app.registry.generator import add_version, draft_version, fill, read_samples
from app.registry.proposals import enough_owners, type_label
from app.registry.resolve import Resolution, resolution_of
from app.registry.shadow import LINES, TrialRead, type_link
from app.storage import Storage, get_storage
from app.worker import celery_app

log = logging.getLogger(__name__)

CHECK_QUEUE = "maintenance"
QUEUE = "llm"
PROMPT_DIR = Path("generator") / "improve" / "v1"
PROMPT_VERSION = "generator/improve/v1"
SCORES_VERSION = 1

MAX_EVAL = 10  # corrected documents each version is compared on (2 extract calls each)
STALE_CLAIM = dt.timedelta(hours=1)

SCORED = (*shadow.BASE_FIELDS, LINES)
_RULES_START = "Merchant rules:"
_RULES_END = "{region_rules}"


# --- Scoring (pure) ---


@dataclass(frozen=True)
class Score:
    """How one version read the corrected documents: field counts only."""

    documents: int = 0
    fields: int = 0
    matched: int = 0
    validators_passed: int = 0
    errors: int = 0

    @property
    def accuracy(self) -> float:
        return self.matched / self.fields if self.fields else 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "documents": self.documents,
            "fields": self.fields,
            "matched": self.matched,
            "accuracy": round(self.accuracy, 4),
            "validators_passed": self.validators_passed,
            "errors": self.errors,
        }


def wrong_fields(trial: TrialRead) -> list[str]:
    """The scored fields where the read differs from the corrected invoice (all, if unread)."""
    if trial.read is None:
        return list(SCORED)
    read = trial.read
    return [name for name in SCORED if trial.saved.get(name) != read.get(name)]


def score(trials: list[TrialRead]) -> Score:
    wrong = sum(len(wrong_fields(t)) for t in trials)
    total = len(SCORED) * len(trials)
    return Score(
        documents=len(trials),
        fields=total,
        matched=total - wrong,
        validators_passed=sum(1 for t in trials if t.read is not None and t.validation_passed),
        errors=sum(1 for t in trials if t.read is None),
    )


def is_better(draft: Score, current: Score) -> bool:
    """The draft switches on only when, on the same documents, it gets more fields right and
    passes the validators on at least as many of them."""
    return (
        draft.documents > 0
        and draft.documents == current.documents
        and draft.matched > current.matched
        and draft.validators_passed >= current.validators_passed
    )


def ready(corrected: int) -> bool:
    """Enough corrected documents to draft version n+1."""
    return corrected >= get_settings().type_improve_min_corrections


# --- Corrected documents ---


def corrected_documents(
    db: Session, type_id: uuid.UUID, since: dt.datetime | None
) -> list[tuple[uuid.UUID, uuid.UUID, dt.datetime]]:
    """(document id, owner id, last corrected) of the type's documents corrected after `since`
    (all when None), newest first."""
    rows = db.execute(
        text(
            "SELECT document_id, user_id, corrected_at FROM type_corrected_documents(:type, :since)"
        ),
        {"type": type_id, "since": since},
    )
    return [(row.document_id, row.user_id, row.corrected_at) for row in rows]


def _amount(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def corrected_answer(db: Session, document: Document) -> dict[str, Any] | None:
    """The document's extraction with its base fields and line items as the user corrected them
    (the saved invoice). Category fields and type extras are kept from the extraction."""
    data = (document.extraction or {}).get("data")
    invoice = db.scalars(select(Invoice).where(Invoice.document_id == document.id)).one_or_none()
    if not isinstance(data, dict) or invoice is None:
        return None
    merchant = db.get(Merchant, invoice.merchant_id) if invoice.merchant_id else None
    answer = deepcopy(data)
    answer.update(
        merchant=merchant.name if merchant else None,
        invoice_no=invoice.invoice_no,
        order_no=invoice.order_no,
        date=invoice.date.isoformat() if invoice.date else None,
        currency=invoice.currency,
        subtotal=_amount(invoice.subtotal),
        tax_total=_amount(invoice.tax_total),
        discount=_amount(invoice.discount),
        shipping=_amount(invoice.shipping),
        grand_total=_amount(invoice.grand_total),
        payment_method=invoice.payment_method,
        card_last4=invoice.card_last4,
    )
    lines = db.scalars(
        select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.line_no)
    )
    answer["line_items"] = [_line_answer(line) for line in lines]
    return answer


def _line_answer(line: LineItem) -> dict[str, Any]:
    extras = line.extras or {}
    type_fields = dict(extras.get("type_fields") or {})
    if line.hsn_code:
        type_fields["hsn_code"] = line.hsn_code
    answer: dict[str, Any] = {
        **(extras.get("category_fields") or {}),
        "description": line.description_raw,
        "qty": _amount(line.qty),
        "unit": line.unit,
        "unit_price": _amount(line.unit_price),
        "line_total": _amount(line.line_total),
        "tax_rate": _amount(line.tax_rate),
        "tax_amount": _amount(line.tax_amount),
    }
    if type_fields:
        answer["extras"] = type_fields
    return answer


def field_name(path: str) -> str:
    """A correction's path as a field name: `line_items/2/qty` → `line_items[].qty`, and a line
    added or deleted (`line_items/3`) → `line_items`."""
    parts = path.split("/")
    if parts[0] == "line_items" and len(parts) > 2:
        return f"line_items[].{parts[2]}"
    return parts[0]


def corrected_fields(owners: list[tuple[uuid.UUID, uuid.UUID]]) -> Counter[str]:
    """For each corrected field, on how many of the documents it was corrected."""
    counts: Counter[str] = Counter()
    for document_id, user_id in owners:
        with user_session(user_id) as db:
            paths = db.scalars(
                select(Correction.field_path)
                .join(Invoice, Invoice.id == Correction.invoice_id)
                .where(Invoice.document_id == document_id)
            )
            counts.update({field_name(p) for p in paths})
    return counts


# --- The prompt note ---


@cache
def load_note(schemas_path: Path) -> str:
    try:
        return (schemas_path / PROMPT_DIR / "improve.md").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LLMConfigError(
            f"could not read {PROMPT_DIR}/improve.md ({type(exc).__name__}); check SCHEMAS_PATH"
        ) from None


def merchant_rules(prompt: str) -> str:
    """The merchant rules part of a generated version's prompt (`type_prompt.md`)."""
    start = prompt.find(_RULES_START)
    if start < 0:
        return ""
    body = prompt[start:].split("\n", 1)[1] if "\n" in prompt[start:] else ""
    return body.split(_RULES_END, 1)[0].strip()


def build_note(version: int, rules: str, fields: Counter[str]) -> str:
    listed = "\n".join(f"- {name}: {count}" for name, count in sorted(fields.items()))
    return fill(
        load_note(get_settings().schemas_path),
        {
            "version": str(version),
            "current_rules": rules or "(none)",
            "corrected_fields": listed or "- (none recorded)",
        },
    )


# --- Checking and claiming ---


def check(type_version_id: uuid.UUID) -> bool:
    """Claim the version's type for an improvement if it is a generated, active type with enough
    newly corrected documents, and queue `improve_type`. True if queued."""
    with system_session() as db:
        version = db.get(InvoiceTypeVersion, type_version_id)
        type_ = db.get(InvoiceType, version.type_id) if version is not None else None
        if (
            type_ is None
            or type_.origin != TypeOrigin.GENERATED.value
            or type_.status != TypeStatus.ACTIVE.value
        ):
            return False
        previous = type_.corrections_seen_at
        rows = corrected_documents(db, type_.id, previous)
        if not ready(len(rows)):
            return False
        newest = max(at for _, _, at in rows)
        claimed = db.execute(
            update(InvoiceType)
            .where(
                InvoiceType.id == type_.id,
                or_(
                    InvoiceType.improving_at.is_(None),
                    InvoiceType.improving_at < dt.datetime.now(dt.UTC) - STALE_CLAIM,
                ),
            )
            .values(improving_at=dt.datetime.now(dt.UTC), corrections_seen_at=newest)
            .returning(InvoiceType.id)
        ).one_or_none()
        db.commit()
        type_id, key = type_.id, type_.key
    if claimed is None:
        return False
    log.info("improve: %s has %d newly corrected documents; drafting", key, len(rows))
    try:
        improve_type.apply_async(args=(str(type_id),), queue=QUEUE)
    except Exception as exc:  # noqa: BLE001 - give the corrections back for the next check
        log.error("improve: could not queue %s (%s)", key, type(exc).__name__)
        release(type_id, corrections_seen_at=previous)
        return False
    return True


def release(type_id: uuid.UUID, **values: Any) -> None:
    with system_session() as db:
        db.execute(
            update(InvoiceType).where(InvoiceType.id == type_id).values(improving_at=None, **values)
        )
        db.commit()


# --- Improving ---


@dataclass(frozen=True)
class Target:
    """The type being improved, as the generator sees it."""

    key: str
    merchant: str | None
    country: str | None
    doc_kind: str | None


@dataclass(frozen=True)
class Outcome:
    key: str
    name: str
    current_version: int
    draft_version: int
    current: Score
    draft: Score
    better: bool
    documents: list[dict[str, Any]] = field(default_factory=list)
    # S-36.7: the corrected documents came from two or more users.
    many_owners: bool = True

    @property
    def switch_on(self) -> bool:
        return self.better and self.many_owners


def improve(
    type_id: uuid.UUID, *, storage: Storage | None = None, router: StageRouter | None = None
) -> Outcome | None:
    """Draft version n+1 of a claimed type from its corrected documents, compare it with the
    current version, and switch it on if it is better. None when the type isn't claimed (a
    message delivered again) or has no active version. Raises on failure; the caller releases."""
    with system_session() as db:
        type_ = db.get(InvoiceType, type_id)
        if type_ is None or type_.improving_at is None:
            return None
        active = db.scalars(
            select(InvoiceTypeVersion).where(
                InvoiceTypeVersion.type_id == type_id, InvoiceTypeVersion.is_active
            )
        ).one_or_none()
        if active is None:
            log.info("improve: %s has no active version; nothing to improve", type_.key)
            return None
        current = resolution_of(type_, active)
        rows = corrected_documents(db, type_id, None)[:MAX_EVAL]
        proposal = db.scalars(
            select(TypeProposal).where(TypeProposal.key == type_.key)
        ).one_or_none()
        target = Target(
            key=type_.key,
            merchant=(proposal.merchant if proposal else None) or type_.display_name,
            country=type_.country,
            doc_kind=type_.doc_kind,
        )
        category = type_.category_or_account_type or generator.GENERAL_CATEGORY
        name = type_label(type_.display_name, type_.country)
        rules = merchant_rules(active.prompt)

    owners = [(document_id, user_id) for document_id, user_id, _ in rows]
    storage = storage or get_storage()
    samples = read_samples(owners, storage, corrected_answer)
    note = build_note(current.version, rules, corrected_fields(owners))
    built = draft_version(
        target,
        samples,
        router or generator.generator_router(),
        category=category,
        note=note,
        prompt_version=PROMPT_VERSION,
    )
    draft = save_version(type_id, built)
    log.info(
        "improve: %s v%d drafted; comparing with v%d", target.key, draft.version, current.version
    )

    current_trials, draft_trials, documents = compare_on(owners, current, draft, storage)
    current_score, draft_score = score(current_trials), score(draft_trials)
    outcome = Outcome(
        key=target.key,
        name=name,
        current_version=current.version,
        draft_version=draft.version,
        current=current_score,
        draft=draft_score,
        better=is_better(draft_score, current_score),
        documents=documents,
        many_owners=enough_owners(user_id for _, user_id in owners),
    )
    save_outcome(type_id, draft.version_id, outcome)
    log.info(
        "improve: %s v%d %s (%d/%d fields right, v%d %d/%d)",
        target.key,
        draft.version,
        "switched on" if outcome.switch_on else "kept as a draft",
        draft_score.matched,
        draft_score.fields,
        current.version,
        current_score.matched,
        current_score.fields,
    )
    notify(outcome)
    return outcome


def save_version(type_id: uuid.UUID, built: generator.Built) -> Resolution:
    """Save the draft as the type's next version, switched off."""
    with system_session() as db:
        type_ = db.scalars(
            select(InvoiceType).where(InvoiceType.id == type_id).with_for_update()
        ).one()
        version = add_version(db, type_, built.prompt, built.schema_ext, built.hints)
        resolution = resolution_of(type_, version)
        db.commit()
    return resolution


def compare_on(
    owners: list[tuple[uuid.UUID, uuid.UUID]],
    current: Resolution,
    draft: Resolution,
    storage: Storage,
) -> tuple[list[TrialRead], list[TrialRead], list[dict[str, Any]]]:
    """Read each corrected document with both versions. A document with no invoice is skipped.
    Also returns, per document, the field names each version got wrong (no values)."""
    current_trials: list[TrialRead] = []
    draft_trials: list[TrialRead] = []
    documents: list[dict[str, Any]] = []
    for document_id, user_id in owners:
        before = shadow.trial_read(user_id, document_id, current, storage)
        after = shadow.trial_read(user_id, document_id, draft, storage)
        if before is None or after is None:
            continue
        current_trials.append(before)
        draft_trials.append(after)
        documents.append(
            {
                "document_id": str(document_id),
                "current_wrong": wrong_fields(before),
                "draft_wrong": wrong_fields(after),
                "current_error": before.error,
                "draft_error": after.error,
            }
        )
    return current_trials, draft_trials, documents


def save_outcome(type_id: uuid.UUID, version_id: uuid.UUID, outcome: Outcome) -> None:
    """Store the scores on the draft and, if it is better, switch it on (`auto`) with a system
    audit entry; release the claim. One transaction."""
    with system_session() as db:
        type_ = db.scalars(
            select(InvoiceType).where(InvoiceType.id == type_id).with_for_update()
        ).one()
        version = db.get_one(InvoiceTypeVersion, version_id)
        version.eval_scores = {
            "version": SCORES_VERSION,
            "kind": "improvement",
            "against_version": outcome.current_version,
            "better": outcome.better,
            "evaluated_at": dt.datetime.now(dt.UTC).isoformat(),
            "current": outcome.current.to_json(),
            "draft": outcome.draft.to_json(),
            "documents": outcome.documents,
        }
        if outcome.switch_on:
            switch = activate(db, type_.key, version.version, Activation.AUTO)
            record(
                db,
                None,
                AuditAction.TYPE_AUTO_ACTIVATE,
                details={
                    "key": type_.key,
                    "from_version": switch.previous,
                    "to_version": switch.current,
                    "reason": "improvement",
                },
            )
        type_.improving_at = None
        db.commit()


def _pct(s: Score) -> str:
    return f"{round(s.accuracy * 100)}%"


def notify(o: Outcome) -> None:
    """Tell the admins how the improvement went. Best effort: the outcome is already saved."""
    if o.better and not o.many_owners:
        title = f"Invoice type improvement waiting for approval: {o.name} (v{o.draft_version})"
        body = (
            f"It read {o.draft.documents} corrected documents better than v{o.current_version} "
            f"({_pct(o.draft)} of fields right, against {_pct(o.current)}), but all of them came "
            f"from one user. Check it and switch it on from its page."
        )
        kind = "info"
    elif o.better:
        title = f"Invoice type improved: {o.name} (v{o.draft_version})"
        body = (
            f"It read {o.draft.documents} corrected documents better than v{o.current_version} "
            f"({_pct(o.draft)} of fields right, against {_pct(o.current)}). It's now active."
        )
        kind = "info"
    else:
        title = f"Invoice type improvement kept as a draft: {o.name} (v{o.draft_version})"
        body = (
            f"It didn't beat v{o.current_version} on {o.draft.documents} corrected documents "
            f"({_pct(o.draft)} of fields right, against {_pct(o.current)}). "
            f"v{o.current_version} stays active."
        )
        kind = "warning"
    _notify(o.key, title, body, kind)


def _notify(key: str, title: str, body: str, kind: str) -> None:
    try:
        notify_admins(title[:200], body=body, link=type_link(key), type=kind)
    except Exception as exc:  # noqa: BLE001 - the outcome is saved; the notice is best effort
        log.error("improve: could not notify admins about %s (%s)", key, type(exc).__name__)


def record_failure(type_id: uuid.UUID) -> None:
    """Release the claim and tell the admins. The corrections it used stay used: the next attempt
    waits for `TYPE_IMPROVE_MIN_CORRECTIONS` new ones."""
    release(type_id)
    with system_session() as db:
        type_ = db.get(InvoiceType, type_id)
        if type_ is None:
            return
        key, name = type_.key, type_label(type_.display_name, type_.country)
    _notify(
        key,
        f"Invoice type improvement failed: {name}",
        "A new version couldn't be drafted from the corrections. The current version stays active.",
        "warning",
    )


# --- Tasks and queueing ---


@celery_app.task(name="registry.improve_type")
def improve_type(type_id: str) -> None:
    """Draft, compare and maybe switch on version n+1 of a claimed type."""
    tid = uuid.UUID(type_id)
    try:
        outcome = improve(tid)
    except Exception as exc:  # noqa: BLE001 - recorded by class name only (may quote content)
        log.warning("improve: type %s failed (%s)", type_id, type(exc).__name__)
        record_failure(tid)
        return
    if outcome is None:
        release(tid)


@celery_app.task(name="registry.check_improvement")
def check_improvement(type_version_id: str) -> None:
    try:
        check(uuid.UUID(type_version_id))
    except Exception as exc:  # noqa: BLE001 - the next edit checks again
        log.error("improve: check failed (%s)", type(exc).__name__)


def queue_check(type_version_id: uuid.UUID | None) -> None:
    """Called once an invoice edit with corrections has committed. Never fails the edit."""
    if type_version_id is None:
        return
    try:
        check_improvement.apply_async(args=(str(type_version_id),), queue=CHECK_QUEUE)
    except Exception as exc:  # noqa: BLE001 - the edit is saved; the next one checks again
        log.error("improve: could not queue a check (%s)", type(exc).__name__)

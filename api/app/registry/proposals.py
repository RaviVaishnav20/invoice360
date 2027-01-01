"""Proposals for unknown types (S-11.1, architecture §5.4 step 1).

When a document resolves to a generic fallback, the extract stage calls `record_sample`: it creates
or updates the `type_proposal` for the key the document would have had if its type existed, and
adds the document to it. Samples are counted across all users; once a proposal holds
`TYPE_MIN_SAMPLES` of them (`ready_for_generation`), the type generator (S-11.2) can draft a type.

- **Intended key:** `{slug}.{cc}.{doc_kind}`, the format of §5.2. The slug comes from the platform
  when triage names one (a marketplace's invoices share its layout, whoever the seller is), else
  from the merchant name: normalised (`normalise_merchant_name`), then ASCII letters and digits
  only, so "Spinneys AE" and "SPINNEYS A.E." are both `spinneysae.ae.tax_invoice`.
- **No proposal** for a document without a doc kind, a country or a usable name, or whose key is
  already a registry type (one the admin disabled, or that has no active version, stays as it is).
  The exception is a type the generator drafted from this proposal (S-11.2): its proposal keeps
  collecting samples, so a draft that fails its test can be retried with them (S-11.3).
- **Idempotent and safe under concurrency:** one `INSERT … ON CONFLICT (key) DO UPDATE` that appends
  the document only if it isn't there yet, so re-running the stage, or two workers adding samples
  of the same key at once, never duplicates a sample or a proposal.
- **Generation** (S-11.2): `claim_for_generation` moves a `collecting` proposal with enough samples
  to `generating` in one conditional update, so only one caller queues the type generator.
- **Status:** a new proposal is `collecting`. Samples are still added in any later status.
- **Switch-on** (S-36.7, `enough_owners`): a draft that passes its background test switches on by
  itself only if its samples come from `MIN_OWNERS` (2) different users. Otherwise the proposal
  waits in `approval` until an admin switches the version on from the type's page; switching it
  on (`app.registry.admin.activate`) makes the proposal `active`.
- **Failures** (S-11.3, `count_failure`): a draft that fails its checks (S-11.2) or its background
  test (`app.registry.shadow`) counts one attempt and sends the proposal back to `collecting`, so
  the next sample retries (§5.4 step 5). After `TYPE_MAX_ATTEMPTS` (default 3) the proposal is
  `failed` for good: it stops spending on generation, the admin is notified, and its documents keep
  the generic fallback. The admin can still make the type by hand (S-10.3).

**Statements** (S-25.1): a statement read with a generic statement fallback adds itself to the
proposal for `{bank}.{cc}.{account_type}` (`record_statement_sample`), e.g.
`emiratesnbd.ae.credit_card`. Those proposals only collect samples for now: the generator and the
background test check invoices, and statement types will be generated once the statement checks
exist (S-25.3), so `ready_for_generation` and `claim_for_generation` leave them alone.

The registry tables accept writes only from an unscoped session, while the extract stage runs as
the document's user, so the sample is written in a separate system session and committed at once.
Only document ids are stored, never content.
"""

import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Uuid, any_, case, func, literal, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.extraction.statement_schema import STATEMENT_ACCOUNT_TYPES
from app.models import InvoiceType, ProposalStatus, TypeProposal
from app.models.type_registry import TYPE_KEY_PATTERN
from app.notifications.service import notify_admins
from app.pipeline.save import country_of, normalise_merchant_name
from app.registry.admin import system_session

log = logging.getLogger(__name__)

_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_DOC_KIND = re.compile(r"^[a-z0-9_-]+$")


@dataclass(frozen=True)
class IntendedType:
    """The type a document would use if the registry had one for it."""

    key: str
    merchant: str  # the name as triage gave it, e.g. "Spinneys AE"
    country: str
    doc_kind: str


def intended_type(triage: dict[str, Any]) -> IntendedType | None:
    """The key a document's own type would have, or None when triage doesn't say enough."""
    doc_kind = _text(triage.get("doc_kind"))
    country = country_of(triage, _text(triage.get("currency")))
    if doc_kind is None or country is None or not _DOC_KIND.fullmatch(doc_kind):
        return None
    for value in (triage.get("platform"), triage.get("merchant_name")):
        name = _text(value)
        if name is None:
            continue
        slug = _NOT_SLUG.sub("", normalise_merchant_name(name))
        key = f"{slug}.{country.lower()}.{doc_kind}"
        if slug and re.fullmatch(TYPE_KEY_PATTERN, key):
            return IntendedType(key=key, merchant=name[:255], country=country, doc_kind=doc_kind)
    return None


def intended_statement_type(
    bank: str | None, country: str | None, account_type: str
) -> IntendedType | None:
    """The key a statement's own type would have, `{bank}.{cc}.{account_type}`, or None when the
    bank or country isn't known."""
    name = _text(bank)
    if name is None or country is None or account_type not in STATEMENT_ACCOUNT_TYPES:
        return None
    slug = _NOT_SLUG.sub("", normalise_merchant_name(name))
    key = f"{slug}.{country.lower()}.{account_type}"
    if not slug or not re.fullmatch(TYPE_KEY_PATTERN, key):
        return None
    return IntendedType(
        key=key, merchant=name[:255], country=country.upper(), doc_kind=account_type
    )


def is_statement_proposal(proposal: TypeProposal) -> bool:
    """A proposal for a statement type: its doc kind is an account type."""
    return proposal.doc_kind in STATEMENT_ACCOUNT_TYPES


def record_sample(triage: dict[str, Any], document_id: uuid.UUID) -> TypeProposal | None:
    """Add a document read with a generic fallback to the proposal for its intended key, in a
    system session of its own. Returns the proposal, or None when there's nothing to propose."""
    return _record(intended_type(triage), document_id)


def record_statement_sample(
    bank: str | None, country: str | None, account_type: str, document_id: uuid.UUID
) -> TypeProposal | None:
    """`record_sample` for a statement read with a generic statement fallback."""
    return _record(intended_statement_type(bank, country, account_type), document_id)


def _record(intended: IntendedType | None, document_id: uuid.UUID) -> TypeProposal | None:
    if intended is None:
        log.info("proposals: document %s has no intended type key", document_id)
        return None
    with system_session() as db:
        proposal = add_sample(db, intended, document_id)
        db.commit()
    return proposal


def add_sample(db: Session, intended: IntendedType, document_id: uuid.UUID) -> TypeProposal | None:
    """Create or update the proposal for `intended` with `document_id` (an unscoped session; the
    caller commits). None when the key is already a registry type with no proposal."""
    is_type = db.scalar(select(InvoiceType.id).where(InvoiceType.key == intended.key)) is not None
    has_proposal = (
        db.scalar(select(TypeProposal.id).where(TypeProposal.key == intended.key)) is not None
    )
    if is_type and not has_proposal:
        log.info("proposals: %s is already a registry type; no proposal", intended.key)
        return None
    samples = TypeProposal.__table__.c.sample_documents
    statement = (
        insert(TypeProposal)
        .values(
            key=intended.key,
            merchant=intended.merchant,
            country=intended.country,
            doc_kind=intended.doc_kind,
            sample_documents=[document_id],
            status=ProposalStatus.COLLECTING.value,
        )
        .on_conflict_do_update(
            constraint="uq_type_proposals_key",
            set_={
                "sample_documents": _append_once(samples, document_id),
                "updated_at": func.now(),
            },
        )
        .returning(TypeProposal.id)
    )
    proposal_id = db.scalar(statement)
    proposal = db.get(TypeProposal, proposal_id, populate_existing=True)
    if proposal is not None:
        log.info(
            "proposals: %s has %d sample(s), status %s",
            proposal.key,
            len(proposal.sample_documents),
            proposal.status,
        )
    return proposal


# S-36.7 (REVIEW M12): a generated version changes how every user's documents are read, so it
# switches on by itself only when its examples come from this many different users. Otherwise it
# waits for an admin to switch it on from the type's page.
MIN_OWNERS = 2


def enough_owners(owner_ids: Iterable[uuid.UUID]) -> bool:
    """Whether the examples behind a version come from `MIN_OWNERS` different users."""
    return len(set(owner_ids)) >= MIN_OWNERS


def ready_for_generation(proposal: TypeProposal) -> bool:
    """True once the proposal has at least `TYPE_MIN_SAMPLES` samples (§5.4 step 2). Never for a
    statement proposal, until statement types can be generated (S-25.3)."""
    if is_statement_proposal(proposal):
        return False
    return len(proposal.sample_documents) >= get_settings().type_min_samples


def claim_for_generation(db: Session, proposal_id: uuid.UUID) -> bool:
    """Move a `collecting` proposal with enough samples to `generating`. True for the one caller
    that made the move; False when it isn't ready, or another caller already claimed it. The
    caller commits."""
    claimed = db.scalar(
        update(TypeProposal)
        .where(
            TypeProposal.id == proposal_id,
            TypeProposal.status == ProposalStatus.COLLECTING.value,
            func.coalesce(TypeProposal.doc_kind, "").not_in(STATEMENT_ACCOUNT_TYPES),
            func.cardinality(TypeProposal.sample_documents) >= get_settings().type_min_samples,
        )
        .values(status=ProposalStatus.GENERATING.value, updated_at=func.now())
        .returning(TypeProposal.id)
    )
    return claimed is not None


COUNTRY_NAMES = {"AE": "UAE", "IN": "India"}


def type_label(name: str | None, country: str | None) -> str:
    """How notifications name a type: "Spinneys · UAE"."""
    return " · ".join(part for part in (name, COUNTRY_NAMES.get(country or "", country)) if part)


FAILED_LINK = "/invoice-types"


def count_failure(proposal_id: uuid.UUID, from_status: ProposalStatus) -> ProposalStatus | None:
    """Count one failed attempt for a proposal in `from_status` (`generating` or `testing`): back
    to `collecting`, or to `failed` once it has `TYPE_MAX_ATTEMPTS`, which notifies the admins.
    Returns the new status, or None when the proposal wasn't in `from_status` (a message delivered
    again), so an attempt is never counted twice."""
    limit = get_settings().type_max_attempts
    with system_session() as db:
        row = db.execute(
            update(TypeProposal)
            .where(TypeProposal.id == proposal_id, TypeProposal.status == from_status.value)
            .values(
                attempts=TypeProposal.attempts + 1,
                status=case(
                    (TypeProposal.attempts + 1 >= limit, ProposalStatus.FAILED.value),
                    else_=ProposalStatus.COLLECTING.value,
                ),
                updated_at=func.now(),
            )
            .returning(
                TypeProposal.status,
                TypeProposal.attempts,
                TypeProposal.merchant,
                TypeProposal.country,
                TypeProposal.key,
            )
        ).one_or_none()
        db.commit()
    if row is None:
        return None
    status = ProposalStatus(row.status)
    log.info("proposals: %s attempt %d failed; now %s", row.key, row.attempts, status)
    if status == ProposalStatus.FAILED:
        name = type_label(row.merchant, row.country)
        try:
            notify_admins(
                f"New invoice type failed: {name or row.key}"[:200],
                body=f"Tried {row.attempts} times. Its invoices keep using the generic extractor.",
                link=FAILED_LINK,
                type="warning",
            )
        except Exception as exc:  # noqa: BLE001 - the status is saved; the notice is best effort
            log.error(
                "proposals: could not notify admins about %s (%s)", row.key, type(exc).__name__
            )
    return status


def _append_once(samples: Any, document_id: uuid.UUID) -> Any:
    """`sample_documents` with `document_id` appended, unless it is already there."""
    value = literal(document_id, Uuid())
    return case((value == any_(samples), samples), else_=func.array_append(samples, value))


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None

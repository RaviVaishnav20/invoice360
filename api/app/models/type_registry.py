"""The type registry: invoice and statement types, their versions, aliases and proposals
(S-10.1, architecture §5.2, §16).

All four tables are global (no `user_id`): types are shared by every user. Every session may read
them, but only an unscoped (system) session may write them (`app.rls.enable_system_write_only`),
so a request scoped to a user can never change a type.

- `invoice_types`: one row per key, `{merchant_or_bank}.{country}.{doc_kind_or_account_type}`
  (e.g. `amazon.ae.tax_invoice`), or `generic.{country}.{category}` for the fallbacks.
- `invoice_type_versions`: what one version extracts with. A saved version never changes: a
  database trigger refuses updates to its content (prompt, schema, hints, examples, mapping,
  model preference, source). Only its scores and activation state may change. At most one
  version per type is active (a partial unique index).
- `invoice_type_aliases`: other names a type's merchant goes by, matched by normalised form.
- `type_proposals`: keys seen without a type of their own, waiting for a generated one (§5.4).
- `type_version_gates`: the regression gate's runs (S-33.1): a version the admin asked to switch on,
  read on the type's eval set next to the version that was active, with both versions' scores.
"""

import datetime as dt
import uuid
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# `amazon.ae.tax_invoice`: three dot-separated parts of lower-case letters, digits, _ and -.
TYPE_KEY_PATTERN = r"^[a-z0-9_-]+\.[a-z]{2}\.[a-z0-9_-]+$"


class TypeFamily(StrEnum):
    INVOICE = "invoice"
    STATEMENT = "statement"


class TypeStatus(StrEnum):
    ACTIVE = "active"  # used for documents that resolve to it
    DISABLED = "disabled"  # kept, but resolution skips it


class TypeOrigin(StrEnum):
    SEED = "seed"  # from files under schemas/types/ (`make seed-types`)
    GENERATED = "generated"  # drafted by the type generator (S-11.2)
    MANUAL = "manual"  # created by the admin (S-10.3)


class Activation(StrEnum):
    """How a version became active."""

    SEED = "seed"  # `make seed-types` switched to the newest file version
    AUTO = "auto"  # passed the background test (S-11.3)
    MANUAL = "manual"  # the admin activated it (S-10.3)
    ROLLBACK = "rollback"  # a newer version was rolled back to this one


class GateStatus(StrEnum):
    """Where a regression gate run is (S-33.1)."""

    TESTING = "testing"  # queued or running
    PASSED = "passed"  # no key metric dropped by more than the tolerance: switched on
    UNTESTED = "untested"  # too few reviewed documents to compare on: switched on anyway
    REFUSED = "refused"  # a key metric dropped too far: not switched on
    FAILED = "failed"  # the test itself broke: not switched on
    CANCELLED = "cancelled"  # the active version changed during the test: not switched on
    OVERRIDDEN = "overridden"  # refused or failed, then switched on by the admin with a reason


class ProposalStatus(StrEnum):
    COLLECTING = "collecting"  # waiting for enough samples
    GENERATING = "generating"
    TESTING = "testing"
    ACTIVE = "active"  # its generated type switched on
    FAILED = "failed"  # gave up after repeated failures


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )


def _now() -> Mapped[dt.datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class InvoiceType(Base):
    __tablename__ = "invoice_types"
    __table_args__ = (
        UniqueConstraint("key", name="uq_invoice_types_key"),
        CheckConstraint(f"key ~ '{TYPE_KEY_PATTERN}'", name="key"),
        CheckConstraint(_in("family", TypeFamily), name="family"),
        CheckConstraint(_in("status", TypeStatus), name="status"),
        CheckConstraint(_in("origin", TypeOrigin), name="origin"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(200))
    family: Mapped[str] = mapped_column(String(16))
    display_name: Mapped[str] = mapped_column(String(200))
    merchant_or_bank: Mapped[str] = mapped_column(String(100))
    country: Mapped[str] = mapped_column(String(2))
    # A category (`ecommerce`) for invoices, an account type (`credit_card`) for statements.
    category_or_account_type: Mapped[str | None] = mapped_column(String(64))
    doc_kind: Mapped[str | None] = mapped_column(String(64))  # None for the generic fallbacks
    status: Mapped[str] = mapped_column(String(16), server_default=TypeStatus.ACTIVE.value)
    origin: Mapped[str] = mapped_column(String(16))
    # Improvements from corrections (S-11.5): corrections up to this time were already used, and
    # the claim held while an improvement runs.
    corrections_seen_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    improving_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = _now()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class InvoiceTypeAlias(Base):
    __tablename__ = "invoice_type_aliases"
    __table_args__ = (
        UniqueConstraint("type_id", "normalised_alias", name="uq_invoice_type_aliases_type_alias"),
        CheckConstraint("normalised_alias <> ''", name="normalised_alias"),
        Index("ix_invoice_type_aliases_normalised_alias", "normalised_alias"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice_types.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(String(255))  # as written, e.g. "Amazon UAE"
    normalised_alias: Mapped[str] = mapped_column(String(255))  # `normalise_merchant_name`
    created_at: Mapped[dt.datetime] = _now()


class InvoiceTypeVersion(Base):
    __tablename__ = "invoice_type_versions"
    __table_args__ = (
        UniqueConstraint("type_id", "version", name="uq_invoice_type_versions_type_version"),
        CheckConstraint("version > 0", name="version"),
        CheckConstraint(
            f"activation IS NULL OR {_in('activation', Activation)}", name="activation"
        ),
        CheckConstraint("NOT is_active OR activated_at IS NOT NULL", name="active_has_time"),
        # One active version per type.
        Index(
            "uq_invoice_type_versions_one_active",
            "type_id",
            unique=True,
            postgresql_where=text("is_active"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice_types.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    # The system prompt, with `{category}` and `{region_rules}` left for the extract stage.
    prompt: Mapped[str] = mapped_column(Text)
    schema_ext: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # type extension layer
    detection_hints: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    # PII-redacted extracted JSON, never raw documents (§5.4).
    few_shots: Mapped[list[Any]] = mapped_column(JSONB, server_default="[]")
    column_mapping: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # statements (M6)
    model_pref: Mapped[str | None] = mapped_column(String(64))
    # Where it came from: `types/<key>/v<n>` for seeded files; None for generated versions.
    source: Mapped[str | None] = mapped_column(String(255))
    # SHA-256 of the seeded files, to notice a file changed after it was seeded.
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    eval_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    shadow_results: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    activation: Mapped[str | None] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column(server_default="false")
    activated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    rolled_back_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    # Who rolled it back and why (S-11.4): {"by": "admin"} or {"by": "watchdog", "bad", "window"}.
    rollback_reason: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[dt.datetime] = _now()


class TypeProposal(Base):
    __tablename__ = "type_proposals"
    __table_args__ = (
        UniqueConstraint("key", name="uq_type_proposals_key"),
        CheckConstraint(f"key ~ '{TYPE_KEY_PATTERN}'", name="key"),
        CheckConstraint(_in("status", ProposalStatus), name="status"),
        CheckConstraint("attempts >= 0", name="attempts"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(200))
    merchant: Mapped[str | None] = mapped_column(String(255))
    country: Mapped[str | None] = mapped_column(String(2))
    doc_kind: Mapped[str | None] = mapped_column(String(64))
    # Documents of any user that would use this type. Ids only: no content.
    sample_documents: Mapped[list[uuid.UUID]] = mapped_column(ARRAY(Uuid()), server_default="{}")
    status: Mapped[str] = mapped_column(String(16), server_default=ProposalStatus.COLLECTING.value)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    created_at: Mapped[dt.datetime] = _now()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TypeVersionGate(Base):
    __tablename__ = "type_version_gates"
    __table_args__ = (
        CheckConstraint(_in("status", GateStatus), name="status"),
        CheckConstraint("tolerance >= 0 AND tolerance <= 1", name="tolerance"),
        Index("ix_type_version_gates_version_id", "version_id", "created_at"),
        # One gate per type tests at a time.
        Index(
            "uq_type_version_gates_one_testing",
            "type_id",
            unique=True,
            postgresql_where=text("status = 'testing'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    type_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("invoice_types.id", ondelete="CASCADE"))
    # The candidate: the version the admin asked to switch on.
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoice_type_versions.id", ondelete="CASCADE")
    )
    # The version that was active when the test ran; None when the type had none.
    baseline_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoice_type_versions.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), server_default=GateStatus.TESTING.value)
    tolerance: Mapped[Decimal] = mapped_column(Numeric(5, 4))
    # Both versions' metrics, counts and wrong field names (`app.registry.gate`): never values.
    scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(String(100))  # an error's class name
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    override_reason: Mapped[str | None] = mapped_column(Text)
    overridden_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    overridden_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = _now()
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))

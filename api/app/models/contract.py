"""Service contracts and the user's corrections to them (S-21.4, architecture §11, §16).

A contract (a 1-year Etisalat plan, a gym membership) is a document whose terms are read instead
of an invoice (`app.pipeline.contract`). It is never spending: nothing was paid on it. It gives
the provider's subscription its commitment period, and the reminder job its dates.

One contract per document (`document_id` is unique): reading the document again updates the same
row. `end_date` is the printed end of the minimum term, else the start date plus the term
(`end_date_estimated` is then true). Only the last 4 digits of an account or contract number are
kept. Both tables are user-owned, with row-level security.
"""

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import FX_RATE, MONEY, _created_at, _user_fk, _uuid_pk

SERVICES = ("mobile", "internet", "tv", "bundle", "gym", "other")
FEE_PERIODS = ("monthly", "quarterly", "yearly", "other")


def _in(column: str, values: tuple[str, ...]) -> str:
    listed = ", ".join(f"'{v}'" for v in values)
    return f"{column} IS NULL OR {column} IN ({listed})"


class Contract(Base):
    __tablename__ = "contracts"
    __table_args__ = (
        UniqueConstraint("document_id", name="uq_contracts_document_id"),
        UniqueConstraint("id", "user_id", name="uq_contracts_id_user_id"),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_contracts_document_id_documents",
            ondelete="CASCADE",
        ),
        CheckConstraint(_in("service", SERVICES), name="service"),
        CheckConstraint(_in("fee_period", FEE_PERIODS), name="fee_period"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("account_last4 ~ '^[0-9]{4}$'", name="account_last4"),
        CheckConstraint("min_term_months >= 0 AND min_term_months <= 120", name="min_term_months"),
        CheckConstraint("notice_days >= 0 AND notice_days <= 365", name="notice_days"),
        CheckConstraint("fee >= 0", name="fee"),
        CheckConstraint("early_termination_fee >= 0", name="early_termination_fee"),
        Index("ix_contracts_user_id_end_date", "user_id", "end_date"),
        Index("ix_contracts_merchant_id", "merchant_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    merchant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("merchants.id", ondelete="SET NULL")
    )
    provider: Mapped[str | None] = mapped_column(String(200))
    service: Mapped[str | None] = mapped_column(String(16))
    plan: Mapped[str | None] = mapped_column(String(200))
    fee: Mapped[Decimal | None] = mapped_column(MONEY)
    currency: Mapped[str | None] = mapped_column(String(3))
    fee_period: Mapped[str | None] = mapped_column(String(16))
    # AED per 1 unit of `currency` on the start date, and the fee in AED (`app.fx.convert`).
    fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    fee_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    start_date: Mapped[dt.date | None] = mapped_column(Date)
    min_term_months: Mapped[int | None] = mapped_column(Integer)
    end_date: Mapped[dt.date | None] = mapped_column(Date)
    end_date_estimated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    notice_days: Mapped[int | None] = mapped_column(Integer)
    auto_renews: Mapped[bool | None] = mapped_column(Boolean)
    early_termination_fee: Mapped[Decimal | None] = mapped_column(MONEY)
    account_last4: Mapped[str | None] = mapped_column(String(4))
    prompt_version: Mapped[str | None] = mapped_column(String(100))
    reviewed_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ContractCorrection(Base):
    """A user's change to one field of a contract (S-21.4), as `corrections` are for invoices."""

    __tablename__ = "contract_corrections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["contract_id", "user_id"],
            ["contracts.id", "contracts.user_id"],
            name="fk_contract_corrections_contract_id_contracts",
            ondelete="CASCADE",
        ),
        CheckConstraint("field_path <> ''", name="field_path"),
        Index("ix_contract_corrections_contract_id_at", "contract_id", "at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    contract_id: Mapped[uuid.UUID] = mapped_column()
    field_path: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

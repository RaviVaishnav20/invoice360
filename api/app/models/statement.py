"""Bank and card statements and their transactions (S-25.2, architecture §9.3, §16).

User-owned tables with row-level security. The admin never sees them: there is no
`admin_spending_*` view of either and `app_admin` has no grant (§13).

- `statements`: one per document. The header as printed (period, balances, totals, card fields),
  the statement type it was read with, and per page what was read (`pages`: rows, printed page
  totals and whether they agree). `account_id` is null when the statement's account couldn't be
  told. `check_status` is filled in by the balance checks (S-25.3).
- `transactions`: one per printed row, in printed order (`row_no`, from 1), after the pages are
  joined and rows split across a page break repaired (`app.statements.merge`). `amount` is
  positive; `direction` says which way the money went. The AED amount and the rate used are kept
  next to the original (`app.fx.convert`), null when there's no rate yet.

Reading the statement again replaces its transactions (`app.statements.save`).
"""

import datetime as dt
import enum
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import FX_RATE, MONEY, _created_at, _user_fk, _uuid_pk


class Direction(enum.StrEnum):
    DEBIT = "debit"  # money out of the account, or charged to a card
    CREDIT = "credit"  # money in, or paid to a card


class Statement(Base):
    __tablename__ = "statements"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_statements_id_user_id"),
        UniqueConstraint("document_id", name="uq_statements_document_id"),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_statements_document_id_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_statements_account_id_accounts",
        ),
        CheckConstraint("account_type IN ('bank_account', 'credit_card')", name="account_type"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        Index("ix_statements_user_id_account_id_period_end", "user_id", "account_id", "period_end"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    account_type: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str | None] = mapped_column(String(3))
    period_start: Mapped[dt.date | None] = mapped_column(Date)
    period_end: Mapped[dt.date | None] = mapped_column(Date)
    opening_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    closing_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    total_debits: Mapped[Decimal | None] = mapped_column(MONEY)
    total_credits: Mapped[Decimal | None] = mapped_column(MONEY)
    # Card fields, as printed (credit card statements only).
    statement_date: Mapped[dt.date | None] = mapped_column(Date)
    due_date: Mapped[dt.date | None] = mapped_column(Date)
    previous_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    total_due: Mapped[Decimal | None] = mapped_column(MONEY)
    minimum_due: Mapped[Decimal | None] = mapped_column(MONEY)
    credit_limit: Mapped[Decimal | None] = mapped_column(MONEY)
    purchases: Mapped[Decimal | None] = mapped_column(MONEY)
    payments: Mapped[Decimal | None] = mapped_column(MONEY)
    fees_and_interest: Mapped[Decimal | None] = mapped_column(MONEY)
    # The other account-type fields and type extras (holder name, branch, instalment plans, …).
    # Document content: never log it.
    account_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    page_count: Mapped[int] = mapped_column()
    # Per page: {"page_no", "rows", "repaired", "dropped", "totals": {…}, "check": ok|mismatch|none}
    pages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    type_key: Mapped[str | None] = mapped_column(String(100))
    type_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoice_type_versions.id", ondelete="SET NULL")
    )
    # The balance checks' result (S-25.3); null until they run.
    check_status: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_transactions_id_user_id"),
        UniqueConstraint("statement_id", "row_no", name="uq_transactions_statement_id_row_no"),
        ForeignKeyConstraint(
            ["statement_id", "user_id"],
            ["statements.id", "statements.user_id"],
            name="fk_transactions_statement_id_statements",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_transactions_account_id_accounts",
        ),
        CheckConstraint("direction IN ('debit', 'credit')", name="direction"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("row_no >= 1", name="row_no"),
        Index("ix_transactions_user_id_account_id_txn_date", "user_id", "account_id", "txn_date"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    statement_id: Mapped[uuid.UUID] = mapped_column()
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    row_no: Mapped[int] = mapped_column()
    page_no: Mapped[int] = mapped_column()
    txn_date: Mapped[dt.date | None] = mapped_column(Date)
    post_date: Mapped[dt.date | None] = mapped_column(Date)
    # As printed. Document content: never log it.
    description_raw: Mapped[str | None] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    direction: Mapped[str] = mapped_column(String(6))
    currency: Mapped[str | None] = mapped_column(String(3))
    # AED per 1 unit of `currency` on the row's date, and the amount in AED (`app.fx.convert`).
    fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    amount_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    balance_after: Mapped[Decimal | None] = mapped_column(MONEY)
    reference: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[dt.datetime] = _created_at()

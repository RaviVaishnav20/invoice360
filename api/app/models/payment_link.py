"""Invoices linked to the transactions that paid them (S-28.1, architecture §10.4, §16).

A user-owned table with row-level security. The admin never sees it: there is no
`admin_spending_*` view of it and `app_admin` has no grant (§13).

- `invoice_id` and `txn_id`: the invoice (or a payment proof that still counts) and the card or
  bank transaction. Both reference their rows with the user's id, so a link never crosses users;
  deleting either side deletes the link.
- `allocated_amount`: how much of the transaction paid this invoice, in the transaction's
  currency. The engine allocates the whole transaction; the user's links split it (S-28.2), so
  one charge can pay several invoices and one invoice can be paid by several charges. The links
  that pay (`PAYING`) never add up to more than the transaction, nor to more than the invoice's
  total (`app.matching.manual`).
- `score`: the matching score, 0 to 1 (`app.matching.score`); 0 for a pair the engine wouldn't
  have offered.
- `status`: `auto` (linked by the engine: high score, unique on both sides) or `suggested`
  (shown to the user to confirm). `app.matching.engine.refresh_links` works both out again from
  scratch. The user's own (S-28.2) are never touched by it: `user` (linked by hand, or a
  suggestion accepted) and `rejected` (a suggestion rejected or a link unlinked; it pays nothing
  and keeps the engine from offering the pair again).
"""

import datetime as dt
import enum
import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import MONEY, _created_at, _user_fk, _uuid_pk


class LinkStatus(enum.StrEnum):
    AUTO = "auto"
    SUGGESTED = "suggested"
    USER = "user"
    REJECTED = "rejected"


# The links that pay an invoice: their allocations count.
PAYING = (LinkStatus.AUTO.value, LinkStatus.USER.value)

LINK_STATUSES_SQL = ", ".join(f"'{s.value}'" for s in LinkStatus)


class PaymentLink(Base):
    __tablename__ = "payment_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["invoice_id", "user_id"],
            ["invoices.id", "invoices.user_id"],
            name="fk_payment_links_invoice_id_invoices",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_payment_links_txn_id_transactions",
            ondelete="CASCADE",
        ),
        UniqueConstraint("invoice_id", "txn_id", name="uq_payment_links_invoice_id_txn_id"),
        CheckConstraint(f"status IN ({LINK_STATUSES_SQL})", name="status"),
        CheckConstraint("score >= 0 AND score <= 1", name="score"),
        CheckConstraint("allocated_amount > 0", name="allocated_amount"),
        Index("ix_payment_links_user_id_invoice_id", "user_id", "invoice_id"),
        Index("ix_payment_links_txn_id", "txn_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    invoice_id: Mapped[uuid.UUID] = mapped_column()
    txn_id: Mapped[uuid.UUID] = mapped_column()
    allocated_amount: Mapped[Decimal] = mapped_column(MONEY)
    score: Mapped[Decimal] = mapped_column(Numeric(4, 3))
    status: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[dt.datetime] = _created_at()

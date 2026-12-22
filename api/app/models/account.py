"""Bank accounts and cards (S-24.1, architecture §9.1).

A user-owned table with row-level security. The admin never sees it: there is no
`admin_spending_*` view of it and `app_admin` has no grant (§13).

- `last4` is the only part of a number ever kept: the API refuses anything longer, and the database
  checks it is exactly four digits. A wallet may have none.
- `card_member` is the name printed on a card; only cards have one.
- `type_key` is the statement type that reads this account's statements; statement routing fills
  it in (S-25.1).
- Archiving keeps the row, so its statements and transactions stay linked; it can be restored.
- One row per user, bank, type and last 4, archived ones included.
"""

import datetime as dt
import enum
import uuid

from sqlalchemy import CheckConstraint, DateTime, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class AccountType(enum.StrEnum):
    SAVINGS = "savings"
    CURRENT = "current"
    CREDIT_CARD = "credit_card"
    DEBIT_CARD = "debit_card"
    WALLET = "wallet"


CARD_TYPES = frozenset({AccountType.CREDIT_CARD, AccountType.DEBIT_CARD})


class AccountStatus(enum.StrEnum):
    ACTIVE = "active"
    ARCHIVED = "archived"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    listed = ", ".join(f"'{v.value}'" for v in values)
    return f"{column} IN ({listed})"


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_accounts_id_user_id"),
        CheckConstraint(_in("type", AccountType), name="type"),
        CheckConstraint(_in("status", AccountStatus), name="status"),
        CheckConstraint("last4 ~ '^[0-9]{4}$'", name="last4"),
        CheckConstraint("last4 IS NOT NULL OR type = 'wallet'", name="last4_required"),
        CheckConstraint("country ~ '^[A-Z]{2}$'", name="country"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint(
            "card_member IS NULL OR type IN ('credit_card', 'debit_card')", name="card_member"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    bank: Mapped[str] = mapped_column(String(100))
    country: Mapped[str] = mapped_column(String(2))
    type: Mapped[str] = mapped_column(String(16))
    last4: Mapped[str | None] = mapped_column(String(4))
    currency: Mapped[str] = mapped_column(String(3))
    nickname: Mapped[str | None] = mapped_column(String(100))
    card_member: Mapped[str | None] = mapped_column(String(100))
    type_key: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default=AccountStatus.ACTIVE)
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# Unique per user, bank (case ignored), type and last 4; a wallet without a number counts as ''.
Index(
    "uq_accounts_user_bank_type_last4",
    Account.user_id,
    func.lower(Account.bank),
    Account.type,
    func.coalesce(Account.last4, ""),
    unique=True,
)

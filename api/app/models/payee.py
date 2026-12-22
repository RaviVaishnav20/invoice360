"""People and businesses the user sends money to (S-27.3, architecture §10.1, §16).

A user-owned table with row-level security. The admin never sees it: there is no
`admin_spending_*` view of it and `app_admin` has no grant (§13).

- `name` is how the user calls the payee; `pattern` is what finds their transactions: the
  normalised words of a name (`app.statements.merchants.normalise`) that appear in a row's
  merchant or description, or a UPI VPA (`name@bank`). One payee per user and pattern.
- `kind`: own (another account of the user's own), family, friend or merchant.
- `counts_as_spend`: money sent to them counts under "Transfers to others". Yes by default, no for
  the user's own (`app.statements.payees`).

Names and patterns are personal data: never log them.
"""

import datetime as dt
import enum
import uuid

from sqlalchemy import Boolean, CheckConstraint, DateTime, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import _created_at, _user_fk, _uuid_pk


class PayeeKind(enum.StrEnum):
    OWN = "own"
    FAMILY = "family"
    FRIEND = "friend"
    MERCHANT = "merchant"


PAYEE_KINDS_SQL = ", ".join(f"'{k.value}'" for k in PayeeKind)


class Payee(Base):
    __tablename__ = "payees"
    __table_args__ = (
        UniqueConstraint("user_id", "pattern", name="uq_payees_user_id_pattern"),
        CheckConstraint(f"kind IN ({PAYEE_KINDS_SQL})", name="kind"),
        CheckConstraint("pattern <> ''", name="pattern"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    name: Mapped[str] = mapped_column(String(100))
    pattern: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(8))
    counts_as_spend: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

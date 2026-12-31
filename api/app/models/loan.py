"""Loans found in bank statements (S-34.19, architecture §9.4, §16).

`loans` (per user, row-level security): one per loan the user is paying, or has paid off. Made by
`app.loans.detect` from the `loan_disbursal` and `loan_payment` transactions it groups, which link
to it (`transactions.loan_id`); the user can then edit it, merge it into another or close it.

- `loan_last4`: the last 4 digits of the loan number when a description prints it, never more.
- `amount`: what was lent (the disbursal), null until known. `monthly_payment`: the usual EMI.
- `status`: `active` or `closed`, with when and why (`closed_reason`).
- `active_confirmed_on`: the day the user said a loan whose payments stopped is still running.
- `match_keys`: what detection groups its rows by (`no:<lender>:<last4>`, or the paying account,
  lender and EMI); a merged loan's keys move to the loan it joined, so detection never makes it
  again.
- `edited`: the fields the user changed: detection leaves them as the user set them.

The admin never sees loans: no `admin_spending_*` view and no grant to `app_admin` (§13).
"""

import datetime as dt
import enum
import uuid
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import MONEY, _created_at, _user_fk, _uuid_pk


class LoanKind(enum.StrEnum):
    PERSONAL = "personal"
    CAR = "car"
    HOME = "home"
    OTHER = "other"


class LoanStatus(enum.StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"


class ClosedReason(enum.StrEnum):
    PAID_OFF = "paid_off"  # paid at least the amount, and the payments stopped
    FINAL_ROW = "final_row"  # a final, settlement or foreclosure payment was seen
    USER = "user"  # the user marked it closed


def _sql(values: type[enum.StrEnum]) -> str:
    return ", ".join(f"'{v.value}'" for v in values)


# The fields a user may change; detection never overwrites one the user changed (`edited`).
EDITABLE = ("lender", "kind", "amount", "monthly_payment", "rate", "start_date")


class Loan(Base):
    __tablename__ = "loans"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_loans_id_user_id"),
        CheckConstraint(f"kind IN ({_sql(LoanKind)})", name="kind"),
        CheckConstraint(f"status IN ({_sql(LoanStatus)})", name="status"),
        CheckConstraint(f"closed_reason IN ({_sql(ClosedReason)})", name="closed_reason"),
        CheckConstraint("(status = 'closed') = (closed_reason IS NOT NULL)", name="closed_set"),
        CheckConstraint("loan_last4 ~ '^[0-9]{4}$'", name="loan_last4"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("monthly_payment > 0", name="monthly_payment_positive"),
        CheckConstraint("rate >= 0 AND rate < 100", name="rate"),
        Index("ix_loans_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    lender: Mapped[str] = mapped_column(String(100))
    loan_last4: Mapped[str | None] = mapped_column(String(4))
    kind: Mapped[str] = mapped_column(String(8), default=LoanKind.OTHER.value)
    currency: Mapped[str] = mapped_column(String(3))
    start_date: Mapped[dt.date | None] = mapped_column(Date)
    amount: Mapped[Decimal | None] = mapped_column(MONEY)
    monthly_payment: Mapped[Decimal | None] = mapped_column(MONEY)
    rate: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))  # yearly, in percent
    status: Mapped[str] = mapped_column(String(8), default=LoanStatus.ACTIVE.value)
    closed_on: Mapped[dt.date | None] = mapped_column(Date)
    closed_reason: Mapped[str | None] = mapped_column(String(10))
    active_confirmed_on: Mapped[dt.date | None] = mapped_column(Date)
    match_keys: Mapped[list[str]] = mapped_column(
        ARRAY(String(160)), default=list, server_default=text("'{}'")
    )
    edited: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), default=list, server_default=text("'{}'")
    )
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

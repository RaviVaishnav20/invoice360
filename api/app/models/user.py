"""Users who sign in (architecture §13, §16).

This is the identity table, not a user-owned table, so it has no `user_id` column and no
row-level security policy.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Numeric,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("role IN ('user', 'admin')", name="role"),
        CheckConstraint("status IN ('active', 'disabled')", name="status"),
        CheckConstraint("display_currency ~ '^[A-Z]{3}$'", name="display_currency"),
        CheckConstraint("home_country ~ '^[A-Z]{2}$'", name="home_country"),
        CheckConstraint("ai_budget_aed > 0", name="ai_budget_aed"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(
        String(16), default=UserRole.USER, server_default=UserRole.USER.value
    )
    status: Mapped[str] = mapped_column(
        String(16), default=UserStatus.ACTIVE, server_default=UserStatus.ACTIVE.value
    )
    display_currency: Mapped[str] = mapped_column(String(3), default="AED", server_default="AED")
    home_country: Mapped[str | None] = mapped_column(String(2))
    # Set when an admin creates the account or resets its password; cleared when the user
    # chooses their own password.
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    # Reminders (S-20.3): 30 days before a warranty ends, 2 days before a return window closes.
    notify_warranty_expiry: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )
    notify_return_window: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # Contract reminders (S-21.4): 30 days before a minimum term ends, and before the notice
    # deadline of a contract that renews on its own.
    notify_contract_end: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # The nudge about a large electronics or appliance charge with no invoice (S-28.3).
    notify_missing_invoice: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true()
    )
    # The reminder 3 days before a credit card's payment is due (S-29.2).
    notify_card_due: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # Made by `make seed-demo` (S-14.1); `make clear-demo` deletes these users and all their data.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Monthly AI budget in AED, set by an admin (S-33.2); None is no cap. Once this month's AI cost
    # reaches it, bulk and Gmail work pauses (`app.budget`).
    ai_budget_aed: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    # The first day of the last month the user and the admins were told it was reached.
    ai_budget_notified_month: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

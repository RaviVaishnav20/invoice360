"""Reminders already sent (S-20.3, architecture §11, §16).

One row per reminder a user was sent, so the daily job sends each reminder exactly once. `key`
names what it was about and when it was due, for example
`warranty:<invoice id>:<line no>:2027-01-20`. It uses the line number, not the line item id,
because reading an invoice again replaces its line items. A changed date makes a new key, and so
a new reminder.
"""

import datetime as dt
import uuid

from sqlalchemy import Date, DateTime, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ReminderSent(Base):
    __tablename__ = "reminders_sent"
    __table_args__ = (UniqueConstraint("user_id", "key", name="uq_reminders_sent_user_id_key"),)

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(200))
    sent_on: Mapped[dt.date] = mapped_column(Date)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

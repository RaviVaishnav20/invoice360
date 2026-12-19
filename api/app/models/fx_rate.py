"""Exchange rates (S-12.1, architecture §6.2).

`fx_rates` is a global table (no `user_id`): rates are reference data shared by every user. Every
session may read it; only an unscoped (system) session may write it
(`app.rls.enable_system_write_only`), so a request scoped to a user can never change a rate.

A row holds one rate for one currency on one date, from one source:

- `ecb`: the ECB daily reference rate, as published: **units of `currency` per 1 EUR**.
- `manual`: entered by the admin for a currency ECB doesn't cover (or to correct one):
  **AED per 1 unit of `currency`**, the way people quote it ("1 PKR = 0.0132 AED").

AED itself is never stored: it is pegged to USD (`app.fx.rates.AED_PER_USD`), so its rate comes from
the USD rate of the same day. Conversion lives in `app.fx.rates`.
"""

import datetime as dt
import uuid
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import CheckConstraint, Date, DateTime, Index, Numeric, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# Rates keep 10 decimal places: an AED value per unit of a weak currency (IRR, VND) is tiny.
RATE_PRECISION = 20
RATE_SCALE = 10


class FxSource(StrEnum):
    ECB = "ecb"
    MANUAL = "manual"


class FxRate(Base):
    __tablename__ = "fx_rates"
    __table_args__ = (
        Index("uq_fx_rates_currency_date_source", "currency", "rate_date", "source", unique=True),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("currency <> 'AED'", name="not_aed"),
        CheckConstraint("source IN ('ecb', 'manual')", name="source"),
        CheckConstraint("rate > 0", name="positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    rate_date: Mapped[dt.date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    source: Mapped[str] = mapped_column(String(16))
    rate: Mapped[Decimal] = mapped_column(Numeric(RATE_PRECISION, RATE_SCALE))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

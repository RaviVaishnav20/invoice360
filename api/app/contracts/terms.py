"""A contract's terms as read (S-21.4), and the dates worked out from them.

`ContractExtraction` loads the extraction answer (`schemas/contracts/v1/schema.json`) into Python
types: amounts become `Decimal` (never float), dates become `date`. `account_last4` is cut to its
last 4 digits whatever the model sent, so a full number is never stored.

- **End of the minimum term:** the printed end date, else the start date plus the term in months
  (a month end stays in range: 31 Jan + 1 month = 28 Feb).
- **Notice deadline:** the end of the term minus the notice period, only for a contract that renews
  on its own (otherwise there is nothing to stop).
"""

import calendar
import datetime as dt
import re
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from app.extraction.models import Amount

Service = Literal["mobile", "internet", "tv", "bundle", "gym", "other"]
FeePeriod = Literal["monthly", "quarterly", "yearly", "other"]

_DIGITS = re.compile(r"[0-9]")


def last4(value: Any) -> str | None:
    """The last 4 digits of a number, or None when it has fewer than 4."""
    if value is None:
        return None
    digits = "".join(_DIGITS.findall(str(value)))
    return digits[-4:] if len(digits) >= 4 else None


Last4 = Annotated[str | None, BeforeValidator(last4)]


class ContractExtraction(BaseModel):
    """The terms of one contract, as printed. None means not printed."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    provider: str | None = Field(default=None, max_length=200)
    service: Service | None = None
    plan: str | None = Field(default=None, max_length=200)
    fee: Amount | None = None  # the schema allows no sign: never negative
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    fee_period: FeePeriod | None = None
    start_date: dt.date | None = None
    min_term_months: int | None = Field(default=None, ge=0, le=120)
    end_date: dt.date | None = None
    notice_days: int | None = Field(default=None, ge=0, le=365)
    auto_renews: bool | None = None
    early_termination_fee: Amount | None = None
    account_last4: Last4 = None


def add_months(day: dt.date, months: int) -> dt.date:
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    last = calendar.monthrange(year, month + 1)[1]
    return dt.date(year, month + 1, min(day.day, last))


def term_end(
    printed: dt.date | None, start: dt.date | None, months: int | None
) -> tuple[dt.date | None, bool]:
    """The end of the minimum term, and whether it was worked out (not printed)."""
    if printed is not None:
        return printed, False
    if start is not None and months:
        return add_months(start, months), True
    return None, False


def notice_by(
    end: dt.date | None, notice_days: int | None, auto_renews: bool | None
) -> dt.date | None:
    """The last day to give notice so a contract that renews on its own doesn't."""
    if end is None or auto_renews is not True:
        return None
    return end - dt.timedelta(days=notice_days or 0)


def money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"

"""Which months each account's statements cover (S-25.5, architecture §9.1).

A statement covers the days of its printed period. Without one, it covers its first to its last
transaction date (a CSV export prints no period), and with neither it covers nothing. Overlapping
statements simply cover the same days.

Each calendar month is then:

    covered   every day of it is in some statement
    partial   some days are
    missing   none are

The months run from the first one with any day covered to the later of the last such month and
the month before the current one, so a month that is over but has no statement shows as missing,
while the current month, not over yet, never does. An account with no statement has no months.

Gaps are the runs of consecutive months that aren't covered, each run one status.
"""

import calendar
import datetime as dt
import enum
import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Statement, Transaction

Period = tuple[dt.date, dt.date]


class MonthStatus(enum.StrEnum):
    COVERED = "covered"
    PARTIAL = "partial"
    MISSING = "missing"


@dataclass(frozen=True)
class Month:
    month: dt.date  # its first day
    status: MonthStatus
    days_covered: int
    days: int


@dataclass(frozen=True)
class Gap:
    start: dt.date  # first day of its first month
    end: dt.date  # first day of its last month
    status: MonthStatus  # partial or missing
    months: int


@dataclass(frozen=True)
class Coverage:
    account_id: uuid.UUID
    months: list[Month]
    gaps: list[Gap]


def _first_of(day: dt.date) -> dt.date:
    return day.replace(day=1)


def _next_month(month: dt.date) -> dt.date:
    return (month + dt.timedelta(days=32)).replace(day=1)


def _days_in(month: dt.date) -> int:
    return calendar.monthrange(month.year, month.month)[1]


def _merge(periods: Iterable[Period]) -> list[Period]:
    """The periods joined where they overlap or touch, in date order."""
    merged: list[Period] = []
    for start, end in sorted(p if p[0] <= p[1] else (p[1], p[0]) for p in periods):
        if merged and start <= merged[-1][1] + dt.timedelta(days=1):
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def months_covered(periods: Iterable[Period], today: dt.date) -> list[Month]:
    """Every month from the first covered one on, with how much of it the periods cover."""
    spans = _merge(periods)
    if not spans:
        return []
    last_over = _first_of(_first_of(today) - dt.timedelta(days=1))  # the month before today's
    month, stop = _first_of(spans[0][0]), max(_first_of(spans[-1][1]), last_over)
    months: list[Month] = []
    while month <= stop:
        days = _days_in(month)
        month_end = month.replace(day=days)
        covered = sum(
            (min(end, month_end) - max(start, month)).days + 1
            for start, end in spans
            if start <= month_end and end >= month
        )
        status = (
            MonthStatus.COVERED
            if covered >= days
            else MonthStatus.PARTIAL
            if covered
            else MonthStatus.MISSING
        )
        months.append(Month(month, status, covered, days))
        month = _next_month(month)
    return months


def gaps_of(months: list[Month]) -> list[Gap]:
    """The runs of months that aren't covered, each of one status."""
    gaps: list[Gap] = []
    for m in months:
        if m.status == MonthStatus.COVERED:
            continue
        last = gaps[-1] if gaps else None
        if last and last.status == m.status and _next_month(last.end) == m.month:
            gaps[-1] = Gap(last.start, m.month, m.status, last.months + 1)
        else:
            gaps.append(Gap(m.month, m.month, m.status, 1))
    return gaps


def account_periods(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, list[Period]]:
    """Per account, the days each of its statements covers."""
    dates = (
        select(
            Transaction.statement_id,
            func.min(Transaction.txn_date).label("first"),
            func.max(Transaction.txn_date).label("last"),
        )
        .where(Transaction.user_id == user_id)
        .group_by(Transaction.statement_id)
        .subquery()
    )
    rows = db.execute(
        select(
            Statement.account_id,
            Statement.period_start,
            Statement.period_end,
            dates.c.first,
            dates.c.last,
        )
        .outerjoin(dates, dates.c.statement_id == Statement.id)
        .where(Statement.user_id == user_id, Statement.account_id.is_not(None))
    ).all()
    periods: dict[uuid.UUID, list[Period]] = {}
    for account_id, period_start, period_end, first, last in rows:
        start = period_start or first
        end = period_end or last
        if account_id is None or start is None or end is None:
            continue
        periods.setdefault(account_id, []).append((start, end))
    return periods


def coverage(db: Session, user_id: uuid.UUID, today: dt.date | None = None) -> list[Coverage]:
    """Month-by-month coverage of every account of the user's that has a statement."""
    today = today or dt.datetime.now(dt.UTC).date()
    result: list[Coverage] = []
    for account_id, periods in account_periods(db, user_id).items():
        months = months_covered(periods, today)
        result.append(Coverage(account_id, months, gaps_of(months)))
    return result

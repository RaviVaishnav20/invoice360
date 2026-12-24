"""What AI costs, for the admin (S-33.2, architecture §13, §14).

Every figure is a sum over `llm_calls`, read through `admin_spending_ai_costs` as `app_admin`
(`as_app_admin`): one row per call with its user, document id, stage, provider, model, status,
tokens and cost, and nothing else. System calls (no user, such as type generation) are counted too,
under "System". Months are budget months (`app.budget.service`, UAE calendar).

- cost by user, stage, provider and model for the chosen month, and by month for the 12 months up
  to it
- average cost per document: the cost of the calls made for a document, over how many documents
  had calls (calls with no document, like type generation, aren't in it)
- each user's monthly budget, and how many of their documents are paused by it
  (`admin_spending_documents`, status only)

Costs are exact sums (six decimal places, as stored); the page rounds them for display.
"""

import datetime as dt
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.admin.spending import as_app_admin
from app.budget.service import BUDGET_TZ, month_bounds, next_month

TREND_MONTHS = 12
ZERO = Decimal(0)


_BY_USER = text(
    """
    SELECT user_id,
           coalesce(sum(cost_aed), 0) AS cost_aed,
           count(*) AS calls,
           count(DISTINCT document_id) AS documents,
           coalesce(sum(cost_aed) FILTER (WHERE document_id IS NOT NULL), 0) AS document_cost_aed
    FROM admin_spending_ai_costs
    WHERE created_at >= :start AND created_at < :end
    GROUP BY user_id
    """
)
_TOTALS = text(
    """
    SELECT coalesce(sum(cost_aed), 0) AS cost_aed,
           coalesce(sum(cost_usd), 0) AS cost_usd,
           count(*) AS calls,
           count(*) FILTER (WHERE status <> 'ok') AS failed_calls,
           count(*) FILTER (WHERE cost_aed IS NULL) AS unpriced_calls,
           count(DISTINCT document_id) AS documents,
           coalesce(sum(cost_aed) FILTER (WHERE document_id IS NOT NULL), 0) AS document_cost_aed
    FROM admin_spending_ai_costs
    WHERE created_at >= :start AND created_at < :end
    """
)
_BY_STAGE = text(
    """
    SELECT stage, coalesce(sum(cost_aed), 0) AS cost_aed, count(*) AS calls
    FROM admin_spending_ai_costs
    WHERE created_at >= :start AND created_at < :end
    GROUP BY stage
    ORDER BY cost_aed DESC, stage
    """
)
_BY_PROVIDER = text(
    """
    SELECT provider, model, coalesce(sum(cost_aed), 0) AS cost_aed, count(*) AS calls
    FROM admin_spending_ai_costs
    WHERE created_at >= :start AND created_at < :end
    GROUP BY provider, model
    ORDER BY cost_aed DESC, provider, model
    """
)
# A call's budget month, as a date (its first day), in the zone passed as `:tz`.
_BY_MONTH = text(
    """
    SELECT date_trunc('month', created_at AT TIME ZONE :tz)::date AS month,
           coalesce(sum(cost_aed), 0) AS cost_aed, count(*) AS calls
    FROM admin_spending_ai_costs
    WHERE created_at >= :start AND created_at < :end
    GROUP BY 1
    """
)
_PAUSED = text(
    "SELECT user_id, count(*) AS paused FROM admin_spending_documents "
    "WHERE status = 'paused' GROUP BY user_id"
)


def average(cost: Decimal, documents: int) -> Decimal | None:
    """Cost per document, to six places; None with no documents."""
    if documents <= 0:
        return None
    return (Decimal(cost) / documents).quantize(Decimal("0.000001"))


def add_months(month: dt.date, months: int) -> dt.date:
    index = month.year * 12 + month.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


@dataclass(frozen=True)
class Slice:
    """Cost and calls of one stage, provider and model, or month."""

    key: str
    cost_aed: Decimal
    calls: int
    model: str | None = None


@dataclass(frozen=True)
class UserCost:
    cost_aed: Decimal = ZERO
    calls: int = 0
    documents: int = 0
    document_cost_aed: Decimal = ZERO


@dataclass
class AICosts:
    month: dt.date
    cost_aed: Decimal = ZERO
    cost_usd: Decimal = ZERO
    calls: int = 0
    failed_calls: int = 0
    unpriced_calls: int = 0
    documents: int = 0
    avg_per_document_aed: Decimal | None = None
    users: dict[uuid.UUID | None, UserCost] = field(default_factory=dict)
    paused: dict[uuid.UUID, int] = field(default_factory=dict)
    stages: list[Slice] = field(default_factory=list)
    providers: list[Slice] = field(default_factory=list)
    months: list[Slice] = field(default_factory=list)


def ai_costs(db: Session, month: dt.date) -> AICosts:
    """AI costs for the budget month starting on `month`, read as app_admin."""
    start, end = month_bounds(month)
    trend_start, _ = month_bounds(add_months(month, -(TREND_MONTHS - 1)))
    span = {"start": start, "end": end}
    with as_app_admin(db):
        totals = db.execute(_TOTALS, span).one()
        users = {
            r.user_id: UserCost(
                Decimal(r.cost_aed), r.calls, r.documents, Decimal(r.document_cost_aed)
            )
            for r in db.execute(_BY_USER, span)
        }
        stages = [Slice(r.stage, Decimal(r.cost_aed), r.calls) for r in db.execute(_BY_STAGE, span)]
        providers = [
            Slice(r.provider, Decimal(r.cost_aed), r.calls, r.model)
            for r in db.execute(_BY_PROVIDER, span)
        ]
        by_month = {
            r.month: r
            for r in db.execute(_BY_MONTH, {"start": trend_start, "end": end, "tz": BUDGET_TZ.key})
        }
        paused = {r.user_id: r.paused for r in db.execute(_PAUSED)}
    months = []
    day = add_months(month, -(TREND_MONTHS - 1))
    while day <= month:
        row = by_month.get(day)
        months.append(
            Slice(day.isoformat(), Decimal(row.cost_aed) if row else ZERO, row.calls if row else 0)
        )
        day = next_month(day)
    return AICosts(
        month=month,
        cost_aed=Decimal(totals.cost_aed),
        cost_usd=Decimal(totals.cost_usd),
        calls=totals.calls,
        failed_calls=totals.failed_calls,
        unpriced_calls=totals.unpriced_calls,
        documents=totals.documents,
        avg_per_document_aed=average(Decimal(totals.document_cost_aed), totals.documents),
        users=users,
        paused=paused,
        stages=stages,
        providers=providers,
        months=months,
    )

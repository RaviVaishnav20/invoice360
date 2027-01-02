"""Spending totals for the Overview tab (S-14.2, architecture §12).

Spend is read from the spend ledger (S-29.1, `app.ledger`), which counts every dirham once:
invoices that count, at their AED amount; the FX and bank fees of the ones paid by linked
transactions; statement-only spend; unaccounted cash; and the cost of cross-currency transfers.

- Every line has a **spend day** (an invoice's own date, or the UTC day its document was
  uploaded; a transaction's date). Every date filter and bucket uses it.
- An invoice with a total but no AED amount yet (no rate) is left out and counted in
  `not_converted`, as is a statement row that counts as spend or a refund but has no AED amount.
- **By category**, an invoice's AED amount is split over its lines in proportion to their
  `line_total` (lines with a positive total only), so tax, shipping and discounts are shared out and
  category totals add up to total spend. A line without a category, and an invoice without such
  lines, count as uncategorised. Other lines carry their own category (a statement row's, "Bank
  and transfer fees" for fees). **Cash (unaccounted)** (§10.3) is a top-level line of its own and
  never shows in a drill-down. Amounts are rounded to fils only after summing.
- **Purchases** are invoice and statement lines (refunds included); fees and cash are not.
- **Merchants**: an invoice's merchant, or the name a statement row gives. A statement name equal
  to one of the invoice merchants' names (case aside) joins that merchant.
- **Recent** lists purchases: invoices (with a link to them) and statement rows.
- **Waiting** (S-36.5): statement rows that may have paid a card, waiting for the user's answer
  (`possible_card_payments`), and rows the AI couldn't type yet (`untyped`, not counted until a
  beat job types them). The user's own only: 0 in "view as".
- Display amounts (S-12.3) are worked out per spend day with `DisplayConverter`, the same rate an
  invoice on that day is shown with, then summed. They are None when a day has no display rate.

Every query filters on `user_id` as well as running in the user's session (row-level security).
For an admin's "view as" (S-15.2) the same queries read the `admin_spending_*` views instead
(`source=ADMIN_VIEWS`), in a transaction run as `app_admin`: the same ledger lines (S-29.4), with
the payment type only.
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import (
    CTE,
    ColumnElement,
    String,
    and_,
    case,
    cast,
    distinct,
    exists,
    func,
    or_,
    select,
)
from sqlalchemy.orm import Session, aliased

from app import ledger
from app.accounts.attribution import UNLINKED
from app.admin import views
from app.admin.views import USER_TABLES, Source
from app.clock import DEFAULT_TZ, today_in
from app.documents.duplicates import FINISHED
from app.fx.convert import FILS, DisplayConverter
from app.models import Document, DocumentStatus, Invoice, PaymentLink, Transaction
from app.models.payment_link import LinkStatus
from app.models.statement import SpendStatus
from app.overview.filters import (
    NO_FILTERS,
    TRANSFER_TYPES,
    Filters,
    left_out_categories,
    left_out_merchant_names,
    split_lines,
)
from app.statements.reclassify import asked_about, untyped

INCLUDED = (DocumentStatus.PROCESSED.value, DocumentStatus.NEEDS_REVIEW.value)
TREND_MONTHS = 12
TOP_MERCHANTS = 10
RECENT = 10
ZERO = Decimal(0)


def today(tz: dt.tzinfo = DEFAULT_TZ) -> dt.date:
    """Today where the user is (`tz`, from the browser; Dubai when unknown), so "This month"
    turns over at their midnight, not UTC's (S-36.10). Tests replace it."""
    return today_in(tz)


def month_start(day: dt.date) -> dt.date:
    return day.replace(day=1)


def add_months(day: dt.date, months: int) -> dt.date:
    """The first of the month `months` after `day`'s month (negative goes back)."""
    index = day.year * 12 + day.month - 1 + months
    return dt.date(index // 12, index % 12 + 1, 1)


def default_range(on: dt.date) -> tuple[dt.date, dt.date]:
    """The last 12 calendar months, this one included."""
    return add_months(on, -(TREND_MONTHS - 1)), on


@dataclass
class Money:
    """An amount in AED and in the display currency (None when a rate is missing)."""

    aed: Decimal = ZERO
    display: Decimal | None = ZERO

    def add(self, aed: Decimal, display: Decimal | None) -> None:
        self.aed += aed
        self.display = None if self.display is None or display is None else self.display + display

    def rounded(self) -> "Money":
        display = None if self.display is None else _fils(self.display)
        return Money(_fils(self.aed), display)


def _fils(amount: Decimal) -> Decimal:
    return amount.quantize(FILS, rounding=ROUND_HALF_UP)


@dataclass
class Bucket:
    key: Any  # what the rows were grouped by: a day, an ID, a country
    money: Money = field(default_factory=Money)
    count: int = 0


@dataclass(frozen=True)
class CategoryNode:
    id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str


@dataclass
class Overview:
    date_from: dt.date
    date_to: dt.date
    display_currency: str
    this_month: Money
    year_to_date: Money
    in_range: Money
    purchase_count: int  # invoice and statement lines
    trend: list[tuple[dt.date, Money]]
    category_parent: CategoryNode | None
    # node (None: uncategorised, or unaccounted cash), can be drilled into, amount, unaccounted cash
    categories: list[tuple[CategoryNode | None, bool, Money, bool]]
    merchants: list[tuple[uuid.UUID | None, str | None, str | None, Money]]  # id, name, country
    countries: list[tuple[str | None, Money]]
    recent: list[dict[str, Any]]
    needs_review: int
    possible_duplicates: int
    not_converted: int
    # Charges with a suggested invoice, both still counted (REVIEW.md H5). 0 in "view as": the
    # admin never sees transactions or links.
    possible_double_counts: int = 0
    # Purchases that may have paid a card, waiting for the user's answer (S-36.5, REVIEW.md M4),
    # and statement rows not typed yet, so not counted (S-36.5, REVIEW.md M7). 0 in "view as".
    possible_card_payments: int = 0
    untyped: int = 0


class CategoryNotFound(LookupError):
    pass


class BadRange(ValueError):
    pass


class Aggregator:
    def __init__(
        self,
        db: Session,
        user_id: uuid.UUID,
        display_currency: str,
        countries: Sequence[str],
        source: Source = USER_TABLES,
        filters: Filters = NO_FILTERS,
        window: tuple[dt.date, dt.date] | None = None,
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.source = source
        self.filters = filters
        self.window = window
        self.display = DisplayConverter(db, display_currency, source.fx_rates)
        self.countries = [c.upper() for c in countries]
        self.base = self._included()
        self._split: CTE | None = None

    # --- Building blocks ---

    def _included(self) -> CTE:
        """The ledger lines that count as spend (`app.ledger.lines`), with their spend day."""
        return ledger.lines(self.source, self.user_id, self.countries)

    @property
    def split(self) -> CTE:
        """The lines the Overview's filters keep, an invoice split over its line items
        (`app.overview.filters.split_lines`). The Overview's figures all read it."""
        if self._split is None:
            self._split = split_lines(
                self.db, self.source, self.user_id, self.countries, self.filters, self.window
            )
        return self._split

    def _between(self, start: dt.date, end: dt.date) -> Any:
        return and_(self.split.c.day >= start, self.split.c.day <= end)

    def _buckets(self, rows: Iterable[Any]) -> dict[Any, Bucket]:
        """Rows of (key, day, aed, count) summed per key, with display amounts per day."""
        buckets: dict[Any, Bucket] = {}
        for key, day, aed, count in rows:
            bucket = buckets.setdefault(key, Bucket(key))
            bucket.money.add(aed, self.display.total(None, None, aed, day))
            bucket.count += count
        return buckets

    # --- Totals ---

    def daily(self, start: dt.date, end: dt.date) -> dict[dt.date, Bucket]:
        split = self.split.c
        purchase = case((split.kind.in_(ledger.PURCHASES), split.line_id))
        rows = self.db.execute(
            select(split.day, split.day, func.sum(split.aed), func.count(distinct(purchase)))
            .where(self._between(start, end))
            .group_by(split.day)
        ).all()
        return self._buckets(rows)

    @staticmethod
    def total(days: dict[dt.date, Bucket], start: dt.date, end: dt.date) -> tuple[Money, int]:
        money, count = Money(), 0
        for day, bucket in days.items():
            if start <= day <= end:
                money.add(bucket.money.aed, bucket.money.display)
                count += bucket.count
        return money.rounded(), count

    def trend(self, days: dict[dt.date, Bucket], end: dt.date) -> list[tuple[dt.date, Money]]:
        months = [add_months(end, n) for n in range(-(TREND_MONTHS - 1), 1)]
        result = []
        for first in months:
            last = add_months(first, 1) - dt.timedelta(days=1)
            result.append((first, self.total(days, first, last)[0]))
        return result

    # --- Breakdowns ---

    def by_merchant(
        self, start: dt.date, end: dt.date, limit: int | None = TOP_MERCHANTS
    ) -> list[tuple[Any, str | None, str | None, Money]]:
        """The top merchants (all of them when `limit` is None): (id, name, country, amount). A
        statement row's merchant has no id; it joins an invoice merchant of the same name (case
        aside)."""
        base = self.split.c
        rows = self.db.execute(
            select(base.merchant_id, base.merchant, base.day, func.sum(base.aed), func.count())
            .where(self._between(start, end), has_merchant(self.split))
            .group_by(base.merchant_id, base.merchant, base.day)
        ).all()
        ids = {row.merchant_id for row in rows if row.merchant_id is not None}
        found, key = merchant_keys(self.db, self.source, ids)
        buckets = self._buckets((key(r[0], r[1]), r[2], r[3], r[4]) for r in rows)
        result: list[tuple[Any, str | None, str | None, Money]] = []
        for b in sorted(buckets.values(), key=_largest)[:limit]:
            if isinstance(b.key, tuple):
                result.append((None, b.key[1], None, b.money.rounded()))
                continue
            merchant = found.get(b.key)
            name, country = (merchant.name, merchant.country) if merchant else (None, None)
            result.append((b.key, name, country, b.money.rounded()))
        return result

    def by_country(self, start: dt.date, end: dt.date) -> list[tuple[Any, Money]]:
        """Spend per country."""
        split = self.split.c
        rows = self.db.execute(
            select(split.country, split.day, func.sum(split.aed), func.count())
            .where(self._between(start, end))
            .group_by(split.country, split.day)
        ).all()
        return [
            (b.key, b.money.rounded()) for b in sorted(self._buckets(rows).values(), key=_largest)
        ]

    def by_category(
        self, start: dt.date, end: dt.date, parent_id: uuid.UUID | None
    ) -> tuple[CategoryNode | None, list[tuple[CategoryNode | None, bool, Money, bool]]]:
        """Spend per category under `parent_id` (top level when None): (node, can be drilled
        into, amount, is unaccounted cash). Unaccounted cash is a top-level line of its own."""
        c = self.source.categories.c
        nodes = {
            row.id: CategoryNode(row.id, row.parent_id, row.name)
            for row in self.db.execute(select(c.id, c.parent_id, c.name))
        }
        parent = None
        if parent_id is not None:
            parent = nodes.get(parent_id)
            if parent is None:
                raise CategoryNotFound(parent_id)
        has_children = {node.parent_id for node in nodes.values()}

        # Each invoice is already shared out over its lines (`split_lines`).
        split = self.split.c
        rows = self.db.execute(
            select(split.is_cash, split.category_id, split.day, func.sum(split.aed))
            .where(self._between(start, end))
            .group_by(split.is_cash, split.category_id, split.day)
        ).all()

        cash = [(day, day, aed, 0) for unaccounted, _, day, aed in rows if unaccounted]
        rolled: dict[uuid.UUID | None, Money] = defaultdict(Money)
        leaves = self._buckets(
            (leaf, day, aed, 0) for unaccounted, leaf, day, aed in rows if not unaccounted
        )
        for leaf, money in ((b.key, b.money) for b in leaves.values()):
            bucket = bucket_under(nodes, leaf, parent_id)
            if not isinstance(bucket, Outside):
                rolled[bucket].add(money.aed, money.display)
        items = []
        for key, money in sorted(rolled.items(), key=lambda kv: (-kv[1].aed, str(kv[0]))):
            node = nodes.get(key) if key is not None else None
            drill = key is not None and key != parent_id and key in has_children
            items.append((node, drill, money.rounded(), False))
        if parent_id is None and cash:
            money = self.total(self._buckets(cash), start, end)[0]
            items.append((None, False, money, True))
            items.sort(key=lambda item: -item[2].aed)  # stable: ties keep their order
        return parent, items

    def recent(self, start: dt.date, end: dt.date) -> list[dict[str, Any]]:
        """The latest purchases: invoices (`invoice_id` set) and statement rows."""
        merchants = self.source.merchants
        base = self.split.c
        # A purchase the filters keep part of, shown whole; one row per line.
        lines = (
            select(
                base.kind,
                base.line_id,
                base.id,
                base.day,
                base.currency,
                base.grand_total,
                base.line_aed.label("aed"),
                base.created_at,
                base.merchant_id,
                base.merchant,
            )
            .where(self._between(start, end), base.kind.in_(ledger.PURCHASES))
            .distinct()
            .subquery("purchases")
        )
        p = lines.c
        rows = self.db.execute(
            select(
                p.kind,
                p.line_id,
                p.id,
                p.day,
                p.currency,
                p.grand_total,
                p.aed,
                func.coalesce(merchants.c.name, p.merchant).label("merchant"),
            )
            .outerjoin(merchants, merchants.c.id == p.merchant_id)
            .order_by(p.day.desc(), p.created_at.desc(), p.line_id.desc())
            .limit(RECENT)
        ).all()
        return [
            {
                "id": row.line_id,
                "kind": row.kind,
                "invoice_id": row.id,
                "date": row.day,
                "merchant": row.merchant,
                "currency": row.currency,
                "grand_total": row.grand_total,
                "aed": row.aed,
                "display": self.display.total(row.grand_total, row.currency, row.aed, row.day),
            }
            for row in rows
        ]

    # --- Alerts (all time and every country, but the other filters apply) ---

    def _invoice_kept(
        self, invoice_id: Any, merchant_id: Any, payment_method: Any, paid_account: Any = None
    ) -> list[Any]:
        """Conditions keeping an invoice the filters don't leave out: its merchant isn't left
        out; some of its lines are in a category that counts (uncategorised when it has none);
        and, for the user, a payer that counts paid it (`payment_method` None in "view as"). With
        no paying link, the payer is the account it was paid with (`paid_account`), else cash or
        "not linked", as `app.accounts.attribution` gives it."""
        f = self.filters
        out: list[Any] = []
        if f.merchant_ids:
            out.append(or_(merchant_id.is_(None), merchant_id.not_in(f.merchant_ids)))
        ids, uncategorised, _ = left_out_categories(self.db, self.source, f)
        if ids or uncategorised:
            li = self.source.line_items.c
            line = and_(li.invoice_id == invoice_id, li.user_id == self.user_id, li.line_total != 0)
            named: Any = li.category_id.is_not(None)
            if ids:
                named = and_(named, li.category_id.not_in(ids))
            kept_line = named if uncategorised else or_(named, li.category_id.is_(None))
            has_kept = exists(select(li.invoice_id).where(line, kept_line))
            if uncategorised:
                out.append(has_kept)
            else:
                out.append(or_(has_kept, ~exists(select(li.invoice_id).where(line))))
        if f.accounts and payment_method is not None:
            wanted = [str(a) for a in f.accounts]
            payers = (
                select(PaymentLink.id)
                .join(
                    Transaction,
                    and_(
                        Transaction.id == PaymentLink.txn_id,
                        Transaction.user_id == PaymentLink.user_id,
                    ),
                )
                .where(
                    PaymentLink.user_id == self.user_id,
                    PaymentLink.invoice_id == invoice_id,
                    PaymentLink.status.in_([LinkStatus.AUTO.value, LinkStatus.USER.value]),
                )
            )
            fallback: Any = case((payment_method == "cash", "cash"), else_="unlinked")
            if paid_account is not None:
                fallback = func.coalesce(cast(paid_account, String), fallback)
            out.append(
                or_(
                    exists(payers.where(_account_key(Transaction.account_id).not_in(wanted))),
                    and_(~exists(payers), fallback.not_in(wanted)),
                )
            )
        return out

    def _txn_kept(self) -> list[Any]:
        """Conditions keeping a statement row the filters don't leave out (user only)."""
        f = self.filters
        out: list[Any] = []
        if f.accounts:
            wanted = [str(a) for a in f.accounts]
            out.append(_account_key(Transaction.account_id).not_in(wanted))
        if f.transfers:
            out.append(
                or_(Transaction.txn_type.is_(None), Transaction.txn_type.not_in(TRANSFER_TYPES))
            )
        ids, uncategorised, _ = left_out_categories(self.db, self.source, f)
        if ids:
            out.append(or_(Transaction.category_id.is_(None), Transaction.category_id.not_in(ids)))
        if uncategorised:
            out.append(Transaction.category_id.is_not(None))
        names = left_out_merchant_names(self.db, self.source, f)
        if names:
            out.append(
                or_(Transaction.merchant.is_(None), func.lower(Transaction.merchant).not_in(names))
            )
        return out

    def possible_double_counts(self) -> int:
        """Charges that count as spend, with a suggested invoice that counts too: neither side is
        linked yet, so the same spend may be counted twice until the user decides."""
        if self.source.views:
            return 0
        paying = [LinkStatus.AUTO.value, LinkStatus.USER.value]
        txn_paid = (
            select(PaymentLink.id)
            .where(
                PaymentLink.user_id == self.user_id,
                PaymentLink.txn_id == Transaction.id,
                PaymentLink.status.in_(paying),
            )
            .exists()
        )
        other = aliased(PaymentLink)
        invoice_paid = (
            select(other.id)
            .where(
                other.user_id == self.user_id,
                other.invoice_id == Invoice.id,
                other.status.in_(paying),
            )
            .exists()
        )
        suggested = (
            select(PaymentLink.id)
            .join(
                Invoice,
                and_(Invoice.id == PaymentLink.invoice_id, Invoice.user_id == PaymentLink.user_id),
            )
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                PaymentLink.user_id == self.user_id,
                PaymentLink.txn_id == Transaction.id,
                PaymentLink.status == LinkStatus.SUGGESTED.value,
                Document.status.in_(INCLUDED),
                Invoice.counts_in_totals.is_(True),
                Invoice.grand_total_aed.is_not(None),
                ~invoice_paid,
                *self._invoice_kept(Invoice.id, Invoice.merchant_id, None),
            )
            .exists()
        )
        found = self.db.scalar(
            select(func.count())
            .select_from(Transaction)
            .where(
                Transaction.user_id == self.user_id,
                Transaction.spend_status == SpendStatus.SPEND,
                Transaction.amount_aed.is_not(None),
                ~txn_paid,
                suggested,
                *self._txn_kept(),
            )
        )
        return found or 0

    def waiting(self) -> tuple[int, int]:
        """Statement rows waiting for the user or the app: open card payment questions, and rows
        not typed yet (`app.statements.reclassify.Waiting`)."""
        if self.source.views:
            return 0, 0

        def count(condition: ColumnElement[bool]) -> int:
            return (
                self.db.scalar(
                    select(func.count())
                    .select_from(Transaction)
                    .where(Transaction.user_id == self.user_id, condition, *self._txn_kept())
                )
                or 0
            )

        return count(asked_about()), count(untyped())

    def alerts(self) -> tuple[int, int, int]:
        if self.source.views:
            return self._alerts_from_views()
        kept = self._invoice_kept(
            Invoice.id, Invoice.merchant_id, Invoice.payment_method, Invoice.paid_account_id
        )
        needs_review = self.db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                Document.status == DocumentStatus.NEEDS_REVIEW.value,
                *kept,
            )
        )
        not_converted = (
            self.db.scalar(
                select(func.count())
                .select_from(Invoice)
                .join(
                    Document,
                    and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
                )
                .where(
                    Invoice.user_id == self.user_id,
                    Document.status.in_(INCLUDED),
                    Invoice.counts_in_totals.is_(True),
                    Invoice.grand_total.is_not(None),
                    Invoice.grand_total_aed.is_(None),
                    *kept,
                )
            )
            or 0
        )
        not_converted += (
            self.db.scalar(
                select(func.count())
                .select_from(Transaction)
                .where(
                    Transaction.user_id == self.user_id,
                    Transaction.spend_status.in_([SpendStatus.SPEND, SpendStatus.REFUND]),
                    Transaction.amount_aed.is_(None),
                    *self._txn_kept(),
                )
            )
            or 0
        )
        # Near-duplicates only (S-17.4): a `duplicate` with an invoice, or one only suggested
        # (S-36.4), which still counts. An exact re-upload is certain, not "possible", and has
        # no invoice.
        duplicates = self.db.scalar(
            select(func.count())
            .select_from(Invoice)
            .join(
                Document,
                and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
            )
            .where(
                Invoice.user_id == self.user_id,
                or_(
                    Document.status == DocumentStatus.DUPLICATE.value,
                    and_(
                        Document.possible_duplicate_of.is_not(None),
                        Document.status.in_(FINISHED),
                    ),
                ),
                *kept,
            )
        )
        return needs_review or 0, duplicates or 0, not_converted or 0

    def _alerts_from_views(self) -> tuple[int, int, int]:
        """`alerts` from the admin spending views (the invoices view holds only invoices whose
        document is `processed` or `needs_review`)."""
        v = views.INVOICES.c
        kept = self._invoice_kept(v.id, v.merchant_id, None)
        needs_review = self.db.scalar(
            select(func.count()).where(
                v.user_id == self.user_id,
                v.document_status == DocumentStatus.NEEDS_REVIEW.value,
                *kept,
            )
        )
        not_converted = self.db.scalar(
            select(func.count()).where(
                v.user_id == self.user_id,
                v.counts_in_totals.is_(True),
                v.grand_total.is_not(None),
                v.grand_total_aed.is_(None),
                *kept,
            )
        )
        # The documents view has no invoice, so near-duplicates aren't filtered.
        d = views.DOCUMENTS.c
        duplicates = self.db.scalar(
            select(func.count()).where(d.user_id == self.user_id, d.near_duplicate.is_(True))
        )
        return needs_review or 0, duplicates or 0, not_converted or 0


def has_merchant(split: CTE) -> Any:
    """The lines "Top merchants" counts: purchases (an unknown merchant among them) and an
    invoice's fees; not cash or transfer costs."""
    return split.c.kind.in_(ledger.PURCHASES) | split.c.merchant_id.is_not(None)


MerchantKey = uuid.UUID | tuple[str, str | None]


def merchant_keys(
    db: Session, source: Source, ids: Iterable[uuid.UUID]
) -> tuple[dict[uuid.UUID, Any], Callable[[uuid.UUID | None, str | None], MerchantKey]]:
    """The invoice merchants among `ids` (rows of id, name, country), and the key "Top
    merchants" groups a line by: its merchant's id; for a statement row, the id of the one found
    merchant of the same name (case aside), else ("name", the printed name). An unknown merchant
    is ("name", None)."""
    m = source.merchants.c
    found = {
        row.id: row for row in db.execute(select(m.id, m.name, m.country).where(m.id.in_(set(ids))))
    }
    by_name: dict[str, list[uuid.UUID]] = defaultdict(list)
    for row in found.values():
        by_name[row.name.casefold()].append(row.id)

    def key(merchant_id: uuid.UUID | None, name: str | None) -> MerchantKey:
        if merchant_id is not None:
            return merchant_id
        same = by_name.get((name or "").casefold(), [])
        return same[0] if len(same) == 1 else ("name", name)

    return found, key


def _account_key(account_id: Any) -> Any:
    """The "Paid from" key of a transaction's account (`app.accounts.attribution`)."""
    return func.coalesce(cast(account_id, String), UNLINKED)


class Outside:
    """A line that isn't under the category being drilled into."""


OUTSIDE = Outside()


def bucket_under(
    nodes: dict[uuid.UUID, CategoryNode], leaf: uuid.UUID | None, parent_id: uuid.UUID | None
) -> uuid.UUID | Outside | None:
    """Where a line in category `leaf` is counted when showing the children of `parent_id` (top
    level when None): the ancestor of `leaf` (or `leaf`) that is a direct child of `parent_id`,
    `parent_id` itself for a line sitting on it, None for uncategorised at the top level, and
    `OUTSIDE` when the line isn't under `parent_id`."""
    if leaf is None or leaf not in nodes:  # uncategorised, or its category was just removed
        return None if parent_id is None else OUTSIDE
    if leaf == parent_id:
        return parent_id
    seen: set[uuid.UUID] = set()
    current = nodes[leaf]
    while current.id not in seen:
        seen.add(current.id)
        if current.parent_id == parent_id:
            return current.id
        if current.parent_id is None or current.parent_id not in nodes:
            return OUTSIDE
        current = nodes[current.parent_id]
    return OUTSIDE


def _largest(bucket: Bucket) -> tuple[Decimal, str]:
    return -bucket.money.aed, str(bucket.key)


def overview(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None,
    date_to: dt.date | None,
    countries: Sequence[str] = (),
    category_id: uuid.UUID | None = None,
    source: Source = USER_TABLES,
    filters: Filters = NO_FILTERS,
    tz: dt.tzinfo = DEFAULT_TZ,
) -> Overview:
    now = today(tz)
    default_from, default_to = default_range(now)
    start = date_from or default_from
    end = date_to or default_to
    if start > end:
        raise BadRange(start, end)
    filters.check(source)
    # One per-day query covers the cards, the trend and the chosen range.
    trend_start = add_months(end, -(TREND_MONTHS - 1))
    window_start = min(start, trend_start, dt.date(now.year, 1, 1))
    window_end = max(end, now, add_months(end, 1) - dt.timedelta(days=1))
    window = (window_start, window_end)
    agg = Aggregator(db, user_id, display_currency, countries, source, filters, window)
    days = agg.daily(window_start, window_end)

    in_range, count = agg.total(days, start, end)
    parent, categories = agg.by_category(start, end, category_id)
    needs_review, duplicates, not_converted = agg.alerts()
    card_payments, not_typed = agg.waiting()
    return Overview(
        date_from=start,
        date_to=end,
        display_currency=agg.display.currency,
        this_month=agg.total(days, month_start(now), now)[0],
        year_to_date=agg.total(days, dt.date(now.year, 1, 1), now)[0],
        in_range=in_range,
        purchase_count=count,
        trend=agg.trend(days, end),
        category_parent=parent,
        categories=categories,
        merchants=agg.by_merchant(start, end),
        countries=agg.by_country(start, end),
        recent=agg.recent(start, end),
        needs_review=needs_review,
        possible_duplicates=duplicates,
        not_converted=not_converted,
        possible_double_counts=agg.possible_double_counts(),
        possible_card_payments=card_payments,
        untyped=not_typed,
    )


def filter_options(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    date_from: dt.date | None,
    date_to: dt.date | None,
    countries: Sequence[str] = (),
    source: Source = USER_TABLES,
    tz: dt.tzinfo = DEFAULT_TZ,
) -> tuple[list[CategoryNode], list[tuple[Any, str | None, str | None, Money]]]:
    """What the Overview's filters can leave out (S-34.4): every category, in the tree's order
    (as `GET /categories` gives it), and the merchants with spend in the range, unfiltered, most
    spend first."""
    default_from, default_to = default_range(today(tz))
    start, end = date_from or default_from, date_to or default_to
    if start > end:
        raise BadRange(start, end)
    c = source.categories.c
    categories = [
        CategoryNode(row.id, row.parent_id, row.name)
        for row in db.execute(
            select(c.id, c.parent_id, c.name).order_by(c.position, func.lower(c.name), c.id)
        )
    ]
    agg = Aggregator(db, user_id, display_currency, countries, source)
    return categories, agg.by_merchant(start, end, limit=None)

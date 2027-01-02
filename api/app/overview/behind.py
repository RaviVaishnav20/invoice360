"""What is behind an Overview row (S-34.9, architecture §12): the invoices, and the bank and card
rows, whose spend the row adds up.

A row is named by a selector, `<kind>:<value>`, as the Invoices and Transactions tabs take it in
their `behind` parameter:

| Selector                 | The Overview row                                                  |
|--------------------------|-------------------------------------------------------------------|
| `category:<id>`          | a category, its sub-categories included                           |
| `category:<id>:own`      | a drilled-into category's own line (spend sitting on the parent)  |
| `category:none`          | Uncategorised                                                     |
| `category:cash`          | Cash (unaccounted)                                                |
| `merchant:<id>`          | an invoice merchant (statement rows of its name join it)          |
| `merchant:name:<name>`   | a merchant only statements name, as printed                       |
| `merchant:unknown`       | Unknown merchant                                                  |
| `country:<CC>`           | a country                                                         |
| `country:unknown`        | Unknown country                                                   |
| `account:<id>`           | an account or card in "Paid from"                                 |
| `account:cash`           | Cash, in "Paid from"                                              |
| `account:unlinked`       | Not linked to an account, in "Paid from"                          |
| `account:awaiting`       | No statement yet, in "Paid from" (S-35.8)                         |
| `when:<weekday>:<part>`  | a cell of the Insights heatmap (S-34.17): ISO weekday 1-7, part   |
|                          | of the month 1-4 (days 1-7, 8-14, 15-21, 22 to the end)           |

Everything is read from the lines the Overview itself sums (`app.overview.filters.split_lines`,
with the same date range, countries and `exclude_*` filters), and grouped by the same rules
(`app.overview.service.bucket_under`, `merchant_keys`; `app.accounts.summary.kept_shares` for
"Paid from"). So a row's list holds exactly what its amount counts, and `row_counts` gives the
Overview how many of each there are.

An invoice's line and its FX fee line are the invoice. Statement, cash and transfer-cost lines are
bank and card rows (their transaction). During an admin's "view as" the account rows don't exist
(§13).
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import ledger
from app.accounts.attribution import AWAITING, CASH, UNLINKED, Key, Share
from app.accounts.summary import kept_shares
from app.admin.views import Source
from app.matching.paid_with import account_name
from app.models import Account
from app.overview.filters import (
    CASH_CATEGORY,
    INVOICE_KINDS,
    NONE,
    BadFilter,
    Filters,
    PrivateFilter,
    split_lines,
)
from app.overview.service import (
    CategoryNode,
    MerchantKey,
    Outside,
    bucket_under,
    has_merchant,
    merchant_keys,
)

CATEGORY = "category"
MERCHANT = "merchant"
COUNTRY = "country"
ACCOUNT = "account"
WHEN = "when"
UNKNOWN = "unknown"
OWN = "own"
NAME = "name"
WEEKDAYS = range(1, 8)  # ISO: Monday is 1
MONTH_PARTS = range(1, 5)


def slot(day: dt.date) -> tuple[int, int]:
    """A day's heatmap cell (S-34.17): its ISO weekday, and the part of the month it falls in:
    1 for days 1-7, 2 for 8-14, 3 for 15-21, 4 for 22 to the end."""
    return day.isoweekday(), min((day.day - 1) // 7, 3) + 1


# Lines that come from a bank or card row (`txn_id`): not an invoice's own or fee line.
BANK_KINDS = (ledger.Kind.STATEMENT.value, ledger.Kind.CASH.value, ledger.Kind.TRANSFER_COST.value)


def _uuid(value: str, selector: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise BadFilter(selector) from None


@dataclass(frozen=True)
class Row:
    """An Overview row. `value`: a category id, NONE or CASH_CATEGORY; a merchant id, a printed
    name, or None (unknown); a country code or None (unknown); an account id, CASH or UNLINKED."""

    kind: str
    value: uuid.UUID | str | tuple[int, int] | None
    own: bool = False  # category only: the category's own line, not its sub-categories

    @classmethod
    def parse(cls, selector: str) -> "Row":
        """From `<kind>:<value>`; raises BadFilter on anything else."""
        kind, _, rest = selector.strip().partition(":")
        rest = rest.strip()
        if not rest:
            raise BadFilter(selector)
        if kind == CATEGORY:
            value, _, own = rest.partition(":")
            if value in (NONE, CASH_CATEGORY) and not own:
                return cls(CATEGORY, value)
            if own not in ("", OWN):
                raise BadFilter(selector)
            return cls(CATEGORY, _uuid(value, selector), own == OWN)
        if kind == MERCHANT:
            if rest == UNKNOWN:
                return cls(MERCHANT, None)
            if rest.startswith(f"{NAME}:"):
                name = rest[len(NAME) + 1 :]
                if not name.strip():
                    raise BadFilter(selector)
                return cls(MERCHANT, name)
            return cls(MERCHANT, _uuid(rest, selector))
        if kind == COUNTRY:
            if rest == UNKNOWN:
                return cls(COUNTRY, None)
            if len(rest) != 2 or not rest.isalpha():
                raise BadFilter(selector)
            return cls(COUNTRY, rest.upper())
        if kind == ACCOUNT:
            if rest in (CASH, UNLINKED, AWAITING):
                return cls(ACCOUNT, rest)
            return cls(ACCOUNT, _uuid(rest, selector))
        if kind == WHEN:
            weekday, _, part = rest.partition(":")
            if not (weekday.isdigit() and part.isdigit()):
                raise BadFilter(selector)
            cell = (int(weekday), int(part))
            if cell[0] not in WEEKDAYS or cell[1] not in MONTH_PARTS:
                raise BadFilter(selector)
            return cls(WHEN, cell)
        raise BadFilter(selector)

    @property
    def private(self) -> bool:
        """A row the admin may not open (§13)."""
        return self.kind == ACCOUNT


@dataclass
class Behind:
    invoice_ids: set[uuid.UUID] = field(default_factory=set)
    txn_ids: set[uuid.UUID] = field(default_factory=set)  # bank and card rows

    def add(self, invoice_id: uuid.UUID | None, txn_id: uuid.UUID | None) -> None:
        if invoice_id is not None:
            self.invoice_ids.add(invoice_id)
        elif txn_id is not None:
            self.txn_ids.add(txn_id)


@dataclass(frozen=True)
class _Item:
    """One distinct ledger line (an invoice split part, or a bank row) in the range."""

    invoice_id: uuid.UUID | None  # set on an invoice's own and fee lines
    txn_id: uuid.UUID | None  # set on a bank or card row's lines
    is_cash: bool
    category_id: uuid.UUID | None
    country: str | None
    merchant_id: uuid.UUID | None
    merchant: str | None
    has_merchant: bool  # counted by "Top merchants"
    day: dt.date


def _items(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    start: dt.date,
    end: dt.date,
) -> list[_Item]:
    split = split_lines(db, source, user_id, countries, filters, (start, end))
    s = split.c
    rows = db.execute(
        select(
            func.coalesce(s.id, s.invoice_id).label("invoice_id"),
            s.txn_id,
            s.kind,
            s.is_cash,
            s.category_id,
            s.country,
            s.merchant_id,
            s.merchant,
            has_merchant(split).label("has_merchant"),
            s.day,
        )
        .where(s.day >= start, s.day <= end)
        .distinct()
    ).all()
    return [
        _Item(
            invoice_id=r.invoice_id if r.kind in INVOICE_KINDS else None,
            txn_id=r.txn_id if r.kind in BANK_KINDS else None,
            is_cash=bool(r.is_cash),
            category_id=r.category_id,
            country=r.country,
            merchant_id=r.merchant_id,
            merchant=r.merchant,
            has_merchant=bool(r.has_merchant),
            day=r.day,
        )
        for r in rows
    ]


def _nodes(db: Session, source: Source) -> dict[uuid.UUID, CategoryNode]:
    c = source.categories.c
    return {
        row.id: CategoryNode(row.id, row.parent_id, row.name)
        for row in db.execute(select(c.id, c.parent_id, c.name))
    }


def _in_subtree(nodes: dict[uuid.UUID, CategoryNode], leaf: uuid.UUID, top: uuid.UUID) -> bool:
    seen: set[uuid.UUID] = set()
    current: uuid.UUID | None = leaf
    while current is not None and current in nodes and current not in seen:
        if current == top:
            return True
        seen.add(current)
        current = nodes[current].parent_id
    return False


class _Grouping:
    """The Overview's grouping rules for a set of lines."""

    def __init__(self, db: Session, source: Source, items: Sequence[_Item]) -> None:
        self.nodes = _nodes(db, source)
        ids = {i.merchant_id for i in items if i.has_merchant and i.merchant_id is not None}
        _, self._merchant_key = merchant_keys(db, source, ids)

    def merchant(self, item: _Item) -> MerchantKey | None:
        """The "Top merchants" key of a line; None when the panel doesn't count it."""
        if not item.has_merchant:
            return None
        return self._merchant_key(item.merchant_id, item.merchant)

    def uncategorised(self, item: _Item) -> bool:
        """Counted as "Uncategorised": no category, or one just removed (as `bucket_under`)."""
        return not item.is_cash and (item.category_id is None or item.category_id not in self.nodes)

    def matches(self, row: Row, item: _Item) -> bool:
        if row.kind == WHEN:
            return slot(item.day) == row.value
        if row.kind == COUNTRY:
            return item.country == row.value
        if row.kind == MERCHANT:
            key = self.merchant(item)
            if key is None:
                return False
            if isinstance(row.value, uuid.UUID):
                return key == row.value
            return key == (NAME, row.value)  # a printed name, or (NAME, None): unknown
        # CATEGORY
        if row.value == CASH_CATEGORY:
            return item.is_cash
        if row.value == NONE:
            return self.uncategorised(item)
        if item.is_cash or item.category_id is None or not isinstance(row.value, uuid.UUID):
            return False
        if row.own:
            return item.category_id == row.value
        return _in_subtree(self.nodes, item.category_id, row.value)


def behind(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    start: dt.date,
    end: dt.date,
    row: Row,
) -> Behind:
    """The invoices and bank rows behind `row` on the Overview for the same range, countries and
    filters."""
    filters.check(source)
    upper = [c.upper() for c in countries]
    if row.kind == ACCOUNT:
        if source.views:
            raise PrivateFilter()
        return _behind_account(db, user_id, upper, filters, start, end, row.value)
    items = _items(db, source, user_id, upper, filters, start, end)
    grouping = _Grouping(db, source, items)
    out = Behind()
    for item in items:
        if grouping.matches(row, item):
            out.add(item.invoice_id, item.txn_id)
    return out


def _behind_account(
    db: Session,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    start: dt.date,
    end: dt.date,
    key: Any,
) -> Behind:
    out = Behind()
    for share_key, share, _aed in kept_shares(db, user_id, start, end, countries, filters):
        if share_key == key:
            _add_share(out, share)
    return out


def _add_share(out: Behind, share: Share) -> None:
    if share.line is not None and share.line[0] == ledger.Kind.INVOICE.value:
        out.add(share.line[1], None)
    else:
        out.add(None, share.txn_id)


# --- Counts for the Overview's rows ---


@dataclass(frozen=True)
class Counts:
    invoices: int = 0
    bank_rows: int = 0


NO_COUNTS = Counts()


def _counted(groups: dict[Any, Behind]) -> dict[Any, Counts]:
    return {k: Counts(len(b.invoice_ids), len(b.txn_ids)) for k, b in groups.items()}


@dataclass
class RowCounts:
    """How many invoices and bank rows are behind each row of the Overview's panels. Keys:
    categories by the panel's item (a category id, None for uncategorised, CASH_CATEGORY for
    unaccounted cash), merchants by `MerchantKey`, countries by code (None: unknown)."""

    categories: dict[Any, Counts]
    merchants: dict[Any, Counts]
    countries: dict[str | None, Counts]
    slots: dict[tuple[int, int], Counts]  # the Insights heatmap's cells, by `slot` (S-34.17)


def row_counts(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    start: dt.date,
    end: dt.date,
    parent_id: uuid.UUID | None,
) -> RowCounts:
    """Counts for the Categories (under `parent_id`), Top merchants and By country panels, and
    the Insights heatmap's cells."""
    upper = [c.upper() for c in countries]
    items = _items(db, source, user_id, upper, filters, start, end)
    grouping = _Grouping(db, source, items)
    categories: dict[Any, Behind] = defaultdict(Behind)
    merchants: dict[Any, Behind] = defaultdict(Behind)
    by_country: dict[str | None, Behind] = defaultdict(Behind)
    slots: dict[tuple[int, int], Behind] = defaultdict(Behind)
    for item in items:
        by_country[item.country].add(item.invoice_id, item.txn_id)
        slots[slot(item.day)].add(item.invoice_id, item.txn_id)
        key = grouping.merchant(item)
        if key is not None:
            merchants[key].add(item.invoice_id, item.txn_id)
        if item.is_cash:
            if parent_id is None:
                categories[CASH_CATEGORY].add(item.invoice_id, item.txn_id)
            continue
        bucket = bucket_under(grouping.nodes, item.category_id, parent_id)
        if not isinstance(bucket, Outside):
            categories[bucket].add(item.invoice_id, item.txn_id)
    return RowCounts(
        _counted(categories), _counted(merchants), _counted(by_country), _counted(slots)
    )


def account_counts(shares: Iterable[tuple[Key, Share, Any]]) -> dict[Key, Counts]:
    """For "Paid from": invoices and bank rows per payer, from `kept_shares`."""
    groups: dict[Key, Behind] = defaultdict(Behind)
    for key, share, _aed in shares:
        _add_share(groups[key], share)
    return _counted(groups)


def row_name(db: Session, source: Source, user_id: uuid.UUID, row: Row) -> str | None:
    """The name of what a row names by id (a category, a merchant, an account), or the printed
    name of a statement-only merchant; None for the rest (unknown, uncategorised, a country),
    which the page names itself."""
    if row.kind == MERCHANT and isinstance(row.value, str):
        return row.value
    if not isinstance(row.value, uuid.UUID):
        return None
    if row.kind == CATEGORY:
        c = source.categories.c
        name: str | None = db.scalar(select(c.name).where(c.id == row.value))
        return name
    if row.kind == MERCHANT:
        m = source.merchants.c
        merchant: str | None = db.scalar(select(m.name).where(m.id == row.value))
        return merchant
    if row.kind == ACCOUNT and not source.views:
        account = db.scalar(
            select(Account).where(Account.id == row.value, Account.user_id == user_id)
        )
        return account_name(account)
    return None

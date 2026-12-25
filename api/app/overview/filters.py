"""What the Overview counts (S-34.4, architecture §12): leave out transfers, accounts and cards,
categories and merchants.

Every filter lists what is left out, so anything new (an account added later, a new category)
counts until the user leaves it out:

- **transfers**: the spend that is money moved rather than bought: statement rows typed
  `sent_to_others` or `wallet_topup`, and the cost of transfers between own accounts
  (`transfer_cost`). Own transfers and card bill payments never count anyway (§10.1).
- **accounts**: the keys "Paid from" uses (`app.accounts.attribution`): an account's id, `cash`
  or `unlinked`. A statement, cash or transfer-cost line goes with its transaction's account; an
  invoice and its FX fee line keep the part the remaining payers paid, as "Paid from" splits them.
- **categories**: a category leaves out its sub-categories too; `none` is "Uncategorised" and
  `cash` is "Cash (unaccounted)". An invoice keeps the lines in the other categories (its amount
  is shared out over its lines as the category chart does).
- **merchants**: an invoice merchant's id, or `name:<printed name>` for a statement-only merchant.
  A statement row whose printed name is a left-out merchant's name (case aside) goes too.

`split_lines` applies them to the spend ledger in the database. Only the account split of an
invoice is worked out in Python (the same code as "Paid from", so the two never disagree) and sent
to the query as a list of (invoice, part kept).

During an admin's "view as" only the category and merchant filters exist: accounts and transfers
are not spending the admin may see (§13).
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import CTE, Numeric, String, Uuid, and_, case, cast, column, func, select, values
from sqlalchemy.orm import Session

from app import ledger
from app.accounts.attribution import CASH, UNLINKED, LineKey, attributed
from app.admin.views import Source
from app.models import Transaction
from app.models.statement import TxnType

ZERO = Decimal(0)
NONE = "none"  # uncategorised
CASH_CATEGORY = "cash"  # "Cash (unaccounted)"
NAME_PREFIX = "name:"
# Statement rows that move money rather than buy something (§10.1).
TRANSFER_TYPES = (TxnType.SENT_TO_OTHERS.value, TxnType.WALLET_TOPUP.value)
INVOICE_KINDS = (ledger.Kind.INVOICE.value, ledger.Kind.FX_FEE.value)


class BadFilter(ValueError):
    """A filter value that isn't a known kind of key."""


class PrivateFilter(PermissionError):
    """An account or transfer filter during "view as"."""


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise BadFilter(value) from None


@dataclass(frozen=True)
class Filters:
    transfers: bool = False  # leave out transfer spend
    accounts: frozenset[uuid.UUID | str] = frozenset()  # account ids, CASH, UNLINKED
    categories: frozenset[uuid.UUID | str] = frozenset()  # category ids, NONE, CASH_CATEGORY
    merchant_ids: frozenset[uuid.UUID] = frozenset()
    merchant_names: frozenset[str] = frozenset()  # printed names, case folded

    @classmethod
    def parse(
        cls,
        transfers: bool = False,
        accounts: Iterable[str] = (),
        categories: Iterable[str] = (),
        merchants: Iterable[str] = (),
    ) -> "Filters":
        """From the query's `exclude_*` values; raises BadFilter on a value of no known kind."""
        account_keys = frozenset(
            v if v in (CASH, UNLINKED) else _uuid(v) for v in (a.strip() for a in accounts)
        )
        category_keys = frozenset(
            v if v in (NONE, CASH_CATEGORY) else _uuid(v) for v in (c.strip() for c in categories)
        )
        ids: set[uuid.UUID] = set()
        names: set[str] = set()
        for value in merchants:
            if value.startswith(NAME_PREFIX):
                name = value[len(NAME_PREFIX) :].strip()
                if not name:
                    raise BadFilter(value)
                names.add(name.casefold())
            else:
                ids.add(_uuid(value.strip()))
        return cls(transfers, account_keys, category_keys, frozenset(ids), frozenset(names))

    @property
    def private(self) -> bool:
        """Uses a filter the admin may not use (§13)."""
        return self.transfers or bool(self.accounts)

    @property
    def active(self) -> bool:
        return self.private or bool(self.categories or self.merchant_ids or self.merchant_names)

    def check(self, source: Source) -> None:
        if source.views and self.private:
            raise PrivateFilter()


NO_FILTERS = Filters()


def left_out_categories(
    db: Session, source: Source, filters: Filters
) -> tuple[set[uuid.UUID], bool, bool]:
    """The category ids left out (each with its sub-categories), and whether uncategorised and
    unaccounted cash are left out."""
    chosen = {c for c in filters.categories if isinstance(c, uuid.UUID)}
    ids: set[uuid.UUID] = set()
    if chosen:
        c = source.categories.c
        children: dict[uuid.UUID | None, list[uuid.UUID]] = defaultdict(list)
        for row in db.execute(select(c.id, c.parent_id)):
            children[row.parent_id].append(row.id)
        todo = list(chosen)
        while todo:
            current = todo.pop()
            if current in ids:
                continue
            ids.add(current)
            todo.extend(children.get(current, ()))
    return ids, NONE in filters.categories, CASH_CATEGORY in filters.categories


def left_out_merchant_names(db: Session, source: Source, filters: Filters) -> set[str]:
    """Printed names (case folded) whose statement rows are left out: the chosen names, and the
    names of the chosen invoice merchants."""
    names = set(filters.merchant_names)
    if filters.merchant_ids:
        m = source.merchants.c
        for (name,) in db.execute(select(m.name).where(m.id.in_(filters.merchant_ids))):
            if name:
                names.add(name.casefold())
    return names


def _line_key(kind: str, line_id: uuid.UUID, invoice_id: uuid.UUID | None) -> LineKey:
    """The key `attributed` gives a line's shares."""
    if invoice_id is not None and kind in INVOICE_KINDS:
        return (ledger.Kind.INVOICE.value, invoice_id)
    return (kind, line_id)


def account_parts(
    db: Session,
    user_id: uuid.UUID,
    countries: Sequence[str],
    accounts: frozenset[uuid.UUID | str],
    start: dt.date,
    end: dt.date,
) -> dict[uuid.UUID, Decimal]:
    """For each invoice in the window that a left-out account (or cash, or "not linked") paid
    part of: the part of it (and its FX fee) the other payers paid, 0 to 1."""
    whole: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    kept: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    touched: set[uuid.UUID] = set()
    for share in attributed(db, user_id, start, end, countries):
        if share.line is None or share.line[0] != ledger.Kind.INVOICE.value:
            continue
        invoice_id = share.line[1]
        whole[invoice_id] += share.aed
        if share.key in accounts:
            touched.add(invoice_id)
        else:
            kept[invoice_id] += share.aed
    parts: dict[uuid.UUID, Decimal] = {}
    for invoice_id in touched:
        total = whole[invoice_id]
        parts[invoice_id] = kept[invoice_id] / total if total != 0 else ZERO
    return parts


def split_lines(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    window: tuple[dt.date, dt.date] | None = None,
) -> CTE:
    """The ledger lines (`app.ledger.lines`) that the filters keep, with an invoice line split
    over its line items: one row per (line, category), `aed` the part counted. Also `line_aed`,
    the whole line's AED amount. `window` bounds the account split; needed with account filters.

    An invoice's AED amount is shared out over its lines in proportion to their `line_total`:
    the lines of the same sign as its total (a purchase's discount lines are left out; a refund,
    stored negative, is shared by its negative lines). An invoice with no such lines is one row,
    uncategorised. Other lines (statement rows, fees, cash) keep their own category."""
    filters.check(source)
    base = ledger.lines(source, user_id, countries)
    li = source.line_items.c
    sign = func.sign(li.line_total)
    items = (
        select(
            li.invoice_id,
            li.category_id,
            li.line_total,
            sign.label("sign"),
            func.sum(li.line_total).over(partition_by=(li.invoice_id, sign)).label("lines_total"),
        )
        .where(li.user_id == user_id, li.line_total != 0)
        .cte("items")
    )
    share = case(
        (items.c.invoice_id.is_(None), base.c.aed),
        else_=base.c.aed * items.c.line_total / items.c.lines_total,
    )
    # Only an invoice line has an `id`: other lines keep their own category.
    joined = and_(items.c.invoice_id == base.c.id, items.c.sign == func.sign(base.c.aed))
    category = func.coalesce(items.c.category_id, base.c.category_id)
    is_cash = base.c.kind == ledger.Kind.CASH.value
    from_ = base.outerjoin(items, joined)
    where: list[Any] = []

    ids, uncategorised, cash = left_out_categories(db, source, filters)
    if ids:
        where.append(~and_(category.is_not(None), category.in_(ids)))
    if uncategorised:
        where.append(~and_(category.is_(None), ~is_cash))
    if cash:
        where.append(~is_cash)

    names = left_out_merchant_names(db, source, filters)
    if filters.merchant_ids:
        where.append(
            ~and_(base.c.merchant_id.is_not(None), base.c.merchant_id.in_(filters.merchant_ids))
        )
    if names:
        where.append(
            ~and_(
                base.c.merchant_id.is_(None),
                base.c.merchant.is_not(None),
                func.lower(base.c.merchant).in_(names),
            )
        )

    amount: Any = share
    if filters.private:  # user source only (checked above)
        txn = Transaction.__table__.alias("txn")
        from_ = from_.outerjoin(txn, and_(txn.c.id == base.c.txn_id, txn.c.user_id == user_id))
        if filters.transfers:
            where.append(base.c.kind != ledger.Kind.TRANSFER_COST.value)
            where.append(
                ~and_(
                    base.c.kind == ledger.Kind.STATEMENT.value,
                    txn.c.txn_type.is_not(None),
                    txn.c.txn_type.in_(TRANSFER_TYPES),
                )
            )
        if filters.accounts:
            key = func.coalesce(cast(txn.c.account_id, String), UNLINKED)
            wanted = [str(a) for a in filters.accounts]
            where.append(~and_(base.c.kind.not_in(INVOICE_KINDS), key.in_(wanted)))
            if window is None:
                raise ValueError("an account filter needs a window")
            parts = account_parts(db, user_id, countries, filters.accounts, *window)
            dropped = [i for i, part in parts.items() if part == 0]
            scaled = [(i, part) for i, part in parts.items() if part != 0]
            if dropped:
                where.append(
                    ~and_(
                        base.c.kind.in_(INVOICE_KINDS),
                        base.c.invoice_id.is_not(None),
                        base.c.invoice_id.in_(dropped),
                    )
                )
            if scaled:
                kept = (
                    values(column("invoice_id", Uuid), column("part", Numeric), name="kept")
                    .data(scaled)
                    .alias("kept")
                )
                from_ = from_.outerjoin(
                    kept,
                    and_(base.c.kind.in_(INVOICE_KINDS), kept.c.invoice_id == base.c.invoice_id),
                )
                amount = share * func.coalesce(kept.c.part, 1)

    query = select(
        base.c.kind,
        base.c.line_id,
        base.c.id,
        base.c.invoice_id,
        base.c.txn_id,
        base.c.merchant_id,
        base.c.merchant,
        base.c.country,
        base.c.currency,
        base.c.grand_total,
        base.c.aed.label("line_aed"),
        amount.label("aed"),
        base.c.day,
        base.c.created_at,
        category.label("category_id"),
        is_cash.label("is_cash"),
    ).select_from(from_)
    if where:
        query = query.where(*where)
    result: CTE = query.cte("split")
    return result


def kept_parts(
    db: Session,
    source: Source,
    user_id: uuid.UUID,
    countries: Sequence[str],
    filters: Filters,
    start: dt.date,
    end: dt.date,
) -> dict[LineKey, Decimal]:
    """For "Paid from": the part of each line in the range (an invoice with its fee line) that
    the category, merchant and transfer filters keep, 0 to 1. Lines not listed are kept whole.
    Account filters are applied by dropping the left-out keys' shares."""
    without_accounts = Filters(
        transfers=filters.transfers,
        categories=filters.categories,
        merchant_ids=filters.merchant_ids,
        merchant_names=filters.merchant_names,
    )
    if not without_accounts.active:
        return {}
    everything = split_lines(db, source, user_id, countries, NO_FILTERS)
    kept = split_lines(db, source, user_id, countries, without_accounts)

    def sums(cte: CTE) -> dict[LineKey, Decimal]:
        out: dict[LineKey, Decimal] = defaultdict(Decimal)
        for kind, line_id, invoice_id, aed in db.execute(
            select(cte.c.kind, cte.c.line_id, cte.c.invoice_id, func.sum(cte.c.aed))
            .where(cte.c.day >= start, cte.c.day <= end)
            .group_by(cte.c.kind, cte.c.line_id, cte.c.invoice_id)
        ):
            out[_line_key(kind, line_id, invoice_id)] += aed or ZERO
        return out

    whole, part = sums(everything), sums(kept)
    result: dict[LineKey, Decimal] = {}
    for key, total in whole.items():
        left = part.get(key, ZERO)
        if left == total:
            continue
        result[key] = left / total if total != 0 else ZERO
    return result

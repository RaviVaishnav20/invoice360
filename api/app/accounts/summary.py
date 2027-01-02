"""Per-account figures for the Accounts tab and the Overview's "Paid from" (S-29.2, §12).

**Who paid** each line of spend: `app.accounts.attribution`.

**Per account** (`account_summaries`), in a date range (spend days):

- spend, and spend and income per month (income: credits whose `spend_status` is `income`);
- balance trend (accounts that aren't credit cards): each month's last printed balance, a row's
  `balance_after` (in the statement's printed order) or a statement's closing balance on its last
  day; months with nothing printed are left out, never carried forward;
- card due (credit cards, `card_due`): the latest statement's due date, total and minimum due,
  credit limit, and what was paid towards it since (card payment credits after the statement
  date, repeats left out);
- fees: the bank's fees (fee rows that count, less fee rows that are a purchase's printed FX fee),
  interest charged, and FX fees (printed `fx_fee` on purchases that count, plus the ledger's
  `fx_fee` lines given to the account: what linked charges cost beyond their invoices);
- money moved between own accounts (`transfer_pairs`): sent to and received from each other
  account, how many, and the transfer cost.

The user's own data only, read in their row-level-security scope; never during "view as" (§13).
Descriptions and merchant names are document content: never log them.
"""

import datetime as dt
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from app import ledger
from app.accounts.attribution import AWAITING, CASH, UNLINKED, Key, Share, attributed
from app.admin.views import USER_TABLES
from app.fx.convert import DisplayConverter, to_aed
from app.fx.rates import AED
from app.matching.paid_with import account_name
from app.models import Account, PaymentLink, Statement, Transaction, TransferPair
from app.models.account import AccountStatus, AccountType
from app.models.payment_link import PAYING
from app.models.statement import Direction, SpendStatus, TxnType
from app.overview.filters import NO_FILTERS, Filters, kept_parts
from app.overview.service import Money, add_months, month_start

ZERO = Decimal(0)
CASH_LABEL = "Cash"
UNLINKED_LABEL = "Not linked to an account"
AWAITING_LABEL = "No statement yet"


def _day() -> Any:
    """A transaction's day: its date, else its posting date."""
    return func.coalesce(Transaction.txn_date, Transaction.post_date)


# --- Paid from ---


@dataclass
class PaidFromSlice:
    key: Key
    name: str
    account_type: str | None  # None for cash, unlinked and awaiting
    money: Money = field(default_factory=Money)
    invoices: int = 0  # behind its amount (S-34.9)
    bank_rows: int = 0


def kept_shares(
    db: Session,
    user_id: uuid.UUID,
    start: dt.date,
    end: dt.date,
    countries: Sequence[str] = (),
    filters: Filters = NO_FILTERS,
) -> Iterator[tuple[Key, Share, Decimal]]:
    """The shares "Paid from" counts between `start` and `end`, with their payer's key (an
    account that is gone is "Not linked to an account"; an unlinked invoice after the newest
    statement is "No statement yet", S-35.8) and the part of the share the Overview's
    filters keep (S-34.4). A left-out payer's shares, and lines the filters leave out, are
    skipped."""
    upper = [c.upper() for c in countries]
    parts = kept_parts(db, USER_TABLES, user_id, upper, filters, start, end)
    shares = [
        s for s in attributed(db, user_id, start, end, countries) if s.key not in filters.accounts
    ]
    known = _accounts(db, user_id, {s.key for s in shares if isinstance(s.key, uuid.UUID)})
    newest = newest_statement_day(db, user_id)
    for share in shares:
        part = parts.get(share.line) if share.line is not None else None
        if part == 0:
            continue
        key = share.key if share.key in known or share.key == CASH else UNLINKED
        if key == UNLINKED and share.txn_id is None and (newest is None or share.day > newest):
            key = AWAITING
        yield key, share, share.aed if part is None else share.aed * part


def newest_statement_day(db: Session, user_id: uuid.UUID) -> dt.date | None:
    """The last day any of the user's statements covers (S-35.8): its period's end, else its
    date, else its latest row. An invoice after it can't have been matched to a statement yet.
    None when the user has no statement."""
    printed: dt.date | None = db.scalar(
        select(func.max(func.coalesce(Statement.period_end, Statement.statement_date))).where(
            Statement.user_id == user_id
        )
    )
    rows: dt.date | None = db.scalar(select(func.max(_day())).where(Transaction.user_id == user_id))
    days = [d for d in (printed, rows) if d is not None]
    return max(days) if days else None


def paid_from(
    db: Session,
    user_id: uuid.UUID,
    display_currency: str,
    start: dt.date,
    end: dt.date,
    countries: Sequence[str] = (),
    filters: Filters = NO_FILTERS,
) -> list[PaidFromSlice]:
    """Spend between `start` and `end` by who paid it, largest first. Adds up to the
    Overview's spend in the same range, countries and filters (S-34.4): a left-out payer's
    slice goes, and each line keeps the part the other filters keep. Each slice also counts the
    invoices and bank rows behind it (S-34.9, `app.overview.behind`)."""
    from app.overview.behind import account_counts  # it imports this module

    display = DisplayConverter(db, display_currency)
    shares = list(kept_shares(db, user_id, start, end, countries, filters))
    counts = account_counts(shares)
    per_day: dict[tuple[Key, dt.date], Decimal] = defaultdict(Decimal)
    for key, share, aed in shares:
        per_day[(key, share.day)] += aed
    names = _accounts(db, user_id, {k for k, _ in per_day if isinstance(k, uuid.UUID)})
    slices: dict[Key, PaidFromSlice] = {}
    for (key, day), aed in per_day.items():
        if key not in slices:
            account = names.get(key)
            if account is not None:
                slices[key] = PaidFromSlice(key, account_name(account) or "", account.type)
            else:
                label = {CASH: CASH_LABEL, AWAITING: AWAITING_LABEL}.get(str(key), UNLINKED_LABEL)
                slices[key] = PaidFromSlice(key, label, None)
        slices[key].money.add(aed, display.total(None, None, aed, day))
    result = [
        PaidFromSlice(
            s.key,
            s.name,
            s.account_type,
            s.money.rounded(),
            counts[s.key].invoices,
            counts[s.key].bank_rows,
        )
        for s in slices.values()
    ]
    return sorted(result, key=lambda s: (-s.money.aed, s.name))


def _accounts(db: Session, user_id: uuid.UUID, ids: Iterable[uuid.UUID]) -> dict[Key, Account]:
    wanted = list(ids)
    if not wanted:
        return {}
    return {
        a.id: a
        for a in db.scalars(
            select(Account).where(Account.user_id == user_id, Account.id.in_(wanted))
        )
    }


# --- Card due ---


@dataclass(frozen=True)
class CardDue:
    account: Account
    statement_id: uuid.UUID
    statement_date: dt.date | None
    due_date: dt.date
    currency: str
    total_due: Decimal | None
    minimum_due: Decimal | None
    credit_limit: Decimal | None
    paid: Decimal  # card payments since the statement date, in the card's currency

    @property
    def is_paid(self) -> bool:
        return self.total_due is not None and self.paid >= self.total_due

    def aed(self, db: Session, amount: Decimal | None) -> Decimal | None:
        on = self.statement_date or self.due_date
        return to_aed(db, amount, self.currency, on).grand_total_aed


def card_dues(db: Session, user_id: uuid.UUID) -> list[CardDue]:
    """Each active credit card's latest statement that prints a due date."""
    cards = list(
        db.scalars(
            select(Account).where(
                Account.user_id == user_id,
                Account.type == AccountType.CREDIT_CARD.value,
                Account.status == AccountStatus.ACTIVE.value,
            )
        )
    )
    out: list[CardDue] = []
    for card in cards:
        statement = db.scalars(
            select(Statement)
            .where(
                Statement.user_id == user_id,
                Statement.account_id == card.id,
                Statement.due_date.is_not(None),
            )
            .order_by(
                Statement.due_date.desc(),
                func.coalesce(Statement.statement_date, Statement.period_end).desc().nulls_last(),
                Statement.created_at.desc(),
            )
            .limit(1)
        ).first()
        if statement is None or statement.due_date is None:
            continue
        since = statement.statement_date or statement.period_end
        paid_query = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
            Transaction.user_id == user_id,
            Transaction.account_id == card.id,
            Transaction.direction == Direction.CREDIT.value,
            Transaction.txn_type == TxnType.CARD_PAYMENT.value,
            Transaction.duplicate_of_id.is_(None),
        )
        if since is not None:
            paid_query = paid_query.where(_day() > since)
        out.append(
            CardDue(
                account=card,
                statement_id=statement.id,
                statement_date=statement.statement_date or statement.period_end,
                due_date=statement.due_date,
                currency=statement.currency or card.currency,
                total_due=statement.total_due,
                minimum_due=statement.minimum_due,
                credit_limit=statement.credit_limit,
                paid=Decimal(db.scalar(paid_query) or 0),
            )
        )
    return out


# --- Per account ---


@dataclass
class MonthFigures:
    month: dt.date
    spend: Decimal = ZERO
    income: Decimal = ZERO


@dataclass(frozen=True)
class BalancePoint:
    month: dt.date
    on: dt.date
    balance: Decimal
    balance_aed: Decimal | None


@dataclass
class Fees:
    bank: Decimal = ZERO
    interest: Decimal = ZERO
    fx: Decimal = ZERO


@dataclass
class Moved:
    account_id: uuid.UUID
    name: str
    sent: Decimal = ZERO
    received: Decimal = ZERO
    count: int = 0
    cost: Decimal = ZERO


@dataclass
class AccountSummary:
    account: Account
    spend: Decimal
    this_month: Decimal
    months: list[MonthFigures]
    balances: list[BalancePoint]
    card_due: CardDue | None
    fees: Fees
    moved: list[Moved]


def months_between(start: dt.date, end: dt.date) -> list[dt.date]:
    out, month = [], month_start(start)
    while month <= end:
        out.append(month)
        month = add_months(month, 1)
    return out


def account_summaries(
    db: Session, user_id: uuid.UUID, start: dt.date, end: dt.date, today: dt.date
) -> list[AccountSummary]:
    """Each active account's figures between `start` and `end`; this month's spend is for
    `today`'s month, whatever the range."""
    accounts = list(
        db.scalars(
            select(Account)
            .where(Account.user_id == user_id, Account.status == AccountStatus.ACTIVE.value)
            .order_by(Account.created_at, Account.id)
        )
    )
    if not accounts:
        return []
    months = months_between(start, end)
    this_month = month_start(today)
    first = min(start, this_month)
    last = max(end, add_months(this_month, 1) - dt.timedelta(days=1))

    figures: dict[uuid.UUID, dict[dt.date, MonthFigures]] = {
        a.id: {m: MonthFigures(m) for m in months} for a in accounts
    }
    spend: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    current: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    fx_lines: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    for share in attributed(db, user_id, first, last):
        if not isinstance(share.key, uuid.UUID) or share.key not in figures:
            continue
        if month_start(share.day) == this_month:
            current[share.key] += share.aed
        if start <= share.day <= end:
            spend[share.key] += share.aed
            figures[share.key][month_start(share.day)].spend += share.aed
    for share in _fx_fee_shares(db, user_id, start, end):
        if isinstance(share.key, uuid.UUID):
            fx_lines[share.key] += share.aed

    for account_id, day, income in db.execute(
        select(Transaction.account_id, _day(), func.sum(func.abs(Transaction.amount_aed)))
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.CREDIT.value,
            Transaction.spend_status == SpendStatus.INCOME.value,
            Transaction.amount_aed.is_not(None),
            _day().between(start, end),
        )
        .group_by(Transaction.account_id, _day())
    ).all():
        if account_id in figures and day is not None:
            figures[account_id][month_start(day)].income += income

    fees = _fees(db, user_id, start, end)
    for account_id, amount in fx_lines.items():
        fees[account_id].fx += amount
    dues = {d.account.id: d for d in card_dues(db, user_id)}
    moved = _moved(db, user_id, start, end)
    balances = _balances(db, user_id, [a for a in accounts if a.type != AccountType.CREDIT_CARD])

    return [
        AccountSummary(
            account=a,
            spend=spend[a.id],
            this_month=current[a.id],
            months=list(figures[a.id].values()),
            balances=[p for p in balances.get(a.id, []) if start <= p.on <= end],
            card_due=dues.get(a.id),
            fees=fees[a.id],
            moved=moved.get(a.id, []),
        )
        for a in accounts
    ]


def _fx_fee_shares(db: Session, user_id: uuid.UUID, start: dt.date, end: dt.date) -> list[Share]:
    """The ledger's FX and bank fee lines, given to the accounts that paid their invoices in
    proportion to what each charged."""
    base = ledger.lines(USER_TABLES, user_id)
    fees = db.execute(
        select(base.c.invoice_id, base.c.day, base.c.aed).where(
            base.c.kind == ledger.Kind.FX_FEE.value, base.c.day >= start, base.c.day <= end
        )
    ).all()
    if not fees:
        return []
    weights: dict[uuid.UUID, dict[uuid.UUID, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for invoice_id, account_id, allocated, amount, amount_aed in db.execute(
        select(
            PaymentLink.invoice_id,
            Transaction.account_id,
            PaymentLink.allocated_amount,
            Transaction.amount,
            Transaction.amount_aed,
        )
        .join(
            Transaction,
            and_(Transaction.id == PaymentLink.txn_id, Transaction.user_id == PaymentLink.user_id),
        )
        .where(
            PaymentLink.user_id == user_id,
            PaymentLink.invoice_id.in_([f.invoice_id for f in fees]),
            PaymentLink.status.in_(PAYING),
            Transaction.account_id.is_not(None),
            Transaction.amount != 0,
            Transaction.amount_aed.is_not(None),
        )
    ).all():
        if account_id is not None and amount_aed is not None:  # filtered above
            weights[invoice_id][account_id] += allocated * abs(amount_aed) / abs(amount)
    out: list[Share] = []
    for invoice_id, day, aed in fees:
        w = weights.get(invoice_id)
        total = sum(w.values(), ZERO) if w else ZERO
        if not w or total == 0:
            continue
        for account_id, weight in w.items():
            out.append(Share(account_id, day, aed * weight / total, ledger.Kind.FX_FEE.value))
    return out


def _fees(db: Session, user_id: uuid.UUID, start: dt.date, end: dt.date) -> dict[uuid.UUID, Fees]:
    out: dict[uuid.UUID, Fees] = defaultdict(Fees)
    before = aliased(Transaction)
    fx_fee_row = (
        select(before.id)
        .where(
            before.user_id == Transaction.user_id,
            before.statement_id == Transaction.statement_id,
            before.row_no == Transaction.row_no - 1,
            before.foreign_amount.is_not(None),
            before.fx_fee == Transaction.amount,
        )
        .exists()
    )
    charged = and_(
        Transaction.user_id == user_id,
        Transaction.direction == Direction.DEBIT.value,
        Transaction.spend_status == SpendStatus.SPEND.value,
        Transaction.amount_aed.is_not(None),
        _day().between(start, end),
    )
    for account_id, txn_type, is_fx, amount in db.execute(
        select(
            Transaction.account_id,
            Transaction.txn_type,
            fx_fee_row,
            func.sum(func.abs(Transaction.amount_aed)),
        )
        .where(charged, Transaction.txn_type.in_([TxnType.FEE.value, TxnType.INTEREST.value]))
        .group_by(Transaction.account_id, Transaction.txn_type, fx_fee_row)
    ).all():
        if account_id is None:
            continue
        if txn_type == TxnType.INTEREST.value:
            out[account_id].interest += amount
        elif not is_fx:
            out[account_id].bank += amount
    # Printed FX fees on purchases (a fee row noted on its purchase is counted here, once).
    for account_id, amount in db.execute(
        select(
            Transaction.account_id,
            func.sum(Transaction.fx_fee * func.abs(Transaction.amount_aed) / Transaction.amount),
        )
        .where(charged, Transaction.fx_fee.is_not(None), Transaction.fx_fee > 0)
        .group_by(Transaction.account_id)
    ).all():
        if account_id is not None and amount:
            out[account_id].fx += amount
    return out


def _moved(
    db: Session, user_id: uuid.UUID, start: dt.date, end: dt.date
) -> dict[uuid.UUID, list[Moved]]:
    debit, credit = aliased(Transaction), aliased(Transaction)
    rows = db.execute(
        select(
            debit.account_id,
            credit.account_id,
            func.abs(debit.amount_aed),
            func.abs(credit.amount_aed),
            TransferPair.cost_aed,
        )
        .join(
            debit,
            and_(debit.id == TransferPair.debit_txn_id, debit.user_id == TransferPair.user_id),
        )
        .join(
            credit,
            and_(credit.id == TransferPair.credit_txn_id, credit.user_id == TransferPair.user_id),
        )
        .where(
            TransferPair.user_id == user_id,
            func.coalesce(debit.txn_date, debit.post_date).between(start, end),
            debit.account_id.is_not(None),
            credit.account_id.is_not(None),
        )
    ).all()
    names = _accounts(db, user_id, {a for r in rows for a in r[:2] if a is not None})
    found: dict[uuid.UUID, dict[uuid.UUID, Moved]] = defaultdict(dict)

    def entry(owner: uuid.UUID, other: uuid.UUID) -> Moved:
        if other not in found[owner]:
            found[owner][other] = Moved(other, account_name(names.get(other)) or "")
        return found[owner][other]

    for from_id, to_id, sent_aed, received_aed, cost in rows:
        if from_id is None or to_id is None:  # filtered above
            continue
        sent = entry(from_id, to_id)
        sent.sent += sent_aed or ZERO
        sent.count += 1
        sent.cost += cost or ZERO
        got = entry(to_id, from_id)
        got.received += received_aed or ZERO
        got.count += 1
    return {
        owner: sorted(m.values(), key=lambda x: (-(x.sent + x.received), x.name))
        for owner, m in found.items()
    }


def _balances(
    db: Session, user_id: uuid.UUID, accounts: list[Account]
) -> dict[uuid.UUID, list[BalancePoint]]:
    """Each account's last printed balance per month, oldest first."""
    if not accounts:
        return {}
    ids = [a.id for a in accounts]
    currency = {a.id: a.currency for a in accounts}
    # (day, statement's closing balance after its rows, order within the day) → balance
    best: dict[tuple[uuid.UUID, dt.date], tuple[tuple[dt.date, int, int], Decimal, str]] = {}

    def offer(
        account_id: uuid.UUID, rank: tuple[dt.date, int, int], value: Decimal, cur: str
    ) -> None:
        key = (account_id, month_start(rank[0]))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, value, cur)

    rows: list[Any] = db.execute(
        select(
            Transaction.statement_id,
            Transaction.account_id,
            Transaction.row_no,
            _day(),
            Transaction.balance_after,
            Transaction.currency,
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.account_id.in_(ids),
            Transaction.balance_after.is_not(None),
            Transaction.duplicate_of_id.is_(None),
            _day().is_not(None),
        )
        .order_by(Transaction.statement_id, Transaction.row_no)
    ).all()  # type: ignore[assignment]
    by_statement: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for row in rows:
        by_statement[row.statement_id].append(row)
    for statement_rows in by_statement.values():
        # A statement printed newest first is read from the bottom up.
        newest_first = statement_rows[0][3] > statement_rows[-1][3]
        for row in statement_rows:
            order = -row.row_no if newest_first else row.row_no
            offer(
                row.account_id,
                (row[3], 0, order),
                row.balance_after,
                row.currency or currency[row.account_id],
            )
    for account_id, period_end, closing, cur in db.execute(
        select(
            Statement.account_id,
            Statement.period_end,
            Statement.closing_balance,
            Statement.currency,
        ).where(
            Statement.user_id == user_id,
            Statement.account_id.in_(ids),
            Statement.period_end.is_not(None),
            Statement.closing_balance.is_not(None),
        )
    ).all():
        if account_id is None or period_end is None or closing is None:  # filtered above
            continue
        offer(account_id, (period_end, 1, 0), closing, cur or currency[account_id])

    out: dict[uuid.UUID, list[BalancePoint]] = defaultdict(list)
    for (account_id, month), ((on, _, _), value, cur) in sorted(
        best.items(), key=lambda kv: kv[0][1]
    ):
        aed = value if cur == AED else to_aed(db, value, cur, on).grand_total_aed
        out[account_id].append(BalancePoint(month, on, value, aed))
    return out

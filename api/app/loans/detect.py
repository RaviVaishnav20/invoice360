"""Finding the user's loans in their bank statement rows (S-34.19, architecture §9.4).

`detect_loans` groups the user's `loan_disbursal` and `loan_payment` rows (typed by the rules in
`schemas/txn_type/v3/rules.json`, the AI or the user, `app.statements.classify`) into loans and
links each row to its loan (`transactions.loan_id`). Rows left out of spend as repeats or
reversals are skipped.

**Grouping.** A row whose description prints a loan number ("LOAN A/C 001234567890") is grouped by
its lender and the number's last 4 digits (`no:<lender>:1234`); the full number is never stored or
logged. Only a number after a loan word counts ("A/C 1234" alone is the paying account's, S-36.3),
and never one ending in the paying account's last 4. Rows of one number whose merchant isn't named
(their lender is the account's bank) join that number's one named lender, so two lenders' loans
with the same last 4 stay two and one loan's rows stay one. A payment without one
joins the one number group of the same lender with the same EMI (within 1%), else a group of its
lender and EMI (`emi:<lender>:<emi>`); a final or settlement payment, whose amount is the balance,
joins the lender's group paid last before it. The lender is the merchant the row names, else the
paying account's bank. A disbursal without a number joins the group of the same lender or account
whose first payment follows it within `DISBURSAL_DAYS`, else is a loan of its own (`disb:…`).

**Loans.** A group becomes the loan that holds its key in `match_keys`; else a loan of the same
lender with the same monthly payment (an EMI group whose usual amount moved); else a loan not
claimed yet that holds the key of the number without its lender (`no:1234`, written before S-36.3),
which then takes the new key in its place; else a new loan. Two
groups that land on one loan (the user merged them) are one loan. Its fields come from its rows:
lender, last 4, currency, start (the disbursal, else the first payment), amount (the disbursal),
monthly payment (the most common payment) and kind (car, home or personal words), except the ones
the user changed (`edited`).

**Closing** (unless the user set the status): a final, settlement or foreclosure payment closes
it on that day. Otherwise it is closed as paid off when the payments add up to at least the
amount *and* they stopped: no payment in the last `STOPPED_MONTHS` months the paying account's
statements cover. Interest makes the payments reach the amount before the end, so the amount alone
never closes a loan; and coverage, not today, says whether they stopped, so a statement not
uploaded yet doesn't. A loan whose payments stopped short of its amount stays active and the
Loans page asks the user (`app.loans.service.needs_check`). A loan closed as paid off opens again
when later payments are found.

Running it again sets the same values and adds nothing. A row that is no longer a loan's loses its
link, and a loan left with no rows goes, unless the user changed it: deleting or re-reading a
statement works loans out again (`app.statements.special.refresh_accounts`), so a loan seen only
on it goes too. Descriptions are document content: never log them.
"""

import datetime as dt
import logging
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import (
    Account,
    ClosedReason,
    ExcludedReason,
    Loan,
    LoanKind,
    LoanStatus,
    Statement,
    Transaction,
    TxnType,
)
from app.models.statement import MerchantSource
from app.statements.merchants import normalise

log = logging.getLogger(__name__)

DISBURSAL = TxnType.LOAN_DISBURSAL.value
PAYMENT = TxnType.LOAN_PAYMENT.value
LOAN_TYPES = (DISBURSAL, PAYMENT)
DISBURSAL_DAYS = 60  # the most days from a disbursal to the loan's first payment
STOPPED_MONTHS = 2
EMI_TOLERANCE = Decimal("0.01")
LENDER_MAX = 100
UNKNOWN_LENDER = "Loan"
KNOWN_MERCHANT = frozenset(
    {MerchantSource.RULE.value, MerchantSource.ALIAS.value, MerchantSource.AI.value}
)

# "LOAN A/C 001234567890", "LN NO: XXXX5678", "PL ACCT 12345678": the loan number, at least 6
# characters ending in 4 digits, after a loan word. "A/C 12345678" alone is the paying account.
_LOAN_NO = re.compile(
    r"\b(?:loan|ln|pl)\b\.?\s*(?:(?:a\s*/\s*c|acc?t|account)\b\.?\s*)?"
    r"(?:no\b\.?|num(?:ber)?\b)?\s*[:#-]?\s*([0-9xX*]{2,}[0-9]{4})\b",
    re.IGNORECASE,
)
_FINAL = re.compile(
    r"\b(?:final|settlement|settled|foreclosure|foreclosed|fore\s+closure|pre\s*closure|"
    r"preclosed|closure)\b",
    re.IGNORECASE,
)
KIND_WORDS: tuple[tuple[LoanKind, frozenset[str]], ...] = (
    (LoanKind.CAR, frozenset({"car", "auto", "vehicle"})),
    (LoanKind.HOME, frozenset({"home", "housing", "mortgage"})),
    (LoanKind.PERSONAL, frozenset({"personal", "pl"})),
)


def add_months(day: dt.date, months: int) -> dt.date:
    """`day` moved by whole months, on the last day of a shorter month."""
    total = day.year * 12 + day.month - 1 + months
    year, month = divmod(total, 12)
    month += 1
    for last in (31, 30, 29, 28):
        try:
            return dt.date(year, month, min(day.day, last))
        except ValueError:
            continue
    raise ValueError(day)  # pragma: no cover - every month has a 28th


def loan_number(description: str | None, account_last4: str | None = None) -> str | None:
    """The last 4 digits of the loan number a description prints, if any. A number ending in the
    paying account's last 4 (`account_last4`) is that account's, not the loan's."""
    for found in _LOAN_NO.finditer(description or ""):
        last4 = found.group(1)[-4:]
        if last4 != account_last4:
            return last4
    return None


def is_final(description: str | None) -> bool:
    return bool(_FINAL.search(description or ""))


def kind_of(descriptions: Iterable[str | None]) -> LoanKind:
    words = {w for d in descriptions for w in normalise(d or "").split()}
    for kind, keys in KIND_WORDS:
        if words & keys:
            return kind
    return LoanKind.OTHER


def stopped(last_payment: dt.date | None, covered_to: dt.date | None) -> bool:
    """No payment in the last `STOPPED_MONTHS` months of statements."""
    if last_payment is None or covered_to is None:
        return False
    return covered_to > add_months(last_payment, STOPPED_MONTHS)


def coverage_ends(db: Session, user_id: uuid.UUID) -> dict[uuid.UUID, dt.date]:
    """The last day each of the user's accounts has statements for: the latest period end, else
    the latest row."""
    ends: dict[uuid.UUID, dt.date] = {}
    for account_id, day in db.execute(
        select(
            Transaction.account_id,
            func.max(func.coalesce(Transaction.txn_date, Transaction.post_date)),
        )
        .where(Transaction.user_id == user_id, Transaction.account_id.is_not(None))
        .group_by(Transaction.account_id)
    ):
        if account_id is not None and day is not None:
            ends[account_id] = day
    for account_id, end in db.execute(
        select(Statement.account_id, func.max(Statement.period_end))
        .where(Statement.user_id == user_id, Statement.account_id.is_not(None))
        .group_by(Statement.account_id)
    ):
        if account_id is not None and end is not None:
            ends[account_id] = max(end, ends.get(account_id, end))
    return ends


@dataclass(frozen=True)
class Row:
    txn: Transaction
    day: dt.date
    lender: str  # as shown
    lender_key: str
    number: str | None
    named: bool  # the lender is the merchant the row names, not the account's bank

    @property
    def payment(self) -> bool:
        return self.txn.txn_type == PAYMENT


@dataclass
class Group:
    key: str
    rows: list[Row] = field(default_factory=list)

    @property
    def payments(self) -> list[Row]:
        return sorted((r for r in self.rows if r.payment), key=lambda r: (r.day, r.txn.row_no))

    @property
    def first_payment(self) -> dt.date | None:
        days = [r.day for r in self.rows if r.payment]
        return min(days) if days else None


def usual_amount(amounts: Sequence[Decimal]) -> Decimal | None:
    """The most common amount; a tie goes to the larger."""
    if not amounts:
        return None
    counts = Counter(amounts)
    return max(counts, key=lambda a: (counts[a], a))


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= max(a, b) * EMI_TOLERANCE


def _lender(row: Transaction, account: Account | None) -> tuple[str, bool]:
    """The row's lender, and whether the row names it (else it is the account's bank)."""
    if row.merchant and row.merchant_source in KNOWN_MERCHANT:
        return row.merchant[:LENDER_MAX], True
    return (account.bank[:LENDER_MAX] if account else UNKNOWN_LENDER), False


def _rows(db: Session, user_id: uuid.UUID) -> list[Row]:
    txns = db.scalars(
        select(Transaction)
        .where(
            Transaction.user_id == user_id,
            Transaction.txn_type.in_(LOAN_TYPES),
            Transaction.excluded_reason == ExcludedReason.LOAN.value,  # not repeats or reversals
        )
        .order_by(Transaction.id)
    ).all()
    accounts = {
        a.id: a for a in db.scalars(select(Account).where(Account.user_id == user_id)).all()
    }
    out = []
    for txn in txns:
        day = txn.txn_date or txn.post_date
        if day is None:
            continue
        account = accounts.get(txn.account_id) if txn.account_id else None
        lender, named = _lender(txn, account)
        number = loan_number(txn.description_raw, account.last4 if account else None)
        out.append(Row(txn, day, lender, normalise(lender) or "loan", number, named))
    return out


def _cluster(payments: Sequence[Row]) -> list[list[Row]]:
    """Payments of one lender, in runs of the same amount (within 1%)."""
    runs: list[list[Row]] = []
    for row in sorted(payments, key=lambda r: (r.txn.amount, r.day, r.txn.id)):
        if runs and _close(runs[-1][0].txn.amount, row.txn.amount):
            runs[-1].append(row)
        else:
            runs.append([row])
    return runs


def group_rows(rows: Sequence[Row]) -> list[Group]:
    """The rows in loan groups (see the module's docstring)."""
    groups: dict[str, Group] = {}

    def add(key: str, row: Row) -> None:
        groups.setdefault(key, Group(key)).rows.append(row)

    # Rows with a number: by lender and number. Rows whose lender is only the account's bank join
    # the number's one named lender; with none, or several, they keep their own.
    by_number: dict[str, list[Row]] = {}
    for row in rows:
        if row.number:
            by_number.setdefault(row.number, []).append(row)
    for number, rs in by_number.items():
        named = {r.lender_key for r in rs if r.named}
        for row in rs:
            lender_key = next(iter(named)) if len(named) == 1 else row.lender_key
            add(f"no:{lender_key}:{number}", row)
    numbered = list(groups.values())

    # Payments without a number: the one numbered group of the lender with that EMI, else by EMI.
    loose: dict[str, list[Row]] = {}
    finals: list[Row] = []
    for row in rows:
        if row.number or not row.payment:
            continue
        if is_final(row.txn.description_raw):
            finals.append(row)  # its amount is the balance, not the EMI: placed below
            continue
        emis = [
            g
            for g in numbered
            if any(r.lender_key == row.lender_key for r in g.rows)
            and (emi := usual_amount([r.txn.amount for r in g.payments])) is not None
            and _close(emi, row.txn.amount)
        ]
        if len(emis) == 1:
            emis[0].rows.append(row)
        else:
            loose.setdefault(row.lender_key, []).append(row)
    for lender_key, payments in loose.items():
        for run in _cluster(payments):
            emi = usual_amount([r.txn.amount for r in run])
            for row in run:
                add(f"emi:{lender_key}:{emi}", row)

    # A final or settlement payment without a number: the lender's group paid last before it.
    for row in sorted(finals, key=lambda r: r.day):
        before = [
            (max(r.day for r in g.payments if r.day <= row.day), g.key, g)
            for g in groups.values()
            if any(
                r.payment and r.lender_key == row.lender_key and r.day <= row.day for r in g.rows
            )
        ]
        if before:
            max(before, key=lambda b: (b[0], b[1]))[2].rows.append(row)
        else:
            add(f"emi:{row.lender_key}:{row.txn.amount}", row)

    # Disbursals without a number: the group whose first payment follows within the window.
    for row in sorted((r for r in rows if not r.number and not r.payment), key=lambda r: r.day):
        best: Group | None = None
        for group in groups.values():
            first = group.first_payment
            if first is None or not (row.day <= first <= row.day + dt.timedelta(DISBURSAL_DAYS)):
                continue
            if any(not r.payment for r in group.rows):
                continue  # it has its disbursal
            same = any(
                r.payment
                and (r.lender_key == row.lender_key or r.txn.account_id == row.txn.account_id)
                for r in group.rows
            )
            if same and (best is None or first < (best.first_payment or first)):
                best = group
        if best is not None:
            best.rows.append(row)
        else:
            add(f"disb:{row.lender_key}:{row.day.isoformat()}", row)
    return sorted(groups.values(), key=lambda g: (min(r.day for r in g.rows), g.key))


def _lender_of_key(key: str) -> str | None:
    parts = key.split(":")
    return parts[1] if parts[0] in ("emi", "disb") and len(parts) == 3 else None


def legacy_key(key: str) -> str | None:
    """The key a number group had before S-36.3, without its lender: `no:1234`."""
    parts = key.split(":")
    return f"no:{parts[2]}" if parts[0] == "no" and len(parts) == 3 else None


def _find_loan(group: Group, loans: Sequence[Loan], claimed: set[uuid.UUID]) -> Loan | None:
    for loan in loans:
        if group.key in loan.match_keys:
            return loan
    old = legacy_key(group.key)
    if old is not None:
        return next((x for x in loans if x.id not in claimed and old in x.match_keys), None)
    lender_key = _lender_of_key(group.key)
    emi = usual_amount([r.txn.amount for r in group.payments])
    if not group.key.startswith("emi:") or emi is None:
        return None
    for loan in loans:
        if loan.id in claimed or loan.monthly_payment is None:
            continue
        if any(
            _lender_of_key(k) == lender_key for k in loan.match_keys if k.startswith("emi:")
        ) and _close(loan.monthly_payment, emi):
            return loan
    return None


@dataclass
class DetectResult:
    loans: int = 0
    created: int = 0
    deleted: int = 0
    closed: int = 0
    linked: int = 0


def _mode(values: Iterable[str]) -> str | None:
    counts = Counter(values)
    return max(counts, key=lambda v: (counts[v], v)) if counts else None


def _fill(loan: Loan, rows: Sequence[Row], covered: dict[uuid.UUID, dt.date]) -> None:
    edited = set(loan.edited or ())
    payments = sorted((r for r in rows if r.payment), key=lambda r: (r.day, r.txn.row_no))
    disbursals = sorted((r for r in rows if not r.payment), key=lambda r: r.day)
    numbers = {r.number for r in rows if r.number}
    loan.loan_last4 = sorted(numbers)[0] if len(numbers) == 1 else loan.loan_last4
    if "lender" not in edited:
        loan.lender = _mode(r.lender for r in rows) or UNKNOWN_LENDER
    currency = _mode(r.txn.currency for r in (disbursals or payments) if r.txn.currency)
    loan.currency = currency or loan.currency or "AED"
    if "start_date" not in edited:
        loan.start_date = (disbursals or payments)[0].day
    if "amount" not in edited and disbursals:
        loan.amount = disbursals[0].txn.amount
    if "monthly_payment" not in edited:
        loan.monthly_payment = (
            usual_amount([r.txn.amount for r in payments]) or loan.monthly_payment
        )
    if "kind" not in edited:
        loan.kind = kind_of(r.txn.description_raw for r in rows).value
    if "status" in edited:
        return
    finals = [r for r in payments if is_final(r.txn.description_raw)]
    last = payments[-1].day if payments else None
    paid = sum((r.txn.amount for r in payments if r.txn.currency == loan.currency), Decimal(0))
    ends = [covered[a] for a in {r.txn.account_id for r in payments} if a in covered]
    if finals:
        loan.status, loan.closed_reason = LoanStatus.CLOSED.value, ClosedReason.FINAL_ROW.value
        loan.closed_on = finals[-1].day
    elif loan.amount is not None and paid >= loan.amount and stopped(last, max(ends, default=None)):
        loan.status, loan.closed_reason = LoanStatus.CLOSED.value, ClosedReason.PAID_OFF.value
        loan.closed_on = last
    else:
        loan.status, loan.closed_reason, loan.closed_on = LoanStatus.ACTIVE.value, None, None


def lock(db: Session, user_id: uuid.UUID) -> None:
    """The lock classifying takes (`app.statements.classify.lock_transactions`): loans are
    worked out from the same rows. Taken again by the same transaction, it doesn't wait."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"transactions:{user_id}"},
    )


def detect_loans(db: Session, user_id: uuid.UUID) -> DetectResult:
    """Group the user's loan rows into loans and link them (see the module's docstring). `db` is
    scoped to the user; the caller commits."""
    lock(db, user_id)
    result = DetectResult()
    rows = _rows(db, user_id)
    loans = list(
        db.scalars(select(Loan).where(Loan.user_id == user_id).order_by(Loan.created_at, Loan.id))
    )
    covered = coverage_ends(db, user_id)

    members: dict[uuid.UUID, list[Row]] = {}
    claimed: set[uuid.UUID] = set()
    for group in group_rows(rows):
        loan = _find_loan(group, loans, claimed)
        if loan is None:
            loan = Loan(
                user_id=user_id,
                lender=group.rows[0].lender,
                currency=group.rows[0].txn.currency or "AED",
                kind=LoanKind.OTHER.value,
                status=LoanStatus.ACTIVE.value,
                match_keys=[],
                edited=[],
            )
            db.add(loan)
            db.flush()
            loans.append(loan)
            result.created += 1
        claimed.add(loan.id)
        if group.key not in loan.match_keys:
            old = legacy_key(group.key)
            loan.match_keys = [*(k for k in loan.match_keys if k != old), group.key]
        members.setdefault(loan.id, []).extend(group.rows)

    linked = {r.txn.id: loan_id for loan_id, rs in members.items() for r in rs}
    for row in rows:
        target = linked.get(row.txn.id)
        if row.txn.loan_id != target:
            row.txn.loan_id = target
    # Rows that are no longer a loan's lose their link.
    for txn in db.scalars(
        select(Transaction).where(
            Transaction.user_id == user_id,
            Transaction.loan_id.is_not(None),
            Transaction.id.not_in(list(linked) or [uuid.uuid4()]),
        )
    ):
        txn.loan_id = None
    result.linked = len(linked)

    for loan in loans:
        rows_of = members.get(loan.id)
        if rows_of:
            _fill(loan, rows_of, covered)
            result.loans += 1
            result.closed += loan.status == LoanStatus.CLOSED.value
        elif not loan.edited:
            db.delete(loan)
            result.deleted += 1
        else:
            result.loans += 1
            result.closed += loan.status == LoanStatus.CLOSED.value
    db.flush()
    log.info(
        "loans: %d loan(s), %d new, %d gone, %d closed, %d row(s) linked",
        result.loans,
        result.created,
        result.deleted,
        result.closed,
        result.linked,
    )
    return result

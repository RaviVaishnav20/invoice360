"""Link each invoice to the transaction that paid it (S-28.1, architecture §10.4).

`refresh_links` works out a user's `payment_links` again from scratch:

- **Invoices:** the ones that count in totals, with a date, a currency and a total above zero,
  whose documents are finished. Refunds and cash receipts never take part (a cash receipt draws
  down the cash pool, `app.statements.cash`). A payment proof that still counts (no invoice of
  its own, S-18.2) is matched like an invoice; one linked to its invoice no longer counts, and the
  invoice carries the link.
- **Transactions:** debits with a date that count as spend (a purchase, a fee, a wallet top-up or
  money sent to others), or whose type isn't known yet. A charge left out only because a credit
  reversed it takes part too: once it pays an invoice it is no longer reversed, and the credit is
  a refund (`app.statements.special.unreverse_paying`, REVIEW.md H6); the links are then worked
  out again, so a refund document is matched to that credit in the same run (S-36.5).
  Duplicates, reversal credits, transfers, card bill payments and cash withdrawals never take
  part, and instalments only as below.
- **Refunds** (REVIEW.md H7): a refund document (stored negative) is matched the same way, at its
  size, against card and bank credits that count as a refund. Only a certain pair is linked
  (`auto`), never suggested: linking a refund by hand isn't offered. The spend ledger then counts
  the refund once, through the document, instead of through both it and the credit.
- **Paid late** (REVIEW.md H5): a charge of exactly the invoice's amount that names its merchant,
  after `MATCH_MAX_DAYS` but within `MATCH_SUGGEST_MAX_DAYS`, is a candidate too
  (`app.matching.score.late_score`), but only ever suggested. Until the user decides, the
  Overview counts it as a possible double count (`app.overview.service`).
- **Instalments** (S-34.26): a plan whose purchase is on no statement is linked to the invoice it
  pays off (`app.matching.instalments`), unless an ordinary charge already pays that invoice.
- **Pairs:** every candidate pair is scored (`app.matching.score`). A pair scoring at least
  `MATCH_AUTO_SCORE`, and the only such pair of both its invoice and its transaction, is linked
  (`auto`). Every other pair from `MATCH_SUGGEST_SCORE` up is a suggestion, unless its invoice or
  transaction is already linked. So two equally good invoices for one charge are both suggested
  and neither is linked: a link is never a guess.

Only `auto` and `suggested` rows are the engine's: it compares what it works out with what is
stored and changes only the difference, so running it again on the same data changes nothing.
The user's own rows (S-28.2) are kept: the invoice and the transaction of a `user` link are left
out, and a `rejected` pair is never offered again (its invoice and transaction can still match
others).

It runs whenever either side arrives or changes: a document finishing the pipeline
(`app.pipeline.tasks`), an invoice edited or deleted, and a statement's rows typed again
(`app.statements.classify.classify_rows`, `app.statements.special.refresh_accounts`). Links
decide which part of a charge is statement-only spend in the spend ledger (S-29.1), so trips are
grouped again after it. The caller commits. Merchant names and descriptions are document
content: never log them.
"""

import logging
import uuid
from bisect import bisect_left, bisect_right
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal

from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents.payments import merchant_names
from app.documents.screenshots import FINISHED
from app.matching.instalments import Instalment, plan_links
from app.matching.paid_with import refresh_payment_types
from app.matching.score import InvoiceSide, Rules, TxnSide, late_score, score
from app.models import Account, Document, Invoice, Merchant, PaymentLink, Transaction
from app.models.invoice import REFUND
from app.models.payment_link import LinkStatus
from app.models.statement import Direction, ExcludedReason, SpendStatus, TxnType
from app.statements.cash import CASH

log = logging.getLogger(__name__)

AED = "AED"

ENGINE_STATUSES = (LinkStatus.AUTO.value, LinkStatus.SUGGESTED.value)
# Spend a bill or receipt can be behind. Cash withdrawals are the cash pool's (§10.3).
PAYABLE_TYPES = (
    TxnType.PURCHASE.value,
    TxnType.FEE.value,
    TxnType.WALLET_TOPUP.value,
    TxnType.SENT_TO_OTHERS.value,
)


@dataclass
class Result:
    linked: int = 0
    suggested: int = 0
    added: int = 0
    removed: int = 0
    changed: int = 0
    pairs: dict[tuple[uuid.UUID, uuid.UUID], tuple[str, Decimal]] = field(default_factory=dict)


def lock(db: Session, user_id: uuid.UUID) -> None:
    """One matching run per user at a time. Released at commit or rollback."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"matching:{user_id}"},
    )


def rules() -> Rules:
    settings = get_settings()
    return Rules(
        max_days=settings.match_max_days,
        fx_tolerance=settings.match_fx_tolerance,
        late_days=settings.match_suggest_max_days,
    )


def _normalised(value: str | None) -> str:
    from app.pipeline.save import normalise_merchant_name  # imports the pipeline

    return normalise_merchant_name(value) if value else ""


def _in_aed(aed: Decimal | None, amount: Decimal, currency: str | None) -> Decimal | None:
    """The AED amount stored, or the amount itself when it is in AED (no rate needed)."""
    return amount if aed is None and currency == AED else aed


def invoices_of(db: Session, user_id: uuid.UUID) -> list[InvoiceSide]:
    rows = db.execute(
        select(Invoice, Merchant)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.counts_in_totals.is_(True),
            Invoice.date.is_not(None),
            Invoice.currency.is_not(None),
            Invoice.grand_total > 0,
            or_(Invoice.doc_kind.is_(None), Invoice.doc_kind != REFUND),
            # A cash receipt never takes part, unless the user said an account paid it (S-34.9).
            or_(
                Invoice.payment_method.is_(None),
                Invoice.payment_method != CASH,
                Invoice.paid_account_id.is_not(None),
            ),
            Document.status.in_(FINISHED),
        )
        .order_by(Invoice.date, Invoice.id)
    ).all()
    return [side for invoice, merchant in rows if (side := invoice_side(invoice, merchant))]


def refund_invoices_of(db: Session, user_id: uuid.UUID) -> list[InvoiceSide]:
    """Refund documents that count, at their size (they are stored negative)."""
    rows = db.execute(
        select(Invoice, Merchant)
        .join(
            Document,
            and_(Document.id == Invoice.document_id, Document.user_id == Invoice.user_id),
        )
        .outerjoin(Merchant, Merchant.id == Invoice.merchant_id)
        .where(
            Invoice.user_id == user_id,
            Invoice.counts_in_totals.is_(True),
            Invoice.date.is_not(None),
            Invoice.currency.is_not(None),
            Invoice.grand_total < 0,
            Invoice.doc_kind == REFUND,
            Document.status.in_(FINISHED),
        )
        .order_by(Invoice.date, Invoice.id)
    ).all()
    return [
        replace(
            side,
            total=abs(side.total),
            total_aed=abs(side.total_aed) if side.total_aed is not None else None,
        )
        for invoice, merchant in rows
        if (side := invoice_side(invoice, merchant))
    ]


def invoice_side(invoice: Invoice, merchant: Merchant | None) -> InvoiceSide | None:
    """What the score needs of an invoice; None without a date, a currency or a total."""
    if invoice.date is None or invoice.currency is None or invoice.grand_total is None:
        return None
    return InvoiceSide(
        id=invoice.id,
        date=invoice.date,
        currency=invoice.currency,
        total=invoice.grand_total,
        total_aed=_in_aed(invoice.grand_total_aed, invoice.grand_total, invoice.currency),
        card_last4=invoice.card_last4,
        names=frozenset(merchant_names(merchant)) if merchant else frozenset(),
        account_id=invoice.paid_account_id,
    )


def transactions_of(db: Session, user_id: uuid.UUID) -> list[TxnSide]:
    rows = db.execute(
        select(Transaction, Account.last4)
        .outerjoin(
            Account,
            and_(Account.id == Transaction.account_id, Account.user_id == Transaction.user_id),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.amount > 0,
            or_(Transaction.txn_date.is_not(None), Transaction.post_date.is_not(None)),
            Transaction.duplicate_of_id.is_(None),
            Transaction.instalment_of_id.is_(None),
            Transaction.reversal_of_id.is_(None),
            or_(
                and_(
                    or_(
                        Transaction.spend_status == SpendStatus.SPEND.value,
                        Transaction.excluded_reason == ExcludedReason.REVERSAL.value,
                    ),
                    Transaction.txn_type.in_(PAYABLE_TYPES),
                ),
                Transaction.txn_type.is_(None),
            ),
        )
        .order_by(Transaction.txn_date, Transaction.id)
    ).all()
    return [txn_side(txn, last4) for txn, last4 in rows]


def instalments_of(db: Session, user_id: uuid.UUID) -> list[Instalment]:
    """Instalments that count because their purchase is on no statement (S-34.26)."""
    rows = db.execute(
        select(Transaction, Account.last4)
        .outerjoin(
            Account,
            and_(Account.id == Transaction.account_id, Account.user_id == Transaction.user_id),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.DEBIT.value,
            Transaction.amount > 0,
            or_(Transaction.txn_date.is_not(None), Transaction.post_date.is_not(None)),
            Transaction.duplicate_of_id.is_(None),
            Transaction.txn_type == TxnType.INSTALMENT.value,
            Transaction.instalment_of_id.is_(None),
            Transaction.spend_status == SpendStatus.SPEND.value,
            Transaction.instalment_no.is_not(None),
            Transaction.instalments_total > 1,
        )
        .order_by(Transaction.txn_date, Transaction.id)
    ).all()
    return [
        Instalment(txn_side(txn, last4), txn.instalment_no, txn.instalments_total)
        for txn, last4 in rows
        if txn.instalment_no is not None and txn.instalments_total is not None
    ]


def credits_of(db: Session, user_id: uuid.UUID) -> list[TxnSide]:
    """Credits with a date that count as a refund: what a refund document can be matched to."""
    rows = db.execute(
        select(Transaction, Account.last4)
        .outerjoin(
            Account,
            and_(Account.id == Transaction.account_id, Account.user_id == Transaction.user_id),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.direction == Direction.CREDIT.value,
            Transaction.amount > 0,
            or_(Transaction.txn_date.is_not(None), Transaction.post_date.is_not(None)),
            Transaction.duplicate_of_id.is_(None),
            Transaction.reversal_of_id.is_(None),
            Transaction.spend_status == SpendStatus.REFUND.value,
        )
        .order_by(Transaction.txn_date, Transaction.id)
    ).all()
    return [txn_side(txn, last4) for txn, last4 in rows]


def txn_side(txn: Transaction, account_last4: str | None) -> TxnSide:
    """What the score needs of a transaction."""
    texts = {_normalised(txn.merchant), _normalised(txn.description_raw)} - {""}
    return TxnSide(
        id=txn.id,
        txn_date=txn.txn_date,
        post_date=txn.post_date,
        currency=txn.currency,
        amount=txn.amount,
        amount_aed=_in_aed(txn.amount_aed, txn.amount, txn.currency),
        foreign_amount=txn.foreign_amount,
        foreign_currency=txn.foreign_currency,
        account_last4=account_last4,
        texts=frozenset(texts),
        account_id=txn.account_id,
    )


def work_out(
    invoices: list[InvoiceSide],
    txns: list[TxnSide],
    rules: Rules,
    *,
    auto_score: Decimal,
    suggest_score: Decimal,
    taken_invoices: frozenset[uuid.UUID] = frozenset(),
    taken_txns: frozenset[uuid.UUID] = frozenset(),
    rejected: frozenset[tuple[uuid.UUID, uuid.UUID]] = frozenset(),
) -> dict[tuple[uuid.UUID, uuid.UUID], tuple[str, Decimal]]:
    """The links to store: (invoice id, transaction id) → (status, score). Pure."""
    # Transactions by each of their dates, so an invoice looks only at its window.
    by_day: list[tuple[int, int]] = sorted(
        (day.toordinal(), i)
        for i, t in enumerate(txns)
        for day in {t.txn_date, t.post_date}
        if day is not None
    )
    days = [d for d, _ in by_day]
    scored: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = {}
    late: set[tuple[uuid.UUID, uuid.UUID]] = set()  # paid late: only ever suggested
    window = max(rules.max_days, rules.late_days)
    for invoice in invoices:
        if invoice.id in taken_invoices:
            continue
        start = invoice.date.toordinal()
        lo, hi = bisect_left(days, start), bisect_right(days, start + window)
        for _, i in by_day[lo:hi]:
            txn = txns[i]
            pair = (invoice.id, txn.id)
            if txn.id in taken_txns or pair in scored or pair in rejected:
                continue
            value = score(invoice, txn, rules)
            if value is None and (value := late_score(invoice, txn, rules)) is not None:
                late.add(pair)
            if value is not None and value >= suggest_score:
                scored[pair] = value
    high = [p for p, value in scored.items() if value >= auto_score and p not in late]
    per_invoice = Counter(inv for inv, _ in high)
    per_txn = Counter(txn for _, txn in high)
    auto = {pair for pair in high if per_invoice[pair[0]] == 1 and per_txn[pair[1]] == 1}
    linked_invoices = {inv for inv, _ in auto}
    linked_txns = {txn for _, txn in auto}
    out: dict[tuple[uuid.UUID, uuid.UUID], tuple[str, Decimal]] = {}
    for pair, value in scored.items():
        if pair in auto:
            out[pair] = (LinkStatus.AUTO.value, value)
        elif pair[0] not in linked_invoices and pair[1] not in linked_txns:
            out[pair] = (LinkStatus.SUGGESTED.value, value)
    return out


def refresh_links(db: Session, user_id: uuid.UUID) -> Result:
    """Work the user's automatic links and suggestions out again and store the difference. The
    caller commits."""
    lock(db, user_id)
    settings = get_settings()
    stored = db.scalars(select(PaymentLink).where(PaymentLink.user_id == user_id)).all()
    kept = [link for link in stored if link.status == LinkStatus.USER.value]
    rejected = frozenset(
        (link.invoice_id, link.txn_id)
        for link in stored
        if link.status == LinkStatus.REJECTED.value
    )
    txns = transactions_of(db, user_id)
    credits = credits_of(db, user_id)
    instalments = instalments_of(db, user_id)
    invoices = invoices_of(db, user_id)
    taken_invoices = frozenset(link.invoice_id for link in kept)
    taken_txns = frozenset(link.txn_id for link in kept)
    wanted = work_out(
        invoices,
        txns,
        rules(),
        auto_score=settings.match_auto_score,
        suggest_score=settings.match_suggest_score,
        taken_invoices=taken_invoices,
        taken_txns=taken_txns,
        rejected=rejected,
    )
    in_plans = {row.txn.id for row in instalments}
    plans = plan_links(
        invoices,
        instalments,
        taken={inv for (inv, _), (status, _) in wanted.items() if status == LinkStatus.AUTO.value}
        | {link.invoice_id for link in kept if link.txn_id not in in_plans},
        chosen=[(link.invoice_id, link.txn_id) for link in kept if link.txn_id in in_plans],
        rejected=rejected,
    )
    in_full = {inv for (inv, _), (status, _) in plans.items() if status == LinkStatus.AUTO.value}
    wanted = {pair: v for pair, v in wanted.items() if pair[0] not in in_full} | plans
    refunds = work_out(
        refund_invoices_of(db, user_id),
        credits,
        rules(),
        auto_score=settings.match_auto_score,
        suggest_score=settings.match_suggest_score,
        taken_invoices=taken_invoices,
        taken_txns=taken_txns,
        rejected=rejected,
    )
    wanted |= {pair: v for pair, v in refunds.items() if v[0] == LinkStatus.AUTO.value}
    amounts = {t.id: t.amount for t in (*txns, *credits, *(row.txn for row in instalments))}
    result = Result(pairs=wanted)
    current = {
        (link.invoice_id, link.txn_id): link for link in stored if link.status in ENGINE_STATUSES
    }
    for pair, link in current.items():
        if pair not in wanted:
            db.delete(link)
            result.removed += 1
            continue
        status, value = wanted[pair]
        if (link.status, link.score, link.allocated_amount) != (status, value, amounts[pair[1]]):
            link.status, link.score, link.allocated_amount = status, value, amounts[pair[1]]
            result.changed += 1
    db.flush()  # deletes first: a pair removed and added again never clashes
    for pair, (status, value) in wanted.items():
        if pair in current:
            continue
        db.add(
            PaymentLink(
                user_id=user_id,
                invoice_id=pair[0],
                txn_id=pair[1],
                allocated_amount=amounts[pair[1]],
                score=value,
                status=status,
            )
        )
        result.added += 1
    db.flush()
    from app.statements.special import unreverse_paying  # it imports this module's callers

    if unreverse_paying(db, user_id):  # a reversed charge that now pays an invoice (REVIEW.md H6)
        # Its credit is now a refund, which a refund document may pay back: match again, once, so
        # the refund counts once in this run (S-36.5, review #8). The second run finds no
        # reversed charge that pays an invoice, so it ends there.
        return refresh_links(db, user_id)
    refresh_payment_types(db, user_id)  # what the admin sees of how it was paid (S-28.3)
    from app.trips.grouping import group_trips  # it reads the pipeline's documents

    group_trips(db, user_id)  # statement-only spend, which links change, joins trips (S-29.1)
    result.linked = sum(1 for s, _ in wanted.values() if s == LinkStatus.AUTO.value)
    result.suggested = len(wanted) - result.linked
    log.info(
        "matching for user %s: %d linked, %d suggested (%d added, %d removed, %d changed)",
        user_id,
        result.linked,
        result.suggested,
        result.added,
        result.removed,
        result.changed,
    )
    return result


def link_transactions(user_id: uuid.UUID) -> Result:
    """`refresh_links` in a session of its own, committed. Called by the pipeline when a
    document finishes."""
    with user_session(user_id) as db:
        result = refresh_links(db, user_id)
        db.commit()
        return result

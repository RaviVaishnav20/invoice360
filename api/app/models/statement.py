"""Bank and card statements and their transactions (S-25.2, architecture §9.3, §16).

User-owned tables with row-level security. The admin never sees them: there is no
`admin_spending_*` view of either and `app_admin` has no grant (§13).

- `statements`: one per document. The header as printed (period, balances, totals, card fields),
  the statement type it was read with, and per page what was read (`pages`: rows, printed page
  totals and whether they agree). `account_id` is null when the statement's account couldn't be
  told. `check_status` and `checks` are the balance checks' result (S-25.3).
- `transactions`: one per printed row, in printed order (`row_no`, from 1), after the pages are
  joined and rows split across a page break repaired (`app.statements.merge`). `amount` is
  positive; `direction` says which way the money went. The AED amount and the rate used are kept
  next to the original (`app.fx.convert`), null when there's no rate yet. `check` and
  `expected_balance` are the row's balance check (S-25.3). `duplicate_of_id` marks a row an
  earlier statement of the account already printed (S-25.5): it stays, but is never counted.
  The card quirks of S-25.6 (`app.statements.special`): a row charged in another currency keeps
  the original amount and currency, the bank's rate and the fee printed with it; an instalment of
  a plan is `txn_type` `instalment`, linked to the purchase it pays off (`instalment_of_id`); a
  reversal is linked to the charge it cancels (`reversal_of_id`). The merchant read from the
  description (S-26.1, `app.statements.merchants`): how it was paid (`channel`), the name, branch
  or mall, city and country, a UPI payee's VPA and the bank's reference for the payment.
  What it is (S-26.2, `app.statements.classify`): `txn_type`, how it was found
  (`txn_type_source`), the spending category, and the first `spend_status` (§10.1), with
  `excluded_reason` when it is left out of spend. `category_source` is `user` when the user
  picked the category (S-29.3): classifying again keeps it. A loan received or paid links to its
  loan (`loan_id`, S-34.19, `app.loans.detect`).
- `merchant_aliases` (per user): a normalised merchant text from a description → the merchant's
  name and location, from the user's earlier AI answers (S-26.1). Per user since S-36.7: the texts
  include the names of people paid by transfer.
- `merchant_categories` (global, no `user_id`): a normalised merchant name → its spending
  category, from earlier AI answers for any user (S-26.2). Every session reads it; only an
  unscoped (system) session writes it.
- `transfer_pairs`: a debit in one of the user's accounts and the credit it became in another
  (S-27.1, `app.statements.transfers`): an own transfer, or a card bill payment. Both sides are
  typed as the pair's kind and left out of spend. A row is in one pair at most.
- `transfer_prompts`: a debit that looks like a transfer to the user's own account with no other
  side yet (S-27.3, `app.statements.probable`): the other account's bank and last 4 as read from
  the description, whether the user added that account, and the account. While it exists the row
  is left out of spend (`probable_own_transfer`).
- `merchant_rules`: the user's "Always treat this merchant as…" (S-29.3,
  `app.statements.reclassify`): a merchant's normalised name → the type and/or category of the
  user's rows of that merchant, read before the shared rules and caches.
- `statement_corrections`: a user's changes to a statement's totals or rows on the review screen
  (S-25.3), as `corrections` are for invoices.
- `statement_page_reads`: the AI's answer for each page already read, kept until the statement is
  saved, so reading again after one page failed calls only that page (S-34.23).

Reading the statement again replaces its transactions (`app.statements.save`).
"""

import datetime as dt
import enum
import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.invoice import FX_RATE, MONEY, _created_at, _user_fk, _uuid_pk


class TxnType(enum.StrEnum):
    """What a transaction is (architecture §9.4). S-25.6 sets `instalment`; S-26.2 the rest, and
    E27 settles transfers and card payments."""

    PURCHASE = "purchase"
    REFUND = "refund"
    OWN_TRANSFER = "own_transfer"
    CARD_PAYMENT = "card_payment"
    SALARY = "salary"
    INCOME_OTHER = "income_other"
    INTEREST = "interest"
    FEE = "fee"
    CASH_WITHDRAWAL = "cash_withdrawal"
    WALLET_TOPUP = "wallet_topup"
    INSTALMENT = "instalment"
    INVESTMENT = "investment"
    SENT_TO_OTHERS = "sent_to_others"
    # A loan paid into a bank account, and a payment towards it (S-34.19, `app.loans`): never
    # income, never spend. Both link to their loan (`loan_id`).
    LOAN_DISBURSAL = "loan_disbursal"
    LOAN_PAYMENT = "loan_payment"


TXN_TYPES_SQL = ", ".join(f"'{t.value}'" for t in TxnType)


class TxnTypeSource(enum.StrEnum):
    """Where a transaction's type came from (S-26.2)."""

    RULE = "rule"  # `schemas/txn_type/v<n>/rules.json`, or an instalment found by S-25.6
    AI = "ai"  # the batched `txn_type` call
    PAIR = "pair"  # one side of a pair of the user's own accounts (S-27.1, `transfer_pairs`)
    USER = "user"  # the user said so ("Not mine" on a probable own transfer, S-27.3): kept


TXN_TYPE_SOURCES_SQL = ", ".join(f"'{s.value}'" for s in TxnTypeSource)


class SpendStatus(enum.StrEnum):
    """How a transaction counts (S-26.2, architecture §10.1). Null until its type is known."""

    SPEND = "spend"  # adds to spending
    REFUND = "refund"  # money back: negative spend
    INCOME = "income"  # salary, interest, other money in (the user's only, never the admin's)
    EXCLUDED = "excluded"  # left out: `excluded_reason` says why


SPEND_STATUSES_SQL = ", ".join(f"'{s.value}'" for s in SpendStatus)


class ExcludedReason(enum.StrEnum):
    DUPLICATE = "duplicate"  # an earlier statement already printed it (S-25.5)
    REVERSAL = "reversal"  # one side of a charge and its reversal (S-25.6)
    INSTALMENT = "instalment"  # an instalment of a counted purchase, or a plan's booking credit
    OWN_TRANSFER = "own_transfer"
    CARD_PAYMENT = "card_payment"
    INVESTMENT = "investment"  # savings and investments are shown apart
    # Looks like a transfer to the user's own account, with no other side yet (S-27.3).
    PROBABLE_OWN_TRANSFER = "probable_own_transfer"
    PAYEE = "payee"  # sent to a payee the user doesn't count as spend (S-27.3)
    LOAN = "loan"  # a loan received or a payment towards one, shown on Loans (S-34.19)


EXCLUDED_REASONS_SQL = ", ".join(f"'{r.value}'" for r in ExcludedReason)


class Channel(enum.StrEnum):
    """How a transaction was paid, as its description shows (S-26.1)."""

    POS = "pos"  # a card payment: a POS prefix, or the card network's "merchant city country"
    UPI = "upi"
    NEFT = "neft"
    IMPS = "imps"
    RTGS = "rtgs"
    ATM = "atm"


CHANNELS_SQL = ", ".join(f"'{c.value}'" for c in Channel)


class MerchantSource(enum.StrEnum):
    """Where a transaction's merchant name came from (S-26.1), in the order they're tried."""

    RULE = "rule"  # the brand list in `schemas/merchants/v<n>/rules.json`, or an ATM
    ALIAS = "alias"  # the global `merchant_aliases` cache
    AI = "ai"  # the batched `merchant` call
    TEXT = "text"  # nothing knew it (or the AI call failed): the description's text, tidied
    NONE = "none"  # the description names no merchant (a bank's own entry, or only codes)


MERCHANT_SOURCES_SQL = ", ".join(f"'{s.value}'" for s in MerchantSource)


class Direction(enum.StrEnum):
    DEBIT = "debit"  # money out of the account, or charged to a card
    CREDIT = "credit"  # money in, or paid to a card


class Statement(Base):
    __tablename__ = "statements"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_statements_id_user_id"),
        # A document holds one statement, or several joined in one PDF (S-34.7).
        UniqueConstraint("document_id", "part_no", name="uq_statements_document_id_part_no"),
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_statements_document_id_documents",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_statements_account_id_accounts",
        ),
        CheckConstraint("account_type IN ('bank_account', 'credit_card')", name="account_type"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("part_no >= 1", name="part_no"),
        Index("ix_statements_user_id_account_id_period_end", "user_id", "account_id", "period_end"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    # Which statement of its document, in page order: 1 unless the PDF joins several (S-34.7).
    part_no: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    account_type: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str | None] = mapped_column(String(3))
    period_start: Mapped[dt.date | None] = mapped_column(Date)
    period_end: Mapped[dt.date | None] = mapped_column(Date)
    opening_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    closing_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    total_debits: Mapped[Decimal | None] = mapped_column(MONEY)
    total_credits: Mapped[Decimal | None] = mapped_column(MONEY)
    # Card fields, as printed (credit card statements only).
    statement_date: Mapped[dt.date | None] = mapped_column(Date)
    due_date: Mapped[dt.date | None] = mapped_column(Date)
    previous_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    total_due: Mapped[Decimal | None] = mapped_column(MONEY)
    minimum_due: Mapped[Decimal | None] = mapped_column(MONEY)
    credit_limit: Mapped[Decimal | None] = mapped_column(MONEY)
    purchases: Mapped[Decimal | None] = mapped_column(MONEY)
    payments: Mapped[Decimal | None] = mapped_column(MONEY)
    fees_and_interest: Mapped[Decimal | None] = mapped_column(MONEY)
    # The other account-type fields and type extras (holder name, branch, instalment plans, …).
    # Document content: never log it.
    account_fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    page_count: Mapped[int] = mapped_column()
    # Per page: {"page_no", "rows", "repaired", "dropped", "totals": {…}, "check": ok|mismatch|none}
    pages: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    type_key: Mapped[str | None] = mapped_column(String(100))
    type_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("invoice_type_versions.id", ondelete="SET NULL")
    )
    # The balance checks' result (S-25.3, `app.statements.checks`): ok, failed or none; null
    # until they run. `checks` holds every statement-level check that ran:
    # [{"name", "printed", "expected", "ok"}], amounts as strings.
    check_status: Mapped[str | None] = mapped_column(String(16))
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def _starting_page(context: Any) -> Any:
    """`amount_page_no` when not given: the page the row starts on."""
    return context.get_current_parameters()["page_no"]


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_transactions_id_user_id"),
        UniqueConstraint("statement_id", "row_no", name="uq_transactions_statement_id_row_no"),
        ForeignKeyConstraint(
            ["statement_id", "user_id"],
            ["statements.id", "statements.user_id"],
            name="fk_transactions_statement_id_statements",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["account_id", "user_id"],
            ["accounts.id", "accounts.user_id"],
            name="fk_transactions_account_id_accounts",
        ),
        ForeignKeyConstraint(
            ["duplicate_of_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transactions_duplicate_of_id_transactions",
            ondelete="SET NULL (duplicate_of_id)",
        ),
        ForeignKeyConstraint(
            ["instalment_of_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transactions_instalment_of_id_transactions",
            ondelete="SET NULL (instalment_of_id)",
        ),
        ForeignKeyConstraint(
            ["reversal_of_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transactions_reversal_of_id_transactions",
            ondelete="SET NULL (reversal_of_id)",
        ),
        ForeignKeyConstraint(
            ["loan_id", "user_id"],
            ["loans.id", "loans.user_id"],
            name="fk_transactions_loan_id_loans",
            ondelete="SET NULL (loan_id)",
        ),
        CheckConstraint("direction IN ('debit', 'credit')", name="direction"),
        CheckConstraint("duplicate_of_id <> id", name="duplicate_of"),
        CheckConstraint("instalment_of_id <> id", name="instalment_of"),
        CheckConstraint("reversal_of_id <> id", name="reversal_of"),
        CheckConstraint(f"txn_type IN ({TXN_TYPES_SQL})", name="txn_type"),
        CheckConstraint(f"channel IN ({CHANNELS_SQL})", name="channel"),
        CheckConstraint(f"txn_type_source IN ({TXN_TYPE_SOURCES_SQL})", name="txn_type_source"),
        CheckConstraint(f"spend_status IN ({SPEND_STATUSES_SQL})", name="spend_status"),
        CheckConstraint(f"excluded_reason IN ({EXCLUDED_REASONS_SQL})", name="excluded_reason"),
        CheckConstraint(
            "(spend_status = 'excluded') = (excluded_reason IS NOT NULL)",
            name="excluded_reason_set",
        ),
        CheckConstraint(f"merchant_source IN ({MERCHANT_SOURCES_SQL})", name="merchant_source"),
        CheckConstraint("category_source IN ('user')", name="category_source"),
        CheckConstraint("merchant_country ~ '^[A-Z]{2}$'", name="merchant_country"),
        CheckConstraint("foreign_currency ~ '^[A-Z]{3}$'", name="foreign_currency"),
        CheckConstraint(
            "(foreign_amount IS NULL) = (foreign_currency IS NULL)", name="foreign_amount_currency"
        ),
        CheckConstraint("foreign_amount > 0", name="foreign_amount_positive"),
        CheckConstraint("bank_fx_rate > 0", name="bank_fx_rate_positive"),
        CheckConstraint("fx_fee >= 0", name="fx_fee"),
        CheckConstraint(
            "instalment_no >= 1 AND instalment_no <= instalments_total", name="instalment_no"
        ),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency"),
        CheckConstraint("row_no >= 1", name="row_no"),
        CheckConstraint("amount_page_no >= page_no", name="amount_page_no"),
        CheckConstraint("\"check\" IN ('ok', 'failed', 'none')", name="check"),
        Index("ix_transactions_user_id_account_id_txn_date", "user_id", "account_id", "txn_date"),
        Index("ix_transactions_duplicate_of_id", "duplicate_of_id"),
        Index("ix_transactions_instalment_of_id", "instalment_of_id"),
        Index("ix_transactions_reversal_of_id", "reversal_of_id"),
        Index("ix_transactions_category_id", "category_id"),
        Index("ix_transactions_loan_id", "loan_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    statement_id: Mapped[uuid.UUID] = mapped_column()
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    row_no: Mapped[int] = mapped_column()
    page_no: Mapped[int] = mapped_column()  # the page the row starts on
    # The page its amount is printed on: a later one when a page break split the row (S-25.3).
    amount_page_no: Mapped[int] = mapped_column(default=_starting_page)
    txn_date: Mapped[dt.date | None] = mapped_column(Date)
    post_date: Mapped[dt.date | None] = mapped_column(Date)
    # As printed. Document content: never log it.
    description_raw: Mapped[str | None] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    direction: Mapped[str] = mapped_column(String(6))
    currency: Mapped[str | None] = mapped_column(String(3))
    # AED per 1 unit of `currency` on the row's date, and the amount in AED (`app.fx.convert`).
    fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    amount_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    balance_after: Mapped[Decimal | None] = mapped_column(MONEY)
    reference: Mapped[str | None] = mapped_column(String(100))
    # The row's balance check (S-25.3): ok, failed or none (no balance to check against), and the
    # balance worked out from the row before. Null until the checks run.
    check: Mapped[str | None] = mapped_column(String(8))
    expected_balance: Mapped[Decimal | None] = mapped_column(MONEY)
    # The row on an earlier statement of the account that already printed this transaction
    # (S-25.5, `app.statements.overlap`): this one stays on its statement but is never counted.
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column()
    # The user said it is a transaction of its own ("Not a repeat", S-36.4): never a repeat.
    not_repeat: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Charged in another currency (S-25.6), as printed: the original amount and currency, the
    # bank's rate (statement currency per 1 unit of it) and a fee printed with the row (the bank's
    # own fee row, when it prints one, stays a transaction of its own).
    foreign_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    foreign_currency: Mapped[str | None] = mapped_column(String(3))
    bank_fx_rate: Mapped[Decimal | None] = mapped_column(FX_RATE)
    fx_fee: Mapped[Decimal | None] = mapped_column(MONEY)
    # "EPP 03/12" as printed (S-25.6).
    instalment_no: Mapped[int | None] = mapped_column()
    instalments_total: Mapped[int | None] = mapped_column()
    # What the transaction is (`TxnType`); null until known. S-25.6 sets only `instalment`.
    txn_type: Mapped[str | None] = mapped_column(String(20))
    # The purchase an instalment pays off, or that a plan's booking credit moves into the plan
    # (S-25.6, `app.statements.special`). Null on an instalment whose purchase isn't found yet.
    instalment_of_id: Mapped[uuid.UUID | None] = mapped_column()
    # The charge this credit reverses (S-25.6): the pair cancels out.
    reversal_of_id: Mapped[uuid.UUID | None] = mapped_column()
    # The merchant read from the description (S-26.1, `app.statements.merchants`). All null until
    # worked out; `merchant_source` says how the name was found (`MerchantSource`). The VPA and
    # the reference are as printed in the description (`reference` stays what the bank printed in
    # a column of its own). Document content: never log them.
    channel: Mapped[str | None] = mapped_column(String(8))
    merchant: Mapped[str | None] = mapped_column(String(255))
    merchant_location: Mapped[str | None] = mapped_column(String(255))
    merchant_city: Mapped[str | None] = mapped_column(String(100))
    merchant_country: Mapped[str | None] = mapped_column(String(2))
    merchant_source: Mapped[str | None] = mapped_column(String(8))
    upi_vpa: Mapped[str | None] = mapped_column(String(255))
    channel_ref: Mapped[str | None] = mapped_column(String(64))
    # Where `txn_type` came from (S-26.2, `TxnTypeSource`); null while the type is unknown.
    txn_type_source: Mapped[str | None] = mapped_column(String(8))
    # The spending category (S-26.2): from the type (fees, cash, transfers to others) or the
    # merchant. Null for income, transfers, card payments and investments, or when unknown.
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    # `user` when the user picked the category (S-29.3): kept when the row is classified again.
    category_source: Mapped[str | None] = mapped_column(String(8))
    # How it counts (`SpendStatus`, §10.1), and why it is left out (`ExcludedReason`). Worked out
    # again whenever the type or the account's links change (`app.statements.spend`). Null while
    # the type is unknown (unless it is a duplicate or a reversal).
    spend_status: Mapped[str | None] = mapped_column(String(8))
    excluded_reason: Mapped[str | None] = mapped_column(String(24))
    # The loan a `loan_disbursal` or `loan_payment` row belongs to (S-34.19, `app.loans.detect`).
    loan_id: Mapped[uuid.UUID | None] = mapped_column()
    created_at: Mapped[dt.datetime] = _created_at()


# The types a user may give a row, or a merchant rule: every type but `instalment`, which only
# the instalment finder (S-25.6) gives.
USER_TYPES = tuple(t.value for t in TxnType if t is not TxnType.INSTALMENT)
USER_TYPES_SQL = ", ".join(f"'{t}'" for t in USER_TYPES)


class MerchantRule(Base):
    """A user's "Always treat this merchant as…" (S-29.3): their rows whose merchant's normalised
    name is `pattern` get `txn_type` and/or `category_id`. Row-level security: each user sees only
    their own. Names and patterns are personal data: never log them."""

    __tablename__ = "merchant_rules"
    __table_args__ = (
        UniqueConstraint("user_id", "pattern", name="uq_merchant_rules_user_id_pattern"),
        CheckConstraint("pattern <> ''", name="pattern"),
        CheckConstraint(f"txn_type IN ({USER_TYPES_SQL})", name="txn_type"),
        CheckConstraint("txn_type IS NOT NULL OR category_id IS NOT NULL", name="something"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    pattern: Mapped[str] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(255))
    txn_type: Mapped[str | None] = mapped_column(String(20))
    category_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[dt.datetime] = _created_at()
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MerchantAlias(Base):
    """Per user: a normalised merchant text ("carrefour moe") → the merchant's name and location,
    from an AI answer for this user (S-26.1). A null name means the text names no merchant. Per
    user (S-36.7): transfer descriptions name the people the user pays."""

    __tablename__ = "merchant_aliases"
    __table_args__ = (
        CheckConstraint("pattern <> ''", name="pattern"),
        UniqueConstraint("user_id", "pattern", name="uq_merchant_aliases_user_id_pattern"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    pattern: Mapped[str] = mapped_column(String(255))
    merchant: Mapped[str | None] = mapped_column(String(255))
    location: Mapped[str | None] = mapped_column(String(255))
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class MerchantCategory(Base):
    """Global: a normalised merchant name ("cafe nero") → its spending category, from an AI answer
    (S-26.2). Read by every session, written only by an unscoped one (the worker's system
    session)."""

    __tablename__ = "merchant_categories"
    __table_args__ = (CheckConstraint("pattern <> ''", name="pattern"),)

    pattern: Mapped[str] = mapped_column(String(255), primary_key=True)
    category_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), index=True
    )
    prompt_version: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TransferKind(enum.StrEnum):
    """What a pair of the user's own transactions is (architecture §10.2)."""

    OWN_TRANSFER = "own_transfer"  # bank account → bank account
    CARD_PAYMENT = "card_payment"  # bank account → credit card ("payment received")
    CROSS_CURRENCY = "cross_currency"  # S-27.2
    EXCHANGE_HOUSE = "exchange_house"  # S-27.2


TRANSFER_KINDS_SQL = ", ".join(f"'{k.value}'" for k in TransferKind)


class TransferPair(Base):
    """A debit in one of the user's accounts and the credit it became in another (S-27.1). Worked
    out again from scratch by `app.statements.transfers.refresh_pairs`. `cost_aed` is what the
    move cost (S-27.2); null for a same-currency pair."""

    __tablename__ = "transfer_pairs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["debit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transfer_pairs_debit_txn_id_transactions",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["credit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transfer_pairs_credit_txn_id_transactions",
            ondelete="CASCADE",
        ),
        UniqueConstraint("debit_txn_id", name="uq_transfer_pairs_debit_txn_id"),
        UniqueConstraint("credit_txn_id", name="uq_transfer_pairs_credit_txn_id"),
        CheckConstraint("debit_txn_id <> credit_txn_id", name="sides"),
        CheckConstraint(f"kind IN ({TRANSFER_KINDS_SQL})", name="kind"),
        CheckConstraint("cost_aed >= 0", name="cost_aed"),
        Index("ix_transfer_pairs_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    debit_txn_id: Mapped[uuid.UUID] = mapped_column()
    credit_txn_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(16))
    cost_aed: Mapped[Decimal | None] = mapped_column(MONEY)
    created_at: Mapped[dt.datetime] = _created_at()


class PromptStatus(enum.StrEnum):
    """Where a probable own transfer's prompt stands (S-27.3)."""

    OPEN = "open"  # waiting for the user: "Add it?"
    ADDED = "added"  # the user added the account: waiting for its statement


PROMPT_STATUSES_SQL = ", ".join(f"'{s.value}'" for s in PromptStatus)


class TransferPrompt(Base):
    """A debit that looks like a transfer to the user's own account, with no other side yet
    (S-27.3). Worked out again by `app.statements.probable.refresh_prompts`; it goes when the row
    pairs or the user says "Not mine". `bank` and `last4` are what the description names (null
    when it names none); `account_id` is the user's account with them, when there is one."""

    __tablename__ = "transfer_prompts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_transfer_prompts_txn_id_transactions",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["account_id"],
            ["accounts.id"],
            name="fk_transfer_prompts_account_id_accounts",
            ondelete="SET NULL",
        ),
        UniqueConstraint("txn_id", name="uq_transfer_prompts_txn_id"),
        CheckConstraint(f"status IN ({PROMPT_STATUSES_SQL})", name="status"),
        CheckConstraint("last4 ~ '^[0-9]{4}$'", name="last4"),
        Index("ix_transfer_prompts_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    txn_id: Mapped[uuid.UUID] = mapped_column()
    bank: Mapped[str | None] = mapped_column(String(100))
    last4: Mapped[str | None] = mapped_column(String(4))
    account_id: Mapped[uuid.UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(8), default=PromptStatus.OPEN.value)
    created_at: Mapped[dt.datetime] = _created_at()


class QuestionStatus(enum.StrEnum):
    """Where a card payment question stands (S-36.5)."""

    OPEN = "open"  # waiting for the user: "Did this pay card ••4821?"
    YES = "yes"  # it did: the two rows are a pair
    NO = "no"  # it's a purchase: never paired, never asked again


QUESTION_STATUSES_SQL = ", ".join(f"'{s.value}'" for s in QuestionStatus)


class CardPaymentQuestion(Base):
    """A debit typed as a purchase that may have paid a card or moved money to the user's other
    account (S-36.5, REVIEW.md M4): a credit of the same amount the same or the next day is worded
    so, but nothing on the debit says it. Worked out again by `app.statements.transfers` with the
    pairs; the user's answer (`yes`, `no`) is kept. `kind` is the pair's kind if the answer is yes
    (`card_payment` or `own_transfer`). Deleting either row deletes it."""

    __tablename__ = "card_payment_questions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["debit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_card_payment_questions_debit_txn_id_transactions",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["credit_txn_id", "user_id"],
            ["transactions.id", "transactions.user_id"],
            name="fk_card_payment_questions_credit_txn_id_transactions",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "debit_txn_id", "credit_txn_id", name="uq_card_payment_questions_debit_txn_id"
        ),
        CheckConstraint(f"status IN ({QUESTION_STATUSES_SQL})", name="status"),
        CheckConstraint(f"kind IN ({TRANSFER_KINDS_SQL})", name="kind"),
        Index("ix_card_payment_questions_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    debit_txn_id: Mapped[uuid.UUID] = mapped_column()
    credit_txn_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(8), default=QuestionStatus.OPEN.value)
    created_at: Mapped[dt.datetime] = _created_at()


class StatementCorrection(Base):
    """A user's change to one value of a statement (S-25.3): a total (`closing_balance`) or a
    row's field (`rows.12.amount`). Values are document content: never log them."""

    __tablename__ = "statement_corrections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["statement_id", "user_id"],
            ["statements.id", "statements.user_id"],
            name="fk_statement_corrections_statement_id_statements",
            ondelete="CASCADE",
        ),
        CheckConstraint("field_path <> ''", name="field_path"),
        Index("ix_statement_corrections_statement_id_at", "statement_id", "at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    statement_id: Mapped[uuid.UUID] = mapped_column()
    field_path: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StatementPageRead(Base):
    """One statement page's answer from the AI, kept until the statement is saved (S-34.23), so a
    stage put back on the queue, or "Try again", reads only the pages that failed.

    `request_hash` is the SHA-256 of everything the page call sends (system prompt, schema,
    messages, image bytes): an answer is reused only for the very same request, so a new prompt
    version or a replaced file reads the page again. The answer is document content: never log it.
    """

    __tablename__ = "statement_page_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "user_id"],
            ["documents.id", "documents.user_id"],
            name="fk_statement_page_reads_document_id_documents",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "document_id",
            "page_no",
            "request_hash",
            name="uq_statement_page_reads_document_id_page_no_request_hash",
        ),
        CheckConstraint("page_no >= 1", name="page_no"),
        CheckConstraint("read_from IN ('text', 'image', 'text_then_image')", name="read_from"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = _user_fk()
    document_id: Mapped[uuid.UUID] = mapped_column()
    page_no: Mapped[int] = mapped_column(SmallInteger)
    prompt_version: Mapped[str] = mapped_column(String(64))
    request_hash: Mapped[str] = mapped_column(String(64))
    answer: Mapped[dict[str, Any]] = mapped_column(JSONB)
    repaired: Mapped[bool] = mapped_column(default=False, server_default="false")
    # How the page was read (S-34.24): text, image, or text_then_image. None on older rows: image.
    read_from: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[dt.datetime] = _created_at()

    def __repr__(self) -> str:  # never shows the answer
        return f"StatementPageRead(id={self.id!s}, page_no={self.page_no})"

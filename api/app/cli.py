"""Command-line tasks.

- `python -m app.cli create-admin --email … --name …` creates a real admin. The password is read
  with a hidden prompt (asked twice), never from arguments or the environment.
- `python -m app.cli seed-e2e` creates or refreshes the two fixed end-to-end test accounts
  (`E2E_USERS`). Only these accounts take their password from the environment (`E2E_PASSWORD`),
  so `make e2e` can run without a prompt. Their notifications are reset too: the user gets one
  unread notification (`E2E_NOTIFICATION`), the admin none. The user also gets the invoices in
  `E2E_INVOICES` (S-8.1), from merchant `E2E_MERCHANT`, replacing those of an earlier seed, the
  sorting tests' assets and paged invoices (`E2E_ASSETS`, `E2E_PAGING_*`, S-34.13), and
  one invoice with a wrong total from `E2E_REVIEW_MERCHANT` for the editing test (S-8.2), and
  `E2E_DELETE_INVOICES` and `E2E_QUEUE_DELETE_INVOICES` from `E2E_DELETE_MERCHANT` for the
  delete tests, and `E2E_QUEUE_SAVE_INVOICES` for saving before approving (S-35.6), and per
  Playwright project two invoices, a failed document and an invoice in review for acting on
  several rows at once (`E2E_BULK_*`, S-34.6), and a yearly PDF holding two
  statements (`E2E_YEARLY_FILENAME`, S-34.7), and a statement whose transfers ask which account
  they went to (`E2E_PROMPT_*`, S-34.8), and an order PDF split into four invoices
  (`E2E_SPLIT_FILENAME`, S-34.11), and per Playwright project a photo of two receipts waiting
  for them to be marked (`E2E_RECEIPTS_FILENAME`, S-34.12). The admin gets two
  statements waiting for a password it has saved (`E2E_SAVED_PW_FILENAMES`, S-34.5).
"""

import argparse
import datetime as dt
import getpass
import hashlib
import io
import os
import secrets
import sys
import uuid
from decimal import Decimal
from typing import Any

import pymupdf
from PIL import Image
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.auth.e2e import E2E_ADMIN, E2E_TEMP_EMAIL_PATTERN, E2E_USER
from app.auth.lockout import LoginLockout
from app.auth.passwords import MIN_PASSWORD_LENGTH, hash_password
from app.auth.router import normalize_email
from app.config import get_settings
from app.crypto import encrypt
from app.db import get_sessionmaker, user_session
from app.documents.keys import document_prefix, original_key, page_key
from app.documents.receipt_photos import receipts_photo
from app.documents.receipts import MARK_RECEIPTS
from app.documents.splitting import part_id, part_sha256
from app.flights.sync import TRAVEL_RECORD, sync_flights
from app.loans.detect import detect_loans
from app.models import (
    Account,
    AccountType,
    AuditLog,
    Batch,
    Category,
    Correction,
    Document,
    DocumentPage,
    DocumentPassword,
    DocumentStatus,
    ExcludedReason,
    Flight,
    Invoice,
    LineItem,
    Loan,
    Merchant,
    MerchantSource,
    MergeSignal,
    MergeState,
    MergeSuggestion,
    Notification,
    PromptStatus,
    PurchaseNature,
    SpendStatus,
    Statement,
    Transaction,
    TransferPrompt,
    TxnType,
    TxnTypeSource,
    User,
    UserRole,
    UserStatus,
)
from app.notifications.service import notify
from app.pipeline.preprocess import PASSWORD_PROTECTED
from app.products.recurring import detect_for_user
from app.products.service import match_lines
from app.redis_client import get_redis
from app.storage import Storage, get_storage
from app.validation.rules import Context, validate_invoice

E2E_PASSWORD_ENV = "E2E_PASSWORD"  # noqa: S105 - name of the variable, not a password

# (email, display name, role) of the accounts the Playwright tests sign in with.
E2E_USERS: tuple[tuple[str, str, UserRole], ...] = (
    (E2E_ADMIN, "E2E admin", UserRole.ADMIN),
    (E2E_USER, "E2E user", UserRole.USER),
)
# Accounts the Playwright tests create through the admin screen (`E2E_TEMP_EMAIL_PATTERN`) are
# removed on each seed.
# The one unread notification the E2E user starts with.
E2E_NOTIFICATION = "Welcome to Invoice 360"
# The E2E user's invoices for the invoice list test: (date, category, total, status, invoice_no).
# Each has one line in that top-level category, the name the Invoices list shows (S-35.8).
E2E_MERCHANT = "E2E Corner Shop"
E2E_SEED_FILENAME = "e2e-seed-invoice.jpg"
E2E_INVOICES: tuple[tuple[dt.date, str, Decimal, DocumentStatus, str], ...] = (
    (dt.date(2026, 1, 10), "Groceries", Decimal("42.50"), DocumentStatus.PROCESSED, "E2E-1"),
    (dt.date(2026, 2, 14), "Dining", Decimal("118.00"), DocumentStatus.NEEDS_REVIEW, "E2E-2"),
    (dt.date(2026, 3, 3), "Groceries", Decimal("7.25"), DocumentStatus.PROCESSED, "E2E-3"),
)

# The Recurring test (S-34.16): noon grocery orders this many days before the seed, each with
# tomatoes (two spellings, one product) and diapers, so both are bought often at uneven gaps:
# (days ago, [(description, category, qty, unit, AED)]).
E2E_RECURRING_MERCHANT = "E2E Noon Grocery"
E2E_DIAPERS = "Pampers Diapers Size 4, 9-14 kg, 44 pcs"
E2E_RecurringItem = tuple[str, str, str, str | None, str]
E2E_RECURRING_ORDERS: tuple[tuple[int, tuple[E2E_RecurringItem, ...]], ...] = (
    (
        100,
        (
            ("Tomatoes - 1 kg", "Produce", "1", "kg", "6.00"),
            (E2E_DIAPERS, "Household", "1", None, "89.00"),
        ),
    ),
    (
        95,
        (
            ("Tomato 1kg", "Produce", "2", "kg", "12.00"),
            (E2E_DIAPERS, "Household", "1", None, "89.00"),
        ),
    ),
    (40, (("Tomatoes - 1 kg", "Produce", "1", "kg", "7.00"),)),
    (
        2,
        (
            ("Tomato 1kg", "Produce", "1", "kg", "6.50"),
            (E2E_DIAPERS, "Household", "2", None, "178.00"),
        ),
    ),
)

# The sorting tests (S-34.13): durable items from `E2E_ASSET_MERCHANT` for the Assets filters
# and sort, (item, brand, model, AED price, bought on), and `E2E_PAGING_COUNT` invoices from
# `E2E_PAGING_MERCHANT` of AED 1.00, 2.00, ..., all in 2024 (outside every other test's dates), more
# than one page of the Invoices tab, for sorting across pages.
E2E_ASSET_MERCHANT = "E2E Gadget Shop"
E2E_ASSETS: tuple[tuple[str, str, str, Decimal, dt.date], ...] = (
    ("Laptop", "Apple", "MacBook Air", Decimal("4999.00"), dt.date(2024, 4, 2)),
    ("Television", "Sony", "Bravia", Decimal("2600.00"), dt.date(2024, 4, 10)),
    ("Kettle", "Philips", "HD9350", Decimal("150.00"), dt.date(2024, 4, 20)),
)
E2E_PAGING_MERCHANT = "E2E Paging Shop"
E2E_PAGING_COUNT = 52

# The invoice the editing test fixes: subtotal 100 + tax 5 printed as a total of 150.
# The Accounts tab's statements (S-29.2): a card whose payment is due in `E2E_DUE_IN_DAYS` days
# and a current account with a printed balance. Re-made on every run (deleting a statement's
# document deletes the statement and its rows).
E2E_STATEMENT_FILENAME = "e2e-seed-statement.pdf"
E2E_CARD = ("E2E Card", "9090")
E2E_CURRENT = ("E2E Current", "9191")
E2E_DUE_IN_DAYS = 10
# The transactions test (S-29.3): an own transfer out of the current account per Playwright project,
# so the desktop and phone runs each reclassify their own.
E2E_TRANSFERS = ("E2E TRANSFER DESKTOP", "E2E TRANSFER PHONE")
# The Overview filters test (S-34.4): two accounts with categorised spend in June 2025, a month no
# other test touches: (nickname, last 4, type, [(day, merchant, AED, category)]).
E2E_FILTER_MONTH = (dt.date(2025, 6, 1), dt.date(2025, 6, 30))
E2E_FILTER_ACCOUNTS: tuple[
    tuple[str, str, AccountType, tuple[tuple[dt.date, str, Decimal, str], ...]], ...
] = (
    (
        "E2E Filters Card",
        "9292",
        AccountType.CREDIT_CARD,
        (
            (dt.date(2025, 6, 10), "E2E Filter Grocer", Decimal("80.00"), "Groceries"),
            (dt.date(2025, 6, 12), "E2E Filter Cinema", Decimal("45.00"), "Other"),
        ),
    ),
    (
        "E2E Filters Bank",
        "9393",
        AccountType.CURRENT,
        ((dt.date(2025, 6, 15), "E2E Filter Fuel", Decimal("30.00"), "Fuel and transport"),),
    ),
)
# The Overview's rows open their invoices (S-34.9): per project, a month with two invoices whose
# merchant is unknown (AED 20 and AED 35, numbered `E2E-U-<PROJECT>-<n>`); the test names one.
E2E_BEHIND_MONTHS = {"DESKTOP": dt.date(2025, 3, 1), "PHONE": dt.date(2025, 4, 1)}
E2E_BEHIND_TOTALS = (Decimal("20.00"), Decimal("35.00"))

E2E_REVIEW_MERCHANT = "E2E Review Shop"
E2E_REVIEW_INVOICE = "E2E-R1"
# "Next to fix" (S-34.10), per Playwright project: two invoices in review with a wrong total, the
# first newer, in a month no other test looks at.
E2E_NEXT_MERCHANT = "E2E Next Shop"
E2E_NEXT_INVOICES = (
    ("E2E-NEXT-{project}-1", dt.date(2024, 11, 2)),
    ("E2E-NEXT-{project}-2", dt.date(2024, 11, 1)),
)
# The delete test: one invoice per Playwright project, since the projects may run at the same time.
E2E_DELETE_MERCHANT = "E2E Delete Shop"
E2E_DELETE_INVOICES = ("E2E-D-DESKTOP", "E2E-D-PHONE")
# Deleting from the review queue (S-34.1): one invoice in review per Playwright project, the oldest
# in the queue (desktop first), so a run steps past at most the other run's invoice.
E2E_QUEUE_DELETE_INVOICES = (
    ("E2E-Q-DESKTOP", dt.date(2026, 1, 1)),
    ("E2E-Q-PHONE", dt.date(2026, 1, 2)),
)
# Saving an edit before approving in the review queue (S-35.6): one invoice in review per
# Playwright project, right after the ones above in the queue.
E2E_QUEUE_SAVE_INVOICES = (
    ("E2E-S-DESKTOP", dt.date(2026, 1, 3)),
    ("E2E-S-PHONE", dt.date(2026, 1, 4)),
)
# Acting on several rows of the Invoices tab (S-34.6), per Playwright project: two processed
# invoices and a failed document (its filename matches the same search) to delete together, and an
# invoice in review to approve from the action bar.
E2E_BULK_MERCHANT = "E2E Bulk Shop"
E2E_BULK_PROJECTS = ("DESKTOP", "PHONE")
# Two savings accounts per e2e project that are really one (S-34.18): the test merges "Away" into
# "Keep". One statement each, in months of their own and with no rows, so no figure elsewhere
# changes. (nickname, last 4, statement month)
E2E_MERGE_ACCOUNTS = (
    ("E2E Merge Keep {project}", "61{n}1", (dt.date(2024, 3, 1), dt.date(2024, 3, 31))),
    ("E2E Merge Away {project}", "62{n}2", (dt.date(2024, 4, 1), dt.date(2024, 4, 30))),
)
# Two loans found in a bank statement (S-34.19), for the Loans page: one still being paid and one
# settled. The statement names no account (so the Accounts tab's figures don't change) and its
# rows are dated 2024, left out of spend; the lender is the rows' merchant. (description,
# direction, day, amount)
E2E_LOAN_LENDER = "Mashreq"
E2E_LOAN_ROWS = (
    ("LOAN DISBURSAL LOAN A/C 000055556666", "credit", dt.date(2024, 5, 2), "30000.00"),
    *(
        ("PL EMI LOAN A/C 000055556666", "debit", dt.date(2024, month, 5), "1350.00")
        for month in (6, 7, 8, 9)
    ),
    ("CAR LOAN EMI LN NO 000077778888", "debit", dt.date(2024, 5, 20), "900.00"),
    ("CAR LOAN EMI LN NO 000077778888", "debit", dt.date(2024, 6, 20), "900.00"),
    ("CAR LOAN FORECLOSURE LN NO 000077778888", "debit", dt.date(2024, 7, 20), "4200.00"),
)
# Travel records for the Travel page (S-34.20): an IndiGo itinerary emailed in 2019 for two
# travellers, and a 2024 Emirates boarding pass for one; and (S-34.35) a 2022 train ticket and a
# 2023 bus ticket with no fare, for one. Rows only (no file), named `E2E_TRAVEL_FILENAME`, so the
# next seed removes them and their journeys. (booking reference, passengers, mode, segments as
# (origin, destination, date, flight or train number))
E2E_TRAVEL_FILENAME = "e2e-seed-travel-{n}.png"
E2E_TRAVEL_RECORDS: tuple[
    tuple[str, tuple[str, ...], str, tuple[tuple[str, str, str, str | None], ...]], ...
] = (
    (
        "6EXY9Q",
        ("Asha Example", "Ravi Example"),
        "flight",
        (("BOM", "GOI", "2019-02-03", "6E 345"), ("GOI", "BOM", "2019-02-07", "6E 346")),
    ),
    ("K7QX2M", ("EXAMPLE/ASHA MS",), "flight", (("DXB", "LHR", "2024-05-10", "EK 1"),)),
    ("4512367890", ("ASHA EXAMPLE",), "train", (("NDLS", "JP", "2022-11-04", "12015"),)),
    ("RB77120", ("Asha Example",), "bus", (("Dubai", "Abu Dhabi", "2023-06-18", None),)),
)
# The price typed on one of them (S-34.36): the 2019 flight to Goa for two, so the Travel page has
# a spend, and a cent that only one of the two shares can take. (flight number, AED)
E2E_TRAVEL_PRICE = ("6E345", Decimal("1000.01"))
E2E_BULK_FAILED_FILENAME = "e2e-bulk-{project}-failed.jpg"
# A yearly PDF joining two monthly card statements (S-34.7), in an upload batch of its own, with
# no account (so the Accounts tab's figures don't change): January adds up, February doesn't.
E2E_YEARLY_FILENAME = "e2e-yearly-statement.pdf"
E2E_YEARLY_PARTS = (
    (dt.date(2025, 1, 1), dt.date(2025, 1, 31), "ok"),
    (dt.date(2025, 2, 1), dt.date(2025, 2, 28), "failed"),
)
# An order PDF holding four invoices on four pages, split into one part per page (S-34.11), in an
# upload batch of its own. Rows only: no files, and its parts have no invoices.
E2E_SPLIT_FILENAME = "e2e-split-order.pdf"
E2E_SPLIT_PAGES = 4
# Two photos of one receipt with a "Merge?" suggestion between them (S-36.6): the first's total
# was corrected, so merging asks first. In an upload batch of its own; rows only, no files.
E2E_CORRECTED_FILENAME = "e2e-corrected-{n}.jpg"
# Their merchant: not E2E_MERCHANT, whose invoices the list tests count (S-36.8 found the clash).
E2E_CORRECTED_MERCHANT = "E2E Receipt Kiosk"
# A made-up photo of two receipts on a table, waiting for its receipts to be marked (S-34.12): one
# per Playwright project, as marking them crops it. In an upload batch of its own, with its files.
E2E_RECEIPTS_FILENAME = "e2e-two-receipts-{project}.jpg"
# A current account's statement with a probable own transfer per e2e project whose description
# names no account (S-34.8), and a savings account it can be said to have gone to.
E2E_PROMPT_FILENAME = "e2e-prompt-statement.pdf"
E2E_PROMPT_ROWS = ("OWN ACCOUNT TRANSFER E2E DESKTOP", "OWN ACCOUNT TRANSFER E2E PHONE")
E2E_PROMPT_TARGET = ("E2E Prompt savings", "5501")
# A statement from Gmail stopped at "Password needed" (S-34.2), its Gmail account since
# disconnected with "keep documents": the email's sender and subject are still shown.
E2E_LOCKED_FILENAME = "e2e-locked-statement.pdf"
E2E_LOCKED_EMAIL = {
    "from_name": "E2E Bank eStatements",
    "from_email": "estatements@e2ebank.example",
    "subject": "Your E2E Bank statement is ready",
    "sent_at": "2026-11-12T08:30:00+00:00",
}


# Opening "password needed" documents with a saved password (S-34.5): the admin's own statements,
# one per Playwright project, locked with a password made up for each seed and saved for
# `E2E_SAVED_BANK`, plus a saved password for `E2E_WRONG_BANK` that doesn't open them. Seeded for
# the admin because no other test saves a password for it, which would queue them again.
E2E_SAVED_PW_FILENAMES = ("E2ESavedBank_Statement_desktop.pdf", "E2ESavedBank_Statement_phone.pdf")
E2E_SAVED_BANK = "E2E Saved Bank"
E2E_WRONG_BANK = "E2E Other Bank"


class CliError(Exception):
    """A problem to show the user; exits with status 1."""


def create_admin(db: Session, email: str, name: str, password: str) -> User:
    email = normalize_email(email)
    name = name.strip()
    if "@" not in email:
        raise CliError("EMAIL doesn't look like an email address.")
    if not name:
        raise CliError("NAME can't be empty.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CliError(f"The password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise CliError("A user with this email already exists.")
    user = User(
        email=email,
        display_name=name,
        password_hash=hash_password(password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def remove_e2e_users(db: Session, storage: Storage | None = None) -> int:
    """Delete the end-to-end test accounts (and with them their data, files and audit entries)
    from this database: ones an older `make e2e` left in a real stack (REVIEW H1). Returns how
    many."""
    storage = storage or get_storage()
    ids = select(User.id).where(
        or_(User.email.in_([E2E_ADMIN, E2E_USER]), User.email.like(E2E_TEMP_EMAIL_PATTERN))
    )
    db.execute(
        delete(AuditLog).where(or_(AuditLog.target_user_id.in_(ids), AuditLog.actor_id.in_(ids)))
    )
    deleted = db.scalars(delete(User).where(User.id.in_(ids)).returning(User.id)).all()
    db.commit()
    for user_id in deleted:
        storage.delete_prefix(str(user_id))
    return len(deleted)


def seed_e2e(db: Session, password: str) -> list[User]:
    """Create the E2E_USERS, or reset their password, role, status, notifications, bank
    accounts and saved statement passwords, and remove the users earlier test runs created (with
    their audit entries). Safe to run again."""
    if not get_settings().e2e_stack:
        raise CliError(
            "The end-to-end test accounts are seeded only in the e2e stack. Run make e2e, which "
            "starts one of its own."
        )
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CliError(
            f"{E2E_PASSWORD_ENV} must be set and at least {MIN_PASSWORD_LENGTH} characters."
        )
    temp_ids = select(User.id).where(User.email.like(E2E_TEMP_EMAIL_PATTERN))
    db.execute(
        delete(AuditLog).where(
            or_(AuditLog.target_user_id.in_(temp_ids), AuditLog.actor_id.in_(temp_ids))
        )
    )
    db.execute(delete(User).where(User.email.like(E2E_TEMP_EMAIL_PATTERN)))
    users = []
    for email, name, role in E2E_USERS:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email)
            db.add(user)
        user.display_name = name
        user.role = role
        user.status = UserStatus.ACTIVE
        user.password_hash = hash_password(password)
        user.must_change_password = False
        users.append(user)
    db.commit()
    for user in users:
        # Notifications are user-owned: row-level security needs a session scoped to each user.
        with user_session(user.id) as scoped:
            scoped.execute(delete(Notification).where(Notification.user_id == user.id))
            # Accounts, cards and saved passwords the settings tests added (S-24.1, S-24.2). A
            # statement an earlier run uploaded is kept, no longer naming its account.
            scoped.execute(delete(DocumentPassword).where(DocumentPassword.user_id == user.id))
            scoped.execute(
                delete(Document).where(
                    Document.user_id == user.id,
                    Document.original_filename == E2E_STATEMENT_FILENAME,
                )
            )
            for table in (Transaction, Statement, Document):
                scoped.execute(
                    update(table)
                    .where(table.user_id == user.id, table.account_id.is_not(None))
                    .values(account_id=None)
                )
            scoped.execute(delete(Account).where(Account.user_id == user.id))
            scoped.execute(delete(Loan).where(Loan.user_id == user.id))  # S-34.19, seeded again
            # S-34.20, seeded again: the travel records, and every flight with them.
            scoped.execute(
                delete(Document).where(
                    Document.user_id == user.id,
                    Document.original_filename.like(E2E_TRAVEL_FILENAME.format(n="%")),
                )
            )
            scoped.execute(delete(Flight).where(Flight.user_id == user.id))
            if user.role == UserRole.USER:
                notify(scoped, user.id, E2E_NOTIFICATION, body="Your account is ready.")
                _seed_e2e_invoices(scoped, user.id, _e2e_merchant(db, E2E_MERCHANT))
                _seed_e2e_sorting(
                    scoped,
                    user.id,
                    _e2e_merchant(db, E2E_ASSET_MERCHANT),
                    _e2e_merchant(db, E2E_PAGING_MERCHANT),
                )
                _seed_e2e_recurring(scoped, user.id, _e2e_merchant(db, E2E_RECURRING_MERCHANT))
                _seed_e2e_delete_invoices(scoped, user.id, _e2e_merchant(db, E2E_DELETE_MERCHANT))
                _seed_e2e_bulk(scoped, user.id, _e2e_merchant(db, E2E_BULK_MERCHANT))
                _seed_e2e_review_invoice(scoped, user.id, _e2e_merchant(db, E2E_REVIEW_MERCHANT))
                next_shop = _e2e_merchant(db, E2E_NEXT_MERCHANT)
                for project in E2E_BULK_PROJECTS:
                    for number, date in E2E_NEXT_INVOICES:
                        _seed_e2e_review_invoice(
                            scoped, user.id, next_shop, number.format(project=project), date
                        )
                _seed_e2e_statements(scoped, user.id)
                _seed_e2e_filter_statements(scoped, user.id)
                _seed_e2e_merge_accounts(scoped, user.id)
                _seed_e2e_loans(scoped, user.id)
                _seed_e2e_travel(scoped, user.id)
                _seed_e2e_unknown_merchants(scoped, user.id)
                _seed_e2e_locked_statement(scoped, user.id)
                _seed_e2e_yearly_statement(scoped, user.id)
                _seed_e2e_transfer_prompts(scoped, user.id)
                _seed_e2e_split_order(scoped, user.id)
                _seed_e2e_corrected_merge(
                    scoped, user.id, _e2e_merchant(db, E2E_CORRECTED_MERCHANT)
                )
                _seed_e2e_receipts_to_mark(scoped, user.id)
            else:
                # The admin's own review queue (S-8.3): one invoice, approved by the e2e test.
                _delete_e2e_seed(scoped, user.id)
                _seed_e2e_review_invoice(scoped, user.id, _e2e_merchant(db, E2E_REVIEW_MERCHANT))
                _seed_e2e_saved_password_statements(scoped, user.id)
            scoped.commit()
    return users


def _seed_e2e_statements(db: Session, user_id: uuid.UUID) -> None:
    """A card statement printing a payment due date, and a current account's statement with a
    salary, its balance and an own transfer per e2e project (S-29.3). Rows only: the documents
    have no file."""
    today = dt.datetime.now(dt.UTC).date()
    start, end = today - dt.timedelta(days=45), today - dt.timedelta(days=15)
    for (nickname, last4), account_type, statement_type in (
        (E2E_CARD, AccountType.CREDIT_CARD, "credit_card"),
        (E2E_CURRENT, AccountType.CURRENT, "bank_account"),
    ):
        account = Account(
            user_id=user_id,
            bank="Emirates NBD",
            country="AE",
            type=account_type.value,
            last4=last4,
            currency="AED",
            nickname=nickname,
        )
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_STATEMENT_FILENAME,
            mime="application/pdf",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:statement:{last4}".encode()).hexdigest(),
            status=DocumentStatus.PROCESSED,
            doc_kind="card_statement"
            if account_type == AccountType.CREDIT_CARD
            else "bank_statement",
            page_count=1,
        )
        db.add_all([account, document])
        db.flush()
        statement = Statement(
            user_id=user_id,
            document_id=document.id,
            account_id=account.id,
            account_type=statement_type,
            currency="AED",
            period_start=start,
            period_end=end,
            page_count=1,
        )
        if account_type == AccountType.CREDIT_CARD:
            statement.statement_date = end
            statement.due_date = today + dt.timedelta(days=E2E_DUE_IN_DAYS)
            statement.total_due = Decimal("1250.00")
            statement.minimum_due = Decimal("100.00")
            statement.credit_limit = Decimal("20000.00")
            row = dict(
                amount=Decimal("1250.00"),
                direction="debit",
                txn_type="purchase",
                spend_status="spend",
                description_raw="E2E ELECTRONICS DUBAI AE",
                merchant="E2E Electronics",
            )
        else:
            statement.opening_balance = Decimal("5000.00")
            statement.closing_balance = Decimal("13000.00")
            row = dict(
                amount=Decimal("8000.00"),
                direction="credit",
                txn_type="salary",
                spend_status="income",
                description_raw="SALARY CREDIT",
                balance_after=Decimal("13000.00"),
            )
        rows: list[dict[str, Any]] = [row]
        if account_type != AccountType.CREDIT_CARD:
            rows += [
                dict(
                    amount=Decimal("600.00"),
                    direction="debit",
                    txn_type="own_transfer",
                    spend_status="excluded",
                    excluded_reason="own_transfer",
                    description_raw=description,
                    # Typed by the user, as the test leaves it: a rule-typed own transfer with no
                    # other side is only a probable one (S-27.3) once the pairing runs again.
                    txn_type_source="user",
                )
                for description in E2E_TRANSFERS
            ]
        db.add(statement)
        db.flush()
        for row_no, values in enumerate(rows, start=1):
            db.add(
                Transaction(
                    user_id=user_id,
                    statement_id=statement.id,
                    account_id=account.id,
                    row_no=row_no,
                    page_no=1,
                    amount_page_no=1,
                    txn_date=start + dt.timedelta(days=5),
                    currency="AED",
                    fx_rate=Decimal(1),
                    amount_aed=values["amount"],
                    **({"txn_type_source": "rule"} | values),
                )
            )


def _seed_e2e_filter_statements(db: Session, user_id: uuid.UUID) -> None:
    """The Overview filters test's accounts and statement rows (`E2E_FILTER_ACCOUNTS`). Rows
    only: the documents have no file, and carry `E2E_STATEMENT_FILENAME`, so the next seed
    removes them."""
    start, end = E2E_FILTER_MONTH
    for nickname, last4, account_type, rows in E2E_FILTER_ACCOUNTS:
        card = account_type == AccountType.CREDIT_CARD
        account = Account(
            user_id=user_id,
            bank="Emirates NBD",
            country="AE",
            type=account_type.value,
            last4=last4,
            currency="AED",
            nickname=nickname,
        )
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_STATEMENT_FILENAME,
            mime="application/pdf",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:statement:{last4}".encode()).hexdigest(),
            status=DocumentStatus.PROCESSED,
            doc_kind="card_statement" if card else "bank_statement",
            page_count=1,
        )
        db.add_all([account, document])
        db.flush()
        statement = Statement(
            user_id=user_id,
            document_id=document.id,
            account_id=account.id,
            account_type="credit_card" if card else "bank_account",
            currency="AED",
            period_start=start,
            period_end=end,
            page_count=1,
        )
        db.add(statement)
        db.flush()
        for row_no, (day, merchant, amount, category) in enumerate(rows, start=1):
            category_id = db.scalar(select(Category.id).where(Category.name == category))
            if category_id is None:
                raise CliError(f'The category "{category}" is missing. Run the migrations first.')
            db.add(
                Transaction(
                    user_id=user_id,
                    statement_id=statement.id,
                    account_id=account.id,
                    row_no=row_no,
                    page_no=1,
                    amount_page_no=1,
                    txn_date=day,
                    currency="AED",
                    fx_rate=Decimal(1),
                    amount=amount,
                    amount_aed=amount,
                    direction="debit",
                    txn_type="purchase",
                    txn_type_source="rule",
                    spend_status="spend",
                    description_raw=merchant.upper(),
                    merchant=merchant,
                    category_id=category_id,
                )
            )


def _seed_e2e_merge_accounts(db: Session, user_id: uuid.UUID) -> None:
    """The merge test's accounts (`E2E_MERGE_ACCOUNTS`), per project. Statements without rows; the
    documents have no file and carry `E2E_STATEMENT_FILENAME`, so the next seed removes them."""
    for n, project in enumerate(E2E_BULK_PROJECTS):
        for nickname, last4, (start, end) in E2E_MERGE_ACCOUNTS:
            digits = last4.format(n=n)
            account = Account(
                user_id=user_id,
                bank="ADCB",
                country="AE",
                type=AccountType.SAVINGS.value,
                last4=digits,
                currency="AED",
                nickname=nickname.format(project=project),
            )
            db.add(account)
            db.flush()
            document = Document(
                user_id=user_id,
                source_channel="upload",
                original_filename=E2E_STATEMENT_FILENAME,
                mime="application/pdf",
                size_bytes=1,
                sha256=hashlib.sha256(f"{user_id}:merge:{digits}".encode()).hexdigest(),
                status=DocumentStatus.PROCESSED,
                doc_kind="bank_statement",
                page_count=1,
                account_id=account.id,
            )
            db.add(document)
            db.flush()
            db.add(
                Statement(
                    user_id=user_id,
                    document_id=document.id,
                    account_id=account.id,
                    account_type="bank_account",
                    currency="AED",
                    period_start=start,
                    period_end=end,
                    page_count=1,
                )
            )
    db.flush()


def _seed_e2e_loans(db: Session, user_id: uuid.UUID) -> None:
    """The Loans page's two loans (`E2E_LOAN_ROWS`), found by `app.loans.detect` as a real
    statement's would be. Rows only: the document has no file and carries
    `E2E_STATEMENT_FILENAME`, so the next seed removes it (and the loans with it)."""
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename=E2E_STATEMENT_FILENAME,
        mime="application/pdf",
        size_bytes=1,
        sha256=hashlib.sha256(f"{user_id}:loans".encode()).hexdigest(),
        status=DocumentStatus.PROCESSED,
        doc_kind="bank_statement",
        page_count=1,
    )
    db.add(document)
    db.flush()
    statement = Statement(
        user_id=user_id,
        document_id=document.id,
        account_type="bank_account",
        currency="AED",
        period_start=dt.date(2024, 5, 1),
        period_end=dt.date(2024, 9, 30),
        page_count=1,
    )
    db.add(statement)
    db.flush()
    for row_no, (description, direction, day, amount) in enumerate(E2E_LOAN_ROWS, start=1):
        disbursal = direction == "credit"
        db.add(
            Transaction(
                user_id=user_id,
                statement_id=statement.id,
                row_no=row_no,
                page_no=1,
                amount_page_no=1,
                txn_date=day,
                description_raw=description,
                amount=Decimal(amount),
                direction=direction,
                currency="AED",
                fx_rate=Decimal(1),
                amount_aed=Decimal(amount),
                merchant=E2E_LOAN_LENDER,
                merchant_source=MerchantSource.RULE.value,
                txn_type=(TxnType.LOAN_DISBURSAL if disbursal else TxnType.LOAN_PAYMENT).value,
                txn_type_source=TxnTypeSource.RULE.value,
                spend_status=SpendStatus.EXCLUDED.value,
                excluded_reason=ExcludedReason.LOAN.value,
            )
        )
    db.flush()
    detect_loans(db, user_id)


def _seed_e2e_travel(db: Session, user_id: uuid.UUID) -> None:
    """The Travel page's journeys (`E2E_TRAVEL_RECORDS`), from travel records read as a real
    boarding pass, itinerary or train ticket would be, then synced (`app.flights.sync`)."""
    for n, (reference, passengers, mode, legs) in enumerate(E2E_TRAVEL_RECORDS, start=1):
        data = {
            "booking_reference": reference,
            "supplier_references": None,
            "passengers": list(passengers),
            "segments": [
                {
                    "mode": mode,
                    "origin": origin,
                    "destination": destination,
                    "departure_date": day,
                    "departure_time": None,
                    "arrival_date": None,
                    "airline": None,
                    "flight_number": number,
                    "cabin": None,
                    "pnr": None,
                }
                for origin, destination, day, number in legs
            ],
        }
        db.add(
            Document(
                user_id=user_id,
                source_channel="upload",
                original_filename=E2E_TRAVEL_FILENAME.format(n=n),
                mime="image/png",
                size_bytes=1,
                sha256=hashlib.sha256(f"{user_id}:travel:{n}".encode()).hexdigest(),
                status=DocumentStatus.PROCESSED,
                doc_kind=TRAVEL_RECORD,
                page_count=1,
                extraction={"data": data, "prompt_version": "travel_record/v2", "repaired": False},
            )
        )
    db.flush()
    sync_flights(db, user_id)
    number, price = E2E_TRAVEL_PRICE
    priced = db.scalars(
        select(Flight).where(Flight.user_id == user_id, Flight.flight_number == number)
    ).one()
    priced.amount, priced.currency = price, "AED"
    priced.fx_rate, priced.amount_aed = Decimal("1"), price
    priced.user_edited = True  # as a price the user typed: sync keeps it


def _seed_e2e_locked_statement(db: Session, user_id: uuid.UUID) -> None:
    """Replace the Gmail statement waiting for its password (S-34.2), in a Gmail batch of its own.
    A row only: it has no file."""
    db.execute(
        delete(Batch).where(
            Batch.user_id == user_id,
            Batch.id.in_(
                select(Document.batch_id).where(
                    Document.user_id == user_id,
                    Document.original_filename == E2E_LOCKED_FILENAME,
                )
            ),
        )
    )
    batch = Batch(user_id=user_id, source_channel="gmail")
    db.add(batch)
    db.flush()
    db.add(
        Document(
            user_id=user_id,
            batch_id=batch.id,
            source_channel="gmail",
            original_filename=E2E_LOCKED_FILENAME,
            mime="application/pdf",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:locked".encode()).hexdigest(),
            status=DocumentStatus.PASSWORD_NEEDED,
            rejection_reason=PASSWORD_PROTECTED,
            source_email=E2E_LOCKED_EMAIL,
        )
    )


def _seed_e2e_yearly_statement(db: Session, user_id: uuid.UUID) -> None:
    """Replace the yearly PDF of two statements (S-34.7), in an upload batch of its own. Rows
    only: it has no file and no transactions."""
    db.execute(
        delete(Batch).where(
            Batch.user_id == user_id,
            Batch.id.in_(
                select(Document.batch_id).where(
                    Document.user_id == user_id,
                    Document.original_filename == E2E_YEARLY_FILENAME,
                )
            ),
        )
    )
    db.execute(
        delete(Document).where(
            Document.user_id == user_id, Document.original_filename == E2E_YEARLY_FILENAME
        )
    )
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    document = Document(
        user_id=user_id,
        batch_id=batch.id,
        source_channel="upload",
        original_filename=E2E_YEARLY_FILENAME,
        mime="application/pdf",
        size_bytes=1,
        sha256=hashlib.sha256(f"{user_id}:yearly".encode()).hexdigest(),
        status=DocumentStatus.NEEDS_REVIEW,
        doc_kind="card_statement",
        page_count=2,
    )
    db.add(document)
    db.flush()
    for part_no, (start, end, check) in enumerate(E2E_YEARLY_PARTS, start=1):
        db.add(
            Statement(
                user_id=user_id,
                document_id=document.id,
                part_no=part_no,
                account_type="credit_card",
                currency="AED",
                period_start=start,
                period_end=end,
                page_count=1,
                pages=[{"page_no": part_no, "rows": 0, "check": "none"}],
                check_status=check,
            )
        )


def _seed_e2e_split_order(db: Session, user_id: uuid.UUID) -> None:
    """Replace the order PDF split into one part per page (S-34.11), in an upload batch of its
    own. Deleting the original deletes its parts."""
    db.execute(
        delete(Batch).where(
            Batch.user_id == user_id,
            Batch.id.in_(
                select(Document.batch_id).where(
                    Document.user_id == user_id,
                    Document.original_filename == E2E_SPLIT_FILENAME,
                )
            ),
        )
    )
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    original = Document(
        user_id=user_id,
        batch_id=batch.id,
        source_channel="upload",
        original_filename=E2E_SPLIT_FILENAME,
        mime="application/pdf",
        size_bytes=1,
        sha256=hashlib.sha256(f"{user_id}:split".encode()).hexdigest(),
        status=DocumentStatus.SPLIT,
        doc_kind="tax_invoice",
        page_count=E2E_SPLIT_PAGES,
    )
    db.add(original)
    db.flush()
    for page in range(1, E2E_SPLIT_PAGES + 1):
        db.add(
            Document(
                id=part_id(original.id, page),
                user_id=user_id,
                batch_id=batch.id,
                source_channel="upload",
                original_filename=E2E_SPLIT_FILENAME,
                mime="application/pdf",
                size_bytes=0,
                sha256=part_sha256(original, (page, page)),
                status=DocumentStatus.PROCESSED,
                doc_kind="tax_invoice",
                page_count=1,
                split_from=original.id,
                split_first_page=page,
                split_last_page=page,
            )
        )
    db.flush()


def _seed_e2e_corrected_merge(db: Session, user_id: uuid.UUID, merchant: Merchant) -> None:
    """Replace the batch of two processed photos of one receipt with a "Merge?" suggestion, the
    first with a corrected total (S-36.6)."""
    names = [E2E_CORRECTED_FILENAME.format(n=n) for n in (1, 2)]
    old = select(Document.batch_id).where(
        Document.user_id == user_id, Document.original_filename.in_(names)
    )
    db.execute(delete(Batch).where(Batch.user_id == user_id, Batch.id.in_(old)))
    db.execute(
        delete(Document).where(Document.user_id == user_id, Document.original_filename.in_(names))
    )
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    documents = []
    for n, name in enumerate(names, start=1):
        document = Document(
            user_id=user_id,
            batch_id=batch.id,
            source_channel="upload",
            original_filename=name,
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:corrected:{n}".encode()).hexdigest(),
            status=DocumentStatus.PROCESSED,
            doc_kind="receipt",
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant.id,
            doc_kind="receipt",
            invoice_no="E2E-C1" if n == 1 else None,
            date=dt.date(2026, 5, 1),
            country="AE",
            currency="AED",
            grand_total=Decimal("105.00") if n == 1 else None,
            fx_rate=Decimal(1) if n == 1 else None,
            grand_total_aed=Decimal("105.00") if n == 1 else None,
            review_status="reviewed" if n == 1 else "unreviewed",
            extras={"category": "grocery"},
        )
        db.add(invoice)
        db.flush()
        if n == 1:
            db.add(
                Correction(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    field_path="grand_total",
                    old_value="150.00",
                    new_value="105.00",
                )
            )
        documents.append(document)
    db.add(
        MergeSuggestion(
            user_id=user_id,
            batch_id=batch.id,
            first_id=documents[0].id,
            second_id=documents[1].id,
            signal=MergeSignal.WEAK.value,
            state=MergeState.SUGGESTED.value,
        )
    )
    db.flush()


def _seed_e2e_receipts_to_mark(
    db: Session, user_id: uuid.UUID, storage: Storage | None = None
) -> None:
    """Replace the photos of two receipts waiting to be marked (S-34.12), with their files. Their
    crops from an earlier run go with them."""
    storage = storage or get_storage()
    names = [E2E_RECEIPTS_FILENAME.format(project=p.lower()) for p in E2E_BULK_PROJECTS]
    old = db.scalars(
        select(Document).where(
            Document.user_id == user_id,
            Document.original_filename.in_(names),
            Document.split_from.is_(None),
        )
    ).all()
    crops = db.scalars(
        select(Document.id).where(Document.split_from.in_([d.id for d in old]))
    ).all()
    for document_id in [*(d.id for d in old), *crops]:
        storage.delete_prefix(document_prefix(user_id, document_id))
    db.execute(
        delete(Batch).where(Batch.id.in_({d.batch_id for d in old if d.batch_id is not None}))
    )
    db.execute(delete(Document).where(Document.id.in_([d.id for d in old])))
    data = receipts_photo(2)
    width, height = Image.open(io.BytesIO(data)).size
    for name in names:
        batch = Batch(user_id=user_id, source_channel="upload")
        db.add(batch)
        db.flush()
        document_id = uuid.uuid4()
        key = original_key(user_id, document_id, "jpg")
        storage.save(key, io.BytesIO(data))
        page = page_key(user_id, document_id, 1, "jpg")
        storage.save(page, io.BytesIO(data))
        db.add(
            Document(
                id=document_id,
                user_id=user_id,
                batch_id=batch.id,
                source_channel="upload",
                original_filename=name,
                original_key=key,
                mime="image/jpeg",
                size_bytes=len(data),
                sha256=hashlib.sha256(f"{document_id}".encode()).hexdigest(),
                status=DocumentStatus.NEEDS_REVIEW,
                doc_kind="receipt",
                page_count=1,
                rejection_reason=MARK_RECEIPTS,
                receipt_boxes=[],
            )
        )
        db.flush()
        db.add(
            DocumentPage(
                user_id=user_id,
                document_id=document_id,
                page_no=1,
                file_key=page,
                source_key=key,
                mime="image/jpeg",
                width=width,
                height=height,
                source_kind="photo",
            )
        )
    db.flush()


def _seed_e2e_transfer_prompts(db: Session, user_id: uuid.UUID) -> None:
    """Replace the statement whose transfers ask which account they went to (S-34.8), in an
    upload batch of its own. Rows only: it has no file. Its prompts are stored as the pairing
    leaves them, and the next pairing keeps them: the rows stay probable own transfers."""
    db.execute(
        delete(Batch).where(
            Batch.user_id == user_id,
            Batch.id.in_(
                select(Document.batch_id).where(
                    Document.user_id == user_id,
                    Document.original_filename == E2E_PROMPT_FILENAME,
                )
            ),
        )
    )
    db.execute(
        delete(Document).where(
            Document.user_id == user_id, Document.original_filename == E2E_PROMPT_FILENAME
        )
    )
    today = dt.datetime.now(dt.UTC).date()
    start, end = today - dt.timedelta(days=75), today - dt.timedelta(days=46)
    current = Account(
        user_id=user_id,
        bank="Emirates NBD",
        country="AE",
        type=AccountType.CURRENT,
        last4="5500",
        currency="AED",
        nickname="E2E Prompt current",
    )
    nickname, last4 = E2E_PROMPT_TARGET
    target = Account(
        user_id=user_id,
        bank="Emirates NBD",
        country="AE",
        type=AccountType.SAVINGS,
        last4=last4,
        currency="AED",
        nickname=nickname,
    )
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add_all([current, target, batch])
    db.flush()
    document = Document(
        user_id=user_id,
        batch_id=batch.id,
        source_channel="upload",
        original_filename=E2E_PROMPT_FILENAME,
        mime="application/pdf",
        size_bytes=1,
        sha256=hashlib.sha256(f"{user_id}:prompts".encode()).hexdigest(),
        status=DocumentStatus.PROCESSED,
        doc_kind="bank_statement",
        account_id=current.id,
        page_count=1,
    )
    db.add(document)
    db.flush()
    statement = Statement(
        user_id=user_id,
        document_id=document.id,
        account_id=current.id,
        account_type="bank_account",
        currency="AED",
        period_start=start,
        period_end=end,
        page_count=1,
        pages=[{"page_no": 1, "rows": len(E2E_PROMPT_ROWS), "check": "none"}],
    )
    db.add(statement)
    db.flush()
    for row_no, description in enumerate(E2E_PROMPT_ROWS, start=1):
        row = Transaction(
            user_id=user_id,
            statement_id=statement.id,
            account_id=current.id,
            row_no=row_no,
            page_no=1,
            amount_page_no=1,
            txn_date=start + dt.timedelta(days=row_no),
            currency="AED",
            fx_rate=Decimal(1),
            amount=Decimal("2500.00"),
            amount_aed=Decimal("2500.00"),
            direction="debit",
            txn_type="own_transfer",
            txn_type_source="rule",
            spend_status="excluded",
            excluded_reason="probable_own_transfer",
            description_raw=description,
        )
        db.add(row)
        db.flush()
        db.add(TransferPrompt(user_id=user_id, txn_id=row.id, status=PromptStatus.OPEN))


def _locked_pdf(password: str) -> bytes:
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 100), "E2E Saved Bank statement", fontsize=14)
    page.insert_text((72, 124), "Total AED 40.95", fontsize=14)
    out = io.BytesIO()
    aes_256: int = pymupdf.PDF_ENCRYPT_AES_256  # type: ignore[attr-defined]  # set at import time
    pdf.save(out, encryption=aes_256, user_pw=password, owner_pw=password + "!")
    pdf.close()
    return out.getvalue()


def _seed_e2e_saved_password_statements(
    db: Session, user_id: uuid.UUID, storage: Storage | None = None
) -> None:
    """Replace the statements waiting for a saved password (S-34.5), with their files. The saved
    passwords were deleted by `seed_e2e` just before."""
    storage = storage or get_storage()
    old = db.scalars(
        select(Document).where(
            Document.user_id == user_id, Document.original_filename.in_(E2E_SAVED_PW_FILENAMES)
        )
    ).all()
    for document in old:
        storage.delete_prefix(document_prefix(user_id, document.id))
    db.execute(
        delete(Batch).where(Batch.id.in_({d.batch_id for d in old if d.batch_id is not None}))
    )
    db.execute(delete(Document).where(Document.id.in_([d.id for d in old])))
    password = secrets.token_hex(8)
    for bank, saved in ((E2E_SAVED_BANK, password), (E2E_WRONG_BANK, secrets.token_hex(8))):
        db.add(
            DocumentPassword(
                user_id=user_id,
                bank=bank,
                encrypted_password=encrypt(saved),
                hint="Made up for this test run",
                ask_every_time=False,
            )
        )
    data = _locked_pdf(password)
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    for filename in E2E_SAVED_PW_FILENAMES:
        document_id = uuid.uuid4()
        key = original_key(user_id, document_id, "pdf")
        storage.save(key, io.BytesIO(data))
        db.add(
            Document(
                id=document_id,
                user_id=user_id,
                batch_id=batch.id,
                source_channel="upload",
                original_filename=filename,
                original_key=key,
                mime="application/pdf",
                size_bytes=len(data),
                sha256=hashlib.sha256(f"{document_id}".encode()).hexdigest(),
                status=DocumentStatus.PASSWORD_NEEDED,
                rejection_reason=PASSWORD_PROTECTED,
            )
        )
    db.flush()


def _e2e_merchant(db: Session, name: str) -> Merchant:
    merchant = db.scalar(
        select(Merchant).where(Merchant.normalised_name == name.lower(), Merchant.country == "AE")
    )
    if merchant is None:
        merchant = Merchant(name=name, normalised_name=name.lower(), country="AE")
        db.add(merchant)
        db.commit()
    return merchant


def _delete_e2e_seed(db: Session, user_id: uuid.UUID) -> None:
    db.execute(
        delete(Document).where(
            Document.user_id == user_id, Document.original_filename == E2E_SEED_FILENAME
        )
    )


def _seed_e2e_invoices(db: Session, user_id: uuid.UUID, merchant: Merchant) -> None:
    """Replace the user's seeded invoices (their documents carry `E2E_SEED_FILENAME`; deleting
    a document deletes its invoice). The documents have no file: they exist only as rows."""
    _delete_e2e_seed(db, user_id)
    categories = {
        name: id_
        for name, id_ in db.execute(
            select(Category.name, Category.id).where(Category.parent_id.is_(None))
        )
    }
    for date, category, total, status, invoice_no in E2E_INVOICES:
        if category not in categories:
            raise CliError(f'The category "{category}" is missing. Run the migrations first.')
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_SEED_FILENAME,
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:{invoice_no}".encode()).hexdigest(),
            status=status,
            doc_kind="receipt",
        )
        db.add(document)
        db.flush()
        db.add(
            Invoice(
                user_id=user_id,
                document_id=document.id,
                merchant_id=merchant.id,
                doc_kind="receipt",
                invoice_no=invoice_no,
                date=date,
                country="AE",
                currency="AED",
                grand_total=total,
                fx_rate=Decimal(1),  # as the save stage stores an AED total (S-12.2)
                grand_total_aed=total,
                extras={"category": category.lower()},
            )
        )
        db.flush()
        invoice_id = db.scalar(select(Invoice.id).where(Invoice.document_id == document.id))
        db.add(
            LineItem(
                user_id=user_id,
                invoice_id=invoice_id,
                line_no=1,
                description_raw=f"{category} {invoice_no}",
                qty=Decimal(1),
                line_total=total,
                category_id=categories[category],
            )
        )


def _seed_e2e_sorting(db: Session, user_id: uuid.UUID, gadgets: Merchant, paging: Merchant) -> None:
    """The sorting tests' assets and paged invoices (S-34.13). Their documents carry
    `E2E_SEED_FILENAME`, so `_seed_e2e_invoices` removed the earlier ones."""
    seeds: list[tuple[str, Merchant, dt.date, Decimal, tuple[str, str, str] | None]] = [
        (f"E2E-A{n}", gadgets, on, price, (item, brand, model))
        for n, (item, brand, model, price, on) in enumerate(E2E_ASSETS, start=1)
    ] + [
        (f"E2E-P{n}", paging, dt.date(2024, 1, 1) + dt.timedelta(days=n), Decimal(n), None)
        for n in range(1, E2E_PAGING_COUNT + 1)
    ]
    for invoice_no, merchant, on, total, item in seeds:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_SEED_FILENAME,
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:{invoice_no}".encode()).hexdigest(),
            status=DocumentStatus.PROCESSED,
            doc_kind="receipt",
            # Uploaded long ago: the Upload tab lists the 50 newest documents, which the other
            # tests' seeded uploads must stay among.
            created_at=dt.datetime.combine(on, dt.time(9), tzinfo=dt.UTC),
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant.id,
            doc_kind="receipt",
            invoice_no=invoice_no,
            date=on,
            country="AE",
            currency="AED",
            grand_total=total,
            fx_rate=Decimal(1),
            grand_total_aed=total,
        )
        db.add(invoice)
        db.flush()
        if item is not None:
            name, brand, model = item
            db.add(
                LineItem(
                    user_id=user_id,
                    invoice_id=invoice.id,
                    line_no=1,
                    description_raw=name,
                    line_total=total,
                    purchase_nature=PurchaseNature.DURABLE.value,
                    extras={"brand": brand, "model": model},
                )
            )


def _seed_e2e_recurring(db: Session, user_id: uuid.UUID, merchant: Merchant) -> None:
    """The Recurring test's noon orders (S-34.16), dated back from today, matched to products
    and worked out as bought often. Their documents carry `E2E_SEED_FILENAME`, so
    `_seed_e2e_invoices` removed the earlier ones."""
    today = dt.datetime.now(dt.UTC).date()
    categories = {name: id_ for name, id_ in db.execute(select(Category.name, Category.id))}
    lines: list[LineItem] = []
    for n, (days_ago, items) in enumerate(E2E_RECURRING_ORDERS, start=1):
        total = sum((Decimal(item[4]) for item in items), Decimal(0))
        on = today - dt.timedelta(days=days_ago)
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_SEED_FILENAME,
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:E2E-NOON-{n}".encode()).hexdigest(),
            status=DocumentStatus.PROCESSED,
            doc_kind="receipt",
            created_at=dt.datetime.combine(on, dt.time(9), tzinfo=dt.UTC),
        )
        db.add(document)
        db.flush()
        invoice = Invoice(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant.id,
            doc_kind="receipt",
            invoice_no=f"E2E-NOON-{n}",
            date=on,
            country="AE",
            currency="AED",
            grand_total=total,
            fx_rate=Decimal(1),
            grand_total_aed=total,
        )
        db.add(invoice)
        db.flush()
        for line_no, (description, category, qty, unit, line_total) in enumerate(items, start=1):
            if category not in categories:
                raise CliError(f'The category "{category}" is missing. Run the migrations first.')
            line = LineItem(
                user_id=user_id,
                invoice_id=invoice.id,
                line_no=line_no,
                description_raw=description,
                qty=Decimal(qty),
                unit=unit,
                line_total=Decimal(line_total),
                category_id=categories[category],
                purchase_nature=PurchaseNature.CONSUMABLE.value,
            )
            db.add(line)
            lines.append(line)
    db.flush()
    match_lines(db, user_id, lines, use_ai=False)
    detect_for_user(db, user_id, today)


def _seed_e2e_delete_invoices(db: Session, user_id: uuid.UUID, merchant: Merchant) -> None:
    """One processed invoice per Playwright project for the delete test, and one in review per
    project for deleting from the review queue (S-34.1), and one in review per project for saving an
    edit before approving (S-35.6). Their documents carry
    `E2E_SEED_FILENAME`, so `_seed_e2e_invoices` removed the earlier ones."""
    seeds = [(n, dt.date(2026, 5, 5), DocumentStatus.PROCESSED) for n in E2E_DELETE_INVOICES] + [
        (n, date, DocumentStatus.NEEDS_REVIEW)
        for n, date in (*E2E_QUEUE_DELETE_INVOICES, *E2E_QUEUE_SAVE_INVOICES)
    ]
    for invoice_no, date, status in seeds:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename=E2E_SEED_FILENAME,
            mime="image/jpeg",
            size_bytes=1,
            sha256=hashlib.sha256(f"{user_id}:{invoice_no}".encode()).hexdigest(),
            status=status,
            doc_kind="receipt",
        )
        db.add(document)
        db.flush()
        db.add(
            Invoice(
                user_id=user_id,
                document_id=document.id,
                merchant_id=merchant.id,
                doc_kind="receipt",
                invoice_no=invoice_no,
                date=date,
                country="AE",
                currency="AED",
                grand_total=Decimal("64.00"),
                fx_rate=Decimal(1),
                grand_total_aed=Decimal("64.00"),
                extras={"category": "grocery"},
            )
        )


def _seed_e2e_bulk(db: Session, user_id: uuid.UUID, merchant: Merchant) -> None:
    """Per Playwright project: invoices E2E-BULK-<P>-1 and -2 (processed), a failed document
    named `E2E_BULK_FAILED_FILENAME`, and E2E-BULK-APPROVE-<P> in review (S-34.6). The invoices'
    documents carry `E2E_SEED_FILENAME`, so `_seed_e2e_invoices` removed the earlier ones; the
    failed documents are replaced here."""
    failed_names = [E2E_BULK_FAILED_FILENAME.format(project=p.lower()) for p in E2E_BULK_PROJECTS]
    db.execute(
        delete(Document).where(
            Document.user_id == user_id, Document.original_filename.in_(failed_names)
        )
    )
    for project, failed_name in zip(E2E_BULK_PROJECTS, failed_names, strict=True):
        db.add(
            Document(
                user_id=user_id,
                source_channel="upload",
                original_filename=failed_name,
                mime="image/jpeg",
                size_bytes=1,
                sha256=hashlib.sha256(f"{user_id}:{failed_name}".encode()).hexdigest(),
                status=DocumentStatus.FAILED,
            )
        )
        seeds = [(f"E2E-BULK-{project}-{n}", DocumentStatus.PROCESSED) for n in (1, 2)] + [
            (f"E2E-BULK-APPROVE-{project}", DocumentStatus.NEEDS_REVIEW)
        ]
        for invoice_no, status in seeds:
            document = Document(
                user_id=user_id,
                source_channel="upload",
                original_filename=E2E_SEED_FILENAME,
                mime="image/jpeg",
                size_bytes=1,
                sha256=hashlib.sha256(f"{user_id}:{invoice_no}".encode()).hexdigest(),
                status=status,
                doc_kind="receipt",
            )
            db.add(document)
            db.flush()
            db.add(
                Invoice(
                    user_id=user_id,
                    document_id=document.id,
                    merchant_id=merchant.id,
                    doc_kind="receipt",
                    invoice_no=invoice_no,
                    date=dt.date(2026, 5, 6),
                    country="AE",
                    currency="AED",
                    grand_total=Decimal("12.00"),
                    fx_rate=Decimal(1),
                    grand_total_aed=Decimal("12.00"),
                    extras={"category": "grocery"},
                )
            )


def _seed_e2e_unknown_merchants(db: Session, user_id: uuid.UUID) -> None:
    """The invoices with no merchant the Overview test opens (`E2E_BEHIND_MONTHS`). Their
    documents carry `E2E_SEED_FILENAME`, so `_seed_e2e_invoices` removed the earlier ones."""
    for project, month in E2E_BEHIND_MONTHS.items():
        for n, total in enumerate(E2E_BEHIND_TOTALS, start=1):
            number = f"E2E-U-{project}-{n}"
            document = Document(
                user_id=user_id,
                source_channel="upload",
                original_filename=E2E_SEED_FILENAME,
                mime="image/jpeg",
                size_bytes=1,
                sha256=hashlib.sha256(f"{user_id}:{number}".encode()).hexdigest(),
                status=DocumentStatus.PROCESSED,
                doc_kind="receipt",
            )
            db.add(document)
            db.flush()
            db.add(
                Invoice(
                    user_id=user_id,
                    document_id=document.id,
                    doc_kind="receipt",
                    invoice_no=number,
                    date=month.replace(day=10 + n),
                    country="AE",
                    currency="AED",
                    grand_total=total,
                    fx_rate=Decimal(1),
                    grand_total_aed=total,
                )
            )
    db.flush()


def _seed_e2e_review_invoice(
    db: Session,
    user_id: uuid.UUID,
    merchant: Merchant,
    invoice_no: str = E2E_REVIEW_INVOICE,
    date: dt.date = dt.date(2026, 4, 1),
) -> None:
    """One `needs_review` invoice whose total is wrong, validated as the pipeline would. Its
    document carries `E2E_SEED_FILENAME`, so `_seed_e2e_invoices` removed the earlier one."""
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename=E2E_SEED_FILENAME,
        mime="image/jpeg",
        size_bytes=1,
        sha256=hashlib.sha256(f"{user_id}:{invoice_no}".encode()).hexdigest(),
        status=DocumentStatus.NEEDS_REVIEW,
        doc_kind="receipt",
    )
    db.add(document)
    db.flush()
    invoice = Invoice(
        user_id=user_id,
        document_id=document.id,
        merchant_id=merchant.id,
        doc_kind="receipt",
        invoice_no=invoice_no,
        date=date,
        country="AE",
        currency="AED",
        subtotal=Decimal("100.00"),
        tax_total=Decimal("5.00"),
        grand_total=Decimal("150.00"),
        fx_rate=Decimal(1),
        grand_total_aed=Decimal("150.00"),
        extras={"category": "grocery"},
    )
    db.add(invoice)
    db.flush()
    line = LineItem(
        user_id=user_id,
        invoice_id=invoice.id,
        line_no=1,
        description_raw="RICE 5KG",
        qty=Decimal("1"),
        unit_price=Decimal("100.00"),
        line_total=Decimal("100.00"),
        tax_rate=Decimal("5.00"),
        tax_amount=Decimal("5.00"),
    )
    db.add(line)
    db.flush()
    invoice.validation = validate_invoice(invoice, [line], Context(received_on=dt.date.today()))


def _clear_e2e_lockouts() -> None:
    settings = get_settings()
    lockout = LoginLockout(
        get_redis(),
        settings.login_max_failures,
        settings.login_max_failures_all_ips,
        settings.login_lockout_seconds,
    )
    for email, _, _ in E2E_USERS:
        lockout.clear_all(email)


def _prompt_password() -> str:
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        raise CliError("The passwords don't match.")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="Create an admin user")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", required=True)
    commands.add_parser("seed-e2e", help=f"Create the end-to-end test users ({E2E_PASSWORD_ENV})")
    commands.add_parser("remove-e2e-users", help="Delete the end-to-end test users")
    args = parser.parse_args(argv)

    try:
        if args.command == "remove-e2e-users":
            with get_sessionmaker()() as db:
                removed = remove_e2e_users(db)
            print(f"Removed {removed} end-to-end test account(s) and their data.")
            return 0
        if args.command == "seed-e2e":
            with get_sessionmaker()() as db:
                users = seed_e2e(db, os.environ.get(E2E_PASSWORD_ENV, ""))
                emails = ", ".join(u.email for u in users)
            _clear_e2e_lockouts()
            print(f"Seeded test users {emails}.")
            return 0
        password = _prompt_password()
        with get_sessionmaker()() as db:
            user = create_admin(db, args.email, args.name, password)
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Created admin {user.email}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

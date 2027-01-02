"""`python -m app.cli create-admin` (S-2.1)."""

import datetime as dt
from collections.abc import Iterator
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli
from app.auth.passwords import verify_password
from app.config import get_settings
from app.models import TransferPrompt, User, UserRole
from tests.test_spend_ledger import tree  # noqa: F401 - fixture

PASSWORD = "a long enough password"  # noqa: S105 - test value


@pytest.fixture(autouse=True)
def categories(tree: None) -> None:  # noqa: F811
    """The seeded category tree, which `seed-e2e` files the Overview filter rows under."""


@pytest.fixture(autouse=True)
def e2e_stack(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """`seed-e2e` runs only in the e2e stack (REVIEW H1, tests/test_e2e_accounts.py)."""
    monkeypatch.setenv("E2E_STACK", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


def answer_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies = iter(answers)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(replies))


def test_create_admin(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    answer_prompts(monkeypatch, PASSWORD, PASSWORD)
    assert cli.main(["create-admin", "--email", "You@Example.com", "--name", "You"]) == 0

    user = db.scalars(select(User)).one()
    assert user.email == "you@example.com"
    assert user.display_name == "You"
    assert user.role == "admin"
    assert user.status == "active"
    assert user.password_hash != PASSWORD
    assert verify_password(user.password_hash, PASSWORD)


def test_passwords_must_match(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answer_prompts(monkeypatch, PASSWORD, PASSWORD + "x")
    assert cli.main(["create-admin", "--email", "you@example.com", "--name", "You"]) == 1
    assert "don't match" in capsys.readouterr().err
    assert db.scalars(select(User)).first() is None


def test_short_password_and_duplicate_email_are_refused(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_prompts(monkeypatch, "short", "short")
    assert cli.main(["create-admin", "--email", "you@example.com", "--name", "You"]) == 1

    cli.create_admin(db, "you@example.com", "You", PASSWORD)
    with pytest.raises(cli.CliError, match="already exists"):
        cli.create_admin(db, "YOU@example.com", "You again", PASSWORD)


def test_seed_e2e_creates_and_refreshes_test_users(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    db.expire_all()
    users = {u.email: u for u in db.scalars(select(User))}
    assert set(users) == {email for email, _, _ in cli.E2E_USERS}
    assert users["e2e-admin@example.com"].role == "admin"
    assert users["e2e-user@example.com"].role == "user"

    # Running again with a new password resets it, re-enables the account and adds no rows.
    users["e2e-user@example.com"].status = "disabled"
    db.commit()
    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD + " 2")
    assert cli.main(["seed-e2e"]) == 0
    db.expire_all()
    users = {u.email: u for u in db.scalars(select(User))}
    assert len(users) == len(cli.E2E_USERS)
    assert users["e2e-user@example.com"].status == "active"
    assert verify_password(users["e2e-user@example.com"].password_hash, PASSWORD + " 2")


def test_seed_e2e_clears_lockout(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.auth.deps import get_lockout
    from app.redis_client import get_redis

    lockout = get_lockout(get_redis())
    for _ in range(10):
        lockout.record_failure("e2e-admin@example.com", "203.0.113.9")
    assert lockout.is_locked("e2e-admin@example.com", "203.0.113.9")

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert not lockout.is_locked("e2e-admin@example.com", "203.0.113.9")


def test_seed_e2e_needs_a_password(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(cli.E2E_PASSWORD_ENV, raising=False)
    assert cli.main(["seed-e2e"]) == 1
    assert cli.E2E_PASSWORD_ENV in capsys.readouterr().err
    assert db.scalars(select(User)).first() is None


def test_seed_e2e_removes_users_from_earlier_e2e_runs(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.audit import record
    from app.models import AuditAction, AuditLog
    from tests.helpers import make_user

    admin = make_user(db, email="root@example.com", role=UserRole.ADMIN)
    temp = make_user(db, email="e2e-temp-desktop-1@example.com")
    keep = make_user(db, email="someone@example.com")
    record(db, admin, AuditAction.USER_CREATE, temp)
    record(db, admin, AuditAction.USER_CREATE, keep)
    db.commit()

    monkeypatch.setenv("E2E_PASSWORD", PASSWORD)
    assert cli.main(["seed-e2e"]) == 0

    db.expire_all()
    emails = set(db.scalars(select(User.email)))
    assert "e2e-temp-desktop-1@example.com" not in emails
    assert {"root@example.com", "someone@example.com"} <= emails
    assert [e.target_user_id for e in db.scalars(select(AuditLog))] == [keep.id]


def test_seed_e2e_resets_notifications(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db import user_session
    from app.models import Notification

    def titles(email: str) -> list[tuple[str, bool]]:
        user = db.scalars(select(User).where(User.email == email)).one()
        with user_session(user.id) as scoped:
            return [(n.title, n.read_at is None) for n in scoped.scalars(select(Notification))]

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert titles("e2e-user@example.com") == [(cli.E2E_NOTIFICATION, True)]
    assert titles("e2e-admin@example.com") == []

    # Read it; seeding again brings back exactly one unread notification.
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        for n in scoped.scalars(select(Notification)):
            n.read_at = n.created_at
        scoped.commit()
    assert cli.main(["seed-e2e"]) == 0
    assert titles("e2e-user@example.com") == [(cli.E2E_NOTIFICATION, True)]


def test_seed_e2e_removes_accounts(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.db import user_session
    from app.models import Account

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        scoped.add(
            Account(
                user_id=user.id,
                bank="FAB",
                country="AE",
                type="savings",
                last4="1234",
                currency="AED",
            )
        )
        scoped.commit()
    assert cli.main(["seed-e2e"]) == 0
    with user_session(user.id) as scoped:  # only the seeded ones (S-29.2) are there again
        assert seeded_accounts(scoped) == SEEDED_ACCOUNTS


# The Accounts tab's (S-29.2), the Overview filters test's (S-34.4) and the merge test's (S-34.18).
SEEDED_ACCOUNTS = [
    "E2E Card",
    "E2E Current",
    "E2E Filters Bank",
    "E2E Filters Card",
    "E2E Merge Away DESKTOP",
    "E2E Merge Away PHONE",
    "E2E Merge Keep DESKTOP",
    "E2E Merge Keep PHONE",
    "E2E Prompt current",
    "E2E Prompt savings",
]
FILTER_ROWS = sum(len(rows) for *_, rows in cli.E2E_FILTER_ACCOUNTS)


def seeded_accounts(db: Session) -> list[str]:
    from app.models import Account

    return sorted(a.nickname or "" for a in db.scalars(select(Account)))


def test_seed_e2e_seeds_the_bulk_rows_once(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Invoices tab's bulk test (S-34.6): per project two invoices, a failed document and an
    invoice in review, made again on every run, never added up."""
    from app.db import user_session
    from app.models import Document, Invoice

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        numbers = scoped.scalars(
            select(Invoice.invoice_no).where(Invoice.invoice_no.like("E2E-BULK-%"))
        ).all()
        assert sorted(n or "" for n in numbers) == sorted(
            [f"E2E-BULK-{p}-{n}" for p in cli.E2E_BULK_PROJECTS for n in (1, 2)]
            + [f"E2E-BULK-APPROVE-{p}" for p in cli.E2E_BULK_PROJECTS]
        )
        failed = scoped.scalars(
            select(Document.status).where(Document.original_filename.like("e2e-bulk-%-failed.jpg"))
        ).all()
        assert failed == ["failed", "failed"]


def test_seed_e2e_seeds_the_next_to_fix_invoices_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Next to fix" (S-34.10): per project two invoices in review, made again on every run."""
    from app.db import user_session
    from app.models import Document, Invoice

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        rows = scoped.execute(
            select(Invoice.invoice_no, Document.status)
            .join(Document, Document.id == Invoice.document_id)
            .where(Invoice.invoice_no.like("E2E-NEXT-%"))
        ).all()
        assert sorted((n or "", status) for n, status in rows) == sorted(
            (number.format(project=p), "needs_review")
            for p in cli.E2E_BULK_PROJECTS
            for number, _ in cli.E2E_NEXT_INVOICES
        )


def test_seed_e2e_seeds_a_card_due_and_a_balance_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Accounts tab's e2e statements (S-29.2): made again on every run, never added up."""
    from app.db import user_session
    from app.models import Flight, Loan, Statement, Transaction

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        assert seeded_accounts(scoped) == SEEDED_ACCOUNTS
        statements = scoped.scalars(select(Statement)).all()
        # The yearly PDF's two statements (S-34.7) have no account.
        # The yearly PDF's two statements (S-34.7) and the prompts' one (S-34.8).
        # The merge test's (S-34.18): one per account, per project. The loans' one (S-34.19).
        merging = len(cli.E2E_MERGE_ACCOUNTS) * len(cli.E2E_BULK_PROJECTS)
        assert len(statements) == (
            3 + len(cli.E2E_FILTER_ACCOUNTS) + len(cli.E2E_YEARLY_PARTS) + merging + 1
        )
        with_loans = set(
            scoped.scalars(select(Transaction.statement_id).where(Transaction.loan_id.is_not(None)))
        )
        yearly = [s for s in statements if s.account_id is None and s.id not in with_loans]
        assert sorted(s.part_no for s in yearly) == [1, 2]
        [card] = [s for s in statements if s.due_date is not None]
        today = dt.datetime.now(dt.UTC).date()
        assert card.due_date == today + dt.timedelta(days=cli.E2E_DUE_IN_DAYS)
        rows = scoped.scalars(select(Transaction)).all()
        assert len(rows) == (
            2
            + len(cli.E2E_TRANSFERS)
            + FILTER_ROWS
            + len(cli.E2E_PROMPT_ROWS)
            + len(cli.E2E_LOAN_ROWS)
        )
        # The Loans page's two (S-34.19), found once however often the seed runs.
        loans = scoped.scalars(select(Loan).order_by(Loan.loan_last4)).all()
        assert [(x.loan_last4, x.status) for x in loans] == [("6666", "active"), ("8888", "closed")]
        # The Travel page's three flights (S-34.20), and its train and bus (S-34.35), made once
        # however often the seed runs.
        flights = scoped.scalars(select(Flight).order_by(Flight.flight_date)).all()
        assert [(f.mode, f.flight_number, f.airline) for f in flights] == [
            ("flight", "6E345", "IndiGo"),
            ("flight", "6E346", "IndiGo"),
            ("train", "12015", None),
            ("bus", None, None),
            ("flight", "EK1", "Emirates"),
        ]
        # One has a price, typed as the user would (S-34.36).
        assert [(f.flight_number, f.amount_aed) for f in flights if f.amount_aed] == [
            cli.E2E_TRAVEL_PRICE
        ]
        prompts = scoped.scalars(select(TransferPrompt)).all()
        assert sorted(p.status for p in prompts) == ["open", "open"]
        filtered = [r for r in rows if r.txn_date and r.txn_date.year == 2025]
        assert all(r.category_id is not None for r in filtered)  # each in a category
    admin = db.scalars(select(User).where(User.email == "e2e-admin@example.com")).one()
    with user_session(admin.id) as scoped:
        assert seeded_accounts(scoped) == []


def test_seed_e2e_transfers_stay_own_transfers_after_pairing(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pairing runs again whenever a transaction changes (the desktop e2e run reclassifies its
    transfer before the phone run looks at its own): neither seeded transfer may turn into a
    probable one."""
    from app.db import user_session
    from app.models import Transaction
    from app.statements.transfers import refresh_pairs

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        refresh_pairs(scoped, user.id)
        scoped.commit()
        transfers = scoped.scalars(
            select(Transaction).where(Transaction.description_raw.in_(cli.E2E_TRANSFERS))
        ).all()
        assert len(transfers) == len(cli.E2E_TRANSFERS)
        for row in transfers:
            assert (row.txn_type, row.spend_status, row.excluded_reason) == (
                "own_transfer",
                "excluded",
                "own_transfer",
            )


def test_seed_e2e_removes_accounts_a_statement_was_matched_to(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A statement uploaded by an e2e run keeps its document; it no longer names the account."""
    from app.db import user_session
    from app.models import Account, Document, Statement, Transaction
    from tests.pipeline_helpers import make_document

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    document = make_document(user.id)
    with user_session(user.id) as scoped:
        account = Account(
            user_id=user.id, bank="FAB", country="AE", type="savings", last4="1234", currency="AED"
        )
        scoped.add(account)
        scoped.flush()
        scoped.get(Document, document.id).account_id = account.id  # type: ignore[union-attr]
        statement = Statement(
            user_id=user.id,
            document_id=document.id,
            account_id=account.id,
            account_type="bank_account",
            page_count=1,
        )
        scoped.add(statement)
        scoped.flush()
        scoped.add(
            Transaction(
                user_id=user.id,
                statement_id=statement.id,
                account_id=account.id,
                row_no=1,
                page_no=1,
                amount=Decimal("1.00"),
                direction="debit",
            )
        )
        scoped.commit()
    assert cli.main(["seed-e2e"]) == 0
    with user_session(user.id) as scoped:
        assert seeded_accounts(scoped) == SEEDED_ACCOUNTS
        assert account.id not in {a.id for a in scoped.scalars(select(Account))}
        kept = scoped.get(Document, document.id)
        assert kept is not None and kept.account_id is None
        assert scoped.get_one(Statement, statement.id).account_id is None
        found = scoped.scalars(select(Transaction).where(Transaction.statement_id == statement.id))
        assert [t.account_id for t in found] == [None]


def test_seed_e2e_removes_saved_passwords(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.crypto import encrypt
    from app.db import user_session
    from app.models import DocumentPassword

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        scoped.add(
            DocumentPassword(
                user_id=user.id, bank="FAB", encrypted_password=encrypt("x"), ask_every_time=False
            )
        )
        scoped.commit()
    assert cli.main(["seed-e2e"]) == 0
    with user_session(user.id) as scoped:
        assert scoped.scalars(select(DocumentPassword)).all() == []


def test_seed_e2e_invoices_replace_earlier_ones(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The E2E user gets the seeded invoices (S-8.1); seeding again doesn't duplicate them."""
    from app.db import user_session
    from app.models import Invoice, LineItem

    def invoice_nos(email: str) -> list[str]:
        user = db.scalars(select(User).where(User.email == email)).one()
        with user_session(user.id) as scoped:
            return sorted(i.invoice_no or "" for i in scoped.scalars(select(Invoice)))

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    assert cli.main(["seed-e2e"]) == 0
    assert cli.main(["seed-e2e"]) == 0
    # E2E-D-*: one invoice per Playwright project for the delete test; E2E-Q-*: the same, in
    # review, for deleting from the review queue (S-34.1); E2E-BULK-*: acting on several rows at
    # once (S-34.6); E2E-U-*: invoices with no merchant, opened from the Overview (S-34.9);
    # E2E-NEXT-*: two invoices in review per project, for "Next to fix" (S-34.10); E2E-A*: the
    # Assets sort and filters, and E2E-P*: more than a page of invoices to sort (S-34.13);
    # E2E-NOON-*: noon orders for the Recurring tab (S-34.16); E2E-C1 and one with no number: two
    # photos of one receipt with a "Merge?" suggestion, the first corrected (S-36.6).
    assert invoice_nos("e2e-user@example.com") == sorted(
        [
            "",
            "E2E-C1",
            *(f"E2E-A{n}" for n in range(1, len(cli.E2E_ASSETS) + 1)),
            *(f"E2E-P{n}" for n in range(1, cli.E2E_PAGING_COUNT + 1)),
            "E2E-1",
            "E2E-2",
            "E2E-3",
            "E2E-BULK-APPROVE-DESKTOP",
            "E2E-BULK-APPROVE-PHONE",
            "E2E-BULK-DESKTOP-1",
            "E2E-BULK-DESKTOP-2",
            "E2E-BULK-PHONE-1",
            "E2E-BULK-PHONE-2",
            "E2E-D-DESKTOP",
            "E2E-D-PHONE",
            "E2E-NEXT-DESKTOP-1",
            "E2E-NEXT-DESKTOP-2",
            "E2E-NEXT-PHONE-1",
            "E2E-NEXT-PHONE-2",
            *(f"E2E-NOON-{n}" for n in range(1, len(cli.E2E_RECURRING_ORDERS) + 1)),
            "E2E-Q-DESKTOP",
            "E2E-Q-PHONE",
            "E2E-R1",
            "E2E-S-DESKTOP",
            "E2E-S-PHONE",
            "E2E-U-DESKTOP-1",
            "E2E-U-DESKTOP-2",
            "E2E-U-PHONE-1",
            "E2E-U-PHONE-2",
        ]
    )
    assert invoice_nos("e2e-admin@example.com") == ["E2E-R1"]  # the review queue test (S-8.3)

    # The noon orders' tomatoes (two spellings) and diapers are products bought often (S-34.16).
    from app.models import Product, RecurringProduct

    noon_user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(noon_user.id) as scoped:
        often = scoped.scalars(
            select(Product.name).join(RecurringProduct, RecurringProduct.product_id == Product.id)
        ).all()
    assert sorted(often) == ["Pampers Diapers Size 4 9-14 kg", "Tomato"]

    # Each seeded asset is one durable item on its own invoice (S-34.13).
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        lines = scoped.scalars(select(LineItem).where(LineItem.purchase_nature == "durable")).all()
        assert sorted(line.description_raw for line in lines) == sorted(
            item for item, *_ in cli.E2E_ASSETS
        )

    # The invoice the editing test fixes (S-8.2) is flagged on its total.
    user = db.scalars(select(User).where(User.email == "e2e-user@example.com")).one()
    with user_session(user.id) as scoped:
        review = scoped.scalars(select(Invoice).where(Invoice.invoice_no == "E2E-R1")).one()
        assert review.validation is not None
        assert list(review.validation["fields"]) == ["grand_total"]


def test_seed_e2e_locks_the_admins_statements_with_a_saved_password(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S-34.5: the admin's statements wait for a password that is saved for `E2E_SAVED_BANK`,
    and seeding again replaces them, files included."""
    from app.db import user_session
    from app.models import Document, DocumentPassword, DocumentStatus
    from app.passwords.prompt import SavedDidntOpen, open_with_saved
    from app.storage import get_storage

    monkeypatch.setenv(cli.E2E_PASSWORD_ENV, PASSWORD)
    monkeypatch.setattr("app.passwords.prompt.start_pipeline", lambda *_: None)
    for _ in range(2):
        assert cli.main(["seed-e2e"]) == 0
    admin = db.scalars(select(User).where(User.email == "e2e-admin@example.com")).one()
    storage = get_storage()

    with user_session(admin.id) as scoped:
        documents = scoped.scalars(
            select(Document).where(Document.original_filename.in_(cli.E2E_SAVED_PW_FILENAMES))
        ).all()
        assert len(documents) == len(cli.E2E_SAVED_PW_FILENAMES)
        rows = {r.bank: r for r in scoped.scalars(select(DocumentPassword))}
        assert set(rows) == {cli.E2E_SAVED_BANK, cli.E2E_WRONG_BANK}
        document = documents[0]
        assert document.status == DocumentStatus.PASSWORD_NEEDED
        assert document.original_key is not None and storage.exists(document.original_key)

        with pytest.raises(SavedDidntOpen):
            open_with_saved(scoped, storage, document, rows[cli.E2E_WRONG_BANK].id)
        open_with_saved(scoped, storage, document, rows[cli.E2E_SAVED_BANK].id)
        assert document.status == DocumentStatus.QUEUED

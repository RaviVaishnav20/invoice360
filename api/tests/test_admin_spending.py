"""Admin spending views and the users overview (S-15.1, architecture §13).

`app_admin` reads the `admin_spending_*` views and nothing else; `app_user` can switch to it but
doesn't inherit its grants. The users overview shows the same figures as each user's Overview.
"""

import datetime as dt
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from app.admin.spending import as_app_admin
from app.config import APP_ADMIN_ROLE, APP_USER_ROLE
from app.db import get_engine, user_session
from app.models import DocumentStatus, User, UserRole, UserStatus
from app.overview import service
from tests.helpers import make_user, signed_in
from tests.test_overview import TODAY, add_duplicate_document, add_invoice

VIEWS = (
    "admin_spending_invoices",
    "admin_spending_line_items",
    "admin_spending_documents",
    # S-15.2: global reference data, so a whole view-as request runs as app_admin.
    "admin_spending_merchants",
    "admin_spending_categories",
    "admin_spending_fx_rates",
    # S-21.1: the Recurring tab.
    "admin_spending_products",
    "admin_spending_recurring_products",
    # S-21.4: contracts' provider, plan, fee and dates.
    "admin_spending_contracts",
    # S-22.3: trips and the items in them (not the ones the user took out).
    "admin_spending_trips",
    "admin_spending_trip_items",
    # S-29.4: spend ledger lines, statement spend and cash included.
    "admin_spending_ledger",
)
BASE_TABLES = (
    "invoices",
    "line_items",
    "documents",
    "document_pages",
    "document_events",
    "batches",
    "corrections",
    "users",
    "audit_log",
    "notifications",
    "llm_calls",
    "merchants",
    "categories",
    "fx_rates",
    "user_category_overrides",
    "upload_tokens",
    "products",
    "product_aliases",
    "recurring_products",
    "contracts",
    "contract_corrections",
    "trips",
    "trip_items",
    # S-24.1, S-24.2: never shown to an admin.
    "accounts",
    "document_passwords",
    # S-34.18: the identity of an account merged into another.
    "account_aliases",
    # S-25.2, S-25.3: statements are never shown to an admin.
    "statements",
    "transactions",
    "statement_corrections",
    # S-28.1: which transaction paid an invoice is the user's alone.
    "payment_links",
    # S-29.4: transfers, payees and the user's rules stay theirs; so does the ledger itself.
    "transfer_pairs",
    "transfer_prompts",
    "payees",
    "merchant_rules",
    "spend_ledger",
)
# Columns that must never reach the admin (card and file details, document content).
HIDDEN = {
    "card_last4",
    "raw_extraction",
    "validation",
    "extras",
    "original_filename",
    "mime",
    "size_bytes",
    "sha256",
    "storage_key",
    "password_hash",
    "email",
    "account_last4",
    "early_termination_fee",
    "notice_days",
    "excluded",
    "last4",
    "card_member",
    "encrypted_password",
    "hint",
    # S-29.4: nothing that names the account, transaction or statement behind a line.
    "account_id",
    "txn_id",
    "statement_id",
    "balance",
    "direction",
    "txn_type",
    "spend_status",
}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as c:
        yield c


def run_as_admin(statement: str) -> None:
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        conn.execute(text(statement))


# --- Database roles and grants ---


@pytest.mark.parametrize("view", VIEWS)
def test_app_admin_can_read_the_views(clean_state: None, view: str) -> None:
    run_as_admin(f"SELECT * FROM {view}")  # noqa: S608 - fixed names


@pytest.mark.parametrize("table", BASE_TABLES)
def test_app_admin_cant_read_the_base_tables(clean_state: None, table: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        run_as_admin(f"SELECT 1 FROM {table} LIMIT 1")  # noqa: S608 - fixed names


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM admin_spending_documents",
        "UPDATE admin_spending_invoices SET grand_total_aed = 0",
        "UPDATE admin_spending_trips SET name = 'x'",
        "DELETE FROM admin_spending_trip_items",
        "INSERT INTO admin_spending_documents (id) VALUES (gen_random_uuid())",
        "SET ROLE app_owner",
        "CREATE TABLE sneaky (id int)",
    ],
)
def test_app_admin_cant_write_or_escalate(clean_state: None, statement: str) -> None:
    with pytest.raises(DBAPIError):
        run_as_admin(statement)


@pytest.mark.parametrize("view", VIEWS)
def test_app_user_cant_read_the_views_without_switching(clean_state: None, view: str) -> None:
    with get_engine().connect() as conn, pytest.raises(ProgrammingError, match="permission denied"):
        conn.execute(text(f"SELECT 1 FROM {view}"))  # noqa: S608 - fixed names


def test_app_admin_role_membership_doesnt_inherit(clean_state: None) -> None:
    with get_engine().connect() as conn:
        row = conn.execute(
            text(
                "SELECT m.inherit_option, m.set_option FROM pg_auth_members m "
                "WHERE m.roleid = CAST(:admin AS regrole) AND m.member = CAST(:user AS regrole)"
            ),
            {"admin": APP_ADMIN_ROLE, "user": APP_USER_ROLE},
        ).one()
    assert (row.inherit_option, row.set_option) == (False, True)


@pytest.mark.parametrize("view", VIEWS)
def test_views_carry_no_hidden_columns(clean_state: None, view: str) -> None:
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        columns = set(conn.execute(text(f"SELECT * FROM {view} LIMIT 0")).keys())  # noqa: S608 - fixed names
    assert columns and not columns & HIDDEN


def test_views_show_spend_only(db: Session) -> None:
    asha = make_user(db)
    add_invoice(asha.id, date=TODAY, total="10.00", lines=[("10.00", None)])
    add_invoice(asha.id, date=TODAY, total="20.00", status=DocumentStatus.FAILED)
    add_duplicate_document(asha.id)
    with as_app_admin(db):
        totals = db.scalars(text("SELECT grand_total FROM admin_spending_invoices")).all()
        lines = db.scalar(text("SELECT count(*) FROM admin_spending_line_items"))
        documents = db.scalar(text("SELECT count(*) FROM admin_spending_documents"))
    assert totals == [Decimal("10.00")]  # the failed one isn't spend
    assert lines == 1
    assert documents == 3


def test_as_app_admin_switches_back(db: Session) -> None:
    with as_app_admin(db):
        assert db.scalar(text("SELECT current_user")) == APP_ADMIN_ROLE
    assert db.scalar(text("SELECT current_user")) == APP_USER_ROLE


def test_as_app_admin_switches_back_after_an_error(db: Session) -> None:
    with pytest.raises(ProgrammingError), as_app_admin(db):
        db.execute(text("SELECT 1 FROM invoices"))
    assert db.scalar(text("SELECT current_user")) == APP_USER_ROLE


def test_as_app_admin_refuses_pending_changes(db: Session) -> None:
    db.add(User(email="x@example.com", display_name="X", password_hash="x"))  # noqa: S106
    with pytest.raises(RuntimeError), as_app_admin(db):
        pass


# --- Users overview ---


def test_users_overview_needs_an_admin(db: Session) -> None:
    make_user(db)
    with signed_in("asha@example.com") as client:
        assert client.get("/admin/users/overview").status_code == 403


def test_users_overview_matches_each_users_overview(
    db: Session, admin: User, admin_client: TestClient
) -> None:
    asha = make_user(db)
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    idle = make_user(db, email="idle@example.com", name="Idle", status=UserStatus.DISABLED)

    # Asha: this month, earlier this year, last year, outside the 12 months, a review, no rate.
    add_invoice(asha.id, date=TODAY, total="100.10")
    add_invoice(
        asha.id, date=dt.date(2026, 12, 1), total="50.05", status=DocumentStatus.NEEDS_REVIEW
    )
    add_invoice(asha.id, date=dt.date(2026, 3, 9), total="40.00")
    add_invoice(asha.id, date=dt.date(2025, 12, 31), total="12.00")
    add_invoice(asha.id, date=dt.date(2025, 6, 1), total="999.00")
    add_invoice(asha.id, date=TODAY, total="70.00", currency="INR", converted=False)
    add_invoice(asha.id, date=dt.date(2026, 12, 20), total="5.00")  # after today
    add_invoice(asha.id, date=TODAY, total="30.00", status=DocumentStatus.FAILED)
    # Undated: counted on its upload day, which was last month.
    add_invoice(
        asha.id, date=None, total="8.00", uploaded=dt.datetime(2026, 11, 30, 23, 0, tzinfo=dt.UTC)
    )
    add_duplicate_document(asha.id)
    # Ravi: one review with no total, one this month.
    add_invoice(ravi.id, date=TODAY, total=None, status=DocumentStatus.NEEDS_REVIEW)
    add_invoice(ravi.id, date=dt.date(2026, 12, 2), total="3.50", aed="1.25", currency="INR")

    response = admin_client.get("/admin/users/overview")
    assert response.status_code == 200, response.text
    rows = {r["id"]: r for r in response.json()}
    assert set(rows) == {str(u.id) for u in (admin, asha, ravi, idle)}

    for user in (asha, ravi):
        with user_session(user.id) as session:
            own = service.overview(session, user.id, "AED", None, None)
        row = rows[str(user.id)]
        assert Decimal(row["spend_this_month_aed"]) == own.this_month.aed
        assert row["invoice_count"] == own.purchase_count  # invoices only: no statements
        assert row["needs_review"] == own.needs_review
        assert row["last_upload_at"] is not None

    assert Decimal(rows[str(asha.id)]["spend_this_month_aed"]) == Decimal("150.15")
    assert rows[str(asha.id)]["invoice_count"] == 4
    assert rows[str(asha.id)]["needs_review"] == 1
    assert Decimal(rows[str(ravi.id)]["spend_this_month_aed"]) == Decimal("1.25")
    assert rows[str(ravi.id)]["needs_review"] == 1

    quiet = rows[str(idle.id)]
    assert quiet["status"] == "disabled"
    assert (quiet["invoice_count"], quiet["needs_review"], quiet["last_upload_at"]) == (0, 0, None)
    assert Decimal(quiet["spend_this_month_aed"]) == 0
    assert not HIDDEN - {"email"} & set(quiet)

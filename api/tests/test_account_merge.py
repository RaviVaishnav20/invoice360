"""Merge one account into another (S-34.18, `app.accounts.merge`).

The preview counts what will move; after a merge every row that pointed at the merged account
points at the kept one, the Overview total is unchanged, transfers between the two disappear, the
merged account is gone and a later statement of it goes to the kept account. Merging another
user's account is a 404, and the admin's view-as can't merge. A test reads every foreign key to
`accounts` from the database, so a new one the merge doesn't move fails.

No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text, update
from sqlalchemy.orm import Session

from app.accounts.merge import MOVED
from app.db import user_session
from app.models import (
    Account,
    AccountAlias,
    AuditLog,
    DocumentPassword,
    Invoice,
    Statement,
    User,
    UserRole,
)
from app.overview import service as overview_service
from app.statements.accounts import find_account
from app.statements.identify import StatementHeader
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_overview import add_invoice
from tests.test_transfers import CREDIT, DEBIT, Book, pairs, state, tree  # noqa: F401 - fixture

NOV = dt.date(2026, 11, 1)
RANGE = {"date_from": "2026-11-01", "date_to": "2026-11-30"}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: dt.date(2026, 12, 15))


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def ben(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="ben@example.com", name="Ben Thomas")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def total(client: TestClient) -> str:
    response = client.get("/overview", params=RANGE)
    assert response.status_code == 200, response.text
    aed: str = response.json()["cards"]["in_range"]["aed"]
    return aed


def password(user_id: uuid.UUID, account_id: uuid.UUID, hint: str) -> None:
    with user_session(user_id) as db:
        db.add(
            DocumentPassword(user_id=user_id, account_id=account_id, hint=hint, ask_every_time=True)
        )
        db.commit()


def pointing_at(user_id: uuid.UUID, account_id: uuid.UUID) -> dict[str, int]:
    """Table → how many of the user's rows point at the account (only tables with any)."""
    found = {}
    with user_session(user_id) as db:
        for table, column in MOVED.items():
            count = db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE {column} = :id"),  # noqa: S608 - fixed names
                {"id": account_id},
            )
            if count:
                found[table] = count
    return found


def merge(client: TestClient, merged: uuid.UUID, kept: uuid.UUID) -> Any:
    return client.post(f"/accounts/{merged}/merge", json={"into": str(kept)})


def preview(client: TestClient, merged: uuid.UUID, kept: uuid.UUID) -> Any:
    return client.get(f"/accounts/{merged}/merge-preview", params={"into": str(kept)})


# --- Moving everything ---


def test_every_row_moves_to_the_kept_account_and_the_total_is_unchanged(
    asha: User, client: TestClient
) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111", bank="ADCB")
    merged = book.account("savings", "2222", bank="ADCB")
    book.statement(kept, [("CARREFOUR CITY CENTRE", "120.00", DEBIT, NOV.replace(day=3))])
    book.statement(
        merged,
        [
            ("LULU HYPERMARKET", "80.50", DEBIT, NOV.replace(day=9)),
            ("NOON.COM", "45.00", DEBIT, NOV.replace(day=12)),
        ],
    )
    invoice_id = add_invoice(asha.id, date=NOV.replace(day=20), total="30.00")
    with user_session(asha.id) as db:
        db.execute(update(Invoice).where(Invoice.id == invoice_id).values(paid_account_id=merged))
        db.commit()
    password(asha.id, merged, "the merged one's")
    before = total(client)

    shown = preview(client, merged, kept)
    assert shown.status_code == 200, shown.text
    assert shown.json() == {
        "statements": 1,
        "transactions": 2,
        "invoices": 1,
        "documents": 1,
        "password_moves": True,
        "password_dropped": False,
        "transfers": 0,
    }
    response = merge(client, merged, kept)
    assert response.status_code == 200, response.text
    assert response.json()["id"] == str(kept)

    assert pointing_at(asha.id, merged) == {}
    assert pointing_at(asha.id, kept) == {
        "statements": 2,
        "transactions": 3,
        "documents": 2,
        "invoices": 1,
        "document_passwords": 1,
        "account_aliases": 1,
    }
    with user_session(asha.id) as db:
        assert db.get(Account, merged) is None
        assert [a.id for a in db.scalars(select(Account))] == [kept]
        assert db.scalar(select(DocumentPassword.hint)) == "the merged one's"
        alias = db.scalars(select(AccountAlias)).one()
        assert (alias.account_id, alias.bank, alias.type, alias.last4) == (
            kept,
            "ADCB",
            "savings",
            "2222",
        )
    assert total(client) == before
    assert [a["id"] for a in client.get("/accounts").json()] == [str(kept)]


def test_the_kept_accounts_password_stays_when_both_have_one(
    asha: User, client: TestClient
) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111", bank="ADCB")
    merged = book.account("savings", "2222", bank="ADCB")
    password(asha.id, kept, "kept")
    password(asha.id, merged, "merged")
    assert preview(client, merged, kept).json()["password_dropped"] is True
    assert merge(client, merged, kept).status_code == 200
    with user_session(asha.id) as db:
        assert [(p.account_id, p.hint) for p in db.scalars(select(DocumentPassword))] == [
            (kept, "kept")
        ]


def test_transfers_between_the_two_disappear(asha: User, client: TestClient) -> None:
    book = Book(asha.id)
    kept = book.account("current", "3301")
    merged = book.account("savings", "7788")
    (sent,) = book.statement(
        kept, [("IB TRF TO 10120017788", "5000.00", DEBIT, NOV.replace(day=10))]
    )
    (got,) = book.statement(
        merged, [("INWARD TRF ASHA MENON", "5000.00", CREDIT, NOV.replace(day=11))]
    )
    assert pairs(asha.id) == {(sent, got, "own_transfer")}
    before = total(client)
    assert preview(client, merged, kept).json()["transfers"] == 1

    assert merge(client, merged, kept).status_code == 200
    assert pairs(asha.id) == set()
    gone = ("own_transfer", "user", None, "excluded", "own_transfer")
    assert state(asha.id, sent) == gone
    assert state(asha.id, got) == gone
    assert total(client) == before


def test_a_later_statement_of_the_merged_account_goes_to_the_kept_one(
    asha: User, client: TestClient
) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111", bank="ADCB")
    merged = book.account("savings", "2222", bank="ADCB")
    assert merge(client, merged, kept).status_code == 200
    header = StatementHeader(
        bank="Abu Dhabi Commercial Bank",
        account_type="savings",
        last4="2222",
        currency="AED",
        card_member=None,
    )
    with user_session(asha.id) as db:
        found = find_account(db, asha.id, header, "bank_account")
        assert found is not None and found.id == kept
        other = StatementHeader(
            bank="Emirates NBD",
            account_type="savings",
            last4="2222",
            currency="AED",
            card_member=None,
        )
        assert find_account(db, asha.id, other, "bank_account") is None


def test_merging_again_carries_the_earlier_alias(asha: User, client: TestClient) -> None:
    book = Book(asha.id)
    first = book.account("savings", "1111", bank="ADCB")
    second = book.account("savings", "2222", bank="ADCB")
    third = book.account("current", "3333", bank="ADCB")
    assert merge(client, first, second).status_code == 200
    assert merge(client, second, third).status_code == 200
    with user_session(asha.id) as db:
        assert sorted((a.account_id, a.last4) for a in db.scalars(select(AccountAlias))) == [
            (third, "1111"),
            (third, "2222"),
        ]


def test_the_kept_account_can_then_be_renamed_and_its_type_changed(
    asha: User, client: TestClient
) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111", bank="ADCB")
    merged = book.account("savings", "2222", bank="ADCB")
    book.statement(merged, [("LULU HYPERMARKET", "80.50", DEBIT, NOV.replace(day=9))])
    assert merge(client, merged, kept).status_code == 200
    edited = client.put(
        f"/accounts/{kept}",
        json={
            "bank": "ADCB",
            "country": "AE",
            "type": "current",
            "last4": "1111",
            "currency": "AED",
            "nickname": "ADCB current account",
            "card_member": "Asha Menon",  # only cards have one: dropped
        },
    )
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert (body["type"], body["nickname"], body["card_member"]) == (
        "current",
        "ADCB current account",
        None,
    )
    with user_session(asha.id) as db:
        assert db.scalar(select(Statement.account_id)) == kept


# --- What is refused ---


@pytest.mark.parametrize(
    ("kept_args", "message"),
    [
        (("savings", "1111", "USD"), "same currency"),
        (("credit_card", "4821", "AED"), "credit card"),
    ],
)
def test_refused_across_currencies_and_kinds(
    asha: User, client: TestClient, kept_args: tuple[str, str, str], message: str
) -> None:
    book = Book(asha.id)
    merged = book.account("savings", "2222", bank="ADCB")
    kind, last4, currency = kept_args
    kept = book.account(kind, last4, currency=currency, bank="ADCB")
    for response in (preview(client, merged, kept), merge(client, merged, kept)):
        assert response.status_code == 400
        assert message in response.json()["detail"]
    assert pointing_at(asha.id, merged) == {} and len(client.get("/accounts").json()) == 2


def test_an_account_cant_be_merged_into_itself(asha: User, client: TestClient) -> None:
    account = Book(asha.id).account("savings", "2222")
    assert merge(client, account, account).status_code == 400


def test_another_users_account_is_a_404(asha: User, ben: User, client: TestClient) -> None:
    mine = Book(asha.id).account("savings", "1111")
    theirs = Book(ben.id).account("savings", "2222")
    for merged, kept in ((mine, theirs), (theirs, mine)):
        assert preview(client, merged, kept).status_code == 404
        assert merge(client, merged, kept).status_code == 404
    with user_session(ben.id) as db:
        assert db.get(Account, theirs) is not None


def test_the_admins_view_as_cant_merge(db: Session, asha: User) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111")
    merged = book.account("savings", "2222")
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as admin_client:
        started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert preview(admin_client, merged, kept).status_code == 403
        assert merge(admin_client, merged, kept).status_code == 403
    with user_session(asha.id) as session:
        assert session.get(Account, merged) is not None


def test_a_merge_is_written_in_the_audit_log(db: Session, asha: User, client: TestClient) -> None:
    book = Book(asha.id)
    kept = book.account("savings", "1111")
    merged = book.account("savings", "2222")
    assert merge(client, merged, kept).status_code == 200
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "account.merge")).one()
    assert (entry.actor_id, entry.target_user_id) == (asha.id, asha.id)
    assert entry.details == {"merged_account_id": str(merged), "kept_account_id": str(kept)}


# --- Every foreign key is moved; aliases are isolated ---


def test_every_foreign_key_to_accounts_is_moved(owner_engine: Engine) -> None:
    with owner_engine.connect() as conn:
        found = {
            (table, column)
            for table, column in conn.execute(
                text(
                    "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
                    "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                    "WHERE c.contype = 'f' AND c.confrelid = 'accounts'::regclass"
                )
            )
        }
    assert found == set(MOVED.items()), "a table points at accounts: move it in a merge"


def _make_alias(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    account = Account(
        user_id=user_id, bank="ADCB", country="AE", type="savings", last4="1111", currency="AED"
    )
    db.add(account)
    db.flush()
    alias = AccountAlias(
        user_id=user_id, account_id=account.id, bank="ADCB", type="savings", last4="2222"
    )
    db.add(alias)
    db.flush()
    return alias.id


def test_account_aliases_are_isolated(clean_state: None) -> None:
    assert_isolated("account_aliases", _make_alias)

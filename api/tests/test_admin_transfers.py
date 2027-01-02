"""The admin never sees money sent to others, or whom it went to (S-34.27, architecture §13).

A month with ordinary spend, two statement rows of money sent to others and the confirmation of a
transfer (an invoice whose merchant is the payee). The user counts all of it; the admin's views,
"view as" and export hold only the ordinary spend.
"""

import datetime as dt
import io
import uuid
import zipfile
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.admin import views
from app.admin.spending import as_app_admin
from app.db import user_session
from app.models import Document, Invoice, Merchant, Trip, TripItem, User, UserRole
from app.overview import service
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice
from tests.test_spend_ledger import CREDIT, DEC, TODAY, Books, tree  # noqa: F401 - fixture

D = Decimal
ROW_PAYEE = "Lata Menon"  # on a statement row
PROOF_PAYEE = "Ravi Kumar"  # on a transfer confirmation
BOTH = "Corner Electricals"  # paid by transfer once, and billed for once
OWN_TOTAL, SEEN_TOTAL = D("1935.00"), D("200.00")


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def admin(db: Session) -> Iterator[TestClient]:
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in("root@example.com") as client:
        yield client


@pytest.fixture
def viewing(admin: TestClient, asha: User) -> TestClient:
    assert admin.post("/admin/view-as", json={"user_id": str(asha.id)}).status_code == 200
    return admin


@pytest.fixture
def own(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def merchant(name: str) -> uuid.UUID:
    with system_session() as system:
        row = Merchant(name=name, normalised_name=name.lower(), country="AE")
        system.add(row)
        system.commit()
        return row.id


def confirmation(user_id: uuid.UUID, merchant_id: uuid.UUID, total: str) -> uuid.UUID:
    """An invoice read from a transfer confirmation, as triage v8 marks it."""
    invoice_id = add_invoice(user_id, date=DEC, total=total, merchant_id=merchant_id)
    with user_session(user_id) as db:
        document_id = db.get_one(Invoice, invoice_id).document_id
        db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(triage={"money_moved": "transfer"})
        )
        db.commit()
    return invoice_id


@pytest.fixture
def month(asha: User) -> dict[str, uuid.UUID]:
    books = Books(asha.id)
    current = books.account()
    both = merchant(BOTH)
    ids = {
        "meal": books.row(current, "120.00", merchant="Zuma", category_name="Dining"),
        "bill": add_invoice(asha.id, date=DEC, total="80.00", merchant_id=both),
        "row": books.row(
            current,
            "1500.00",
            "sent_to_others",
            merchant=ROW_PAYEE,
            category_name="Transfers to others",
        ),
        "proof": confirmation(asha.id, merchant(PROOF_PAYEE), "200.00"),
        "both": confirmation(asha.id, both, "35.00"),
    }
    with user_session(asha.id) as db:
        trip = Trip(
            user_id=asha.id,
            name="Dubai",
            destination="Dubai",
            destination_country="AE",
            start_date=DEC,
            end_date=DEC,
        )
        db.add(trip)
        db.flush()
        items = (("txn_id", "meal"), ("txn_id", "row"), ("invoice_id", "proof"))
        for column, key in items:
            db.add(TripItem(user_id=asha.id, trip_id=trip.id, role="local", **{column: ids[key]}))
        db.commit()
        ids["trip"] = trip.id
    return ids


# --- In the database ---


def test_no_admin_view_holds_them(db: Session, month: dict[str, uuid.UUID]) -> None:
    with as_app_admin(db):
        ledger = {(r.kind, r.id) for r in db.execute(select(views.LEDGER))}
        invoices = set(db.scalars(select(views.INVOICES.c.id)))
        items = {(i.invoice_id, i.line_id) for i in db.execute(select(views.TRIP_ITEMS))}
        names = set(db.scalars(select(views.MERCHANTS.c.name)))
    assert ledger == {("statement", month["meal"]), ("invoice", month["bill"])}
    assert invoices == {month["bill"]}
    assert items == {(None, month["meal"])}
    assert PROOF_PAYEE not in names
    assert BOTH in names  # an ordinary bill names it too


def test_every_admin_view_is_free_of_the_payees(db: Session, month: dict[str, uuid.UUID]) -> None:
    """Also the views added later: whatever they are, no text in them names a payee."""
    with as_app_admin(db):
        relations = db.scalars(
            text(
                "SELECT relname FROM pg_class WHERE relkind = 'v' "
                "AND relname LIKE 'admin\\_spending\\_%'"
            )
        ).all()
        assert len(relations) > 5
        for name in relations:
            rows = db.execute(text(f"SELECT v::text FROM {name} v")).scalars()  # noqa: S608
            content = " ".join(rows)
            assert ROW_PAYEE not in content and PROOF_PAYEE not in content, name


def test_a_returned_transfer_is_hidden_too(db: Session, asha: User) -> None:
    books = Books(asha.id)
    books.row(books.account(), "10.00", "sent_to_others", direction=CREDIT, merchant=ROW_PAYEE)
    with as_app_admin(db):
        assert db.execute(select(views.LEDGER)).all() == []


# --- What the admin is shown ---


def test_the_admins_total_is_the_users_less_the_transfers(
    month: dict[str, uuid.UUID], asha: User, own: TestClient, admin: TestClient
) -> None:
    mine = own.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert D(mine["cards"]["in_range"]["aed"]) == OWN_TOTAL  # the user's own doesn't change
    rows = {r["id"]: r for r in admin.get("/admin/users/overview").json()}
    assert D(rows[str(asha.id)]["spend_this_month_aed"]) == SEEN_TOTAL
    assert admin.post("/admin/view-as", json={"user_id": str(asha.id)}).status_code == 200
    seen = admin.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert D(seen["cards"]["in_range"]["aed"]) == SEEN_TOTAL
    assert "Transfers to others" not in {c["name"] for c in seen["categories"]["items"]}


@pytest.mark.parametrize(
    "path",
    [
        "/overview?date_from=2026-12-01",
        "/overview/options?date_from=2026-12-01",
        "/invoices",
        "/invoices/facets",
        "/insights/merchants?date_from=2026-12-01",
        "/insights/dining?date_from=2026-12-01",
        "/insights/changes",
        "/recurring",
        "/trips",
        "/trips/{trip}",
    ],
)
def test_view_as_never_names_a_payee(
    month: dict[str, uuid.UUID], viewing: TestClient, path: str
) -> None:
    response = viewing.get(path.format(trip=month["trip"]))
    assert response.status_code == 200, response.text
    assert ROW_PAYEE not in response.text and PROOF_PAYEE not in response.text


def test_a_transfer_confirmation_cant_be_opened(
    month: dict[str, uuid.UUID], own: TestClient, viewing: TestClient
) -> None:
    assert own.get(f"/invoices/{month['proof']}").status_code == 200
    assert viewing.get(f"/invoices/{month['proof']}").status_code == 404
    assert viewing.get(f"/invoices/{month['bill']}").status_code == 200


def test_the_trip_leaves_them_out(
    month: dict[str, uuid.UUID], own: TestClient, viewing: TestClient
) -> None:
    mine = own.get(f"/trips/{month['trip']}").json()
    seen = viewing.get(f"/trips/{month['trip']}").json()
    assert D(mine["trip"]["total"]["aed"]) == D("1820.00")
    assert D(seen["trip"]["total"]["aed"]) == D("120.00")
    assert len(seen["items"]) == 1


def test_the_export_leaves_them_out(month: dict[str, uuid.UUID], viewing: TestClient) -> None:
    span = {"date_from": "2026-12-01", "date_to": dt.date(2026, 12, 31).isoformat()}
    response = viewing.get("/export.xlsx", params=span)
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as book:
        content = " ".join(book.read(n).decode("utf-8", "ignore") for n in book.namelist())
    assert "Zuma" in content
    assert ROW_PAYEE not in content and PROOF_PAYEE not in content

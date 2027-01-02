"""The totals leave out money that only moved, and count a purchase once (S-34.26).

Card bill payments and transfers to the user's own name stop at triage, and the command that
finds the ones read before; an invoice paid in instalments; a corrected exchange rate; a cash
receipt an account paid; and the admin's "spend this month". Answers are recorded; no test calls
an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.admin.spending import as_app_admin, user_activity
from app.db import user_session
from app.documents.__main__ import main as documents_cli
from app.fx.convert import recompute_all
from app.fx.rates import set_manual
from app.ledger import SPEND_LEDGER
from app.matching.engine import link_transactions
from app.models import (
    Document,
    Invoice,
    PaymentLink,
    Transaction,
    TransferPair,
    User,
    UserRole,
)
from app.overview import service
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import fake_triage, receipt, status_of, triage_fixture, upload
from tests.test_matching import AUTO, DEBIT, SUGGESTED, bill, card, links
from tests.test_matching import tree as tree  # the category tree fixture
from tests.test_transfers import Book

D = Decimal
NOV = dt.date(2026, 11, 3)
TODAY = dt.date(2026, 11, 20)
LAPTOP = "Sharaf DG"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def ledger(user_id: uuid.UUID) -> list[tuple[str, Decimal]]:
    c = SPEND_LEDGER.c
    with user_session(user_id) as db:
        rows = db.execute(select(c.kind, c.aed).order_by(c.kind, c.aed)).all()
    return [(kind, aed.quantize(D("0.01"))) for kind, aed in rows]


def spent(user_id: uuid.UUID) -> Decimal:
    return sum((aed for _, aed in ledger(user_id)), D(0))


# --- Money that only moved, at triage ---


def moved(kind: str, to: str | None = None) -> dict[str, Any]:
    return {
        **triage_fixture("order_screenshot"),
        "doc_kind": "payment_proof",
        "platform": None,
        "money_moved": kind,
        "transfer_to": to,
    }


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.get_one(Document, document_id)


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (moved("card_bill_payment"), "Card bill payment"),
        (moved("transfer", "MS ASHA K MENON"), "Transfer to your own account"),
    ],
)
def test_money_that_only_moved_is_not_a_bill(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    client: TestClient,
    answer: dict[str, Any],
    reason: str,
) -> None:
    router = fake_triage(monkeypatch, answer)
    document_id = upload(client, receipt())
    document = document_of(asha.id, document_id)
    assert (document.status, document.doc_kind) == ("not_a_bill", "not_a_bill")
    assert (document.rejection_reason or "").startswith(reason)
    assert document.triage is not None and document.triage["doc_kind"] == "payment_proof"
    # The user's name is compared here; the model never gets it.
    sent = f"{router.requests[0]['system']} {router.requests[0]['messages']}"
    assert "Menon" not in sent and "Asha" not in sent


@pytest.mark.parametrize("to", ["Lata Menon", None])
def test_a_transfer_to_someone_else_or_unnamed_still_counts(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient, to: str | None
) -> None:
    fake_triage(monkeypatch, moved("transfer", to))
    assert status_of(asha.id, upload(client, receipt())) != "not_a_bill"


def test_a_statement_is_never_taken_for_money_that_moved(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    answer = {**triage_fixture("card_statement"), "money_moved": "card_bill_payment"}
    fake_triage(monkeypatch, answer)
    assert document_of(asha.id, upload(client, receipt())).doc_kind == "card_statement"


def test_a_transfer_to_someone_else_falls_under_transfers_to_others(asha: User) -> None:
    invoice = bill(asha.id, "Lata Menon", "400.00", doc_kind="payment_proof")
    with user_session(asha.id) as db:
        document_id = db.get_one(Invoice, invoice).document_id
        db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(triage={"money_moved": "transfer", "transfer_to": "Lata Menon"})
        )
        db.commit()
        name = db.scalar(
            text(
                "SELECT c.name FROM spend_ledger l JOIN categories c ON c.id = l.category_id "
                "WHERE l.kind = 'invoice'"
            )
        )
    assert name == "Transfers to others"


# --- The ones read before ---


def test_the_command_lists_then_leaves_out_what_only_moved(
    asha: User, capsys: pytest.CaptureFixture[str]
) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    book.statement(current, [("TRANSFER TO OWN ACCOUNT", "900.00", DEBIT, NOV)])
    cred = bill(asha.id, "CRED", "2500.00", doc_kind="payment_proof")
    own = bill(asha.id, "Remitly", "900.00", doc_kind="payment_proof")
    unsure = bill(asha.id, "Remitly", "111.00", doc_kind="receipt")
    bill(asha.id, "Cred Cafe", "40.00")
    bill(asha.id, "Example Grill", "900.00", doc_kind="receipt")  # same amount, a real bill

    before = spent(asha.id)
    assert documents_cli(["leave-out-moved", "--email", asha.email]) == 0
    out = capsys.readouterr().out
    assert "3 found, 2 sure. Nothing changed." in out
    assert "Cred Cafe" not in out and "Example Grill" not in out
    assert spent(asha.id) == before

    with user_session(asha.id) as db:
        document = {i: db.get_one(Invoice, i).document_id for i in (cred, own, unsure)}
    assert documents_cli(["leave-out-moved", "--email", asha.email, "--apply"]) == 0
    assert "2 left out." in capsys.readouterr().out
    assert status_of(asha.id, document[cred]) == status_of(asha.id, document[own]) == "not_a_bill"
    assert status_of(asha.id, document[unsure]) == "processed"
    assert spent(asha.id) == before - D("3400.00")

    # Again: nothing sure is left. A wrong ID changes nothing; the listed one goes when asked.
    assert documents_cli(["leave-out-moved", "--email", asha.email, "--apply"]) == 0
    assert "0 left out." in capsys.readouterr().out
    assert documents_cli(["leave-out-moved", "--email", asha.email, "--ids", "zzzz"]) == 1
    short = str(document[unsure])[:8]
    assert documents_cli(["leave-out-moved", "--email", asha.email, "--ids", short]) == 0
    assert status_of(asha.id, document[unsure]) == "not_a_bill"


def test_the_command_touches_only_the_named_user(db: Session, asha: User) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben Thomas")
    bill(ben.id, "CRED", "70.00", doc_kind="payment_proof")
    assert documents_cli(["leave-out-moved", "--email", asha.email, "--apply"]) == 0
    assert spent(ben.id) == D("70.00")
    assert documents_cli(["leave-out-moved", "--email", "nobody@example.com"]) == 1


# --- An invoice and its instalments ---


def plan(
    book: Book, months: range, shop: str = "SHARAF DG", amount: str = "300.00", count: int = 12
) -> list[uuid.UUID]:
    rows = [
        (f"EPP {n:02}/{count} {shop}", amount, DEBIT, NOV + dt.timedelta(days=30 * n))
        for n in months
    ]
    ids = card(book, rows)
    with user_session(book.user_id) as db:  # as `refresh_special` types them on a saved statement
        for n, row_id in zip(months, ids, strict=True):
            row = db.get_one(Transaction, row_id)
            row.txn_type, row.txn_type_source, row.spend_status = "instalment", "rule", "spend"
            row.instalment_no, row.instalments_total = n, count
            row.amount_aed = row.amount
        db.commit()
    link_transactions(book.user_id)
    return ids


def test_an_invoice_paid_in_instalments_counts_once(asha: User) -> None:
    laptop = bill(asha.id, LAPTOP, "3600.00")
    rows = plan(Book(asha.id), range(1, 4))
    assert links(asha.id) == {(laptop, r): AUTO for r in rows}
    assert ledger(asha.id) == [("invoice", D("3600.00"))]
    link_transactions(asha.id)  # again: nothing changes
    assert links(asha.id) == {(laptop, r): AUTO for r in rows}


def test_instalments_of_another_total_shop_or_card_still_count(asha: User) -> None:
    bill(asha.id, LAPTOP, "3500.00")
    bill(asha.id, LAPTOP, "3600.00", card_last4="9999")
    bill(asha.id, LAPTOP, "3600.00", NOV + dt.timedelta(days=200))  # after the instalments
    plan(Book(asha.id), range(1, 3))
    assert links(asha.id) == {}


def test_two_invoices_for_one_plan_are_only_suggested(asha: User) -> None:
    one, two = bill(asha.id, LAPTOP, "3600.00"), bill(asha.id, LAPTOP, "3600.00")
    rows = plan(Book(asha.id), range(1, 3))
    assert links(asha.id) == {(one, rows[0]): SUGGESTED, (two, rows[0]): SUGGESTED}


def test_accepting_one_instalment_links_the_plan_and_refusing_it_never_asks_again(
    asha: User, client: TestClient
) -> None:
    unknown = bill(asha.id, "Example Furniture", "3600.00")
    rows = plan(Book(asha.id), range(1, 4))
    assert links(asha.id) == {(unknown, rows[0]): SUGGESTED}
    body = {"invoice_id": str(unknown), "txn_id": str(rows[0])}
    made = client.post("/payment-links", json=body)
    assert made.status_code == 201, made.text
    assert links(asha.id) == {
        (unknown, rows[0]): "user",
        (unknown, rows[1]): AUTO,
        (unknown, rows[2]): AUTO,
    }
    assert ledger(asha.id) == [("invoice", D("3600.00"))]

    with user_session(asha.id) as db:
        db.execute(update(PaymentLink).values(status="rejected"))
        db.commit()
    link_transactions(asha.id)
    assert set(links(asha.id).values()) == {"rejected"}


def test_a_charge_that_pays_the_invoice_wins_over_a_plan(asha: User) -> None:
    laptop = bill(asha.id, LAPTOP, "3600.00")
    book = Book(asha.id)
    (charge,) = book.statement(
        book.account("credit_card", "7777"), [("SHARAF DG DUBAI", "3600.00", DEBIT, NOV)]
    )
    plan(book, range(1, 3))
    assert links(asha.id) == {(laptop, charge): AUTO}


# --- A corrected exchange rate ---


def set_rate(rate: str, currency: str = "INR") -> None:
    with system_session() as system:
        set_manual(system, currency, NOV, D(rate))
        system.commit()


def test_a_corrected_rate_reaches_rows_and_transfer_costs(asha: User) -> None:
    set_rate("0.0400")
    book = Book(asha.id)
    aed, inr = book.account("current", "3301"), book.account("savings", "7788", "INR", "HDFC")
    book.statement(aed, [("REMITLY TRANSFER ASHA MENON", "410.00", DEBIT, NOV)])
    (_, meal) = book.statement(
        inr,
        [
            ("INWARD REMITTANCE ASHA MENON", "10000.00", "credit", NOV),
            ("SWIGGY BANGALORE", "1000.00", DEBIT, NOV),
        ],
        "INR",
    )
    assert recompute_all().transactions >= 2

    def state() -> tuple[Decimal | None, Decimal | None]:
        with user_session(asha.id) as db:
            row = db.get_one(Transaction, meal)
            return row.amount_aed, db.scalar(select(TransferPair.cost_aed))

    assert state() == (D("40.00"), D("10.00"))
    set_rate("0.0405")
    assert recompute_all().transactions == 2
    assert state() == (D("40.50"), D("5.00"))
    assert recompute_all().transactions == 0


# --- Cash ---


def cash_left(user_id: uuid.UUID) -> Decimal:
    return sum((aed for kind, aed in ledger(user_id) if kind == "cash"), D(0))


def withdrawn(book: Book, amount: str) -> None:
    (row,) = book.statement(
        book.account("current", "3301"), [("ATM CASH WITHDRAWAL", amount, DEBIT, NOV)]
    )
    set_aed(book.user_id, row)


def set_aed(user_id: uuid.UUID, *ids: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.execute(
            update(Transaction)
            .where(Transaction.id.in_(ids))
            .values(amount_aed=Transaction.amount, spend_status="spend")
        )
        db.commit()


def test_a_cash_receipt_an_account_paid_leaves_the_cash_pool_alone(
    asha: User, client: TestClient
) -> None:
    book = Book(asha.id)
    withdrawn(book, "500.00")
    grill = bill(asha.id, "Example Grill", "120.00", payment_method="cash")
    assert cash_left(asha.id) == D("380.00")

    (charge,) = card(book, [("EXAMPLE GRILL DUBAI AE", "120.00", DEBIT, NOV)])
    set_aed(asha.id, charge)
    body = {"invoice_id": str(grill), "txn_id": str(charge)}
    assert client.post("/payment-links", json=body).status_code == 201
    assert cash_left(asha.id) == D("500.00")
    assert spent(asha.id) == D("620.00")

    other = bill(asha.id, "Corner Shop", "30.00", payment_method="cash")
    assert cash_left(asha.id) == D("470.00")
    with user_session(asha.id) as db:
        account = db.get_one(Transaction, charge).account_id
        db.execute(update(Invoice).where(Invoice.id == other).values(paid_account_id=account))
        db.commit()
    assert cash_left(asha.id) == D("500.00")


# --- The admin's figure ---


def test_the_admins_month_is_each_users_own_overview(db: Session, asha: User) -> None:
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    ben = make_user(db, email="ben@example.com", name="Ben Thomas")
    withdrawn(Book(asha.id), "500.00")
    bill(asha.id, "Example Grill", "120.00", payment_method="cash")
    set_aed(ben.id, *card(Book(ben.id), [("STARBUCKS DUBAI AE", "32.00", DEBIT, NOV)]))

    with signed_in("root@example.com") as admin:
        rows = {r["id"]: r for r in admin.get("/admin/users/overview").json()}
    for user, amount in ((asha, "500.00"), (ben, "32.00")):  # Ben: card spend only
        with user_session(user.id) as session:
            own = service.overview(session, user.id, "AED", None, None).this_month.aed
        assert D(rows[str(user.id)]["spend_this_month_aed"]) == own == D(amount)


def test_both_ledger_views_agree(db: Session, asha: User) -> None:
    withdrawn(Book(asha.id), "500.00")
    bill(asha.id, "Example Grill", "120.00", payment_method="cash")
    with as_app_admin(db):
        total = db.scalar(text("SELECT sum(aed) FROM admin_spending_ledger"))
    assert total == spent(asha.id)
    assert user_activity(db)[asha.id].spend_this_month_aed == D("500.00")

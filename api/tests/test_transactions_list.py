"""The transactions list and reclassifying (S-29.3, architecture §10.1, §12).

Statement rows are written straight to the database (`Books`, as the spend ledger tests do), then
read and changed through `/transactions`: the filters, the detail with its links and pair, the
reclassify action and "Always treat this merchant (or payee) as…". Reclassifying a transfer shows
in the spend ledger and the Overview at once. No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import MerchantRule, PaymentLink, Transaction, TransferPair, User, UserRole
from app.overview import service as overview_service
from app.statements.classify import classify_rows
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_overview import add_invoice
from tests.test_spend_ledger import DEC, Books, category, lines, link, total
from tests.test_spend_ledger import tree as tree

D = Decimal
TODAY = dt.date(2026, 12, 15)
NOV = dt.date(2026, 11, 20)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def get_row(user_id: uuid.UUID, txn_id: uuid.UUID) -> Transaction:
    with user_session(user_id) as db:
        row = db.get_one(Transaction, txn_id)
        db.expunge(row)
        return row


def ids(body: dict[str, object]) -> list[str]:
    items = body["items"]
    assert isinstance(items, list)
    return [item["id"] for item in items]


def suggest(user_id: uuid.UUID, invoice_id: uuid.UUID, txn_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.add(
            PaymentLink(
                user_id=user_id,
                invoice_id=invoice_id,
                txn_id=txn_id,
                allocated_amount=D("10.00"),
                score=D("0.70"),
                status="suggested",
            )
        )
        db.commit()


# --- the list ---


def test_the_list_filters_and_searches(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    bank = books.account()
    groceries = category("Groceries")
    linked = books.row(card, "100.00", merchant="Carrefour", category_name="Groceries")
    link(asha.id, add_invoice(asha.id, date=DEC, total="100.00"), linked, "100.00")
    suggested = books.row(card, "45.50", merchant="Starbucks", category_name="Dining")
    suggest(asha.id, add_invoice(asha.id, date=DEC, total="45.50"), suggested)
    only = books.row(card, "20.00", merchant="Noon", category_name="Home", day=NOV)
    salary = books.row(bank, "9000.00", "salary", direction="credit", merchant="ACME LLC")
    moved = books.row(bank, "500.00", "own_transfer")

    everything = client.get("/transactions").json()
    assert everything["total"] == 5
    # Newest first; the November row last.
    assert ids(everything)[-1] == str(only)
    by_id = {item["id"]: item for item in everything["items"]}
    assert {
        k: by_id[str(v)]["match"]
        for k, v in {
            "linked": linked,
            "suggested": suggested,
            "only": only,
            "salary": salary,
            "moved": moved,
        }.items()
    } == {
        "linked": "linked",
        "suggested": "suggested",
        "only": "statement_only",
        "salary": None,
        "moved": "excluded",
    }
    assert by_id[str(linked)]["category"] == "Groceries"
    assert by_id[str(linked)]["account"].endswith("••1000")

    def found(**params: str) -> set[str]:
        return set(ids(client.get("/transactions", params=params).json()))

    assert found(account_id=str(bank)) == {str(salary), str(moved)}
    assert found(date_from="2026-12-01") == {str(linked), str(suggested), str(salary), str(moved)}
    assert found(date_to="2026-11-30") == {str(only)}
    assert found(category_id=str(groceries)) == {str(linked)}
    assert found(spend_status="income") == {str(salary)}
    assert found(spend_status="excluded") == {str(moved)}
    assert found(match="statement_only") == {str(only)}
    assert found(match="linked") == {str(linked)}
    assert found(q="starb") == {str(suggested)}
    assert found(q="45.50") == {str(suggested)}
    assert found(q="100%") == set()  # the wildcard is matched as text

    page = client.get("/transactions", params={"limit": 2, "offset": 4}).json()
    assert (page["total"], len(page["items"])) == (5, 1)
    assert client.get("/transactions", params={"match": "lost"}).status_code == 422


def test_the_detail_shows_links_and_the_pair(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    bank = books.account()
    charge = books.row(card, "100.00", merchant="Carrefour", category_name="Groceries")
    invoice = add_invoice(asha.id, date=DEC, total="100.00")
    link(asha.id, invoice, charge, "100.00")
    debit = books.row(bank, "2000.00", "card_payment")
    credit = books.row(card, "2000.00", "card_payment", direction="credit")
    with user_session(asha.id) as db:
        db.add(
            TransferPair(
                user_id=asha.id, debit_txn_id=debit, credit_txn_id=credit, kind="card_payment"
            )
        )
        db.commit()

    detail = client.get(f"/transactions/{charge}").json()
    assert detail["merchant"] == "Carrefour"
    assert detail["description"] == "CARREFOUR"
    assert detail["match"] == "linked"
    assert [k["invoice"]["id"] for k in detail["payments"]["links"]] == [str(invoice)]
    assert detail["pair"] is None
    assert detail["can_have_category"] is True
    assert detail["has_merchant"] is True

    paid = client.get(f"/transactions/{debit}").json()
    assert paid["pair"]["kind"] == "card_payment"
    assert paid["pair"]["other"]["id"] == str(credit)
    assert paid["pair"]["other"]["account"].endswith("••1000")
    assert paid["can_have_category"] is False


# --- reclassifying ---


def test_reclassifying_a_transfer_as_sent_to_others_updates_the_ledger_at_once(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    bank = books.account()
    savings = books.account(bank="ADCB")
    debit = books.row(bank, "750.00", "own_transfer", merchant="Rahul Kumar")
    credit = books.row(savings, "750.00", "own_transfer", direction="credit")
    with user_session(asha.id) as db:
        for txn_id in (debit, credit):
            db.get_one(Transaction, txn_id).txn_type_source = "pair"
        db.add(
            TransferPair(
                user_id=asha.id, debit_txn_id=debit, credit_txn_id=credit, kind="own_transfer"
            )
        )
        db.commit()
    assert total(asha.id) == 0
    before = client.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert before["cards"]["in_range"]["aed"] == "0.00"

    response = client.put(f"/transactions/{debit}", json={"txn_type": "sent_to_others"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["txn_type"], body["txn_type_source"], body["spend_status"]) == (
        "sent_to_others",
        "user",
        "spend",
    )
    assert body["category"] == "Transfers to others"
    assert body["pair"] is None

    # The ledger and the Overview count it straight away.
    assert lines(asha.id) == [("statement", D("750.00"), "Transfers to others")]
    after = client.get("/overview", params={"date_from": "2026-12-01"}).json()
    assert after["cards"]["in_range"]["aed"] == "750.00"
    # The pair is gone; the other side is no longer typed by it.
    with user_session(asha.id) as db:
        assert db.scalars(select(TransferPair)).all() == []
    assert get_row(asha.id, credit).txn_type_source != "pair"


def test_a_picked_category_is_kept_when_classified_again(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    charge = books.row(card, "60.00", merchant="Carrefour", category_name="Groceries")
    restaurants = category("Dining")

    response = client.put(
        f"/transactions/{charge}",
        json={"txn_type": "purchase", "category_id": str(restaurants)},
    )
    assert response.status_code == 200, response.text
    assert response.json()["category_source"] == "user"
    with user_session(asha.id) as db:
        rows = db.scalars(select(Transaction).where(Transaction.id == charge)).all()
        classify_rows(db, asha.id, rows, use_ai=False)
        db.commit()
    row = get_row(asha.id, charge)
    assert (row.category_id, row.txn_type_source) == (restaurants, "user")
    assert lines(asha.id) == [("statement", D("60.00"), "Dining")]


def test_reclassify_refuses_what_cant_be(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    charge = books.row(card, "60.00", merchant="Carrefour", category_name="Groceries")
    groceries = category("Groceries")
    url = f"/transactions/{charge}"
    assert client.put(url, json={"txn_type": "instalment"}).status_code == 400
    assert client.put(url, json={"txn_type": "spaceship"}).status_code == 400
    income = client.put(url, json={"txn_type": "salary", "category_id": str(groceries)})
    assert income.status_code == 400
    assert income.json()["detail"] == "This kind of transaction has no category."
    lost = client.put(url, json={"txn_type": "purchase", "category_id": str(uuid.uuid4())})
    assert lost.status_code == 400
    # Nothing changed.
    assert get_row(asha.id, charge).txn_type_source is None


# --- "Always treat this merchant (or payee) as…" ---


def test_a_merchant_rule_covers_every_row_and_later_ones(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    # Typed by an earlier AI answer, which classifying again keeps.
    first = books.row(
        card, "30.00", merchant="Cafe Nero", category_name="Dining", txn_type_source="ai"
    )
    second = books.row(
        card, "12.00", merchant="CAFE NERO", category_name="Dining", txn_type_source="ai"
    )
    other = books.row(card, "99.00", merchant="Noon", category_name="Home", txn_type_source="ai")
    groceries = category("Groceries")

    response = client.post(
        f"/transactions/{first}/rule",
        json={"target": "merchant", "category_id": str(groceries)},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["rows"] == 2
    assert body["transaction"]["rule"]["category"] == "Groceries"
    assert body["transaction"]["category"] == "Groceries"
    assert get_row(asha.id, second).category_id == groceries
    assert get_row(asha.id, other).category_id == category("Home")

    # Changing the rule updates it, not a second one; a type makes the rows the user's.
    again = client.post(
        f"/transactions/{second}/rule",
        json={"target": "merchant", "txn_type": "sent_to_others"},
    )
    assert again.status_code == 200, again.text
    with user_session(asha.id) as db:
        rules = db.scalars(select(MerchantRule)).all()
        assert [(r.txn_type, r.category_id) for r in rules] == [("sent_to_others", None)]
    assert get_row(asha.id, first).txn_type == "sent_to_others"

    # A row of that merchant classified later reads the rule.
    later = books.row(card, "8.00", None, merchant="Cafe Nero", status=False)
    with user_session(asha.id) as db:
        rows = db.scalars(select(Transaction).where(Transaction.id == later)).all()
        classify_rows(db, asha.id, rows, use_ai=False)
        db.commit()
    row = get_row(asha.id, later)
    assert (row.txn_type, row.txn_type_source, row.spend_status) == (
        "sent_to_others",
        "user",
        "spend",
    )


def test_a_merchant_rule_needs_a_merchant_and_something_to_do(
    asha: User, client: TestClient
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    nameless = books.row(card, "5.00", "fee", merchant_source="none")
    named = books.row(card, "5.00", merchant="Noon")
    nothing = client.post(f"/transactions/{named}/rule", json={"target": "merchant"})
    assert nothing.status_code == 400
    groceries = str(category("Groceries"))
    unnamed = client.post(
        f"/transactions/{nameless}/rule", json={"target": "merchant", "category_id": groceries}
    )
    assert unnamed.status_code == 400
    assert client.get(f"/transactions/{nameless}").json()["has_merchant"] is False


def test_a_payee_rule_switches_their_transfers_off(asha: User, client: TestClient) -> None:
    books = Books(asha.id)
    bank = books.account()
    sent = books.row(bank, "300.00", "sent_to_others", merchant="Rahul Kumar")
    purchase = books.row(bank, "40.00", merchant="Noon")
    assert total(asha.id) == D("340.00")

    refused = client.post(
        f"/transactions/{purchase}/rule", json={"target": "payee", "payee_kind": "own"}
    )
    assert refused.status_code == 400
    assert refused.json()["detail"] == "Mark it as sent to others first."

    response = client.post(
        f"/transactions/{sent}/rule", json={"target": "payee", "payee_kind": "own"}
    )
    assert response.status_code == 200, response.text
    body = response.json()["transaction"]
    assert body["payee"]["kind"] == "own"
    assert body["payee"]["counts_as_spend"] is False
    assert (body["spend_status"], body["excluded_reason"]) == ("excluded", "payee")
    assert total(asha.id) == D("40.00")

    # Again: the same payee is updated.
    client.post(
        f"/transactions/{sent}/rule",
        json={"target": "payee", "payee_kind": "family", "counts_as_spend": True},
    )
    detail = client.get(f"/transactions/{sent}").json()
    assert (detail["payee"]["kind"], detail["spend_status"]) == ("family", "spend")


# --- the user's own only ---


def test_another_users_transaction_is_not_found(db: Session, asha: User) -> None:
    books = Books(asha.id)
    charge = books.row(books.account(), "10.00", merchant="Noon")
    make_user(db, email="ben@example.com", name="Ben")
    with signed_in("ben@example.com") as ben:
        assert ben.get("/transactions").json()["total"] == 0
        assert ben.get(f"/transactions/{charge}").status_code == 404
        assert ben.put(f"/transactions/{charge}", json={"txn_type": "fee"}).status_code == 404
        rule = ben.post(f"/transactions/{charge}/rule", json={"target": "merchant"})
        assert rule.status_code == 404


def test_an_admin_viewing_as_a_user_cant_read_transactions(db: Session, asha: User) -> None:
    books = Books(asha.id)
    charge = books.row(books.account(), "10.00", merchant="Noon")
    make_user(db, email="admin@example.com", name="Admin", role=UserRole.ADMIN)
    with signed_in("admin@example.com") as admin:
        started = admin.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code in (200, 201, 204), started.text
        assert admin.get("/transactions").status_code == 403
        assert admin.get(f"/transactions/{charge}").status_code == 403
        assert admin.put(f"/transactions/{charge}", json={"txn_type": "fee"}).status_code == 403


def test_merchant_rules_are_isolated(asha: User) -> None:
    def make_rule(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        rule = MerchantRule(
            user_id=user_id,
            pattern=f"cafe {uuid.uuid4().hex[:6]}",
            name="Cafe",
            txn_type="purchase",
        )
        db.add(rule)
        db.flush()
        return rule.id

    assert_isolated("merchant_rules", make_rule)


# --- sorting (S-34.13) ---


def in_order(values: list[object], order: str) -> bool:
    filled = [v for v in values if v is not None]
    if values != filled + [None] * (len(values) - len(filled)):
        return False
    return filled == sorted(filled, reverse=order == "desc")  # type: ignore[type-var]


@pytest.fixture
def sortable(asha: User) -> Books:
    books = Books(asha.id)
    card = books.account("credit_card", bank="Mashreq")
    bank = books.account(bank="ADCB")
    books.row(card, "100.00", merchant="carrefour", category_name="Groceries")
    books.row(card, "45.50", merchant="Starbucks", category_name="Dining", day=NOV)
    books.row(card, "20.00", "cash_withdrawal", merchant="emirates Café")
    books.row(bank, "9000.00", "salary", direction="credit", merchant="ACME LLC")
    books.row(bank, "500.00", None, day=dt.date(2026, 10, 1))
    return books


TXN_FIELDS: dict[str, tuple[str, object]] = {
    "date": ("date", str),
    "merchant": ("merchant", None),
    "account": ("account", None),
    "type": ("txn_type", str),
    "category": ("category", None),
    "amount": ("amount_aed", Decimal),
    "invoice": ("match", str),
}


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", list(TXN_FIELDS))
def test_every_allowed_column_sorts_both_ways(
    client: TestClient, sortable: Books, sort: str, order: str
) -> None:
    response = client.get("/transactions", params={"sort": sort, "order": order})
    assert response.status_code == 200
    items = response.json()["items"]
    assert len(items) == 5
    field, read = TXN_FIELDS[sort]
    if read is None:  # names, compared as the table shows them, ignoring case
        shown = [i[field] or (i["description"] if sort == "merchant" else None) for i in items]
        values: list[object] = [None if v is None else v.casefold() for v in shown]
    else:
        values = [None if i[field] is None else read(i[field]) for i in items]  # type: ignore[operator]
    assert in_order(values, order)


def test_the_sort_runs_across_pages(client: TestClient, sortable: Books) -> None:
    pages = [
        client.get(
            "/transactions",
            params={"sort": "amount", "order": "desc", "limit": 2, "offset": offset},
        ).json()["items"]
        for offset in (0, 2, 4)
    ]
    amounts = [Decimal(i["amount_aed"]) for page in pages for i in page]
    assert amounts == [D("9000.00"), D("500.00"), D("100.00"), D("45.50"), D("20.00")]


@pytest.mark.parametrize("params", [{"sort": "secret"}, {"sort": "amount", "order": "up"}])
def test_an_unknown_sort_is_a_400(client: TestClient, params: dict[str, str]) -> None:
    assert client.get("/transactions", params=params).status_code == 400

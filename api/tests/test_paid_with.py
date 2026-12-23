""" "Paid with" and the missing-invoice nudge (S-28.3, architecture §10.4).

The acceptance examples first: a laptop linked to its card charge shows the card in Assets, and an
unlinked large electronics charge produces one nudge. Then the label (nickname, split payments, no
link), what the admin's "view as" gets (the payment type only), and every rule of the nudge: the
threshold, the category, the week's wait and the 90-day limit, a linked or suggested invoice, other
currencies, the user's switch, and that it is sent once.

No test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.assets.reminders import NUDGE_LINK, remind_all
from app.config import get_settings
from app.db import user_session
from app.matching import nudge
from app.matching.paid_with import PaidWith, paid_with
from app.models import (
    Account,
    Category,
    Invoice,
    LineItem,
    Notification,
    PaymentLink,
    Transaction,
    User,
    UserRole,
    Warranty,
)
from app.models.payment_link import LinkStatus
from tests.helpers import ADMIN_LEDGER, admin_views_reading, make_user, signed_in
from tests.test_matching import CARD, DEBIT, NOV, bill, links
from tests.test_matching import tree as tree  # the category tree fixture
from tests.test_transfers import Book

BANK = "current"  # an Account type
AUTO, SUGGESTED, USER = LinkStatus.AUTO.value, LinkStatus.SUGGESTED.value, LinkStatus.USER.value
LAPTOP = ("SHARAF DG MALL OF EMIRATES DUBAI AE", "3499.00", DEBIT, NOV)
WEEK_LATER = NOV + dt.timedelta(days=nudge.WAIT_DAYS)


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as client:
        yield client


def account(
    book: Book, type_: str = CARD, last4: str = "4821", nickname: str | None = None
) -> uuid.UUID:
    account_id = book.account(type_, last4)
    if nickname:
        with user_session(book.user_id) as db:
            db.execute(update(Account).where(Account.id == account_id).values(nickname=nickname))
            db.commit()
    return account_id


def laptop_bill(user_id: uuid.UUID, total: str = "3499.00") -> tuple[uuid.UUID, uuid.UUID]:
    """A Sharaf DG invoice for a laptop with a warranty, so it is an asset. Returns (invoice id,
    line item id)."""
    invoice_id = bill(user_id, "Sharaf DG", total)
    with user_session(user_id) as db:
        line = LineItem(
            user_id=user_id,
            invoice_id=invoice_id,
            line_no=1,
            description_raw="MACBOOK AIR 13 M3",
            line_total=Decimal(total),
        )
        db.add(line)
        db.flush()
        db.add(
            Warranty(
                user_id=user_id,
                invoice_id=invoice_id,
                line_item_id=line.id,
                kind="standard",
                source="invoice",
                period_months=12,
                starts_on=NOV,
                ends_on=NOV.replace(year=NOV.year + 1),
            )
        )
        db.commit()
        return invoice_id, line.id


def electronics(
    user_id: uuid.UUID,
    txn_id: uuid.UUID,
    *,
    category: str = "Electronics",
    amount_aed: str | None = None,
) -> None:
    """Make the transaction a purchase in `category` (a top-level category, or one of its
    children), as the AI classification would."""
    with user_session(user_id) as db:
        found = db.scalars(select(Category).where(Category.name == category)).first()
        assert found is not None, category
        values: dict[str, object] = {"category_id": found.id, "spend_status": "spend"}
        if amount_aed is not None:
            values["amount_aed"] = Decimal(amount_aed)
        db.execute(update(Transaction).where(Transaction.id == txn_id).values(**values))
        db.commit()


def nudges(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Notification).where(
                    Notification.user_id == user_id, Notification.link == NUDGE_LINK
                )
            )
        )


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


# --- The acceptance examples ---


def test_a_linked_laptop_shows_its_card_in_assets(asha: User, asha_client: TestClient) -> None:
    invoice, line = laptop_bill(asha.id)
    book = Book(asha.id)
    (charge,) = book.statement(account(book, nickname="Travel card"), [LAPTOP])
    assert links(asha.id) == {(invoice, charge): AUTO}

    paid = [{"account": "Travel card ••4821", "on": NOV.isoformat()}]
    listed = ok(asha_client.get("/assets"))
    assert [(i["id"], i["paid_with"]) for i in listed["items"]] == [(str(line), paid)]
    assert ok(asha_client.get(f"/assets/{line}"))["paid_with"] == paid
    # The invoice and its line items show it too.
    assert ok(asha_client.get(f"/invoices/{invoice}"))["paid_with"] == paid


def test_an_unlinked_large_electronics_charge_produces_one_nudge(asha: User) -> None:
    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    electronics(asha.id, charge)

    remind_all(WEEK_LATER)
    remind_all(WEEK_LATER)  # the next run, and the day after, send nothing new
    remind_all(WEEK_LATER + dt.timedelta(days=1))

    (sent,) = nudges(asha.id)
    assert sent.title == "AED 3,499 at Sharaf DG has no invoice"
    assert sent.body == "Upload it so the warranty is tracked?"
    assert sent.type == "reminder"


# --- The label ---


def test_without_a_nickname_the_bank_and_type_name_the_account(asha: User) -> None:
    invoice, _ = laptop_bill(asha.id)
    book = Book(asha.id)
    book.statement(account(book), [LAPTOP])
    with user_session(asha.id) as db:
        assert paid_with(db, asha.id, [invoice]) == {
            invoice: [PaidWith(account="Emirates NBD credit card ••4821", on=NOV)]
        }


def test_a_split_payment_lists_both_accounts_oldest_first(
    asha: User, asha_client: TestClient
) -> None:
    invoice, _ = laptop_bill(asha.id, "3499.00")
    book = Book(asha.id)
    later = NOV + dt.timedelta(days=1)
    (card,) = book.statement(
        account(book, nickname="Travel card"), [("SHARAF DG DUBAI AE", "3000.00", DEBIT, later)]
    )
    (bank,) = book.statement(
        account(book, BANK, "1234", nickname="Salary"),
        [("SHARAF DG DUBAI AE", "499.00", DEBIT, NOV)],
    )
    for txn in (card, bank):
        response = asha_client.post(
            "/payment-links", json={"invoice_id": str(invoice), "txn_id": str(txn)}
        )
        ok(response, 201)

    assert ok(asha_client.get(f"/invoices/{invoice}"))["paid_with"] == [
        {"account": "Salary ••1234", "on": NOV.isoformat()},
        {"account": "Travel card ••4821", "on": later.isoformat()},
    ]


def test_suggestions_and_unlinked_invoices_show_nothing(
    asha: User, asha_client: TestClient
) -> None:
    first, _ = laptop_bill(asha.id)
    second, _ = laptop_bill(asha.id)
    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    assert links(asha.id) == {(first, charge): SUGGESTED, (second, charge): SUGGESTED}

    for invoice in (first, second):
        assert ok(asha_client.get(f"/invoices/{invoice}"))["paid_with"] == []
    assert all(i["paid_with"] == [] for i in ok(asha_client.get("/assets"))["items"])


# --- What the admin sees ---


def readable(payload: Any) -> Iterator[str]:
    """Every key and value of a JSON payload as text, leaving out ids and timestamps."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield str(key)
            yield from readable(value)
    elif isinstance(payload, list):
        for value in payload:
            yield from readable(value)
    elif payload is not None and not _is_id_or_timestamp(value := str(payload)):
        yield value


def _is_id_or_timestamp(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        pass
    try:
        dt.datetime.fromisoformat(value)
    except ValueError:
        return False
    return "T" in value


def test_view_as_shows_the_payment_type_only(
    asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    linked, _ = laptop_bill(asha.id)
    printed = bill(asha.id, "Example Grill", "88.00", payment_method="cash")
    unknown = bill(asha.id, "Example Cafe", "12.00", payment_method=None)
    book = Book(asha.id)
    book.statement(account(book, nickname="Travel card"), [LAPTOP])
    assert ok(asha_client.get(f"/invoices/{linked}"))["payment_type"] is None

    ok(admin_client.post("/admin/view-as", json={"user_id": str(asha.id)}))
    for invoice, expected in ((linked, "card"), (printed, "cash"), (unknown, None)):
        response = admin_client.get(f"/invoices/{invoice}")
        detail = ok(response)
        assert (detail["payment_type"], detail["paid_with"]) == (expected, [])
        assert "Travel card" not in response.text
        # Not the raw text: a random id or a timestamp's microseconds can hold "4821" by chance.
        assert not [value for value in readable(detail) if "4821" in value]
    assert admin_client.get("/assets").status_code == 403


def test_a_bank_account_or_wallet_payment_is_its_own_type(
    asha: User, admin_client: TestClient
) -> None:
    bank_paid, _ = laptop_bill(asha.id, "1200.00")
    wallet_paid, _ = laptop_bill(asha.id, "640.00")
    book = Book(asha.id)
    book.statement(account(book, BANK, "1234"), [("SHARAF DG DUBAI AE", "1200.00", DEBIT, NOV)])
    book.statement(account(book, "wallet", "9999"), [("SHARAF DG DUBAI AE", "640.00", DEBIT, NOV)])
    assert set(links(asha.id).values()) == {AUTO}

    ok(admin_client.post("/admin/view-as", json={"user_id": str(asha.id)}))
    types = {
        invoice: ok(admin_client.get(f"/invoices/{invoice}"))["payment_type"]
        for invoice in (bank_paid, wallet_paid)
    }
    assert types == {bank_paid: "bank", wallet_paid: "wallet"}


def paid_by_type(user_id: uuid.UUID, invoice_id: uuid.UUID) -> str | None:
    with user_session(user_id) as db:
        return db.get_one(Invoice, invoice_id).paid_by_type


def test_the_stored_type_follows_unlinking_and_an_account_type_change(
    asha: User, asha_client: TestClient
) -> None:
    invoice, _ = laptop_bill(asha.id)
    book = Book(asha.id)
    card = account(book, nickname="Travel card")
    book.statement(card, [LAPTOP])
    assert paid_by_type(asha.id, invoice) == "card"

    # The account was really a current account: the invoice was paid from the bank.
    edited = asha_client.put(
        f"/accounts/{card}",
        json={
            "bank": "Emirates NBD",
            "country": "AE",
            "type": "current",
            "last4": "4821",
            "currency": "AED",
            "nickname": "Travel card",
            "status": "active",
        },
    )
    ok(edited)
    assert paid_by_type(asha.id, invoice) == "bank"

    (link_id,) = [k["id"] for k in ok(asha_client.get(f"/invoices/{invoice}/payments"))["links"]]
    assert asha_client.delete(f"/payment-links/{link_id}").status_code == 204
    assert paid_by_type(asha.id, invoice) is None
    assert ok(asha_client.get(f"/invoices/{invoice}"))["paid_with"] == []


def test_no_admin_view_reads_payment_links(owner_engine: Engine) -> None:
    """An invoice's payment type for the admin comes from the invoice alone (§13): only the admin
    ledger reads the links, to count each dirham once (S-29.4). (The accounts, statements and
    transactions guards live in test_accounts and test_statement_extract.)"""
    assert admin_views_reading(owner_engine, "payment_links") == ADMIN_LEDGER


# --- The nudge's rules ---


def due(user_id: uuid.UUID, day: dt.date = WEEK_LATER) -> list[uuid.UUID]:
    with user_session(user_id) as db:
        return [m.txn_id for m in nudge.missing_invoices(db, user_id, day)]


def test_the_threshold(asha: User, monkeypatch: pytest.MonkeyPatch) -> None:
    book = Book(asha.id)
    card = account(book)
    at, under = book.statement(
        card,
        [
            ("SHARAF DG DUBAI AE", "500.00", DEBIT, NOV),
            ("SHARAF DG DUBAI AE", "499.99", DEBIT, NOV),
        ],
    )
    for txn in (at, under):
        electronics(asha.id, txn)
    assert due(asha.id) == [at]

    monkeypatch.setenv("NUDGE_MIN_AED", "1000")
    get_settings.cache_clear()
    try:
        assert due(asha.id) == []
    finally:
        get_settings.cache_clear()


def test_appliances_and_subcategories_count_other_categories_dont(asha: User) -> None:
    book = Book(asha.id)
    washer, phone, sofa, untyped = book.statement(
        account(book),
        [
            ("CARREFOUR DUBAI AE", "1899.00", DEBIT, NOV),
            ("EMAX DUBAI AE", "3399.00", DEBIT, NOV),
            ("IKEA DUBAI AE", "2500.00", DEBIT, NOV),
            ("JUMBO DUBAI AE", "2499.00", DEBIT, NOV),
        ],
    )
    electronics(asha.id, washer, category="Appliances")
    electronics(asha.id, phone, category="Phone")  # under Electronics
    electronics(asha.id, sofa, category="Home")
    with user_session(asha.id) as db:  # no category yet
        db.execute(update(Transaction).where(Transaction.id == untyped).values(category_id=None))
        db.commit()

    assert set(due(asha.id)) == {washer, phone}


def test_the_week_of_waiting_and_the_90_day_limit(asha: User) -> None:
    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    electronics(asha.id, charge)

    assert due(asha.id, WEEK_LATER - dt.timedelta(days=1)) == []
    assert due(asha.id, WEEK_LATER) == [charge]
    last = NOV + dt.timedelta(days=nudge.MAX_AGE_DAYS)
    assert due(asha.id, last) == [charge]
    assert due(asha.id, last + dt.timedelta(days=1)) == []


def test_a_linked_or_suggested_invoice_stops_it(asha: User) -> None:
    laptop_bill(asha.id)
    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    electronics(asha.id, charge)
    assert set(links(asha.id).values()) == {AUTO}
    assert due(asha.id) == []

    with user_session(asha.id) as db:
        db.execute(update(PaymentLink).values(status=SUGGESTED))
        db.commit()
    assert due(asha.id) == []

    with user_session(asha.id) as db:  # rejected: the user says that invoice isn't this one
        db.execute(update(PaymentLink).values(status=LinkStatus.REJECTED.value))
        db.commit()
    assert due(asha.id) == [charge]


def test_credits_refunds_and_excluded_rows_are_never_nudged(asha: User) -> None:
    book = Book(asha.id)
    refund, moved = book.statement(
        account(book),
        [
            ("SHARAF DG REFUND DUBAI AE", "3499.00", "credit", NOV),
            ("SHARAF DG DUBAI AE", "3499.00", DEBIT, NOV),
        ],
    )
    electronics(asha.id, refund)
    electronics(asha.id, moved)
    with user_session(asha.id) as db:
        db.execute(
            update(Transaction)
            .where(Transaction.id == moved)
            .values(spend_status="excluded", excluded_reason="duplicate")
        )
        db.commit()
    assert due(asha.id) == []


def test_another_currency_uses_the_aed_amount_and_shows_both(asha: User) -> None:
    book = Book(asha.id)
    inr = book.account(CARD, "7788", currency="INR")
    (charge,) = book.statement(inr, [("CROMA MUMBAI IN", "80000.00", DEBIT, NOV)], currency="INR")
    electronics(asha.id, charge, amount_aed="3520.50")

    remind_all(WEEK_LATER)

    (sent,) = nudges(asha.id)
    assert sent.title.startswith("AED 3,520.50 (INR 80,000) at ")
    assert sent.title.endswith(" has no invoice")


def test_without_a_merchant_the_date_names_it() -> None:
    missing = nudge.MissingInvoice(
        txn_id=uuid.uuid4(),
        on=NOV,
        amount_aed=Decimal("2499"),
        amount=Decimal("2499"),
        currency="AED",
        merchant=None,
    )
    assert nudge.message(missing)[0] == "AED 2,499 on 3 Nov 2026 has no invoice"


def test_the_user_can_turn_it_off(asha: User, asha_client: TestClient) -> None:
    assert ok(asha_client.get("/auth/me"))["notify_missing_invoice"] is True
    changed = ok(asha_client.patch("/auth/me", json={"notify_missing_invoice": False}))
    assert changed["notify_missing_invoice"] is False

    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    electronics(asha.id, charge)
    remind_all(WEEK_LATER)
    assert nudges(asha.id) == []


def test_each_user_is_nudged_about_their_own(db: Session, asha: User) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    book = Book(asha.id)
    (charge,) = book.statement(account(book), [LAPTOP])
    electronics(asha.id, charge)

    remind_all(WEEK_LATER)

    assert len(nudges(asha.id)) == 1
    assert nudges(ben.id) == []

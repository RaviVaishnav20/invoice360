"""A credit note and the card refund it describes (REVIEW.md H7).

A refund document (stored negative) and the card credit that brought the money back both used to
take the amount off spend, so a AED 200 purchase refunded in full added up to -200. Matching now
links a refund document to its card credit when it is certain (an automatic link only, never a
suggestion), and the spend ledger then counts the refund once, through the document. The payments
panel on either side calls it a refund. The user can unlink it like any other link.

No test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Transaction, User
from app.statements.special import refresh_accounts
from tests.helpers import make_user, signed_in
from tests.test_matching import AUTO, CARD, CREDIT, DEBIT, NOV, bill, links, tree  # noqa: F401 - fixture
from tests.test_transfers import Book

D = Decimal
NOON = "NOON.COM DUBAI AE"
LATER = NOV + dt.timedelta(days=10)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


def card_statement(
    user_id: uuid.UUID, rows: list[tuple[str, str, str, dt.date]], last4: str = "4821"
) -> list[uuid.UUID]:
    """A card statement saved as the pipeline leaves it: AED amounts, then every account rule
    worked out again (which ends by matching)."""
    book = Book(user_id)
    account = book.account(CARD, last4)
    ids = book.statement(account, [(d, D(a), w, day) for d, a, w, day in rows])
    with user_session(user_id) as db:
        db.execute(
            update(Transaction).where(Transaction.id.in_(ids)).values(amount_aed=Transaction.amount)
        )
        refresh_accounts(db, user_id, [account])
        db.commit()
    return ids


def spend_total(user_id: uuid.UUID) -> Decimal:
    with user_session(user_id) as db:
        total = db.scalar(text("SELECT coalesce(sum(aed), 0) FROM spend_ledger"))
    return D(total).quantize(D("0.01"))


def credit_note(user_id: uuid.UUID, day: dt.date = LATER) -> uuid.UUID:
    return bill(user_id, "Noon", "-200.00", day, doc_kind="refund")


ROWS = [
    (NOON, "200.00", DEBIT, NOV),
    (NOON, "200.00", CREDIT, LATER + dt.timedelta(days=2)),
]


def test_a_credit_note_links_to_its_card_credit_and_counts_once(asha: User) -> None:
    order = bill(asha.id, "Noon", "200.00")
    refund = credit_note(asha.id)
    charge, credit = card_statement(asha.id, ROWS)

    assert links(asha.id) == {(order, charge): AUTO, (refund, credit): AUTO}
    assert spend_total(asha.id) == D("0.00")


def test_the_card_credit_first_then_the_credit_note(asha: User) -> None:
    order = bill(asha.id, "Noon", "200.00")
    charge, credit = card_statement(asha.id, ROWS)
    assert spend_total(asha.id) == D("0.00")  # no credit note yet: the card credit is the refund

    refund = credit_note(asha.id)

    assert links(asha.id) == {(order, charge): AUTO, (refund, credit): AUTO}
    assert spend_total(asha.id) == D("0.00")


def test_a_credit_note_is_never_linked_to_a_charge_nor_a_bill_to_a_credit(asha: User) -> None:
    credit_note(asha.id, NOV)
    card_statement(asha.id, [(NOON, "200.00", DEBIT, NOV + dt.timedelta(days=1))])
    assert links(asha.id) == {}

    bill(asha.id, "Noon", "200.00", LATER)
    card_statement(asha.id, [(NOON, "200.00", CREDIT, LATER + dt.timedelta(days=1))], "1111")
    assert links(asha.id) == {}


def test_the_payments_panels_call_it_a_refund_and_it_can_be_unlinked(asha: User) -> None:
    bill(asha.id, "Noon", "200.00")
    refund = credit_note(asha.id)
    _charge, credit = card_statement(asha.id, ROWS)

    client: TestClient
    with signed_in(asha.email) as client:
        on_invoice = client.get(f"/invoices/{refund}/payments").json()
        assert on_invoice["refund"] is True
        assert on_invoice["invoice"]["remaining"] == "0.00"
        [link] = on_invoice["links"]
        assert (link["status"], link["allocated_amount"]) == ("auto", "200.00")

        on_txn = client.get(f"/transactions/{credit}/payments").json()
        assert on_txn["refund"] is True
        assert [k["invoice"]["id"] for k in on_txn["links"]] == [str(refund)]

        assert client.delete(f"/payment-links/{link['id']}").status_code == 204

    assert (refund, credit) not in {pair for pair, s in links(asha.id).items() if s == AUTO}
    assert spend_total(asha.id) == D("-200.00")  # the user said they aren't the same refund


def test_a_bills_panel_is_not_a_refund(asha: User) -> None:
    order = bill(asha.id, "Noon", "200.00")
    card_statement(asha.id, ROWS[:1])
    with signed_in(asha.email) as client:
        assert client.get(f"/invoices/{order}/payments").json()["refund"] is False


def test_the_refund_comes_off_the_card_it_went_back_to(asha: User) -> None:
    from app.accounts.attribution import attributed

    bill(asha.id, "Noon", "200.00")
    credit_note(asha.id)
    charge, _credit = card_statement(asha.id, ROWS)
    with user_session(asha.id) as db:
        card = db.get_one(Transaction, charge).account_id
        by_key: dict[object, Decimal] = {}
        for share in attributed(db, asha.id, NOV, LATER + dt.timedelta(days=30)):
            by_key[share.key] = by_key.get(share.key, D(0)) + share.aed
    assert {k: v.quantize(D("0.01")) for k, v in by_key.items() if v} == {}
    assert card is not None

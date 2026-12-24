"""A card charge that paid an invoice, then refunded in full with the same wording (REVIEW.md H6).

The credit used to be taken as a reversal of the charge: both rows were left out, which dropped
the payment link, but the invoice still counted. The purchase stayed in spend although the money
came back. A charge that pays an invoice is no longer reversed: it stays linked to its invoice and
the credit counts as a refund, so the three add up to nothing. Either side may arrive first.

No test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import Transaction, User
from app.statements.special import refresh_accounts
from tests.helpers import make_user
from tests.test_matching import AUTO, CARD, CREDIT, DEBIT, NOV, bill, links, tree  # noqa: F401 - fixture
from tests.test_transfers import Book

D = Decimal
NOON = "NOON.COM DUBAI AE"


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


def card_statement(
    user_id: uuid.UUID, rows: list[tuple[str, str, str, dt.date]]
) -> list[uuid.UUID]:
    """A card statement saved as the pipeline leaves it: AED amounts, then every account rule
    (overlaps, reversals, spend status, pairs and payment links) worked out again."""
    book = Book(user_id)
    account = book.account(CARD, "4821")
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


def statuses(user_id: uuid.UUID, ids: list[uuid.UUID]) -> list[tuple[str | None, str | None]]:
    with user_session(user_id) as db:
        rows = {r.id: r for r in db.scalars(select(Transaction).where(Transaction.id.in_(ids)))}
        return [(rows[i].spend_status, rows[i].excluded_reason) for i in ids]


REFUNDED = [
    (NOON, "500.00", DEBIT, NOV),
    (NOON, "500.00", CREDIT, NOV + dt.timedelta(days=4)),
]


def test_the_invoice_first_then_the_charge_and_its_refund(asha: User) -> None:
    order = bill(asha.id, "Noon", "500.00")
    charge, credit = card_statement(asha.id, REFUNDED)

    assert links(asha.id) == {(order, charge): AUTO}
    assert statuses(asha.id, [charge, credit]) == [("spend", None), ("refund", None)]
    assert spend_total(asha.id) == D("0.00")


def test_the_charge_and_its_refund_first_then_the_invoice(asha: User) -> None:
    charge, credit = card_statement(asha.id, REFUNDED)
    assert spend_total(asha.id) == D("0.00")  # a reversal: neither counts

    order = bill(asha.id, "Noon", "500.00")

    assert links(asha.id) == {(order, charge): AUTO}
    assert statuses(asha.id, [charge, credit]) == [("spend", None), ("refund", None)]
    assert spend_total(asha.id) == D("0.00")


def test_without_an_invoice_it_is_still_a_reversal(asha: User) -> None:
    charge, credit = card_statement(asha.id, REFUNDED)
    assert statuses(asha.id, [charge, credit]) == [
        ("excluded", "reversal"),
        ("excluded", "reversal"),
    ]
    assert spend_total(asha.id) == D("0.00")

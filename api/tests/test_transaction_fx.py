"""Statement rows without an exchange rate (REVIEW.md H9).

A row in a currency with no rate yet has no AED amount and is left out of spend. The Overview
counts it under "not counted: no rate yet", and it is filled in once rates arrive: by
`python -m app.fx recompute`, the daily ECB update and an admin's manual rate.

Rates come from the ECB fixture (`tests/fixtures/fx/`); no test calls the network or an AI service.
"""

import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.orm import Session

from app.db import user_session
from app.fx import ecb, tasks
from app.fx.convert import recompute_all
from app.fx.rates import store_ecb
from app.models import Account, Statement, Transaction, User, UserRole
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import make_document
from tests.test_fx_update import FakeEcb
from tests.test_invoice_fx import FRIDAY, aed_per_inr, in_aed

FIXTURES = Path(__file__).parent / "fixtures" / "fx"
D = Decimal


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


def inr_row(user_id: uuid.UUID) -> uuid.UUID:
    """A counted INR 1,000 purchase on an INR card statement, saved before any rate was loaded."""
    document = make_document(user_id)
    with user_session(user_id) as db:
        account = Account(
            user_id=user_id, bank="HDFC", country="IN", type="credit_card", last4="7788",
            currency="INR",
        )  # fmt: skip
        db.add(account)
        db.flush()
        statement = Statement(
            user_id=user_id,
            document_id=document.id,
            account_id=account.id,
            account_type="credit_card",
            currency="INR",
            period_end=FRIDAY,
            page_count=1,
        )
        db.add(statement)
        db.flush()
        row = Transaction(
            user_id=user_id,
            statement_id=statement.id,
            account_id=account.id,
            row_no=1,
            page_no=1,
            txn_date=FRIDAY,
            description_raw="SWIGGY BANGALORE",
            amount=D("1000.00"),
            direction="debit",
            currency="INR",
            txn_type="purchase",
            spend_status="spend",
        )
        db.add(row)
        db.commit()
        return row.id


def row_of(user_id: uuid.UUID, row_id: uuid.UUID) -> Transaction:
    with user_session(user_id) as db:
        return db.get_one(Transaction, row_id)


def overview(user: User) -> dict[str, Any]:
    with signed_in(user.email) as client:
        response = client.get("/overview", params={"date_from": "2024-01-01"})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def load_ecb_rates() -> None:
    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text()))
        system.commit()


EXPECTED = in_aed("1000.00", aed_per_inr(FRIDAY))


def test_a_row_without_a_rate_is_named_on_the_overview(asha: User) -> None:
    inr_row(asha.id)
    body = overview(asha)
    assert body["cards"]["in_range"]["aed"] == "0.00"
    assert body["alerts"]["not_converted"] == 1


def test_recompute_fills_in_a_row_without_a_rate(asha: User) -> None:
    row_id = inr_row(asha.id)
    assert row_of(asha.id, row_id).amount_aed is None

    load_ecb_rates()
    result = recompute_all()

    row = row_of(asha.id, row_id)
    assert (row.fx_rate, row.amount_aed) == (aed_per_inr(FRIDAY), EXPECTED)
    assert result.transactions == 1
    body = overview(asha)
    assert body["cards"]["in_range"]["aed"] == str(EXPECTED)
    assert body["alerts"]["not_converted"] == 0
    assert recompute_all().changed == 0  # nothing left to change


def test_the_daily_rate_update_fills_it_in(asha: User, monkeypatch: pytest.MonkeyPatch) -> None:
    row_id = inr_row(asha.id)
    monkeypatch.setattr(ecb, "fetch", FakeEcb())
    tasks.update()
    assert row_of(asha.id, row_id).amount_aed == EXPECTED


def test_an_admins_manual_rate_fills_it_in(db: Session, asha: User) -> None:
    row_id = inr_row(asha.id)
    make_user(db, "admin@example.com", "Admin", role=UserRole.ADMIN)
    rate = {"currency": "INR", "rate_date": FRIDAY.isoformat(), "aed_per_unit": "0.0442"}
    with signed_in("admin@example.com") as admin:
        assert admin.post("/admin/fx-rates", json=rate).status_code == 201
    row = row_of(asha.id, row_id)
    assert (row.fx_rate, row.amount_aed) == (D("0.0442"), D("44.20"))

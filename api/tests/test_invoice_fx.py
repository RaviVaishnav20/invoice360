"""Invoice totals in AED (S-12.2, architecture §6.2): converted on save and on edit, and recomputed.

Rates come from the ECB fixture (`tests/fixtures/fx/`): Friday 2024-03-08 and Monday 2024-03-11
have rates, the weekend between doesn't. No test calls the network or an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import ROUND_HALF_UP, Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.states import transition
from app.fx import ecb
from app.fx.__main__ import main as fx_cli
from app.fx.convert import recompute_all
from app.fx.rates import AED_PER_USD, set_manual, store_ecb
from app.invoices.editing import HEADER_FIELDS, LINE_FIELDS
from app.models import Document, DocumentStatus, Invoice, User
from app.pipeline.save import save_invoice
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import extract_fixture, make_document, triage_fixture

S = DocumentStatus
FIXTURES = Path(__file__).parent / "fixtures" / "fx"
FRIDAY = dt.date(2024, 3, 8)
SATURDAY = dt.date(2024, 3, 9)
MONDAY = dt.date(2024, 3, 11)
USD_PER_EUR = {FRIDAY: Decimal("1.0942"), MONDAY: Decimal("1.0926")}
INR_PER_EUR = {FRIDAY: Decimal("90.5375"), MONDAY: Decimal("90.3905")}


def aed_per_inr(day: dt.date) -> Decimal:
    """As `rate()` gives it (12 significant digits), stored with 12 decimals."""
    with localcontext() as ctx:
        ctx.prec = 28
        exact = USD_PER_EUR[day] * AED_PER_USD / INR_PER_EUR[day]
        ctx.prec = 12
        value = +exact
    return value.quantize(Decimal("0.000000000001"), rounding=ROUND_HALF_UP)


def in_aed(total: str, fx_rate: Decimal) -> Decimal:
    return (Decimal(total) * fx_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@pytest.fixture
def rates(db: Session) -> None:
    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text()))
        system.commit()


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def data(currency: str = "INR", date: dt.date | None = FRIDAY, **more: Any) -> dict[str, Any]:
    """The grocery fixture (subtotal 20, tax 1, total 21), in another currency and on a date."""
    return {
        **extract_fixture("grocery_ae"),
        "currency": currency,
        "date": date.isoformat() if date else None,
        **more,
    }


def saved(user_id: uuid.UUID, extraction: dict[str, Any]) -> uuid.UUID:
    """A document through the save stage, as the pipeline leaves it; returns the invoice id."""
    document = make_document(user_id, S.VALIDATING)
    with user_session(user_id) as db:
        row = db.get(Document, document.id)
        assert row is not None
        row.triage = {**triage_fixture("amazon_invoice"), "category": "grocery", "country": "IN"}
        row.extraction = {"data": extraction, "schema": {"category": "grocery"}}
        db.flush()
        invoice_id = save_invoice(db, row)
        transition(db, row, S.PROCESSED)
        db.commit()
    return invoice_id


def invoice(user_id: uuid.UUID, invoice_id: uuid.UUID) -> Invoice:
    with user_session(user_id) as db:
        found = db.scalars(select(Invoice).where(Invoice.id == invoice_id)).one()
        db.expunge(found)
        return found


# --- On save ---


@pytest.mark.usefixtures("rates")
def test_an_inr_invoice_is_converted_at_its_own_dates_rate(asha: User) -> None:
    row = invoice(asha.id, saved(asha.id, data()))
    assert row.currency == "INR" and row.grand_total == Decimal("21.00")  # the original stays
    assert row.fx_rate == aed_per_inr(FRIDAY)
    assert row.grand_total_aed == in_aed("21.00", aed_per_inr(FRIDAY))


@pytest.mark.usefixtures("rates")
def test_a_weekend_invoice_uses_the_business_day_before(asha: User) -> None:
    row = invoice(asha.id, saved(asha.id, data(date=SATURDAY)))
    assert row.fx_rate == aed_per_inr(FRIDAY)


def test_an_aed_invoice_is_its_own_aed_amount(asha: User) -> None:
    row = invoice(asha.id, saved(asha.id, data(currency="AED")))
    assert row.fx_rate == Decimal(1)
    assert row.grand_total_aed == Decimal("21.00")


def test_an_invoice_without_a_date_uses_the_upload_day(asha: User) -> None:
    # USD is pegged, so it converts on any day, including the upload day.
    row = invoice(asha.id, saved(asha.id, data(currency="USD", date=None)))
    assert row.fx_rate == AED_PER_USD
    assert row.grand_total_aed == Decimal("77.12")  # 21 * 3.6725 = 77.1225


def test_without_a_rate_the_aed_fields_stay_empty_and_the_invoice_saves(asha: User) -> None:
    invoice_id = saved(asha.id, data())  # no rates loaded
    row = invoice(asha.id, invoice_id)
    assert row.grand_total == Decimal("21.00")
    assert row.fx_rate is None and row.grand_total_aed is None


@pytest.mark.usefixtures("rates")
def test_saving_again_keeps_one_invoice_with_the_same_conversion(asha: User) -> None:
    invoice_id = saved(asha.id, data())
    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.user_id == asha.id)).one()
        assert save_invoice(db, document) == invoice_id
        db.commit()
        assert db.scalars(select(Invoice)).all()[0].fx_rate == aed_per_inr(FRIDAY)


# --- On edit ---


def form(detail: dict[str, Any], **changes: Any) -> dict[str, Any]:
    body = {key: detail[key] for key in ("merchant", *HEADER_FIELDS)}
    body["line_items"] = [
        {key: line[key] for key in ("id", *LINE_FIELDS)} for line in detail["line_items"]
    ]
    body.update(changes)
    return body


@pytest.mark.usefixtures("rates")
def test_editing_the_date_or_total_converts_again(asha: User, asha_client: TestClient) -> None:
    invoice_id = saved(asha.id, data())
    detail = asha_client.get(f"/invoices/{invoice_id}").json()
    assert Decimal(detail["grand_total_aed"]) == in_aed("21.00", aed_per_inr(FRIDAY))
    assert Decimal(detail["fx_rate"]) == aed_per_inr(FRIDAY)

    after = asha_client.put(
        f"/invoices/{invoice_id}", json=form(detail, date=MONDAY.isoformat(), grand_total="50")
    ).json()
    assert Decimal(after["fx_rate"]) == aed_per_inr(MONDAY)
    assert Decimal(after["grand_total_aed"]) == in_aed("50", aed_per_inr(MONDAY))

    after = asha_client.put(f"/invoices/{invoice_id}", json=form(after, currency="AED")).json()
    assert Decimal(after["grand_total_aed"]) == Decimal("50.00")


@pytest.mark.usefixtures("rates")
def test_the_list_carries_the_aed_amount(asha: User, asha_client: TestClient) -> None:
    saved(asha.id, data())
    [row] = asha_client.get("/invoices").json()["items"]
    assert row["grand_total"] == "21.00"
    assert Decimal(row["grand_total_aed"]) == in_aed("21.00", aed_per_inr(FRIDAY))


# --- Recompute ---


def test_recompute_fills_in_after_a_rate_is_added_for_every_user(asha: User, ben: User) -> None:
    mine = saved(asha.id, data())
    theirs = saved(ben.id, data(currency="SAR"))
    assert invoice(asha.id, mine).grand_total_aed is None

    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text()))
        set_manual(system, "SAR", FRIDAY, Decimal("0.979"))
        system.commit()
    result = recompute_all()

    assert (result.invoices, result.changed, result.without_rate) == (2, 2, 0)
    assert invoice(asha.id, mine).grand_total_aed == in_aed("21.00", aed_per_inr(FRIDAY))
    assert invoice(ben.id, theirs).fx_rate == Decimal("0.979")
    assert invoice(ben.id, theirs).grand_total_aed == Decimal("20.56")  # 21 * 0.979 = 20.559

    again = recompute_all()  # nothing left to change
    assert (again.invoices, again.changed) == (2, 0)


@pytest.mark.usefixtures("rates")
def test_recompute_corrects_a_stale_conversion(asha: User) -> None:
    invoice_id = saved(asha.id, data())
    with user_session(asha.id) as db:
        row = db.get(Invoice, invoice_id)
        assert row is not None
        row.fx_rate, row.grand_total_aed = Decimal("1"), Decimal("21.00")
        db.commit()
    assert recompute_all().changed == 1
    assert invoice(asha.id, invoice_id).fx_rate == aed_per_inr(FRIDAY)


def test_recompute_counts_invoices_still_without_a_rate(
    asha: User, capsys: pytest.CaptureFixture[str]
) -> None:
    saved(asha.id, data())
    assert fx_cli(["recompute"]) == 0
    assert "Reconverted 1 invoices: 0 changed, 1 without a rate." in capsys.readouterr().out

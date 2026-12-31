"""Near-duplicates: one invoice uploaded twice in different forms (S-17.4), and two real
purchases that look alike, which both count (S-36.4).

The pipeline runs inline; triage and extraction answer from recorded fixtures, never an AI service.
The check is off in other tests (every fake upload reads as the same invoice) and on here.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.duplicates import check_document, same_invoice
from app.models import Document, DocumentStatus, Invoice, User
from app.pipeline import tasks
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    fake_extract,
    receipt,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus


@pytest.fixture(autouse=True)
def check_duplicates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", True)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


_SIZE = iter(range(10_000))


def photo(client: TestClient) -> uuid.UUID:
    """A phone photo, different each time (so never an exact duplicate)."""
    return upload(client, receipt(size=(800 + next(_SIZE), 1100)), name="photo.jpg")


def document(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        found = db.get(Document, document_id)
        assert found is not None
        db.expunge(found)
        return found


def invoice_of(user_id: uuid.UUID, document_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        invoice_id = db.scalar(select(Invoice.id).where(Invoice.document_id == document_id))
        assert invoice_id is not None
        return invoice_id


def overview(client: TestClient) -> dict[str, Any]:
    response = client.get("/overview", params={"date_from": "2025-01-01"})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def amazon(**changes: Any) -> dict[str, Any]:
    return {**extract_fixture("amazon_ae"), **changes}


def careem(fare: str) -> dict[str, Any]:
    """A Careem ride receipt: no invoice number, one line, the fare."""
    ride = extract_fixture("uber_ride_ae")
    line = {**ride["line_items"][0], "unit_price": fare, "line_total": fare}
    return {
        **ride,
        "merchant": "Careem",
        "invoice_no": None,
        "date": "2026-12-20",
        "grand_total": fare,
        "line_items": [line],
        "category_fields": {**ride["category_fields"], "base_fare": fare},
    }


def no_number(**changes: Any) -> dict[str, Any]:
    """The Amazon invoice as a photo that shows no invoice or order number."""
    return amazon(invoice_no=None, order_no=None, **changes)


# --- Acceptance ---


def test_the_emailed_pdf_and_a_photo_of_the_same_invoice_count_once(
    asha: User, asha_client: TestClient
) -> None:
    pdf = upload(asha_client, digital_pdf(), name="amazon-invoice.pdf")
    snap = photo(asha_client)

    assert document(asha.id, pdf).status == S.PROCESSED
    copy = document(asha.id, snap)
    assert (copy.status, copy.duplicate_of) == (S.DUPLICATE, pdf)
    [event] = [e for e in events_of(asha.id, snap) if e.to_status == S.DUPLICATE]
    assert event.details == {
        "stage": "enrich",
        "check": "near_duplicate",
        "reason": "invoice_no",
        "duplicate_of": str(pdf),
    }

    body = overview(asha_client)
    assert body["cards"]["in_range"]["aed"] == "200.00"
    assert body["cards"]["purchase_count"] == 1
    assert body["alerts"]["possible_duplicates"] == 1

    detail = asha_client.get(f"/invoices/{invoice_of(asha.id, snap)}").json()
    assert detail["status"] == "duplicate"
    assert detail["duplicate_of"] == str(invoice_of(asha.id, pdf))
    original = asha_client.get(f"/invoices/{invoice_of(asha.id, pdf)}").json()
    assert original["duplicate_of"] is None

    listed = asha_client.get("/invoices", params={"status": "duplicate"}).json()
    assert [row["id"] for row in listed["items"]] == [str(invoice_of(asha.id, snap))]


def test_two_careem_rides_a_little_apart_on_one_day_both_count(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S-36.4: 20.00 and 20.10 are within 1%, but two rides, not one receipt twice."""
    fake_extract(monkeypatch, [careem("20.00"), careem("20.10")])
    first, second = photo(asha_client), photo(asha_client)

    for document_id in (first, second):
        found = document(asha.id, document_id)
        assert found.status != S.DUPLICATE
        assert found.possible_duplicate_of is None
    body = overview(asha_client)
    assert body["cards"]["in_range"]["aed"] == "40.10"
    assert body["cards"]["purchase_count"] == 2
    assert body["alerts"]["possible_duplicates"] == 0


def test_same_date_total_and_line_items_without_numbers_is_a_duplicate(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The photo shows no invoice number; its total and lines are those of the PDF.
    fake_extract(monkeypatch, [amazon(), no_number()])
    first, second = photo(asha_client), photo(asha_client)
    assert document(asha.id, second).duplicate_of == first
    marked = [e.details for e in events_of(asha.id, second) if e.to_status == "duplicate"]
    assert [d["reason"] for d in marked if d] == ["line_items"]


def test_same_date_and_total_without_lines_to_compare_is_only_suggested(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The photo shows no number and no lines: the same invoice, or a second purchase.
    fake_extract(monkeypatch, [amazon(), no_number(line_items=[])])
    first, second = photo(asha_client), photo(asha_client)

    suggested = document(asha.id, second)
    assert (suggested.status, suggested.possible_duplicate_of) == (S.PROCESSED, first)
    body = overview(asha_client)
    assert body["cards"]["in_range"]["aed"] == "400.00"  # both still count
    assert body["alerts"]["possible_duplicates"] == 1
    detail = asha_client.get(f"/invoices/{invoice_of(asha.id, second)}").json()
    assert detail["possible_duplicate_of"] == str(invoice_of(asha.id, first))
    assert detail["duplicate_of"] is None
    listed = asha_client.get("/invoices", params={"status": "duplicate"}).json()
    assert [row["id"] for row in listed["items"]] == [str(invoice_of(asha.id, second))]
    # Checking again changes nothing.
    assert check_document(asha.id, second) == []
    assert check_document(asha.id, first) == []
    assert document(asha.id, second).possible_duplicate_of == first


def test_its_a_duplicate_stops_counting_a_suggestion(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_extract(monkeypatch, [amazon(), no_number(line_items=[])])
    first, second = photo(asha_client), photo(asha_client)

    response = asha_client.post(f"/invoices/{invoice_of(asha.id, second)}/duplicate")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["duplicate_of"]) == ("duplicate", str(invoice_of(asha.id, first)))
    assert body["possible_duplicate_of"] is None
    marked = document(asha.id, second)
    assert (marked.duplicate_of, marked.possible_duplicate_of) == (first, None)
    assert overview(asha_client)["cards"]["in_range"]["aed"] == "200.00"
    # Asked again, there is nothing to confirm.
    again = asha_client.post(f"/invoices/{invoice_of(asha.id, second)}/duplicate")
    assert again.status_code == 409


def test_not_a_duplicate_on_a_suggestion_keeps_it_and_never_asks_again(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_extract(monkeypatch, [amazon(), no_number(line_items=[])])
    first, second = photo(asha_client), photo(asha_client)

    response = asha_client.post(f"/invoices/{invoice_of(asha.id, second)}/not-duplicate")
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["possible_duplicate_of"]) == (
        "processed",
        None,
    )
    kept = document(asha.id, second)
    assert (kept.possible_duplicate_of, kept.not_duplicate_of) == (None, [first])
    assert overview(asha_client)["alerts"]["possible_duplicates"] == 0
    assert check_document(asha.id, second) == []
    assert check_document(asha.id, first) == []
    assert document(asha.id, second).possible_duplicate_of is None


def test_a_suggestion_needs_a_suggested_invoice(
    asha: User, asha_client: TestClient, ben_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_extract(monkeypatch, [amazon(), no_number(line_items=[])])
    first, second = photo(asha_client), photo(asha_client)
    assert asha_client.post(f"/invoices/{invoice_of(asha.id, first)}/duplicate").status_code == 409
    assert asha_client.post(f"/invoices/{uuid.uuid4()}/duplicate").status_code == 404
    # Another user can't answer it.
    assert ben_client.post(f"/invoices/{invoice_of(asha.id, second)}/duplicate").status_code == 404
    assert document(asha.id, second).possible_duplicate_of == first


def test_deleting_the_suggested_original_takes_the_suggestion_away(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_extract(monkeypatch, [amazon(), no_number(line_items=[])])
    first, second = photo(asha_client), photo(asha_client)
    assert asha_client.delete(f"/documents/{first}").status_code == 204
    assert document(asha.id, second).possible_duplicate_of is None
    assert overview(asha_client)["alerts"]["possible_duplicates"] == 0


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"invoice_no": None, "grand_total": "210.00"}, id="total 5% apart"),
        pytest.param(
            {
                "invoice_no": None,
                "order_no": None,
                "line_items": [
                    {**extract_fixture("amazon_ae")["line_items"][0], "line_total": "90.48"},
                    {**extract_fixture("amazon_ae")["line_items"][1], "line_total": "100.00"},
                ],
            },
            id="other line items",
        ),
        pytest.param({"invoice_no": None, "date": "2025-04-04"}, id="another day"),
        pytest.param({"invoice_no": "AE-INV-2025-000124"}, id="another invoice number"),
        pytest.param({"merchant": "Noon"}, id="another merchant"),
    ],
)
def test_different_invoices_are_not_duplicates(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any]
) -> None:
    fake_extract(monkeypatch, [amazon(), amazon(**changes)])
    first, second = photo(asha_client), photo(asha_client)
    # Some read as needing review (the changed total no longer adds up), never as a duplicate,
    # nor suggested as one.
    found = [document(asha.id, d) for d in (first, second)]
    assert S.DUPLICATE not in [d.status for d in found]
    assert [d.possible_duplicate_of for d in found] == [None, None]


def test_another_users_invoice_is_never_a_duplicate(
    asha: User, ben: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    mine, theirs = photo(asha_client), photo(ben_client)
    assert document(asha.id, mine).status == S.PROCESSED
    assert document(ben.id, theirs).status == S.PROCESSED


# --- Which one is the duplicate, and running it again ---


def test_the_later_upload_is_the_duplicate_whichever_finishes_first(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tasks, "CHECK_DUPLICATES", False)
    earlier, later = photo(asha_client), photo(asha_client)
    # The later upload was checked first, before the earlier one finished: nothing then.
    assert check_document(asha.id, earlier) == [later]
    assert document(asha.id, later).duplicate_of == earlier
    assert document(asha.id, earlier).status == S.PROCESSED


def test_checking_again_changes_nothing(asha: User, asha_client: TestClient) -> None:
    first, second = photo(asha_client), photo(asha_client)
    events = len(events_of(asha.id, second))
    assert check_document(asha.id, first) == []
    assert check_document(asha.id, second) == []
    assert len(events_of(asha.id, second)) == events
    assert document(asha.id, second).duplicate_of == first


def test_a_third_copy_is_a_duplicate_of_the_first(asha: User, asha_client: TestClient) -> None:
    first, second, third = photo(asha_client), photo(asha_client), photo(asha_client)
    assert [document(asha.id, d).duplicate_of for d in (second, third)] == [first, first]
    assert overview(asha_client)["alerts"]["possible_duplicates"] == 2


def test_an_exact_re_upload_is_not_a_possible_duplicate(
    asha: User, asha_client: TestClient
) -> None:
    data = receipt(size=(950, 1250))
    upload(asha_client, data)
    again = asha_client.post(
        "/documents", files=[("files", ("bill.jpg", data, "image/jpeg"))]
    ).json()
    assert again["results"][0]["status"] == "duplicate"
    assert overview(asha_client)["alerts"]["possible_duplicates"] == 0


# --- Not a duplicate ---


def test_not_a_duplicate_counts_it_again_and_it_stays_so(
    asha: User, asha_client: TestClient
) -> None:
    first, second = photo(asha_client), photo(asha_client)
    invoice_id = invoice_of(asha.id, second)

    response = asha_client.post(f"/invoices/{invoice_id}/not-duplicate")
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["duplicate_of"]) == ("processed", None)
    kept = document(asha.id, second)
    assert (kept.status, kept.duplicate_of, kept.not_duplicate_of) == (S.PROCESSED, None, [first])

    body = overview(asha_client)
    assert body["cards"]["in_range"]["aed"] == "400.00"
    assert body["alerts"]["possible_duplicates"] == 0
    # Checked again (as after a re-read), the pair is left alone.
    assert check_document(asha.id, second) == []
    assert check_document(asha.id, first) == []
    # A third copy is still a duplicate of the first.
    third = photo(asha_client)
    assert document(asha.id, third).duplicate_of == first


def test_not_a_duplicate_returns_an_invoice_to_review(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The copy's tax doesn't add up, so it was waiting for review when it was marked.
    fake_extract(monkeypatch, [amazon(), amazon(tax_total="50.00")])
    photo(asha_client)
    second = photo(asha_client)
    assert [(e.from_status, e.to_status) for e in events_of(asha.id, second)][-1] == (
        "needs_review",
        "duplicate",
    )

    response = asha_client.post(f"/invoices/{invoice_of(asha.id, second)}/not-duplicate")
    assert response.json()["status"] == "needs_review"


def test_not_a_duplicate_needs_a_duplicate(asha: User, asha_client: TestClient) -> None:
    first = photo(asha_client)
    response = asha_client.post(f"/invoices/{invoice_of(asha.id, first)}/not-duplicate")
    assert response.status_code == 409
    assert asha_client.post(f"/invoices/{uuid.uuid4()}/not-duplicate").status_code == 404


def test_another_user_cant_say_not_a_duplicate(
    asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    photo(asha_client)
    second = photo(asha_client)
    response = ben_client.post(f"/invoices/{invoice_of(asha.id, second)}/not-duplicate")
    assert response.status_code == 404
    assert document(asha.id, second).status == S.DUPLICATE


def test_deleting_the_original_keeps_the_duplicate(asha: User, asha_client: TestClient) -> None:
    first, second = photo(asha_client), photo(asha_client)
    assert asha_client.delete(f"/documents/{first}").status_code == 204
    copy = document(asha.id, second)
    assert (copy.status, copy.duplicate_of) == (S.DUPLICATE, None)
    detail = asha_client.get(f"/invoices/{invoice_of(asha.id, second)}").json()
    assert detail["duplicate_of"] is None
    response = asha_client.post(f"/invoices/{invoice_of(asha.id, second)}/not-duplicate")
    assert response.json()["status"] == "processed"


# --- Rules ---


LINES = (Decimal("40.00"), Decimal("60.00"))


def _invoice(**values: Any) -> Invoice:
    merchant = uuid.UUID(int=1)
    defaults: dict[str, Any] = {
        "merchant_id": merchant,
        "invoice_no": "INV-1042",
        "date": dt.date(2026, 12, 1),
        "currency": "AED",
        "grand_total": Decimal("100.00"),
    }
    return Invoice(**(defaults | values))


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        pytest.param({}, "invoice_no", id="same number"),
        pytest.param({"invoice_no": "inv 1042"}, "invoice_no", id="number written differently"),
        # Two rides on one day: within 1%, still two purchases (S-36.4).
        pytest.param({"invoice_no": None, "grand_total": Decimal("100.10")}, None, id="0.1%"),
        pytest.param({"invoice_no": None, "grand_total": Decimal("101.00")}, None, id="1%"),
        pytest.param({"invoice_no": None}, "date_total", id="same total, nothing else"),
        # Two purchases of the same price on one day, with their own numbers.
        pytest.param({"invoice_no": "INV-1043"}, None, id="another number, same date and total"),
        pytest.param({"invoice_no": None, "currency": "INR"}, None, id="another currency"),
        pytest.param({"invoice_no": None, "date": None}, None, id="no date"),
        pytest.param({"merchant_id": uuid.UUID(int=2)}, None, id="another merchant"),
        pytest.param({"merchant_id": None}, None, id="no merchant"),
    ],
)
def test_same_invoice(other: dict[str, Any], expected: str | None) -> None:
    assert same_invoice(_invoice(), _invoice(**other)) == expected
    assert same_invoice(_invoice(**other), _invoice()) == expected


@pytest.mark.parametrize(
    ("lines_a", "lines_b", "expected"),
    [
        pytest.param(LINES, LINES, "line_items", id="same lines: sure"),
        pytest.param(LINES, (Decimal("100.00"),), None, id="other lines: two purchases"),
        pytest.param(LINES, (), "date_total", id="lines on one only: a suggestion"),
        pytest.param((), (), "date_total", id="no lines: a suggestion"),
    ],
)
def test_same_invoice_without_numbers_compares_line_items(
    lines_a: tuple[Decimal, ...], lines_b: tuple[Decimal, ...], expected: str | None
) -> None:
    a, b = _invoice(invoice_no=None), _invoice(invoice_no=None)
    assert same_invoice(a, b, lines_a, lines_b) == expected
    assert same_invoice(b, a, lines_b, lines_a) == expected
    # Never across totals, even a fils apart.
    other = _invoice(invoice_no=None, grand_total=Decimal("100.01"))
    assert same_invoice(a, other, lines_a, lines_b) is None

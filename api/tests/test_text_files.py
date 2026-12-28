"""Text files as documents (S-34.32): which are accepted, their pages, and the dates of a Flipkart
travel booking, which prints no year. Every booking here is made up."""

import datetime as dt
import io
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import service
from app.documents.filetypes import CSV, TEXT, detect
from app.documents.flipkart_travel import booked_on, read_from_text
from app.extraction.models import InvoiceExtraction
from app.flights.sync import normalise_flight_number
from app.models import Document, DocumentPage, DocumentStatus, User
from app.pipeline.preprocess import (
    DIGITAL,
    REASONS,
    TEXT_TOO_LONG,
    TEXT_UNREADABLE,
    prepare_pdf,
    preprocess_document,
    text_pdf,
)
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import enbd_csv, status_of, upload

BOOKING = """My Travel Bookings

Trip Completed
Booking Id231220123456
JAN
05
BENGALURU
INDORE
IndiGo
6E-123
05 Jan, Fri
BLR22:00
TRAVELLERS
1. Asha Rao
ABC123
Base Fare (1 Traveller)
₹5,225
Coupon Discount (FLY)
- ₹225
Amount Paid
₹5,000
"""


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, "asha@example.com", "Asha Rao")


@pytest.fixture
def asha_client(asha: User) -> TestClient:
    return signed_in(asha.email)


def test_a_text_bill_is_accepted_by_its_name_and_contents() -> None:
    data = BOOKING.encode()
    assert detect(io.BytesIO(data), "trip.txt") == TEXT
    assert detect(io.BytesIO(data), "TRIP.TXT") == TEXT
    assert detect(io.BytesIO(BOOKING.encode("utf-16")), "trip.txt") == TEXT
    assert detect(io.BytesIO(data), "trip.html") is None
    assert detect(io.BytesIO(data)) is None
    assert detect(io.BytesIO(enbd_csv()), "statement.txt") == CSV  # still a statement


@pytest.mark.parametrize(
    "data",
    [
        b"hello",
        b"No amounts, only words, though quite a lot of them in here.",
        b"1\x00" * 50,
        b"\x01\x02 12345678901234567890123456789012345678901234567890",
    ],
)
def test_notes_and_binary_files_are_not_text_bills(data: bytes) -> None:
    assert detect(io.BytesIO(data), "notes.txt") is None


def test_every_line_is_on_the_drawn_page() -> None:
    pages = prepare_pdf(
        text_pdf(BOOKING + "<b>Fees & taxes</b>\n"),
        dpi=100,
        max_pages=30,
        max_pixels=100_000_000,
        text_min_chars=20,
        jpeg_quality=90,
    )
    assert [p.pdf_kind for p in pages] == [DIGITAL]
    lines = [line.strip() for line in (pages[0].text or "").splitlines() if line.strip()]
    wanted = [line for line in BOOKING.splitlines() if line] + ["<b>Fees & taxes</b>"]
    assert lines == wanted


def test_a_text_file_gets_pages(asha: User, asha_client: TestClient) -> None:
    document_id = upload(asha_client, BOOKING.encode(), "trip.txt")
    with user_session(asha.id) as db:
        document = db.get_one(Document, document_id)
        assert document.mime == "text/plain"
        preprocess_document(db, document)
        preprocess_document(db, document)  # again: same pages, not twice
        db.commit()
        pages = db.scalars(select(DocumentPage).where(DocumentPage.document_id == document_id))
        assert [(p.page_no, p.mime) for p in pages] == [(1, "image/png")]


@pytest.mark.parametrize(
    ("ending", "reason"),
    [(b"\x00\x01", TEXT_UNREADABLE), (b"Total 100.00\n" * 20_000, TEXT_TOO_LONG)],
)
def test_a_bad_text_file_fails_with_a_reason(
    asha: User, asha_client: TestClient, ending: bytes, reason: str
) -> None:
    # Only the start of a file is looked at when it is uploaded.
    document_id = upload(asha_client, b"Total 100.00\n" * 6_000 + ending, "trip.txt")
    assert status_of(asha.id, document_id) == DocumentStatus.FAILED
    with user_session(asha.id) as db:
        assert db.get_one(Document, document_id).rejection_reason == REASONS[reason]


def test_a_text_file_is_not_a_page_of_a_combined_document(asha_client: TestClient) -> None:
    files = [("files", ("a.txt", BOOKING.encode())), ("files", ("b.txt", BOOKING.encode()))]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 422
    assert {r["reason"] for r in response.json()["results"]} == {service.TEXT_IN_COMBINE}


# --- Flipkart travel dates ---


def test_the_booking_id_starts_with_the_booking_date() -> None:
    assert booked_on("231220123456") == dt.date(2023, 12, 20)
    assert booked_on("23122012345") == dt.date(2023, 12, 20)  # 5 digits after the date
    for other in (None, "", "ABC123", "231320123456", "2312201234567", "OD231220123456"):
        assert booked_on(other) is None


def trip(**values: Any) -> InvoiceExtraction:
    # As a model reads the page: the airline as the merchant, guessed years, swapped digits.
    segments = [
        {"flight_number": "6E\t123", "departure_date": "2026-12-30", "arrival_date": "2026-12-31"},
        {"flight_number": "IX 541", "departure_date": "2026-01-05", "arrival_date": None},
    ]
    fields = {"booking_reference": None, "segments": segments}
    data = {"merchant": "IndiGo", "date": None, "category_fields": fields}
    return InvoiceExtraction.model_validate({**data, **values})


TWO_FLIGHTS = BOOKING.replace("05 Jan, Fri", "05 Jan, Fri\nAir India Express\nIX-451")


def test_a_text_booking_takes_its_details_from_the_text() -> None:
    settled = read_from_text(trip(), "text/plain", TWO_FLIGHTS)
    assert settled.merchant == "Flipkart"
    numbers = [s["flight_number"] for s in settled.category_fields["segments"]]
    assert [normalise_flight_number(n) for n in numbers] == ["6E123", "IX451"]
    assert settled.date == dt.date(2023, 12, 20)
    assert settled.category_fields["booking_reference"] == "231220123456"
    assert settled.category_fields["segments"] == [
        {"flight_number": "6E 123", "departure_date": "2023-12-30", "arrival_date": "2023-12-31"},
        {"flight_number": "IX 451", "departure_date": "2024-01-05", "arrival_date": None},
    ]
    assert read_from_text(settled, "text/plain", TWO_FLIGHTS) == settled


def test_flight_numbers_stay_as_read_when_the_text_prints_another_count() -> None:
    settled = read_from_text(trip(), "text/plain", BOOKING)
    numbers = [s["flight_number"] for s in settled.category_fields["segments"]]
    assert numbers == ["6E\t123", "IX 541"]


def test_other_documents_keep_what_was_read() -> None:
    assert read_from_text(trip(), "application/pdf", TWO_FLIGHTS) == trip()
    assert read_from_text(trip(), "text/plain", "Emirates\nBooking Id231220123456\n") == trip()


def test_flight_days_come_from_the_text_when_none_was_read() -> None:
    # The model leaves a date without a year empty.
    text = BOOKING.replace("05 Jan, Fri", "31 Dec, Sun\nBLR22:00\n01 Jan, Mon").replace(
        "ABC123", "ABC123\nIX-451\n05 Jan, Fri\n05 Jan, Fri"
    )
    blank = [{"flight_number": None, "departure_date": None, "arrival_date": None}] * 2
    read = trip(category_fields={"booking_reference": None, "segments": blank})
    assert read_from_text(read, "text/plain", text).category_fields["segments"] == [
        {"flight_number": "6E 123", "departure_date": "2023-12-31", "arrival_date": "2024-01-01"},
        {"flight_number": "IX 451", "departure_date": "2024-01-05", "arrival_date": "2024-01-05"},
    ]

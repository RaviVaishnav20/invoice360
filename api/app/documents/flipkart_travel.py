"""Dates of a Flipkart travel booking saved as text (S-34.32).

The booking page of Flipkart Travel (run by Cleartrip), copied into a `.txt` file, prints flights
as "21 Feb, Tue" with no year, and never says when the trip was booked. The booking ID does: its
first six digits are the booking date (230213769216 was booked on 13 February 2023). So the
invoice is dated by its ID, and each flight gets the first year that puts it on or after that day.

The page names the airlines but not Flipkart, so it is known by its wording ("My Travel Bookings",
"Booking Id…"), and the merchant is set here. Its flight numbers are copied from the text too: a
model reading the page can swap digits.

Only text files are touched: a ticket or an email prints full dates.
"""

import datetime as dt
import re
from typing import Any

from app.documents.filetypes import TEXT
from app.extraction.models import InvoiceExtraction

_BOOKING_ID = re.compile(r"^([0-9]{2})([0-9]{2})([0-9]{2})[0-9]{5,6}$")
_PAGE_TITLE = "My Travel Bookings"
_PRINTED_ID = re.compile(r"^Booking Id\s*([0-9]{11,12})\s*$", re.MULTILINE)
_PRINTED_FLIGHT = re.compile(r"^\s*([A-Z0-9]{2}-[0-9]{1,4})\s*$", re.MULTILINE)
_PRINTED_DAY = re.compile(r"^\s*([0-9]{1,2} [A-Z][a-z]{2}), [A-Z][a-z]{2}\s*$", re.MULTILINE)
MERCHANT = "Flipkart"


def booked_on(booking_id: Any) -> dt.date | None:
    """The date a Flipkart travel booking ID starts with; None when it isn't such an ID."""
    match = _BOOKING_ID.match(booking_id.strip()) if isinstance(booking_id, str) else None
    if match is None:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return dt.date(2000 + year, month, day)
    except ValueError:
        return None


def _printed_days(text: str) -> list[str]:
    """Every "21 Feb, Tue" of `text` as an ISO date in a leap year; the real year comes later."""
    days = []
    for printed in _PRINTED_DAY.findall(text):
        try:
            days.append(dt.datetime.strptime(f"{printed} 2000", "%d %b %Y").date().isoformat())
        except ValueError:
            return []
    return days


def _on_or_after(value: Any, earliest: dt.date) -> dt.date | None:
    """The first day on or after `earliest` with the day and month of `value` (an ISO date)."""
    try:
        read = dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    for year in range(earliest.year, earliest.year + 9):  # 29 February may be 8 years away
        try:
            candidate = read.replace(year=year)
        except ValueError:
            continue
        if candidate >= earliest:
            return candidate
    return None


def read_from_text(invoice: InvoiceExtraction, mime: str, text: str) -> InvoiceExtraction:
    """`invoice` with its merchant, booking ID, dates and flight numbers taken from `text`, or as
    it is when `text` isn't a Flipkart travel booking page saved as a text file."""
    if mime != TEXT.mime or _PAGE_TITLE not in text:
        return invoice
    printed = _PRINTED_ID.search(text)
    booked = booked_on(printed.group(1)) if printed else None
    if printed is None or booked is None:
        return invoice

    fields = invoice.category_fields
    segments = fields.get("segments")
    dated: list[Any] = list(segments) if isinstance(segments, list) else []
    flights = _PRINTED_FLIGHT.findall(text)
    days = _printed_days(text)  # each flight prints its departure day, then its arrival day
    earliest = booked
    for n, segment in enumerate(dated):
        if not isinstance(segment, dict):
            continue
        changed = dict(segment)
        if len(flights) == len(dated):  # one printed number per flight, in the same order
            changed["flight_number"] = flights[n].replace("-", " ")  # as Travel reads it
            if len(days) == 2 * len(flights):
                changed["departure_date"], changed["arrival_date"] = days[2 * n : 2 * n + 2]
        departs = _on_or_after(changed.get("departure_date"), earliest)
        if departs is not None:
            changed["departure_date"] = departs.isoformat()
            earliest = departs  # flights are printed in travel order
        arrives = _on_or_after(changed.get("arrival_date"), departs or earliest)
        if arrives is not None:
            changed["arrival_date"] = arrives.isoformat()
        dated[n] = changed
    return invoice.model_copy(
        update={
            "merchant": MERCHANT,
            "date": booked,
            "category_fields": {
                **fields,
                "booking_reference": printed.group(1),
                "segments": dated or segments,
            },
        }
    )

"""Export of a user's data as Excel or CSV, and the admin's spending-only export (S-33.4).

The data is the month from the S-29.4 tests: an invoice paid by a card charge in another currency
(with its FX fee), statement-only spend and a refund, unaccounted cash, a cross-currency own
transfer, and rows that are never spend (salary, a card payment).
"""

# The fixtures come from the S-29.4 tests; ruff takes each test's use of one for a redefinition.
# ruff: noqa: F811

import csv
import datetime as dt
import io
import uuid
import zipfile
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db import user_session
from app.export.files import XLSX_MEDIA_TYPE, ZIP_MEDIA_TYPE
from app.export.sheets import account_label, mask_numbers
from app.models import AuditLog, Invoice, Trip, TripItem, User
from tests.helpers import make_user, signed_in
from tests.test_admin_statement_spend import (  # noqa: F401 - fixtures
    asha,
    asha_client,
    month,
    pinned_today,
    viewing,
)
from tests.test_spend_ledger import DEC, Books, tree  # noqa: F401 - fixture
from tests.test_warranties import make_warranty

D = Decimal
USER_SHEETS = [
    "Summary",
    "Invoices",
    "Line items",
    "Transactions",
    "Spend ledger",
    "Warranties",
    "Trips",
]
ADMIN_SHEETS = ["Summary", "Invoices", "Line items", "Spend ledger", "Trips"]
WHOLE_YEAR = {"date_from": "2026-01-01", "date_to": "2026-12-15"}
# Words that must never be a column of the admin's export (§13).
CLOSED_COLUMNS = ("account", "balance", "card", "file", "reference", "serial", "posted")


def workbook(response: Any) -> dict[str, list[tuple[Any, ...]]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == XLSX_MEDIA_TYPE
    book = load_workbook(io.BytesIO(response.content))
    return {ws.title: list(ws.iter_rows(values_only=True)) for ws in book.worksheets}


def records(rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    header, *body = rows
    return [dict(zip(header, row, strict=True)) for row in body]


def total(rows: list[tuple[Any, ...]]) -> Any:
    return next(r for r in records(rows) if r["Month"] == "Total")["Spend (AED)"]


@pytest.fixture
def extras(asha: User, month: dict[str, uuid.UUID]) -> dict[str, uuid.UUID]:
    """A warranty, a trip holding the month's invoice, and the card the invoice was paid with."""
    with user_session(asha.id) as db:
        warranty = make_warranty(db, asha.id)
        trip = Trip(user_id=asha.id, name="New York", start_date=DEC, end_date=DEC)
        db.add(trip)
        db.flush()
        db.add(
            TripItem(user_id=asha.id, trip_id=trip.id, invoice_id=month["invoice"], role="local")
        )
        db.execute(update(Invoice).where(Invoice.id == month["invoice"]).values(card_last4="4242"))
        db.commit()
    return {"warranty": warranty, "trip": trip.id}


# --- The user's own export ---


def test_the_workbook_has_a_sheet_for_each_kind_of_record(
    extras: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    response = asha_client.get("/export.xlsx")
    sheets = workbook(response)
    assert list(sheets) == USER_SHEETS
    assert response.headers["content-disposition"] == (
        'attachment; filename="invoice360-export-2026-12-15.xlsx"'
    )
    assert response.headers["cache-control"] == "no-store"
    ledger = records(sheets["Spend ledger"])
    assert {r["Kind"] for r in ledger} == {
        "Invoice",
        "FX and bank fees",
        "Statement",
        "Cash (unaccounted)",
        "Transfer cost",
    }
    # Salary and the card payment are transactions, never spend.
    txns = records(sheets["Transactions"])
    assert {"salary", "card_payment"} <= {t["Type"] for t in txns}
    assert not {"Employer"} & {r["Merchant"] for r in ledger}
    (warranty,) = records(sheets["Warranties"])
    assert warranty["Item"] == "TV"
    assert warranty["Months"] == 12
    (trip,) = records(sheets["Trips"])
    assert trip["Trip"] == "New York"
    assert trip["Items"] == 1
    invoice = next(i for i in records(sheets["Invoices"]) if i["Currency"] == "USD")
    assert invoice["Card"] == "••••4242"
    assert invoice["Total"] == 100
    assert invoice["Total (AED)"] == D("367.25")


def test_the_totals_match_the_overview(
    month: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    sheets = workbook(asha_client.get("/export.xlsx"))
    overview = asha_client.get("/overview", params=WHOLE_YEAR).json()
    assert D(str(total(sheets["Summary"]))) == D(overview["cards"]["in_range"]["aed"])
    december = next(r for r in records(sheets["Summary"]) if r["Month"] == dt.datetime(2026, 12, 1))
    trend = next(p for p in overview["trend"] if p["month"] == "2026-12-01")
    assert D(str(december["Spend (AED)"])) == D(trend["amount"]["aed"])
    # The ledger's lines add up to the same.
    lines = sum(D(str(r["Amount (AED)"])) for r in records(sheets["Spend ledger"]))
    assert lines == D(overview["cards"]["in_range"]["aed"])
    assert december["Purchases"] == overview["cards"]["purchase_count"]


def test_amounts_are_numbers_and_dates_are_dates(
    month: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    book = load_workbook(io.BytesIO(asha_client.get("/export.xlsx").content))
    ledger: Worksheet = book["Spend ledger"]
    header = [c.value for c in ledger[1]]
    row = ledger[2]
    day, aed = row[header.index("Day")], row[header.index("Amount (AED)")]
    assert isinstance(day, Cell)
    assert day.is_date
    assert day.number_format == "yyyy-mm-dd"
    assert aed.data_type == "n"
    assert aed.number_format == "#,##0.00"


def test_account_and_card_numbers_show_their_last_4_digits_only(
    asha: User, month: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    books = Books(asha.id)
    card = books.account("credit_card", bank="Mashreq")
    books.row(
        card, "12.00", merchant="POS 4111 1111 1111 1234 DUBAI", reference="AE070331234567890123456"
    )
    txns = records(workbook(asha_client.get("/export.xlsx"))["Transactions"])
    row = next(t for t in txns if t["Account"] and t["Account"].startswith("Mashreq"))
    assert row["Account"] == f"Mashreq credit card ••••{str(1000)[-4:]}"
    assert row["Description"] == "POS ••••1234 DUBAI"
    assert row["Merchant"] == "POS ••••1234 DUBAI"
    assert row["Reference"] == "••••3456"
    assert "4111" not in str(txns)


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("CARD 4111111111111234", "CARD ••••1234"),
        ("TO 1234-5678-9012-3456 OK", "TO ••••3456 OK"),
        ("IBAN AE07 0331 2345 6789 0123 456", "IBAN ••••3456"),
        ("UPI/123456789012/ZOMATO", "UPI/••••9012/ZOMATO"),
        ("REF 12345678901", "REF 12345678901"),  # 11 digits: not an account number
        ("ZOMATO 23 DEC", "ZOMATO 23 DEC"),
        (None, None),
    ],
)
def test_long_numbers_are_cut_to_their_last_4_digits(text: str | None, masked: str | None) -> None:
    assert mask_numbers(text) == masked


def test_an_account_shows_its_nickname_or_bank_and_type() -> None:
    assert account_label("HDFC Bank", "savings", None, "9876") == "HDFC Bank savings ••••9876"
    assert account_label("HDFC Bank", "credit_card", "Travel card", None) == "Travel card"


def test_text_that_looks_like_a_formula_stays_text(asha: User, asha_client: TestClient) -> None:
    books = Books(asha.id)
    card = books.account("credit_card")
    books.row(
        card, "9.00", merchant='=HYPERLINK("http://evil.example","x")', category_name="Dining"
    )
    book = load_workbook(io.BytesIO(asha_client.get("/export.xlsx").content))
    ledger: Worksheet = book["Spend ledger"]
    header = [c.value for c in ledger[1]]
    cell = ledger[2][header.index("Merchant")]
    assert cell.data_type == "s"
    assert cell.value == '=HYPERLINK("http://evil.example","x")'
    archive = zipfile.ZipFile(io.BytesIO(asha_client.get("/export.zip").content))
    rows = list(csv.DictReader(io.StringIO(archive.read("spend-ledger.csv").decode("utf-8-sig"))))
    assert rows[0]["Merchant"] == '\'=HYPERLINK("http://evil.example","x")'
    assert rows[0]["Amount (AED)"] == "9.00"  # numbers are left alone, signs too


def test_the_zip_has_a_csv_file_for_each_sheet(
    extras: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    response = asha_client.get("/export.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == ZIP_MEDIA_TYPE
    assert response.headers["content-disposition"].endswith('invoice360-export-2026-12-15.zip"')
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.namelist() == [
        "summary.csv",
        "invoices.csv",
        "line-items.csv",
        "transactions.csv",
        "spend-ledger.csv",
        "warranties.csv",
        "trips.csv",
    ]
    raw = archive.read("summary.csv")
    assert raw.startswith("\ufeff".encode())  # so Excel reads it as UTF-8
    summary = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    xlsx_total = total(workbook(asha_client.get("/export.xlsx"))["Summary"])
    assert D(summary[-1]["Spend (AED)"]) == D(str(xlsx_total))
    assert summary[-1]["Month"] == "Total"
    assert summary[0]["Month"] == "2026-12-01"  # the warranty's invoice has no amount: no month


def test_signed_out_gets_401() -> None:
    from app.main import app

    with TestClient(app) as client:
        assert client.get("/export.xlsx").status_code == 401
        assert client.get("/export.zip").status_code == 401


# --- Isolation ---


def test_a_user_exports_only_their_own_data(
    db: Session, extras: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    bob = make_user(db, email="bob@example.com", name="Bob")
    with signed_in(bob.email) as client:
        sheets = workbook(client.get("/export.xlsx"))
    assert list(sheets) == USER_SHEETS
    for name, rows in sheets.items():
        if name == "Summary":
            assert records(rows) == [{"Month": "Total", "Spend (AED)": 0, "Purchases": 0}]
        else:
            assert records(rows) == [], name


# --- The admin's export: spending only ---


@pytest.fixture
def admin_sheets(
    extras: dict[str, uuid.UUID], viewing: TestClient
) -> dict[str, list[tuple[Any, ...]]]:
    response = viewing.get("/export.xlsx")
    assert response.headers["content-disposition"] == (
        'attachment; filename="invoice360-spending-2026-12-15.xlsx"'
    )
    return workbook(response)


def test_the_admin_exports_spending_only(admin_sheets: dict[str, list[tuple[Any, ...]]]) -> None:
    assert list(admin_sheets) == ADMIN_SHEETS
    for name, rows in admin_sheets.items():
        for column in rows[0]:
            assert not any(word in str(column).lower() for word in CLOSED_COLUMNS), (name, column)
    ledger = records(admin_sheets["Spend ledger"])
    # The transfer's cost is a fee with no invoice, so a transfer never shows.
    assert "Transfer cost" not in {r["Kind"] for r in ledger}
    assert {r["Payment type"] for r in ledger} <= {"card", "bank", "wallet", "cash", None}
    assert {"card", "bank", "wallet", "cash"} <= {r["Payment type"] for r in ledger}


def test_the_admins_totals_match_the_users(
    admin_sheets: dict[str, list[tuple[Any, ...]]], asha_client: TestClient
) -> None:
    own = workbook(asha_client.get("/export.xlsx"))
    assert admin_sheets["Summary"] == own["Summary"]
    assert len(admin_sheets["Spend ledger"]) == len(own["Spend ledger"])
    assert admin_sheets["Trips"] == own["Trips"]


def test_each_admin_export_is_in_the_audit_log(
    db: Session, asha: User, extras: dict[str, uuid.UUID], viewing: TestClient
) -> None:
    assert viewing.get("/export.zip").status_code == 200
    entries = db.scalars(select(AuditLog).where(AuditLog.action == "export.spending")).all()
    assert [(e.target_user_id, e.details) for e in entries] == [(asha.id, {"format": "zip"})]


def test_a_users_own_export_is_not_audited(
    db: Session, month: dict[str, uuid.UUID], asha_client: TestClient
) -> None:
    assert asha_client.get("/export.xlsx").status_code == 200
    assert db.scalars(select(AuditLog).where(AuditLog.action == "export.spending")).all() == []

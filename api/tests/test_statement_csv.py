"""CSV and Excel statements end to end (S-25.4, architecture §9.3).

The first file of a bank's layout makes one AI call, which maps its columns; the layout is saved
on the statement type version. The second file from the same bank makes no AI call at all, and
passes every balance check. A layout that no longer reads the bank's file is mapped again.

No test calls an AI service: the column answer comes from a recorded fixture, and every other
stage that could call one is faked, so a call would be counted.
"""

import io
import json
import uuid
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import (
    Account,
    Document,
    InvoiceType,
    InvoiceTypeVersion,
    Statement,
    Transaction,
    TypeProposal,
    User,
)
from app.registry.admin import system_session
from app.registry.seed import seed_types
from app.statements.tables import COLUMNS_UNREAD, NOT_A_STATEMENT
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    columns_fixture,
    enbd_csv,
    fake_columns,
    fake_identify,
    fake_statement_pages,
    fake_triage,
    path_of,
)

SCHEMAS = get_settings().schemas_path
D = Decimal
GENERIC = "generic.ae.bank_account"


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


class Calls:
    """Every AI call a spreadsheet could make, faked and counted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, columns: Any = "enbd_savings") -> None:
        self.columns = fake_columns(monkeypatch, columns)
        self.triage = fake_triage(monkeypatch, "enbd_card_statement")
        self.identify = fake_identify(monkeypatch, "enbd_card")
        self.pages = fake_statement_pages(monkeypatch)

    def others(self) -> int:
        return len(self.triage.requests) + len(self.identify.requests) + len(self.pages.requests)


def upload_file(client: TestClient, data: bytes, name: str = "statement.csv") -> uuid.UUID:
    files = [("files", (name, data, "application/octet-stream"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    result = response.json()["results"][0]
    assert result["status"] == "stored", result
    return uuid.UUID(result["document_id"])


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def statement_of(user_id: uuid.UUID, document_id: uuid.UUID) -> tuple[Statement, list[Transaction]]:
    with user_session(user_id) as db:
        statement = db.scalars(select(Statement).where(Statement.document_id == document_id)).one()
        rows = list(
            db.scalars(
                select(Transaction)
                .where(Transaction.statement_id == statement.id)
                .order_by(Transaction.row_no)
            )
        )
        return statement, rows


def saved_layouts(key: str = GENERIC) -> list[dict[str, Any]]:
    with system_session() as db:
        version = db.scalars(
            select(InvoiceTypeVersion)
            .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
            .where(InvoiceType.key == key, InvoiceTypeVersion.is_active)
        ).one()
        layouts: list[dict[str, Any]] = (version.column_mapping or {}).get("layouts", [])
        return layouts


DECEMBER = [
    ("02/12/2026", "NOON.COM", "89.00", "", "14,440.50"),
    ("04/12/2026", "TRANSFER FROM SAVINGS", "", "1,500.00", "15,940.50"),
    ("15/12/2026", "ETISALAT", "299.00", "", "15,641.50"),
    ("18/12/2026", "LULU HYPERMARKET", "1,041.50", "", "14,600.00"),
]


# --- The first file of a layout ---


def test_the_first_csv_makes_one_ai_call_and_saves_the_layout(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    calls = Calls(monkeypatch)
    document_id = upload_file(asha_client, enbd_csv())

    document = document_of(asha.id, document_id)
    assert document.status == "processed", document.rejection_reason
    assert (document.mime, document.page_count) == ("text/csv", 0)
    assert document.doc_kind == "bank_statement"
    assert len(calls.columns.requests) == 1 and calls.others() == 0
    request = calls.columns.requests[0]
    assert request["images"] == []
    assert request["context"].prompt_version == "statements/columns/v1"
    assert "row 5: [1] Date | [2] Value Date" in request["messages"][0]["content"]

    statement, rows = statement_of(asha.id, document_id)
    assert statement.type_key == GENERIC
    assert statement.check_status == "ok"
    assert statement.opening_balance == D("5000.00")
    assert [(r.description_raw, r.amount, r.direction, r.check) for r in rows] == [
        ("CARREFOUR MOE", D("120.50"), "debit", "ok"),
        ("SALARY NOV", D("10000.00"), "credit", "ok"),
        ("DEWA BILL 2026", D("350.00"), "debit", "ok"),
    ]
    assert all(r.amount_aed == r.amount for r in rows)

    # The account is added from the label above the header: only its last 4.
    with user_session(asha.id) as db:
        account = db.scalars(select(Account)).one()
    assert (account.bank, account.last4, account.type) == ("Emirates NBD", "8901", "savings")
    assert document.account_id == account.id

    layouts = saved_layouts()
    assert len(layouts) == 1
    assert layouts[0]["bank"] == "Emirates NBD" and layouts[0]["country"] == "AE"
    # Without its time: "…:02.890145Z" once held the account's last 4 by chance.
    stored = json.dumps(
        [{k: v for k, v in layout.items() if k != "saved_at"} for layout in layouts]
    )
    for value in ("1012345678901", "8901", "CARREFOUR", "4,879.50", "Asha"):
        assert value not in stored
    assert document.extraction is not None
    extraction = document.extraction["statement"]
    assert extraction["read"]["layout"] == "ai" and extraction["read"]["source"] == "table"


def test_the_second_csv_from_the_bank_makes_no_ai_call_and_passes_every_check(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    upload_file(asha_client, enbd_csv(), "november.csv")

    calls = Calls(monkeypatch, columns=RuntimeError("no AI call expected"))
    document_id = upload_file(asha_client, enbd_csv(DECEMBER, opening="14,529.50"), "december.csv")

    document = document_of(asha.id, document_id)
    assert document.status == "processed", document.rejection_reason
    assert calls.columns.requests == [] and calls.others() == 0
    assert document.triage is not None
    assert document.triage["layout_from"] == "saved"
    assert document.triage["prompt_version"] is None
    statement, rows = statement_of(asha.id, document_id)
    assert statement.check_status == "ok"
    assert [r.check for r in rows] == ["ok"] * len(DECEMBER)
    assert sum(r.amount for r in rows if r.direction == "debit") == D("1429.50")
    with user_session(asha.id) as db:
        assert len(db.scalars(select(Account)).all()) == 1  # matched, not added again
    assert len(saved_layouts()) == 1


def test_a_misread_balance_in_a_csv_is_flagged_like_a_pdf(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    rows = [*DECEMBER[:2], ("15/12/2026", "ETISALAT", "299.00", "", "15,000.00"), DECEMBER[3]]
    document_id = upload_file(asha_client, enbd_csv(rows, opening="14,529.50"))

    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"
    statement, saved = statement_of(asha.id, document_id)
    assert statement.check_status == "failed"
    assert [r.check for r in saved] == ["ok", "ok", "failed", "failed"]


def test_a_changed_export_is_mapped_again_and_its_layout_replaced(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    upload_file(asha_client, enbd_csv(), "november.csv")

    # Same header, but the bank now writes dates as 2026-12-02.
    iso = [
        (f"2026-12-{d[:2]}", text, debit, credit, balance)
        for d, text, debit, credit, balance in DECEMBER
    ]
    answer = {**columns_fixture(), "date_format": "%Y-%m-%d"}
    calls = Calls(monkeypatch, columns=answer)
    document_id = upload_file(asha_client, enbd_csv(iso, opening="14,529.50"), "december.csv")

    assert document_of(asha.id, document_id).status == "processed"
    assert len(calls.columns.requests) == 1
    layouts = saved_layouts()
    assert len(layouts) == 1 and layouts[0]["date_format"] == "%Y-%m-%d"


def test_a_bad_mapping_gets_one_repair_call_naming_the_problem(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    wrong = {**columns_fixture(), "date_format": "%Y/%m/%d"}
    calls = Calls(monkeypatch, columns=[wrong, columns_fixture()])
    document_id = upload_file(asha_client, enbd_csv())

    assert document_of(asha.id, document_id).status == "processed"
    assert len(calls.columns.requests) == 2
    repair = calls.columns.requests[1]["messages"][-1]["content"]
    assert "row 7: date" in repair
    assert "CARREFOUR" not in repair and "03/11/2026" not in repair


def test_a_mapping_that_never_fits_fails_the_document_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch, columns={**columns_fixture(), "date_format": "%Y/%m/%d"})
    document_id = upload_file(asha_client, enbd_csv())

    document = document_of(asha.id, document_id)
    assert (document.status, document.rejection_reason) == ("failed", COLUMNS_UNREAD)
    assert saved_layouts() == []


def test_a_spreadsheet_that_isnt_a_statement_fails_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch, columns={**columns_fixture(), "is_statement": False})
    data = b"Name,Phone,City\nAsha,050 111,Dubai\nRavi,050 222,Abu Dhabi\nMina,050 333,Sharjah\n"
    document_id = upload_file(asha_client, data, "contacts.csv")

    document = document_of(asha.id, document_id)
    assert (document.status, document.rejection_reason) == ("failed", NOT_A_STATEMENT)
    assert ("quality", "triage") in path_of(asha.id, document_id)


def test_without_an_account_number_the_one_account_at_the_bank_is_used(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    with user_session(asha.id) as db:
        db.add(
            Account(
                user_id=asha.id,
                bank="ENBD",
                country="AE",
                type="savings",
                last4="1234",
                currency="AED",
                status="active",
            )
        )
        db.commit()
    Calls(monkeypatch, columns={**columns_fixture(), "account_number_label": None})
    document_id = upload_file(asha_client, enbd_csv())

    document = document_of(asha.id, document_id)
    with user_session(asha.id) as db:
        accounts = db.scalars(select(Account)).all()
    assert len(accounts) == 1 and document.account_id == accounts[0].id
    assert document.rejection_reason is not None
    assert document.rejection_reason.startswith("Matched to ENBD savings account ••1234")


def test_a_spreadsheet_is_never_a_sample_for_a_bank_type(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    upload_file(asha_client, enbd_csv())
    with system_session() as db:
        assert db.scalars(select(TypeProposal)).all() == []


# --- Excel ---


def test_an_excel_statement_is_read_the_same_way(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    cells: list[list[Any]] = [
        ["Emirates NBD"],
        ["Account Number:", "1012345678901"],
        [],
        [],
        ["Date", "Value Date", "Description", "Debit", "Credit", "Balance"],
        ["01/11/2026", "01/11/2026", "OPENING BALANCE", None, None, 5000],
        ["03/11/2026", "03/11/2026", "CARREFOUR MOE", 120.5, None, 4879.5],
        ["05/11/2026", "05/11/2026", "SALARY NOV", None, 10000, 14879.5],
    ]
    for row in cells:
        sheet.append(row)
    out = io.BytesIO()
    workbook.save(out)
    calls = Calls(monkeypatch)
    document_id = upload_file(asha_client, out.getvalue(), "statement.xlsx")

    document = document_of(asha.id, document_id)
    assert document.status == "processed", document.rejection_reason
    assert document.mime.endswith("spreadsheetml.sheet")
    assert len(calls.columns.requests) == 1
    statement, rows = statement_of(asha.id, document_id)
    assert statement.check_status == "ok"
    assert [r.amount for r in rows] == [D("120.50"), D("10000.00")]


# --- Uploading ---


def test_a_spreadsheet_cant_be_a_page_of_a_combined_document(asha_client: TestClient) -> None:
    from tests.pipeline_helpers import jpeg

    files = [
        ("files", ("a.jpg", jpeg(), "image/jpeg")),
        ("files", ("b.csv", enbd_csv(), "text/csv")),
    ]
    response = asha_client.post("/documents", files=files, data={"combine": "true"})
    results = {r["filename"]: r for r in response.json()["results"]}
    assert results["b.csv"]["status"] == "rejected"
    assert "spreadsheet" in results["b.csv"]["reason"]


def test_a_csv_inside_a_zip_is_unpacked_like_any_file(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("exports/november.csv", enbd_csv())
    files = [("files", ("exports.zip", out.getvalue(), "application/zip"))]
    response = asha_client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    result = response.json()["results"][0]
    assert result["status"] == "stored"
    assert document_of(asha.id, uuid.UUID(result["document_id"])).status == "processed"


def test_a_spreadsheet_file_opens_as_it_was_uploaded(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    Calls(monkeypatch)
    data = enbd_csv()
    document_id = upload_file(asha_client, data)
    response = asha_client.get(f"/documents/{document_id}/file")
    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-type"].startswith("text/csv")

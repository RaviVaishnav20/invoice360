"""Statements joined in one PDF (S-34.7, architecture §9.3): a yearly download of monthly card
statements is cut where the printed period moves on, and each month is saved, checked and shown
as a statement of its own (`statements.part_no`).

No test calls an AI service: page answers are made up per page (`PageRouter`).
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Document, Statement, Transaction, User
from app.pipeline import tasks
from app.registry.seed import seed_types
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import fake_identify, fake_statement_pages, fake_triage
from tests.test_preprocess_pdf import digital_pdf

SCHEMAS = get_settings().schemas_path
MONTH_END = {1: 31, 2: 28, 3: 31}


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


def month(m: int, previous: str, debit: str, due: str, description: str) -> dict[str, Any]:
    """The first page of a month's card statement: its period, summary and one purchase."""
    return {
        "bank": "Emirates NBD",
        "account_last4": "4821",
        "period_start": f"2025-0{m}-01",
        "period_end": f"2025-0{m}-{MONTH_END[m]}",
        "currency": "AED",
        "account_fields": {"previous_balance": previous, "total_due": due},
        "transactions": [
            {"date": f"2025-0{m}-10", "description": description, "debit": debit, "credit": None}
        ],
    }


def more(m: int, debit: str, description: str) -> dict[str, Any]:
    """A month's next page: rows only, no period."""
    return {
        "transactions": [
            {"date": f"2025-0{m}-20", "description": description, "debit": debit, "credit": None}
        ]
    }


# January 0 → 150, February 150 → 200, March 200 → 220: every month adds up.
YEAR = [
    month(1, "0.00", "100.00", "150.00", "CARREFOUR MOE"),
    more(1, "50.00", "NOON.COM"),
    month(2, "150.00", "50.00", "200.00", "LULU HYPERMARKET"),
    month(3, "200.00", "20.00", "220.00", "ADNOC FUEL"),
]


def upload_pdf(client: TestClient, monkeypatch: pytest.MonkeyPatch, pages: int) -> uuid.UUID:
    fake_triage(monkeypatch, "enbd_card_statement")
    fake_identify(monkeypatch, "enbd_card")
    lines = [[f"Emirates NBD card statement page {n}"] for n in range(1, pages + 1)]
    files = [("files", ("year.pdf", digital_pdf(lines), "application/pdf"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def parts_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[Statement]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Statement)
                .where(Statement.document_id == document_id)
                .order_by(Statement.part_no)
            )
        )


def rows_of(user_id: uuid.UUID, statement_id: uuid.UUID) -> list[Transaction]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Transaction)
                .where(Transaction.statement_id == statement_id)
                .order_by(Transaction.row_no)
            )
        )


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def run_extract_again(user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.scalars(select(Document).where(Document.id == document_id)).one().status = "triage"
        db.commit()
    tasks.run_stage(tasks.STAGES["extract"], str(user_id), str(document_id))


def test_months_joined_in_one_pdf_are_saved_as_statements_of_their_own(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list(YEAR))
    document_id = upload_pdf(asha_client, monkeypatch, 4)

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason == (
        "Added Emirates NBD credit card ••4821 from this statement. "
        "3 statements read, Jan 2025 - Mar 2025, 4 transactions."
    )
    parts = parts_of(asha.id, document_id)
    assert [p.part_no for p in parts] == [1, 2, 3]
    assert [(str(p.period_start), str(p.period_end)) for p in parts] == [
        ("2025-01-01", "2025-01-31"),
        ("2025-02-01", "2025-02-28"),
        ("2025-03-01", "2025-03-31"),
    ]
    assert [(p.previous_balance, p.total_due) for p in parts] == [
        (Decimal("0.00"), Decimal("150.00")),
        (Decimal("150.00"), Decimal("200.00")),
        (Decimal("200.00"), Decimal("220.00")),
    ]
    assert [p.check_status for p in parts] == ["ok", "ok", "ok"]
    assert {p.account_id for p in parts} == {document.account_id}
    # Each statement keeps its own pages, numbered as in the PDF.
    assert [[page["page_no"] for page in p.pages] for p in parts] == [[1, 2], [3], [4]]
    january = rows_of(asha.id, parts[0].id)
    assert [(r.row_no, r.page_no, r.amount) for r in january] == [
        (1, 1, Decimal("100.00")),
        (2, 2, Decimal("50.00")),
    ]
    read = (document.extraction or {})["statement"]["read"]
    assert (read["pages"], read["statements"], read["rows"], read["checks"]) == (4, 3, 4, "ok")

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["statement_id"] == str(parts[0].id)
    assert [(s["id"], s["part_no"], s["period_end"]) for s in detail["statements"]] == [
        (str(p.id), p.part_no, str(p.period_end)) for p in parts
    ]


def test_a_month_that_doesnt_add_up_sends_the_document_to_review_until_it_is_fixed(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    wrong = [*YEAR[:3], month(3, "200.00", "20.00", "999.00", "ADNOC FUEL")]
    fake_statement_pages(monkeypatch, list(wrong))
    document_id = upload_pdf(asha_client, monkeypatch, 4)

    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith("Mar 2025 doesn't add up.")
    parts = parts_of(asha.id, document_id)
    assert [p.check_status for p in parts] == ["ok", "ok", "failed"]
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert [s["check_status"] for s in detail["statements"]] == ["ok", "ok", "failed"]

    # Fixing March on its review screen settles the whole document.
    fixed = asha_client.put(
        f"/statements/{parts[2].id}", json={"previous_balance": "200.00", "total_due": "220.00"}
    )
    assert fixed.status_code == 200, fixed.text
    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason is not None
    assert "add up" not in document.rejection_reason


def test_reading_again_keeps_the_statements_and_drops_the_ones_no_longer_found(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list(YEAR))
    document_id = upload_pdf(asha_client, monkeypatch, 4)
    first = [p.id for p in parts_of(asha.id, document_id)]

    run_extract_again(asha.id, document_id)
    assert [p.id for p in parts_of(asha.id, document_id)] == first
    with user_session(asha.id) as db:
        assert len(list(db.scalars(select(Transaction)))) == 4

    # Read again as one statement (every page now prints January): one statement is left.
    january = [{**page, "period_start": None, "period_end": None} for page in YEAR]
    january[0] = YEAR[0]
    fake_statement_pages(monkeypatch, list(january))
    run_extract_again(asha.id, document_id)
    parts = parts_of(asha.id, document_id)
    assert [(p.id, p.part_no) for p in parts] == [(first[0], 1)]
    with user_session(asha.id) as db:
        assert {t.statement_id for t in db.scalars(select(Transaction))} == {first[0]}


def test_a_month_already_uploaded_is_marked_repeated_in_the_yearly_pdf(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list([YEAR[2]]))
    february = upload_pdf(asha_client, monkeypatch, 1)
    fake_statement_pages(monkeypatch, list(YEAR))
    year = upload_pdf(asha_client, monkeypatch, 4)

    [alone] = parts_of(asha.id, february)
    [kept] = rows_of(asha.id, alone.id)
    assert kept.duplicate_of_id is None
    february_again = parts_of(asha.id, year)[1]
    [repeat] = rows_of(asha.id, february_again.id)
    assert repeat.duplicate_of_id == kept.id
    others = [r for p in parts_of(asha.id, year) if p.part_no != 2 for r in rows_of(asha.id, p.id)]
    assert all(r.duplicate_of_id is None for r in others)


def test_deleting_the_document_removes_every_statement(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list(YEAR))
    document_id = upload_pdf(asha_client, monkeypatch, 4)
    assert asha_client.delete(f"/documents/{document_id}").status_code == 204
    with user_session(asha.id) as db:
        assert list(db.scalars(select(Statement))) == []
        assert list(db.scalars(select(Transaction))) == []


def test_another_user_cant_open_any_of_the_statements(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list(YEAR))
    document_id = upload_pdf(asha_client, monkeypatch, 4)
    bilal = make_user(seeded, email="bilal@example.com", name="Bilal")
    with signed_in(bilal.email) as bilal_client:
        for part in parts_of(asha.id, document_id):
            assert bilal_client.get(f"/statements/{part.id}").status_code == 404
        assert bilal_client.get(f"/documents/{document_id}").status_code == 404
    with user_session(bilal.id) as bilal_db:
        assert list(bilal_db.scalars(select(Statement))) == []

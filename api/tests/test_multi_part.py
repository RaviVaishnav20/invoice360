"""Multi-page and multi-image invoices (S-7.5): labelled parts, overlap read once, double counting
caught, and a retake for the failing part only.

Answers come from recorded fixtures; no test calls an AI service.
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
from app.models import DocumentStatus, Invoice, LineItem, User
from app.pipeline.extract import load_prompt
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    extract_fixture,
    fake_extract,
    fake_triage,
    receipt,
    status_of,
    triage_fixture,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus
PARTS = "Part {} of 3; parts may overlap."


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture(autouse=True)
def grocery_triage(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_triage(
        monkeypatch, {**triage_fixture("amazon_invoice"), "category": "grocery", "country": "AE"}
    )


def three_parts(client: TestClient, middle: bytes | None = None) -> uuid.UUID:
    """A long receipt uploaded as 3 photos with "These are one invoice"."""
    photos = [receipt(size=(900, 1200)), middle or receipt(size=(910, 1210)), receipt((920, 1220))]
    files = [("files", (f"part{i}.jpg", data, "image/jpeg")) for i, data in enumerate(photos, 1)]
    response = client.post("/documents", files=files, data={"combine": "true"})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def saved(user_id: uuid.UUID, document_id: uuid.UUID) -> tuple[Invoice, list[LineItem]]:
    with user_session(user_id) as db:
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        lines = list(
            db.scalars(
                select(LineItem).where(LineItem.invoice_id == invoice.id).order_by(LineItem.line_no)
            )
        )
        return invoice, lines


def doubled() -> dict[str, Any]:
    """The long receipt read with the overlaps counted twice: lines 3-4 again after line 4 (parts
    1 and 2), line 7 again after line 7 (parts 2 and 3)."""
    data = extract_fixture("grocery_long_ae")
    lines = data["line_items"]
    return {**data, "line_items": [*lines[:4], *lines[2:7], lines[6], *lines[7:]]}


# --- What the model is sent ---


def test_the_prompt_says_to_copy_overlapping_lines_once() -> None:
    prompt = load_prompt(get_settings().schemas_path)
    assert "parts may overlap" in prompt.system
    assert "copy them once" in prompt.system
    assert prompt.part_label == "Part {number} of {count}; parts may overlap."


def test_combined_photos_are_labelled_as_parts_in_order(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "grocery_long_ae")
    three_parts(asha_client)

    [request] = router.requests
    assert [image.label for image in request["images"]] == [PARTS.format(i) for i in (1, 2, 3)]
    assert "3 image(s)" in request["messages"][-1]["content"]


def test_pdf_pages_are_labelled_as_pages(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "amazon_ae")
    files = [("files", ("bill.pdf", digital_pdf(), "application/pdf"))]
    assert asha_client.post("/documents", files=files).status_code == 201

    [request] = router.requests
    assert [image.label for image in request["images"]] == ["Page 1 of 2.", "Page 2 of 2."]


def test_a_single_photo_is_page_1_of_1(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "grocery_ae")
    upload(asha_client, receipt())

    [request] = router.requests
    assert [image.label for image in request["images"]] == ["Page 1 of 1."]


def test_tiles_of_a_tall_image_are_labelled_as_parts(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "grocery_long_ae")
    upload(asha_client, receipt(size=(600, 3000)), name="long.jpg")

    [request] = router.requests
    labels = [image.label for image in request["images"]]
    assert len(labels) > 1
    assert labels[0] == f"Part 1 of {len(labels)}; parts may overlap."


# --- Acceptance: 3 overlapping parts give the right line count and total ---


def test_three_overlapping_parts_give_the_right_lines_and_total(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_extract(monkeypatch, "grocery_long_ae")
    document_id = three_parts(asha_client)

    assert status_of(asha.id, document_id) == S.PROCESSED
    invoice, lines = saved(asha.id, document_id)
    assert len(lines) == 9
    assert invoice.grand_total == Decimal("126.00")
    assert sum(line.line_total or 0 for line in lines) == invoice.subtotal == Decimal("120.00")
    assert invoice.validation is not None and invoice.validation["passed"] is True


def test_overlapping_lines_counted_twice_need_review(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_extract(monkeypatch, doubled())
    document_id = three_parts(asha_client)

    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW
    invoice, lines = saved(asha.id, document_id)
    assert len(lines) == 12
    validation = invoice.validation
    assert validation is not None
    assert validation["checks"]["line_sum"] == "fail"
    assert sorted(validation["fields"]) == [
        "line_items",
        "line_items/4",
        "line_items/5",
        "line_items/9",
    ]
    assert "counted twice" in validation["fields"]["line_items"][0]["message"]
    assert validation["fields"]["line_items/9"][0]["message"] == (
        "Looks counted twice: same as line 9."
    )


# --- A blurry part is retaken on its own ---


def test_a_blurry_part_marks_only_that_part_for_retake(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_extract(monkeypatch, "grocery_long_ae")
    document_id = three_parts(asha_client, middle=receipt(size=(910, 1210), blur=6))

    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["status"] == S.UNCLEAR_IMAGE
    assert detail["failed_pages"] == [2]
    assert router.requests == []  # nothing is read until the part is retaken

    files = {"file": ("part2.jpg", receipt(size=(930, 1230)), "image/jpeg")}
    response = asha_client.post(f"/documents/{document_id}/pages/2/replace", files=files)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    [request] = router.requests
    assert [image.label for image in request["images"]] == [PARTS.format(i) for i in (1, 2, 3)]

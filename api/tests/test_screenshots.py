"""Screenshots (S-18.1): the total-visible check, and order screenshots replaced by their invoice.

The pipeline runs inline; triage and extraction answer from recorded fixtures, never an AI service.
The near-duplicate check is on here, to show it leaves a screenshot and its invoice alone.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.documents.screenshots import replace_screenshots
from app.models import Document, DocumentStatus, Invoice, Notification, User, UserRole
from app.overview import service
from app.pipeline import tasks
from app.pipeline.extract import load_prompt
from app.pipeline.quality import UNCLEAR_NOTIFICATION
from app.pipeline.triage import SCREENSHOT_NO_TOTAL, SCREENSHOT_UNCLEAR_TITLE, route
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    events_of,
    extract_fixture,
    fake_extract,
    fake_triage,
    path_of,
    receipt,
    triage_fixture,
    upload,
)

S = DocumentStatus
ORDER_NO = "404-1234567-1234567"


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


def screenshot(client: TestClient) -> uuid.UUID:
    """A PNG screen capture (preprocessing marks it a screenshot), different each time."""
    data = receipt(size=(700 + next(_SIZE), 1400), fmt="PNG")
    return upload(client, data, name="screenshot.png")


def photo(client: TestClient) -> uuid.UUID:
    """A phone photo of the paper invoice, different each time."""
    return upload(client, receipt(size=(800 + next(_SIZE), 1100)), name="photo.jpg")


# The order page shows the order number and total, no invoice number or tax breakdown.
ORDER_PAGE = {**extract_fixture("amazon_ae"), "invoice_no": None}
INVOICE = extract_fixture("amazon_ae")
SCREENSHOT_TRIAGE = triage_fixture("order_screenshot")
INVOICE_TRIAGE = triage_fixture("amazon_invoice")


def answers(monkeypatch: pytest.MonkeyPatch, *pairs: tuple[dict[str, Any], dict[str, Any]]) -> None:
    """Triage and extraction answers, one (triage, extraction) pair per upload in turn."""
    fake_triage(monkeypatch, [t for t, _ in pairs])
    fake_extract(monkeypatch, [e for _, e in pairs])


def document(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        found = db.get(Document, document_id)
        assert found is not None
        db.expunge(found)
        return found


def invoice(user_id: uuid.UUID, document_id: uuid.UUID) -> Invoice:
    with user_session(user_id) as db:
        found = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        db.expunge(found)
        return found


def overview(client: TestClient) -> dict[str, Any]:
    response = client.get("/overview", params={"date_from": "2025-01-01"})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


# --- Acceptance: an order screenshot counts until the real invoice arrives ---


def test_an_order_screenshot_counts_until_its_invoice_arrives(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, INVOICE))
    shot = screenshot(asha_client)

    assert document(asha.id, shot).doc_kind == "order_screenshot"
    provisional = invoice(asha.id, shot)
    assert (provisional.counts_in_totals, provisional.linked_invoice_id) == (True, None)
    body = overview(asha_client)
    assert (body["cards"]["in_range"]["aed"], body["cards"]["purchase_count"]) == ("200.00", 1)

    real = photo(asha_client)

    replaced, real_invoice = invoice(asha.id, shot), invoice(asha.id, real)
    assert (replaced.counts_in_totals, replaced.linked_invoice_id) == (False, real_invoice.id)
    assert real_invoice.counts_in_totals
    # Both documents keep their status: nothing is a duplicate, the total counts once.
    assert (document(asha.id, shot).status, document(asha.id, real).status) == (
        S.PROCESSED,
        S.PROCESSED,
    )
    body = overview(asha_client)
    assert (body["cards"]["in_range"]["aed"], body["cards"]["purchase_count"]) == ("200.00", 1)
    assert body["alerts"]["possible_duplicates"] == 0

    detail = asha_client.get(f"/invoices/{replaced.id}").json()
    linked = (detail["counts_in_totals"], detail["linked_invoice_id"])
    assert linked == (False, str(real_invoice.id))
    rows = {row["id"]: row for row in asha_client.get("/invoices").json()["items"]}
    assert rows[str(replaced.id)]["counts_in_totals"] is False
    assert rows[str(replaced.id)]["doc_kind"] == "order_screenshot"
    assert rows[str(real_invoice.id)]["counts_in_totals"] is True


def test_a_screenshot_of_an_order_already_invoiced_never_counts(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (INVOICE_TRIAGE, INVOICE), (SCREENSHOT_TRIAGE, ORDER_PAGE))
    real, shot = photo(asha_client), screenshot(asha_client)

    replaced = invoice(asha.id, shot)
    assert (replaced.counts_in_totals, replaced.linked_invoice_id) == (
        False,
        invoice(asha.id, real).id,
    )
    assert document(asha.id, real).status == S.PROCESSED
    assert overview(asha_client)["cards"]["in_range"]["aed"] == "200.00"


def test_the_invoice_replaces_it_whatever_merchant_it_names(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # The order page names the platform; the tax invoice names the seller.
    seller = {**INVOICE, "merchant": "Example Trading LLC"}
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, seller))
    shot, real = screenshot(asha_client), photo(asha_client)
    assert invoice(asha.id, shot).linked_invoice_id == invoice(asha.id, real).id


def test_the_order_number_matches_however_it_is_written(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    spaced = {**ORDER_PAGE, "order_no": "#404 1234567 1234567"}
    answers(monkeypatch, (SCREENSHOT_TRIAGE, spaced), (INVOICE_TRIAGE, INVOICE))
    shot, real = screenshot(asha_client), photo(asha_client)
    assert invoice(asha.id, shot).linked_invoice_id == invoice(asha.id, real).id


# --- What never replaces a screenshot ---


def test_another_orders_invoice_doesnt_replace_it(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    other = {**INVOICE, "order_no": "404-7654321-7654321", "invoice_no": "AE-INV-2025-000999"}
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, other))
    shot, _ = screenshot(asha_client), photo(asha_client)
    assert invoice(asha.id, shot).counts_in_totals


def test_a_payment_proof_or_another_screenshot_doesnt_replace_it(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    proof = {**INVOICE_TRIAGE, "doc_kind": "payment_proof", "source_kind": "screenshot"}
    answers(
        monkeypatch,
        (SCREENSHOT_TRIAGE, ORDER_PAGE),
        (proof, {**ORDER_PAGE, "merchant": "GPay"}),
        (SCREENSHOT_TRIAGE, {**ORDER_PAGE, "merchant": "Amazon app"}),
    )
    shot = screenshot(asha_client)
    screenshot(asha_client)
    again = screenshot(asha_client)
    assert invoice(asha.id, shot).counts_in_totals
    assert invoice(asha.id, again).counts_in_totals


def test_another_users_invoice_never_replaces_it(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    ben: User,
    asha_client: TestClient,
    ben_client: TestClient,
) -> None:
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, INVOICE))
    shot = screenshot(asha_client)
    photo(ben_client)
    assert invoice(asha.id, shot).counts_in_totals
    assert overview(asha_client)["cards"]["in_range"]["aed"] == "200.00"


# --- Running it again, and deleting the invoice ---


def test_checking_again_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, INVOICE))
    shot, real = screenshot(asha_client), photo(asha_client)
    before = invoice(asha.id, shot)
    events = len(events_of(asha.id, shot))

    assert replace_screenshots(asha.id, shot) == []
    assert replace_screenshots(asha.id, real) == []
    after = invoice(asha.id, shot)
    assert (after.counts_in_totals, after.linked_invoice_id) == (False, before.linked_invoice_id)
    assert len(events_of(asha.id, shot)) == events


def test_deleting_the_invoice_counts_the_screenshot_again(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, INVOICE))
    shot, real = screenshot(asha_client), photo(asha_client)

    assert asha_client.delete(f"/documents/{real}").status_code == 204
    restored = invoice(asha.id, shot)
    assert (restored.counts_in_totals, restored.linked_invoice_id) == (True, None)
    assert overview(asha_client)["cards"]["in_range"]["aed"] == "200.00"


# --- Near-duplicates ---


def test_a_screenshot_without_an_order_number_is_the_duplicate_not_the_invoice(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    # No order number to match on: the near-duplicate check pairs them by date and total, and
    # the earlier screenshot is the duplicate, never the real invoice.
    no_order = {**ORDER_PAGE, "order_no": None}
    answers(monkeypatch, (SCREENSHOT_TRIAGE, no_order), (INVOICE_TRIAGE, INVOICE))
    shot, real = screenshot(asha_client), photo(asha_client)

    assert document(asha.id, real).status == S.PROCESSED
    copy = document(asha.id, shot)
    assert (copy.status, copy.duplicate_of) == (S.DUPLICATE, real)
    assert overview(asha_client)["cards"]["in_range"]["aed"] == "200.00"


# --- Admin "view as" ---


def test_view_as_leaves_a_replaced_screenshot_out_too(
    monkeypatch: pytest.MonkeyPatch, db: Session, asha: User, asha_client: TestClient
) -> None:
    answers(monkeypatch, (SCREENSHOT_TRIAGE, ORDER_PAGE), (INVOICE_TRIAGE, INVOICE))
    shot, _ = screenshot(asha_client), photo(asha_client)
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)

    with signed_in(admin.email) as viewing:
        started = viewing.post("/admin/view-as", json={"user_id": str(asha.id)})
        assert started.status_code == 200, started.text
        assert overview(viewing)["cards"]["in_range"]["aed"] == "200.00"
        replaced = invoice(asha.id, shot)
        detail = viewing.get(f"/invoices/{replaced.id}").json()
        assert (detail["counts_in_totals"], detail["linked_invoice_id"]) == (
            False,
            str(replaced.linked_invoice_id),
        )
        viewing.delete("/admin/view-as")
        # The users page sums this month: the order was placed on 2025-04-03.
        monkeypatch.setattr(service, "today", lambda *_: dt.date(2025, 4, 20))
        rows = {r["id"]: r for r in viewing.get("/admin/users/overview").json()}
    assert (rows[str(asha.id)]["invoice_count"], rows[str(asha.id)]["spend_this_month_aed"]) == (
        1,
        "200.00",
    )


# --- A screenshot must show its total ---


def test_a_screenshot_without_its_total_is_unclear(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "screenshot_no_total")
    shot = screenshot(asha_client)

    assert path_of(asha.id, shot)[-1] == ("triage", "unclear_image")
    found = document(asha.id, shot)
    assert found.rejection_reason == SCREENSHOT_NO_TOTAL
    [event] = [e for e in events_of(asha.id, shot) if e.to_status == S.UNCLEAR_IMAGE]
    assert event.details == {
        "stage": "triage",
        "doc_kind": "order_screenshot",
        "reason": "total_not_visible",
    }
    with user_session(asha.id) as db:
        [notice] = db.scalars(
            select(Notification).where(Notification.type == UNCLEAR_NOTIFICATION)
        ).all()
    assert (notice.title, notice.link) == (SCREENSHOT_UNCLEAR_TITLE, f"/scan?document={shot}")
    # The user can replace it, as with any unclear image.
    listed = asha_client.get(f"/documents/{shot}").json()
    assert listed["status"] == "unclear_image"


def test_the_blur_check_is_skipped_for_screenshots(asha: User, asha_client: TestClient) -> None:
    # A soft, dark PNG would fail as a photo; as a screenshot it passes on to triage.
    data = receipt(size=(720, 1500), fmt="PNG", blur=3, light=0.3)
    shot = upload(asha_client, data, name="dark-mode.png")
    assert ("quality", "triage") in path_of(asha.id, shot)


@pytest.mark.parametrize(
    ("changes", "screenshot_page", "expected"),
    [
        pytest.param({}, False, S.UNCLEAR_IMAGE, id="triage saw a screenshot"),
        pytest.param({"source_kind": "photo"}, True, S.UNCLEAR_IMAGE, id="a screenshot page"),
        pytest.param({"source_kind": "photo"}, False, None, id="a photo goes on"),
        pytest.param({"missing_parts": ["tax"]}, True, None, id="total shown"),
    ],
)
def test_route_for_a_missing_total(
    changes: dict[str, Any], screenshot_page: bool, expected: DocumentStatus | None
) -> None:
    from app.models import DocumentPage
    from app.pipeline.triage import is_screenshot

    result = {**triage_fixture("screenshot_no_total"), **changes}
    pages = [DocumentPage(page_no=1, source_kind="screenshot" if screenshot_page else None)]
    status, _ = route(result, screenshot=is_screenshot(result, pages))
    assert status == expected


def test_not_a_bill_wins_over_a_missing_total() -> None:
    result = {**triage_fixture("screenshot_no_total"), "is_bill": False, "doc_kind": "not_a_bill"}
    assert route(result, screenshot=True)[0] == S.NOT_A_BILL


# --- The extraction prompt ---


def test_the_prompt_ignores_the_status_bar_and_app_chrome() -> None:
    system = load_prompt(get_settings().schemas_path).system
    assert "status bar" in system
    assert "chrome" in system

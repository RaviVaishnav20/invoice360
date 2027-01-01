"""Saying what a file is on upload, and "Read again as…" (S-34.21).

Answers come from recorded fixtures; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.kinds import (
    OFFERED,
    UserKind,
    family_of,
    fits,
    mismatch_reason,
    offered,
)
from app.models import Document, DocumentStatus, Invoice, User
from app.pipeline.triage import PROMPT_VERSION, stored_user_kind
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    fake_identify,
    fake_triage,
    jpeg,
    path_of,
    skip_quality_gate,
    status_of,
    triage_fixture,
)
from tests.test_preprocess_pdf import digital_pdf

S = DocumentStatus


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, "ben@example.com", "Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as c:
        yield c


@pytest.fixture(autouse=True)
def _pages_pass_quality(monkeypatch: pytest.MonkeyPatch) -> None:
    skip_quality_gate(monkeypatch)


def upload(
    client: TestClient,
    kind: str | None = None,
    data: bytes | None = None,
    name: str = "bill.jpg",
    mime: str = "image/jpeg",
) -> uuid.UUID:
    form = {"kind": kind} if kind is not None else {}
    response = client.post("/documents", files=[("files", (name, data or jpeg(), mime))], data=form)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def statement_pdf() -> bytes:
    return digital_pdf([["Statement of account", "Opening balance 0.00"]])


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def invoices_of(user_id: uuid.UUID) -> list[Invoice]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Invoice)))


def hint(request: dict[str, Any]) -> str:
    content: str = request["messages"][-1]["content"]
    return content


# --- The kinds ---


def test_investment_is_stored_but_not_offered_yet() -> None:
    assert UserKind.INVESTMENT not in OFFERED  # its reading comes with S-34.22
    assert offered(None) is None and offered("auto") is None
    assert offered("statement") == UserKind.STATEMENT
    for bad in ("investment", "receipt", ""):
        with pytest.raises(ValueError):
            offered(bad)


@pytest.mark.parametrize(
    ("kind", "doc_kind", "expected"),
    [
        (UserKind.INVOICE, "receipt", True),
        (UserKind.INVOICE, "flight_ticket", True),
        (UserKind.INVOICE, "bank_statement", False),
        (UserKind.INVOICE, "contract", False),
        (UserKind.INVOICE, "travel_record", False),
        (UserKind.INVOICE, "not_a_bill", False),
        (UserKind.TRAVEL, "travel_record", True),
        (UserKind.TRAVEL, "hotel_booking", True),
        (UserKind.TRAVEL, "card_statement", False),
        (UserKind.TRAVEL, "not_a_bill", False),
        (UserKind.OTHER, "not_a_bill", True),
        (UserKind.OTHER, "receipt", False),
        (UserKind.STATEMENT, "receipt", True),  # never asked: triage is skipped
    ],
)
def test_what_fits_the_users_kind(kind: UserKind, doc_kind: str, expected: bool) -> None:
    assert fits(kind, doc_kind) is expected


def test_mismatch_reasons_say_both() -> None:
    assert (
        mismatch_reason(UserKind.INVOICE, "bank_statement", None)
        == "You said this is an invoice or receipt, but it looks like a bank statement."
    )
    assert (
        mismatch_reason(UserKind.INVOICE, "not_a_bill", "Photo of a person")
        == "You said this is an invoice or receipt, but it doesn't look like one: "
        "Photo of a person."
    )
    assert (
        mismatch_reason(UserKind.OTHER, "receipt", None)
        == "You said this is something other than a bill, but it looks like a bill."
    )
    assert family_of("card_statement") == UserKind.STATEMENT
    assert family_of("travel_record") == UserKind.TRAVEL
    assert family_of("receipt") == UserKind.INVOICE
    assert family_of("not_a_bill") == UserKind.OTHER


# --- On upload ---


def test_the_chosen_kind_is_saved_and_shown(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    document_id = upload(asha_client, "invoice")

    assert document_of(asha.id, document_id).user_kind == "invoice"
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["user_kind"] == "invoice" and detail["looks_like"] is None
    listed = asha_client.get("/documents").json()["items"]
    assert [d["user_kind"] for d in listed] == ["invoice"]


def test_detect_automatically_saves_nothing_and_adds_no_hint(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, "amazon_invoice")
    auto = upload(asha_client, "auto")
    unsaid = upload(asha_client)

    for document_id in (auto, unsaid):
        assert document_of(asha.id, document_id).user_kind is None
        assert path_of(asha.id, document_id)[-1] == FULL_PATH[-1]
    assert len(router.requests) == 2
    assert all("says it is" not in hint(r) for r in router.requests)


@pytest.mark.parametrize("kind", ["investment", "receipt"])
def test_a_kind_that_isnt_offered_is_refused(asha_client: TestClient, kind: str) -> None:
    response = asha_client.post(
        "/documents", files=[("files", ("bill.jpg", jpeg(), "image/jpeg"))], data={"kind": kind}
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Pick what the file is from the list."
    assert asha_client.get("/documents").json()["total"] == 0


def test_the_chosen_kind_is_sent_to_triage(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, "amazon_invoice")
    document_id = upload(asha_client, "invoice")

    [request] = router.requests
    assert "The person who uploaded it says it is an invoice or receipt" in hint(request)
    assert request["context"].prompt_version == PROMPT_VERSION == "triage/v9"
    assert "What they say is a hint" in request["system"]
    document = document_of(asha.id, document_id)
    assert document.triage is not None and document.triage["user_kind"] == "invoice"
    assert document.status == S.PROCESSED and len(invoices_of(asha.id)) == 1


def test_a_statement_skips_triage_and_goes_to_statement_reading(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, "amazon_invoice")
    fake_identify(monkeypatch, "enbd_card")
    document_id = upload(asha_client, "statement", statement_pdf(), "card.pdf", "application/pdf")

    assert router.requests == []  # no triage call
    assert path_of(asha.id, document_id)[-3:] == [
        ("quality", "triage"),
        ("triage", "extracting"),
        ("extracting", "processed"),
    ]
    document = document_of(asha.id, document_id)
    assert document.triage == {
        "user_kind": "statement",
        "doc_kind": "bank_statement",
        "skipped": True,
    }
    # Its account is a credit card's: a card statement after all.
    assert document.doc_kind == "card_statement"
    assert document.account_id is not None
    assert invoices_of(asha.id) == []


def test_a_bank_statement_stays_a_bank_statement(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_identify(monkeypatch, "hdfc_savings")
    document_id = upload(
        asha_client, "statement", statement_pdf(), "savings.pdf", "application/pdf"
    )
    assert document_of(asha.id, document_id).doc_kind == "bank_statement"
    assert status_of(asha.id, document_id) == S.PROCESSED


def test_a_long_contract_still_fails_as_too_long(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, "contract")
    pages = [[f"Agreement page {n}"] for n in range(1, 32)]
    document_id = upload(
        asha_client, "contract", digital_pdf(pages), "contract.pdf", "application/pdf"
    )
    assert router.requests == []
    assert path_of(asha.id, document_id)[-1] == ("triage", "failed")


# --- Not what the user said ---


def test_a_mismatch_goes_to_review_saying_so(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "bank_statement")
    document_id = upload(asha_client, "invoice")

    assert path_of(asha.id, document_id)[-1] == ("triage", "needs_review")
    document = document_of(asha.id, document_id)
    assert document.rejection_reason == (
        "You said this is an invoice or receipt, but it looks like a bank statement."
    )
    assert document.doc_kind is None  # not decided until the user picks
    assert document.triage is not None and document.triage["kind_mismatch"] is True
    assert invoices_of(asha.id) == []
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["looks_like"] == "statement"
    assert detail["events"][-1]["details"]["reason"] == "kind_mismatch"


def test_a_mismatch_on_a_transfer_keeps_its_choice(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    """A transfer receipt is checked against the user's own names, a query of its own: the
    "not what you said" mark must still be saved, so the document in review has its buttons."""
    moved = {**triage_fixture("amazon_invoice"), "money_moved": "transfer", "transfer_to": "Omar"}
    fake_triage(monkeypatch, moved)
    document_id = upload(asha_client, "other")

    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW
    document = document_of(asha.id, document_id)
    assert document.triage is not None
    assert (document.triage["kind_mismatch"], document.triage["user_kind"]) == (True, "other")
    assert asha_client.get(f"/documents/{document_id}").json()["looks_like"] == "invoice"
    response = asha_client.post(f"/documents/{document_id}/keep-kind")
    assert response.status_code == 200, response.text


def test_a_mismatch_is_never_split(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    two = {**triage_fixture("amazon_invoice"), "receipts_in_image": 2}
    two["bills"] = [{"first_page": 1, "last_page": 1}, {"first_page": 2, "last_page": 2}]
    fake_triage(monkeypatch, two)
    pages = [["Invoice one"], ["Invoice two"]]
    document_id = upload(asha_client, "other", digital_pdf(pages), "two.pdf", "application/pdf")
    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW


def test_keeping_invoice_reads_it_as_one(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "selfie")
    document_id = upload(asha_client, "invoice")
    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["rejection_reason"] == (
        "You said this is an invoice or receipt, but it doesn't look like one: Photo of a person."
    )
    assert detail["looks_like"] == "other"

    response = asha_client.post(f"/documents/{document_id}/keep-kind")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.PROCESSED
    assert len(invoices_of(asha.id)) == 1
    document = document_of(asha.id, document_id)
    assert document.triage is not None and document.triage["user_kept_kind"] is True


def test_keeping_other_makes_it_not_a_bill(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    document_id = upload(asha_client, "other")
    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW

    response = asha_client.post(f"/documents/{document_id}/keep-kind")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == S.NOT_A_BILL and body["doc_kind"] == "not_a_bill"
    assert body["rejection_reason"] == "You said this isn't a bill"
    assert invoices_of(asha.id) == []


def test_keep_kind_is_only_for_a_mismatch(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    processed = upload(asha_client, "invoice")
    response = asha_client.post(f"/documents/{processed}/keep-kind")
    assert response.status_code == 409

    fake_triage(monkeypatch, "selfie")
    mismatch = upload(asha_client, "invoice")
    assert ben_client.post(f"/documents/{mismatch}/keep-kind").status_code == 404
    assert status_of(asha.id, mismatch) == S.NEEDS_REVIEW


# --- Read again as… ---


def test_read_again_as_what_it_looks_like(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    router = fake_triage(monkeypatch, "bank_statement")
    document_id = upload(asha_client, "invoice", statement_pdf(), "s.pdf", "application/pdf")
    assert status_of(asha.id, document_id) == S.NEEDS_REVIEW

    response = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "statement"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == S.PROCESSED and body["user_kind"] == "statement"
    assert body["looks_like"] is None and body["doc_kind"] == "card_statement"
    assert len(router.requests) == 1  # read as a statement with no second triage call


def test_read_again_drops_the_earlier_reading(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    document_id = upload(asha_client)
    assert status_of(asha.id, document_id) == S.PROCESSED and len(invoices_of(asha.id)) == 1

    router = fake_triage(monkeypatch, "selfie")
    response = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "other"})

    assert response.status_code == 200, response.text
    assert response.json()["status"] == S.NOT_A_BILL
    assert response.json()["user_kind"] == "other"
    assert invoices_of(asha.id) == []  # the invoice read before is gone
    assert "says it is something other than a bill" in hint(router.requests[-1])
    assert ("processed", "triage") in path_of(asha.id, document_id)


def test_read_again_as_detect_automatically(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "selfie")
    document_id = upload(asha_client, "invoice")
    router = fake_triage(monkeypatch, "selfie")

    response = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "auto"})

    assert response.status_code == 200, response.text
    assert response.json()["user_kind"] is None
    assert response.json()["status"] == S.NOT_A_BILL
    assert "says it is" not in hint(router.requests[-1])


def test_a_failed_document_is_read_again_from_the_start(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    pages = [[f"Agreement page {n}"] for n in range(1, 32)]
    document_id = upload(asha_client, "contract", digital_pdf(pages), "c.pdf", "application/pdf")
    assert status_of(asha.id, document_id) == S.FAILED

    response = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "statement"})

    assert response.status_code == 200, response.text
    assert ("failed", "queued") in path_of(asha.id, document_id)
    assert response.json()["status"] == S.PROCESSED
    assert document_of(asha.id, document_id).user_kind == "statement"


def test_read_again_is_refused_while_it_is_read_or_for_a_bad_kind(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    document_id = upload(asha_client)

    bad = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "investment"})
    assert bad.status_code == 422
    other_user = ben_client.post(f"/documents/{document_id}/read-as", json={"kind": "other"})
    assert other_user.status_code == 404

    with user_session(asha.id) as db:
        document = db.get(Document, document_id)
        assert document is not None
        document.status = S.EXTRACTING  # still being read
        db.commit()
    busy = asha_client.post(f"/documents/{document_id}/read-as", json={"kind": "other"})
    assert busy.status_code == 409
    assert document_of(asha.id, document_id).user_kind is None


def test_uploading_a_stopped_file_again_takes_the_new_kind(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    data = digital_pdf([[f"Agreement page {n}"] for n in range(1, 32)])
    document_id = upload(asha_client, "contract", data, "c.pdf", "application/pdf")
    assert status_of(asha.id, document_id) == S.FAILED

    again = upload(asha_client, "statement", data, "c.pdf", "application/pdf")

    assert again == document_id
    assert document_of(asha.id, document_id).user_kind == "statement"
    assert status_of(asha.id, document_id) == S.PROCESSED


def test_parts_of_a_split_keep_the_users_kind(
    monkeypatch: pytest.MonkeyPatch, asha: User, asha_client: TestClient
) -> None:
    def answer(bills: list[tuple[int, int]]) -> dict[str, Any]:
        return {
            **triage_fixture("amazon_invoice"),
            "source_kind": "digital_pdf",
            "receipts_in_image": len(bills),
            "bills": [{"first_page": f, "last_page": t} for f, t in bills],
            "receipts_per_page": [1] * len(bills),
        }

    fake_triage(monkeypatch, [answer([(1, 1), (2, 2)]), answer([(1, 1)])])
    pages = [["Tax invoice one"], ["Tax invoice two"]]
    original = upload(asha_client, "invoice", digital_pdf(pages), "two.pdf", "application/pdf")

    assert status_of(asha.id, original) == S.SPLIT
    with user_session(asha.id) as db:
        parts = list(db.scalars(select(Document).where(Document.split_from == original)))
    assert len(parts) == 2 and {p.user_kind for p in parts} == {"invoice"}


# --- Isolation ---


def test_another_user_cant_see_the_kind(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, "amazon_invoice")
    upload(asha_client, "invoice")
    with user_session(ben.id) as db:
        assert db.scalars(select(Document.user_kind)).all() == []


def test_a_kind_not_offered_yet_is_detected() -> None:
    # Allowed by the database for S-34.22, but triage has no words for it yet.
    assert stored_user_kind(Document(user_kind="investment")) is None
    assert stored_user_kind(Document(user_kind="travel")) == UserKind.TRAVEL
    assert stored_user_kind(Document(user_kind=None)) is None

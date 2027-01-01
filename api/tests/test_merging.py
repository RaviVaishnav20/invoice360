"""Merging pages of one invoice uploaded as separate files, suggestions and splitting (S-17.3).

The pipeline runs inline; triage and extraction answer from recorded fixtures, never an AI service.
Documents of one upload run one after the other, so a document is compared with the one before it
when it finishes.
"""

import io
import itertools
import uuid
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents.merging import Candidate, merge_neighbours, signal
from app.models import (
    Batch,
    Document,
    DocumentPage,
    DocumentStatus,
    Invoice,
    MergeSignal,
    MergeState,
    MergeSuggestion,
    User,
)
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    extract_fixture,
    fake_extract,
    fake_triage,
    receipt,
    triage_fixture,
)
from tests.test_documents import stored_files
from tests.test_invoice_edit import form

S = DocumentStatus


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


def photos(n: int) -> list[bytes]:
    return [receipt(size=(900 + i * 10, 1200 + i * 10)) for i in range(n)]


def upload_zip(client: TestClient, n: int) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """`n` receipt photos in one ZIP; returns the batch and the documents in ZIP order."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i, data in enumerate(photos(n), start=1):
            zf.writestr(f"invoice/photo-{i}.jpg", data)
    files = [("files", ("invoice.zip", buffer.getvalue(), "application/zip"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    body = response.json()
    return uuid.UUID(body["batch_id"]), [uuid.UUID(r["document_id"]) for r in body["results"]]


_SIZES = itertools.count()


def upload_one(
    client: TestClient, batch_id: uuid.UUID | None = None
) -> tuple[uuid.UUID, uuid.UUID]:
    size = (800 + next(_SIZES), 1100)  # a different photo each time, so never a duplicate
    files = [("files", ("photo.jpg", receipt(size=size), "image/jpeg"))]
    data = {"batch_id": str(batch_id)} if batch_id else {}
    response = client.post("/documents", files=files, data=data)
    assert response.status_code == 201, response.text
    body = response.json()
    return uuid.UUID(body["batch_id"]), uuid.UUID(body["results"][0]["document_id"])


def document(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        found = db.get(Document, document_id)
        assert found is not None
        db.expunge(found)
        return found


def invoices(user_id: uuid.UUID) -> list[Invoice]:
    with user_session(user_id) as db:
        rows = list(db.scalars(select(Invoice)))
        for row in rows:
            db.expunge(row)
        return rows


def page_sources(user_id: uuid.UUID, document_id: uuid.UUID) -> list[str]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(DocumentPage.source_key)
                .where(DocumentPage.document_id == document_id)
                .order_by(DocumentPage.page_no)
            )
        )


def pairs(user_id: uuid.UUID) -> list[tuple[uuid.UUID, uuid.UUID, str, str]]:
    with user_session(user_id) as db:
        return [
            (p.first_id, p.second_id, p.signal, p.state)
            for p in db.scalars(select(MergeSuggestion).order_by(MergeSuggestion.created_at))
        ]


def no_total() -> dict[str, Any]:
    return {**extract_fixture("amazon_ae"), "grand_total": None}


def no_header() -> dict[str, Any]:
    return {**extract_fixture("amazon_ae"), "merchant": None, "invoice_no": None, "order_no": None}


def weak_pair(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The first photo has no total; the second no header. Read together, the whole invoice."""
    fake_triage(
        monkeypatch,
        [
            triage_fixture("amazon_invoice"),
            {**triage_fixture("amazon_invoice"), "merchant_name": None},
        ],
    )
    return fake_extract(monkeypatch, [no_total(), no_header(), extract_fixture("amazon_ae")])


# --- Merged automatically ---


def test_two_photos_of_the_same_invoice_in_a_zip_become_one_invoice(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    extract = fake_extract(monkeypatch)
    batch_id, (first, second) = upload_zip(asha_client, 2)

    kept, merged = document(asha.id, first), document(asha.id, second)
    assert kept.status == S.PROCESSED and kept.page_count == 2
    assert (merged.status, merged.merged_into) == (S.MERGED, first)
    # Pages in order: the first photo's, then the second's (still read from its own upload).
    sources = page_sources(asha.id, first)
    assert sources[0].startswith(f"{asha.id}/{first}/") and sources[1].startswith(
        f"{asha.id}/{second}/"
    )
    # The copied page lives under the kept document's own files.
    assert any(f.startswith(f"{asha.id}/{first}/pages/002.") for f in stored_files())
    # Read three times: each photo, then both pages together.
    assert len(extract.requests) == 3 and len(extract.requests[-1]["images"]) == 2
    [invoice] = invoices(asha.id)
    assert invoice.document_id == first
    assert pairs(asha.id) == [(first, second, "strong", "merged")]

    detail = asha_client.get(f"/batches/{batch_id}").json()
    assert [(d["id"], d["status"], d["merged_into"]) for d in detail["documents"]] == [
        (str(first), "processed", None),
        (str(second), "merged", str(first)),
    ]
    assert detail["suggestions"] == []


def test_three_photos_of_one_invoice_become_one_document_with_three_pages(
    asha: User, asha_client: TestClient
) -> None:
    _, (first, second, third) = upload_zip(asha_client, 3)
    assert document(asha.id, first).page_count == 3
    assert [document(asha.id, d).merged_into for d in (second, third)] == [first, first]
    assert len(invoices(asha.id)) == 1


def test_different_invoice_numbers_are_not_merged(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = {**extract_fixture("amazon_ae"), "invoice_no": "AE-INV-2025-000999", "order_no": None}
    fake_extract(monkeypatch, [extract_fixture("amazon_ae"), other])
    _, (first, second) = upload_zip(asha_client, 2)
    assert [document(asha.id, d).status for d in (first, second)] == [S.PROCESSED, S.PROCESSED]
    assert len(invoices(asha.id)) == 2
    assert pairs(asha.id) == []


def test_photos_uploaded_apart_are_not_neighbours_across_batches(
    asha: User, asha_client: TestClient
) -> None:
    _, first = upload_one(asha_client)
    _, second = upload_one(asha_client)  # a new batch
    assert [document(asha.id, d).status for d in (first, second)] == [S.PROCESSED, S.PROCESSED]


def test_a_reviewed_invoice_is_only_suggested_so_edits_are_kept(
    asha: User, asha_client: TestClient
) -> None:
    batch_id, first = upload_one(asha_client)
    with user_session(asha.id) as db:
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == first)).one()
        invoice.review_status = "reviewed"
        db.commit()
    _, second = upload_one(asha_client, batch_id)

    assert document(asha.id, second).status == S.PROCESSED
    [suggestion] = asha_client.get(f"/batches/{batch_id}").json()["suggestions"]
    assert (suggestion["first_id"], suggestion["second_id"], suggestion["signal"]) == (
        str(first),
        str(second),
        "strong",
    )


def test_checking_again_changes_nothing(asha: User, asha_client: TestClient) -> None:
    _, (first, second) = upload_zip(asha_client, 2)
    before = (stored_files(), pairs(asha.id), document(asha.id, first).page_count)
    assert merge_neighbours(asha.id, first) is None
    assert merge_neighbours(asha.id, second) is None
    assert (stored_files(), pairs(asha.id), document(asha.id, first).page_count) == before


# --- Suggested ---


def test_weak_signals_make_a_suggestion_that_can_be_merged(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    extract = weak_pair(monkeypatch)
    batch_id, (first, second) = upload_zip(asha_client, 2)
    assert len(invoices(asha.id)) == 2
    [suggestion] = asha_client.get(f"/batches/{batch_id}").json()["suggestions"]
    assert (suggestion["first_id"], suggestion["second_id"], suggestion["signal"]) == (
        str(first),
        str(second),
        "weak",
    )

    response = asha_client.post(f"/batches/{batch_id}/suggestions/{suggestion['id']}/merge")
    assert response.status_code == 200, response.text
    assert response.json() == {"document_id": str(first)}
    assert document(asha.id, first).page_count == 2
    assert document(asha.id, second).status == S.MERGED
    [invoice] = invoices(asha.id)
    assert invoice.grand_total == Decimal("200.00")
    assert len(extract.requests) == 3
    assert asha_client.get(f"/batches/{batch_id}").json()["suggestions"] == []
    # Merging it again is refused: it's no longer open.
    again = asha_client.post(f"/batches/{batch_id}/suggestions/{suggestion['id']}/merge")
    assert again.status_code == 409


def correct_total(client: TestClient, document_id: uuid.UUID, total: str) -> uuid.UUID:
    """The user corrects the total of `document_id`'s invoice on its detail page."""
    [invoice] = [i for i in invoices_of_client(client) if i["document_id"] == str(document_id)]
    detail = client.get(f"/invoices/{invoice['id']}").json()
    response = client.put(f"/invoices/{invoice['id']}", json=form(detail, grand_total=total))
    assert response.status_code == 200, response.text
    assert response.json()["review_status"] == "reviewed"
    return uuid.UUID(invoice["id"])


def invoices_of_client(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/invoices", params={"limit": 100})
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


def test_merging_a_corrected_invoice_sends_it_back_to_review(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    weak_pair(monkeypatch)
    batch_id, (first, _) = upload_zip(asha_client, 2)
    invoice_id = correct_total(asha_client, first, "105.00")
    detail = asha_client.get(f"/batches/{batch_id}").json()
    corrected = {d["id"]: d["corrected"] for d in detail["documents"]}
    assert corrected[str(first)] is True  # the web warns before re-reading it
    [suggestion] = detail["suggestions"]

    response = asha_client.post(f"/batches/{batch_id}/suggestions/{suggestion['id']}/merge")
    assert response.status_code == 200, response.text

    # The new reading replaced the correction: it's back in review, not left "reviewed".
    assert document(asha.id, first).status == S.NEEDS_REVIEW
    [invoice] = invoices(asha.id)
    assert invoice.id == invoice_id
    assert invoice.grand_total == Decimal("200.00")
    assert (invoice.review_status, invoice.reviewed_at) == ("unreviewed", None)
    queue = asha_client.get("/invoices", params={"status": "needs_review"}).json()
    assert [i["id"] for i in queue["items"]] == [str(invoice_id)]


def test_an_untouched_invoice_read_again_is_decided_by_its_checks(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    weak_pair(monkeypatch)
    batch_id, (first, _) = upload_zip(asha_client, 2)
    detail = asha_client.get(f"/batches/{batch_id}").json()
    assert {d["corrected"] for d in detail["documents"]} == {False}
    [suggestion] = detail["suggestions"]
    asha_client.post(f"/batches/{batch_id}/suggestions/{suggestion['id']}/merge")
    assert document(asha.id, first).status == S.PROCESSED


def test_a_dismissed_suggestion_is_gone_and_never_comes_back(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    weak_pair(monkeypatch)
    batch_id, (first, second) = upload_zip(asha_client, 2)
    [suggestion] = asha_client.get(f"/batches/{batch_id}").json()["suggestions"]

    response = asha_client.post(f"/batches/{batch_id}/suggestions/{suggestion['id']}/dismiss")
    assert response.status_code == 204
    assert asha_client.get(f"/batches/{batch_id}").json()["suggestions"] == []
    assert merge_neighbours(asha.id, second) is None
    assert pairs(asha.id) == [(first, second, "weak", "dismissed")]
    assert len(invoices(asha.id)) == 2


# --- Split ---


def test_split_undoes_a_merge_and_it_is_not_merged_again(
    asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    extract = fake_extract(monkeypatch)
    batch_id, (first, second) = upload_zip(asha_client, 2)
    copied = {f for f in stored_files() if f.startswith(f"{asha.id}/{first}/pages/002.")}
    assert copied

    response = asha_client.post(f"/documents/{first}/split")
    assert response.status_code == 200, response.text
    assert response.json()["page_count"] == 1

    kept, back = document(asha.id, first), document(asha.id, second)
    assert (kept.status, kept.page_count) == (S.PROCESSED, 1)
    assert (back.status, back.merged_into, back.page_count) == (S.PROCESSED, None, 1)
    assert not copied & stored_files()
    assert page_sources(asha.id, second)[0].startswith(f"{asha.id}/{second}/")
    assert sorted(i.document_id for i in invoices(asha.id)) == sorted([first, second])
    assert len(extract.requests) == 5  # both read again on their own
    assert pairs(asha.id) == [(first, second, "strong", "split")]
    assert merge_neighbours(asha.id, second) is None
    assert asha_client.get(f"/batches/{batch_id}").json()["suggestions"] == []


def test_split_of_a_document_nothing_was_merged_into_is_409(
    asha: User, asha_client: TestClient
) -> None:
    _, first = upload_one(asha_client)
    response = asha_client.post(f"/documents/{first}/split")
    assert response.status_code == 409
    assert response.json()["detail"] == "Nothing was merged into this document."


# --- Delete and isolation ---


def test_deleting_the_kept_document_deletes_the_merged_one_and_both_files(
    asha: User, asha_client: TestClient
) -> None:
    _, (first, second) = upload_zip(asha_client, 2)
    assert asha_client.delete(f"/documents/{first}").status_code == 204
    with user_session(asha.id) as db:
        assert db.get(Document, second) is None
    assert not [f for f in stored_files() if f.startswith(str(asha.id))]


def test_another_user_cant_merge_dismiss_or_split(
    asha: User,
    asha_client: TestClient,
    ben_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    weak_pair(monkeypatch)
    batch_id, (first, _) = upload_zip(asha_client, 2)
    [suggestion] = asha_client.get(f"/batches/{batch_id}").json()["suggestions"]
    base = f"/batches/{batch_id}/suggestions/{suggestion['id']}"
    assert ben_client.post(f"{base}/merge").status_code == 404
    assert ben_client.post(f"{base}/dismiss").status_code == 404
    assert ben_client.post(f"/documents/{first}/split").status_code == 404
    assert len(asha_client.get(f"/batches/{batch_id}").json()["suggestions"]) == 1


def _make_suggestion(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    pair = [
        Document(
            user_id=user_id,
            batch_id=batch.id,
            source_channel="upload",
            original_filename=f"photo-{i}.jpg",
            mime="image/jpeg",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
        )
        for i in (1, 2)
    ]
    db.add_all(pair)
    db.flush()
    suggestion = MergeSuggestion(
        user_id=user_id,
        batch_id=batch.id,
        first_id=pair[0].id,
        second_id=pair[1].id,
        signal=MergeSignal.WEAK,
        state=MergeState.SUGGESTED,
    )
    db.add(suggestion)
    db.flush()
    return suggestion.id


def test_merge_suggestions_are_isolated(clean_state: None) -> None:
    assert_isolated("merge_suggestions", _make_suggestion)


# --- The signals ---


def _candidate(
    merchant: str | None = "amazon ae",
    refs: set[tuple[str, str]] | None = None,
    has_total: bool = True,
) -> Candidate:
    return Candidate(
        document=Document(),
        invoice=Invoice(),
        merchant=merchant,
        refs=frozenset(refs or set()),
        has_total=has_total,
        untouched=True,
    )


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        # Same merchant and invoice number.
        (_candidate(refs={("invoice", "inv1")}), _candidate(refs={("invoice", "inv1")}), "strong"),
        # Same merchant and order number, one with an invoice number too.
        (
            _candidate(refs={("order", "o9"), ("invoice", "inv1")}),
            _candidate(refs={("order", "o9")}),
            "strong",
        ),
        # Same number, another merchant.
        (_candidate(refs={("invoice", "inv1")}), _candidate("noon", {("invoice", "inv1")}), None),
        # An invoice number that happens to equal an order number.
        (_candidate(refs={("invoice", "123")}), _candidate(refs={("order", "123")}), None),
        # No total on the first, no header on the second.
        (_candidate(has_total=False), _candidate(None), "weak"),
        # The first has its total: a separate receipt.
        (_candidate(), _candidate(None), None),
        # The second has a header of its own.
        (_candidate(has_total=False), _candidate(refs={("invoice", "inv2")}), None),
        # Nothing known about the first.
        (_candidate(None, has_total=False), _candidate(None), None),
    ],
)
def test_signals(first: Candidate, second: Candidate, expected: str | None) -> None:
    found = signal(first, second)
    assert (found.value if found else None) == expected

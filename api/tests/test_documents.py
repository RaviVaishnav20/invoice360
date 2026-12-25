"""Documents: upload, duplicates, combine, type checks, the API and isolation (S-3.1)."""

import io
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.db import user_session
from app.documents import service
from app.documents.filetypes import sniff
from app.documents.service import IncomingFile, clean_filename, upload_documents
from app.main import app
from app.models import Batch, Document, DocumentEvent, DocumentPage, User
from app.storage import get_storage
from tests.conftest import TEST_STORAGE_PATH
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated

# --- Sample files: the right first bytes, then something unique ---


def _unique() -> bytes:
    return uuid.uuid4().bytes * 8


def jpeg() -> bytes:
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + _unique()


def png() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + _unique()


def webp() -> bytes:
    return b"RIFF\x24\x00\x00\x00WEBPVP8 " + _unique()


def heic() -> bytes:
    return b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + _unique()


def pdf() -> bytes:
    return b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n" + _unique()


def docx() -> bytes:
    return b"PK\x03\x04\x14\x00\x06\x00" + _unique()  # a zip, as every .docx is


Files = list[tuple[str, tuple[str, bytes, str]]]


def files(*items: tuple[str, bytes]) -> Files:
    return [("files", (name, data, "application/octet-stream")) for name, data in items]


def post(client: TestClient, items: Files, **form: Any) -> Response:
    return client.post("/documents", files=items, data={k: str(v) for k, v in form.items()})


def stored_files() -> set[str]:
    return {
        str(p.relative_to(TEST_STORAGE_PATH)) for p in TEST_STORAGE_PATH.rglob("*") if p.is_file()
    }


def count(owner_engine: Engine, table: str) -> int:
    with owner_engine.connect() as conn:
        return int(conn.scalar(text(f'SELECT count(*) FROM "{table}"')) or 0)  # noqa: S608


@pytest.fixture(autouse=True)
def queued_pipeline(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """These tests are about storing uploads: documents stay `queued` (the pipeline is tested in
    test_pipeline.py). Returns the IDs of the documents that would have been queued."""
    started: list[uuid.UUID] = []
    monkeypatch.setattr(service, "start_pipeline", lambda _user, doc: started.append(doc))
    return started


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


# --- Row-level security on every new table ---


def _make_batch(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    batch = Batch(user_id=user_id, source_channel="upload")
    db.add(batch)
    db.flush()
    return batch.id


def _make_document(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        batch_id=_make_batch(db, user_id),
        source_channel="upload",
        original_filename="private.jpg",
        mime="image/jpeg",
        size_bytes=10,
        sha256="a" * 64,
        original_key=f"{user_id}/x/original.jpg",
    )
    db.add(document)
    db.flush()
    return document.id


def _make_page(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    page = DocumentPage(
        user_id=user_id,
        document_id=_make_document(db, user_id),
        page_no=1,
        file_key="k/1.jpg",
        source_key="k/1.jpg",
        mime="image/jpeg",
    )
    db.add(page)
    db.flush()
    return page.id


def _make_event(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    event = DocumentEvent(
        user_id=user_id, document_id=_make_document(db, user_id), to_status="queued"
    )
    db.add(event)
    db.flush()
    return event.id


@pytest.mark.parametrize(
    ("table", "factory"),
    [
        ("batches", _make_batch),
        ("documents", _make_document),
        ("document_pages", _make_page),
        ("document_events", _make_event),
    ],
)
def test_tables_are_isolated(clean_state: None, table: str, factory: Any) -> None:
    assert_isolated(table, factory)


def test_a_page_cant_point_at_another_users_document(asha: User, ben: User) -> None:
    """The composite foreign key: Ben can't attach a page to Asha's document."""
    from sqlalchemy.exc import IntegrityError

    with user_session(asha.id) as db:
        asha_doc = _make_document(db, asha.id)
        db.commit()
    with user_session(ben.id) as db:
        db.add(
            DocumentPage(
                user_id=ben.id, document_id=asha_doc, page_no=1, file_key="k", mime="image/jpeg"
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()


# --- File types ---


@pytest.mark.parametrize(
    ("data", "ext"),
    [(jpeg(), "jpg"), (png(), "png"), (webp(), "webp"), (heic(), "heic"), (pdf(), "pdf")],
)
def test_accepted_types_are_recognised(data: bytes, ext: str) -> None:
    found = sniff(data[:32])
    assert found is not None and found.ext == ext


@pytest.mark.parametrize("data", [docx(), b"GIF89a" + _unique(), b"hello", b""])
def test_other_types_are_not(data: bytes) -> None:
    assert sniff(data[:32]) is None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("receipt.jpg", "receipt.jpg"),
        ("C:\\Users\\me\\bill.pdf", "bill.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a\x00b\nc.png", "abc.png"),
        ("", "upload"),
        (None, "upload"),
        ("x" * 300 + ".jpg", ("x" * 300 + ".jpg")[-255:]),
    ],
)
def test_clean_filename(name: str | None, expected: str) -> None:
    assert clean_filename(name) == expected


# --- Upload ---


def test_three_files_make_three_documents_in_one_batch(
    asha: User, asha_client: TestClient, owner_engine: Engine
) -> None:
    data = [("a.jpg", jpeg()), ("b.png", png()), ("c.pdf", pdf())]
    response = post(asha_client, files(*data))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["batch_id"]
    assert [r["status"] for r in body["results"]] == ["stored"] * 3
    assert [r["filename"] for r in body["results"]] == ["a.jpg", "b.png", "c.pdf"]

    listed = asha_client.get("/documents", params={"batch_id": body["batch_id"]}).json()
    assert listed["total"] == 3
    assert {d["status"] for d in listed["items"]} == {"queued"}
    assert count(owner_engine, "batches") == 1
    assert count(owner_engine, "document_events") == 3

    for result, (name, content) in zip(body["results"], data, strict=True):
        doc_id = result["document_id"]
        file = asha_client.get(f"/documents/{doc_id}/file")
        assert file.status_code == 200
        assert file.content == content
        assert file.headers["x-content-type-options"] == "nosniff"
        detail = asha_client.get(f"/documents/{doc_id}").json()
        assert detail["original_filename"] == name
        assert detail["events"][0]["from_status"] is None
        assert detail["events"][0]["to_status"] == "queued"
        assert detail["has_file"] is True

    # Laid out as {user_id}/{document_id}/original.ext
    expected = {
        f"{asha.id}/{r['document_id']}/original.{ext}"
        for r, ext in zip(body["results"], ["jpg", "png", "pdf"], strict=True)
    }
    assert stored_files() == expected


def test_an_image_is_its_own_first_page_and_a_pdf_has_none_yet(asha_client: TestClient) -> None:
    image, document = jpeg(), pdf()
    results = post(asha_client, files(("a.jpg", image), ("b.pdf", document))).json()["results"]
    image_id, pdf_id = (r["document_id"] for r in results)

    image_detail = asha_client.get(f"/documents/{image_id}").json()
    assert image_detail["page_count"] == 1
    assert image_detail["pages"] == [
        {"page_no": 1, "mime": "image/jpeg", "width": None, "height": None, "pdf_kind": None}
    ]
    assert asha_client.get(f"/documents/{image_id}/pages/1").content == image

    pdf_detail = asha_client.get(f"/documents/{pdf_id}").json()
    assert pdf_detail["mime"] == "application/pdf"
    assert pdf_detail["pages"] == []
    assert asha_client.get(f"/documents/{pdf_id}/pages/1").status_code == 404
    assert asha_client.get(f"/documents/{pdf_id}/pages/0").status_code == 422


def test_the_type_comes_from_the_content_not_the_name(asha_client: TestClient) -> None:
    result = post(asha_client, files(("photo.png", jpeg()))).json()["results"][0]
    detail = asha_client.get(f"/documents/{result['document_id']}").json()
    assert detail["mime"] == "image/jpeg"
    assert detail["original_filename"] == "photo.png"


def test_heic_and_webp_are_accepted(asha_client: TestClient) -> None:
    response = post(asha_client, files(("a.heic", heic()), ("b.webp", webp())))
    assert response.status_code == 201
    assert [r["status"] for r in response.json()["results"]] == ["stored", "stored"]


# --- Duplicates ---


def test_the_same_file_again_is_a_duplicate(asha_client: TestClient) -> None:
    data = jpeg()
    first = post(asha_client, files(("a.jpg", data))).json()["results"][0]
    second = post(asha_client, files(("copy.jpg", data))).json()["results"][0]
    assert second["status"] == "duplicate"
    assert second["duplicate_of"] == first["document_id"]

    detail = asha_client.get(f"/documents/{second['document_id']}").json()
    assert detail["status"] == "duplicate"
    assert detail["duplicate_of"] == first["document_id"]
    assert detail["events"][0]["to_status"] == "duplicate"
    assert detail["events"][0]["details"] == {"duplicate_of": first["document_id"]}
    # Its own copy of the bytes, so it opens even if the original is deleted.
    assert asha_client.get(f"/documents/{second['document_id']}/file").content == data

    # A third copy points at the original, not at the duplicate.
    third = post(asha_client, files(("again.jpg", data))).json()["results"][0]
    assert third["duplicate_of"] == first["document_id"]


def test_a_duplicate_within_one_request(asha_client: TestClient) -> None:
    data = png()
    results = post(asha_client, files(("a.png", data), ("b.png", data))).json()["results"]
    assert [r["status"] for r in results] == ["stored", "duplicate"]
    assert results[1]["duplicate_of"] == results[0]["document_id"]


def test_another_users_identical_file_is_not_a_duplicate(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    data = jpeg()
    assert post(asha_client, files(("a.jpg", data))).json()["results"][0]["status"] == "stored"
    assert post(ben_client, files(("a.jpg", data))).json()["results"][0]["status"] == "stored"


# --- Combine ---


def test_combine_two_images_makes_one_document_with_two_pages(
    asha: User, asha_client: TestClient
) -> None:
    first, second = jpeg(), png()
    response = post(asha_client, files(("p1.jpg", first), ("p2.png", second)), combine="true")
    assert response.status_code == 201, response.text
    results = response.json()["results"]
    assert len({r["document_id"] for r in results}) == 1
    doc_id = results[0]["document_id"]
    assert [r["status"] for r in results] == ["stored", "stored"]

    detail = asha_client.get(f"/documents/{doc_id}").json()
    assert detail["page_count"] == 2
    assert [p["page_no"] for p in detail["pages"]] == [1, 2]
    assert [p["mime"] for p in detail["pages"]] == ["image/jpeg", "image/png"]
    assert detail["mime"] == "multipart/mixed"
    assert detail["size_bytes"] == len(first) + len(second)
    assert detail["has_file"] is False
    assert asha_client.get(f"/documents/{doc_id}/pages/1").content == first
    assert asha_client.get(f"/documents/{doc_id}/pages/2").content == second
    assert asha_client.get(f"/documents/{doc_id}/pages/3").status_code == 404
    assert asha_client.get(f"/documents/{doc_id}/file").status_code == 404
    assert stored_files() == {
        f"{asha.id}/{doc_id}/originals/001.jpg",
        f"{asha.id}/{doc_id}/originals/002.png",
    }
    assert asha_client.get("/documents").json()["total"] == 1


def test_combining_the_same_pages_again_is_a_duplicate(asha_client: TestClient) -> None:
    pages = files(("p1.jpg", jpeg()), ("p2.jpg", jpeg()))
    first = post(asha_client, pages, combine="true").json()["results"][0]
    again = post(asha_client, pages, combine="true").json()["results"][0]
    assert again["status"] == "duplicate"
    assert again["duplicate_of"] == first["document_id"]
    swapped = post(asha_client, list(reversed(pages)), combine="true").json()["results"][0]
    assert swapped["status"] == "stored"


def test_combine_is_all_or_nothing(asha_client: TestClient, owner_engine: Engine) -> None:
    response = post(
        asha_client,
        files(("p1.jpg", jpeg()), ("notes.docx", docx()), ("bill.pdf", pdf())),
        combine="true",
    )
    assert response.status_code == 422
    results = response.json()["results"]
    assert [r["status"] for r in results] == ["rejected"] * 3
    assert results[0]["reason"] == service.NOT_COMBINED
    assert results[1]["reason"] == service.UNSUPPORTED_TYPE
    assert results[2]["reason"] == service.PDF_IN_COMBINE
    assert count(owner_engine, "documents") == 0
    assert count(owner_engine, "batches") == 0
    assert stored_files() == set()


def test_combine_with_one_file_is_a_normal_upload(asha_client: TestClient) -> None:
    result = post(asha_client, files(("a.pdf", pdf())), combine="true").json()["results"][0]
    assert asha_client.get(f"/documents/{result['document_id']}").json()["has_file"] is True


# --- Rejections and limits ---


def test_an_unsupported_type_is_rejected(asha_client: TestClient, owner_engine: Engine) -> None:
    response = post(asha_client, files(("notes.pdf", docx())))
    assert response.status_code == 422
    body = response.json()
    assert body["batch_id"] is None
    assert body["results"] == [
        {
            "filename": "notes.pdf",
            "status": "rejected",
            "document_id": None,
            "duplicate_of": None,
            "reason": service.UNSUPPORTED_TYPE,
            "archive": None,
        }
    ]
    assert count(owner_engine, "batches") == 0
    assert stored_files() == set()


def test_good_files_are_kept_when_others_are_rejected(asha_client: TestClient) -> None:
    response = post(asha_client, files(("a.jpg", jpeg()), ("b.docx", docx())))
    assert response.status_code == 201
    assert [r["status"] for r in response.json()["results"]] == ["stored", "rejected"]


def test_a_file_over_the_size_limit_is_rejected(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_FILE_BYTES", 200)
    small, big = jpeg(), jpeg() + b"x" * 200
    response = post(asha_client, files(("small.jpg", small), ("big.jpg", big)))
    assert response.status_code == 201
    results = response.json()["results"]
    assert results[1]["status"] == "rejected"
    assert results[1]["reason"] == service.TOO_LARGE
    assert len(stored_files()) == 1


def test_too_many_files_are_refused(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch, owner_engine: Engine
) -> None:
    monkeypatch.setattr(service, "MAX_FILES", 2)
    response = post(asha_client, files(("a.jpg", jpeg()), ("b.jpg", jpeg()), ("c.jpg", jpeg())))
    assert response.status_code == 422
    assert "at most 2 files" in response.json()["detail"]
    assert count(owner_engine, "documents") == 0


def test_no_files_is_refused(asha_client: TestClient) -> None:
    assert asha_client.post("/documents", data={"combine": "false"}).status_code == 422


def test_signed_out_upload_is_refused(clean_state: None) -> None:
    with TestClient(app) as client:
        assert post(client, files(("a.jpg", jpeg()))).status_code == 401
        assert client.get("/documents").status_code == 401
    assert stored_files() == set()


# --- Batches ---


def test_adding_to_an_existing_batch(asha_client: TestClient) -> None:
    batch_id = post(asha_client, files(("a.jpg", jpeg()))).json()["batch_id"]
    response = post(asha_client, files(("b.jpg", jpeg())), batch_id=batch_id)
    assert response.status_code == 201
    assert response.json()["batch_id"] == batch_id
    listed = asha_client.get("/documents", params={"batch_id": batch_id}).json()
    assert listed["total"] == 2


def test_an_unknown_or_another_users_batch_is_404(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    ben_batch = post(ben_client, files(("a.jpg", jpeg()))).json()["batch_id"]
    for batch_id in (ben_batch, str(uuid.uuid4())):
        response = post(asha_client, files(("b.jpg", jpeg())), batch_id=batch_id)
        assert response.status_code == 404
    assert asha_client.get("/documents").json()["total"] == 0


# --- List ---


def test_list_is_newest_first_paginated_and_filtered(asha_client: TestClient) -> None:
    data = jpeg()
    first = post(asha_client, files(("1.jpg", data))).json()["results"][0]["document_id"]
    second = post(asha_client, files(("2.png", png()))).json()["results"][0]["document_id"]
    third = post(asha_client, files(("3.jpg", data))).json()["results"][0]["document_id"]

    page1 = asha_client.get("/documents", params={"limit": 2}).json()
    assert page1["total"] == 3
    assert [d["id"] for d in page1["items"]] == [third, second]
    page2 = asha_client.get("/documents", params={"limit": 2, "offset": 2}).json()
    assert [d["id"] for d in page2["items"]] == [first]

    queued = asha_client.get("/documents", params={"status": "queued"}).json()
    assert {d["id"] for d in queued["items"]} == {first, second}
    both = asha_client.get("/documents", params=[("status", "queued"), ("status", "duplicate")])
    assert both.json()["total"] == 3
    assert asha_client.get("/documents", params={"status": "nonsense"}).status_code == 422
    assert asha_client.get("/documents", params={"limit": 101}).status_code == 422


# --- Another user ---


def test_another_user_gets_404_for_everything(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    doc_id = post(asha_client, files(("a.jpg", jpeg()))).json()["results"][0]["document_id"]
    for suffix in ("", "/file", "/pages/1"):
        path = f"/documents/{doc_id}{suffix}"
        response = ben_client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Document not found."}
    assert ben_client.delete(f"/documents/{doc_id}").status_code == 404
    assert ben_client.get("/documents").json()["total"] == 0
    assert asha_client.get(f"/documents/{doc_id}").status_code == 200


# --- Delete ---


def test_delete_removes_the_rows_and_the_files(
    asha: User, asha_client: TestClient, owner_engine: Engine
) -> None:
    pages = files(("p1.jpg", jpeg()), ("p2.jpg", jpeg()))
    doc_id = post(asha_client, pages, combine="true").json()["results"][0]["document_id"]
    keep = post(asha_client, files(("keep.jpg", jpeg()))).json()["results"][0]["document_id"]

    assert asha_client.delete(f"/documents/{doc_id}").status_code == 204
    assert asha_client.get(f"/documents/{doc_id}").status_code == 404
    assert asha_client.delete(f"/documents/{doc_id}").status_code == 404
    assert count(owner_engine, "documents") == 1
    assert count(owner_engine, "document_pages") == 1  # keep.jpg's page
    assert count(owner_engine, "document_events") == 1
    assert stored_files() == {f"{asha.id}/{keep}/original.jpg"}


def test_deleting_the_original_keeps_its_duplicates(asha_client: TestClient) -> None:
    data = jpeg()
    original = post(asha_client, files(("a.jpg", data))).json()["results"][0]["document_id"]
    copy = post(asha_client, files(("b.jpg", data))).json()["results"][0]["document_id"]
    assert asha_client.delete(f"/documents/{original}").status_code == 204
    detail = asha_client.get(f"/documents/{copy}").json()
    assert detail["status"] == "duplicate"
    assert detail["duplicate_of"] is None
    assert asha_client.get(f"/documents/{copy}/file").content == data


# --- Delete several (S-34.6) ---


def test_bulk_delete_removes_each_and_counts_the_missing(
    asha: User, asha_client: TestClient, owner_engine: Engine
) -> None:
    ids = [
        post(asha_client, files((f"{n}.jpg", jpeg()))).json()["results"][0]["document_id"]
        for n in range(3)
    ]
    gone = str(uuid.uuid4())
    response = asha_client.post("/documents/delete", json={"ids": [ids[0], ids[1], ids[0], gone]})
    assert response.status_code == 200
    assert response.json() == {"deleted": 2, "missing": 1}  # each id counted once
    assert count(owner_engine, "documents") == 1
    assert stored_files() == {f"{asha.id}/{ids[2]}/original.jpg"}
    again = asha_client.post("/documents/delete", json={"ids": [ids[0]]})
    assert again.json() == {"deleted": 0, "missing": 1}


def test_bulk_delete_never_touches_another_users_documents(
    asha_client: TestClient, ben_client: TestClient, owner_engine: Engine
) -> None:
    hers = post(asha_client, files(("a.jpg", jpeg()))).json()["results"][0]["document_id"]
    response = ben_client.post("/documents/delete", json={"ids": [hers]})
    assert response.json() == {"deleted": 0, "missing": 1}
    assert count(owner_engine, "documents") == 1
    assert asha_client.get(f"/documents/{hers}").status_code == 200


@pytest.mark.parametrize(
    "body", [{"ids": []}, {"ids": [str(uuid.uuid4()) for _ in range(101)]}, {"ids": ["x"]}, {}]
)
def test_bulk_delete_rejects_bad_requests(asha_client: TestClient, body: dict[str, Any]) -> None:
    assert asha_client.post("/documents/delete", json=body).status_code == 422


# --- Failure cleanup ---


def test_a_failed_commit_leaves_no_files(asha: User, monkeypatch: pytest.MonkeyPatch) -> None:
    with user_session(asha.id) as db:

        def broken_commit() -> None:
            raise RuntimeError("database went away")

        monkeypatch.setattr(db, "commit", broken_commit)
        with pytest.raises(RuntimeError):
            upload_documents(
                db, get_storage(), asha.id, [IncomingFile("a.jpg", io.BytesIO(jpeg()))]
            )
    assert stored_files() == set()

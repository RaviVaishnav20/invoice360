"""ZIP uploads (S-17.1): unpacking into one batch, ZIP slip, limits, and what gets skipped."""

import io
import stat
import uuid
import zipfile
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.documents import archive, service
from app.models import User
from tests.helpers import make_user, signed_in
from tests.test_documents import count, files, jpeg, pdf, png, post, stored_files

Entry = tuple[str | zipfile.ZipInfo, bytes]


def make_zip(*entries: Entry, compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buffer.getvalue()


def symlink(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


@pytest.fixture(autouse=True)
def queued_pipeline(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    started: list[uuid.UUID] = []
    monkeypatch.setattr(service, "start_pipeline", lambda _user, doc: started.append(doc))
    return started


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


def upload_zip(client: TestClient, data: bytes, name: str = "bills.zip", **form: str) -> Response:
    return post(client, files((name, data)), **form)


# --- Unpacking ---


def test_a_zip_of_50_mixed_files_makes_one_batch_and_lists_what_was_skipped(
    asha_client: TestClient, owner_engine: Engine, queued_pipeline: list[uuid.UUID]
) -> None:
    entries: list[Entry] = []
    entries += [(f"2023/jan/receipt-{i}.jpg", jpeg()) for i in range(20)]
    entries += [(f"2023/feb/invoice-{i}.pdf", pdf()) for i in range(15)]
    entries += [(f"photos/{i}.png", png()) for i in range(5)]
    entries += [(f"notes/{i}.txt", f"note {i}".encode()) for i in range(6)]
    entries += [(f"sheet-{i}.xlsx", b"PK\x03\x04" + uuid.uuid4().bytes) for i in range(3)]
    entries += [("old/more.zip", make_zip(("x.jpg", jpeg())))]
    assert len(entries) == 50
    # Clutter that is dropped without a word, and a folder entry.
    entries += [
        ("__MACOSX/2023/jan/._receipt-0.jpg", b"\x00\x05\x16\x07"),
        (".DS_Store", b"\x00\x00\x00\x01Bud1"),
        ("photos/Thumbs.db", b"\xd0\xcf\x11\xe0"),
        ("empty-folder/", b""),
    ]

    response = upload_zip(asha_client, make_zip(*entries))
    assert response.status_code == 201, response.text
    body = response.json()
    results = body["results"]
    assert len(results) == 50
    assert {r["archive"] for r in results} == {"bills.zip"}
    assert [r["filename"] for r in results] == [str(name) for name, _ in entries[:50]]
    assert [r["status"] for r in results] == ["stored"] * 40 + ["rejected"] * 10
    reasons = [r["reason"] for r in results[40:]]
    assert reasons == [service.UNSUPPORTED_TYPE] * 9 + [archive.NESTED]

    # One batch, 40 documents, each queued once; the ZIP itself isn't stored.
    assert count(owner_engine, "batches") == 1
    assert count(owner_engine, "documents") == 40
    assert len(queued_pipeline) == 40
    assert len(stored_files()) == 40

    detail = asha_client.get(f"/batches/{body['batch_id']}").json()
    assert detail["total"] == 40
    assert detail["skipped"] == [
        {"filename": f"bills.zip/{r['filename']}", "reason": r["reason"]} for r in results[40:]
    ]
    names = {d["original_filename"] for d in detail["documents"]}
    assert "receipt-0.jpg" in names and "invoice-14.pdf" in names


def test_an_entry_keeps_its_bytes(asha_client: TestClient) -> None:
    content = jpeg()
    response = upload_zip(asha_client, make_zip(("a/b/photo.jpg", content)))
    result = response.json()["results"][0]
    assert result["status"] == "stored"
    assert asha_client.get(f"/documents/{result['document_id']}/file").content == content


def test_a_zip_with_files_alongside_goes_into_one_batch(
    asha_client: TestClient, owner_engine: Engine
) -> None:
    zipped = make_zip(("a.jpg", jpeg()), ("b.pdf", pdf()))
    response = post(asha_client, files(("loose.png", png()), ("bills.zip", zipped)))
    assert response.status_code == 201
    results = response.json()["results"]
    assert [(r["filename"], r["archive"]) for r in results] == [
        ("loose.png", None),
        ("a.jpg", "bills.zip"),
        ("b.pdf", "bills.zip"),
    ]
    assert count(owner_engine, "batches") == 1


def test_a_zip_into_an_existing_batch(asha_client: TestClient, owner_engine: Engine) -> None:
    batch_id = post(asha_client, files(("a.jpg", jpeg()))).json()["batch_id"]
    response = upload_zip(asha_client, make_zip(("b.jpg", jpeg())), batch_id=batch_id)
    assert response.json()["batch_id"] == batch_id
    assert count(owner_engine, "batches") == 1


def test_skipped_files_are_noted_on_a_batch_even_when_nothing_was_stored(
    asha_client: TestClient,
) -> None:
    batch_id = post(asha_client, files(("a.jpg", jpeg()))).json()["batch_id"]
    response = upload_zip(asha_client, make_zip(("notes.txt", b"hi")), batch_id=batch_id)
    assert response.status_code == 422
    skipped = asha_client.get(f"/batches/{batch_id}").json()["skipped"]
    assert skipped == [{"filename": "bills.zip/notes.txt", "reason": service.UNSUPPORTED_TYPE}]


def test_a_duplicate_inside_a_zip(asha_client: TestClient) -> None:
    same = jpeg()
    results = upload_zip(asha_client, make_zip(("a.jpg", same), ("copy/a.jpg", same))).json()
    assert [r["status"] for r in results["results"]] == ["stored", "duplicate"]


def test_an_office_document_is_not_opened_as_a_zip(
    asha_client: TestClient, owner_engine: Engine
) -> None:
    docx = make_zip(("[Content_Types].xml", b"<Types/>"), ("word/media/image1.png", png()))
    response = post(asha_client, files(("report.docx", docx)))
    assert response.status_code == 422
    assert response.json()["results"] == [
        {
            "filename": "report.docx",
            "status": "rejected",
            "document_id": None,
            "duplicate_of": None,
            "reason": service.UNSUPPORTED_TYPE,
            "archive": None,
        }
    ]
    assert count(owner_engine, "documents") == 0


def test_a_damaged_entry_is_skipped(asha_client: TestClient) -> None:
    good, bad = jpeg(), jpeg()
    data = bytearray(make_zip(("good.jpg", good), ("bad.jpg", bad), compression=zipfile.ZIP_STORED))
    at = data.rindex(bad[-8:])
    data[at] ^= 0xFF  # flips a byte of the stored entry, so its CRC no longer matches
    results = upload_zip(asha_client, bytes(data)).json()["results"]
    assert [(r["status"], r["reason"]) for r in results] == [
        ("stored", None),
        ("rejected", archive.UNREADABLE_ENTRY),
    ]
    assert len(stored_files()) == 1


# --- ZIP slip ---


@pytest.mark.parametrize(
    "evil",
    [
        "../evil.jpg",
        "bills/../../evil.jpg",
        "..\\..\\evil.jpg",
        "/etc/evil.jpg",
        "C:/Windows/evil.jpg",
        symlink("link.jpg"),
        "__MACOSX/../../evil.jpg",
    ],
)
def test_a_zip_with_an_unsafe_path_is_refused_whole(
    asha_client: TestClient, owner_engine: Engine, evil: str | zipfile.ZipInfo
) -> None:
    data = make_zip(("fine.jpg", jpeg()), (evil, jpeg()))
    response = upload_zip(asha_client, data)
    assert response.status_code == 422
    assert response.json()["results"] == [
        {
            "filename": "bills.zip",
            "status": "rejected",
            "document_id": None,
            "duplicate_of": None,
            "reason": archive.UNSAFE_PATHS,
            "archive": None,
        }
    ]
    assert count(owner_engine, "documents") == 0
    assert count(owner_engine, "batches") == 0
    assert stored_files() == set()


def test_zip_slip_names_are_seen_as_unsafe() -> None:
    def info(name: str) -> zipfile.ZipInfo:
        return zipfile.ZipInfo(name)

    assert archive._is_unsafe(info("../a"))
    assert archive._is_unsafe(info("a/../../b"))
    assert archive._is_unsafe(info("D:\\b"))
    assert not archive._is_unsafe(info("a/b..c/d.jpg"))
    assert not archive._is_unsafe(info("./a/b.jpg"))


# --- Limits ---


def test_too_many_files(asha_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive, "MAX_ENTRIES", 3)
    data = make_zip(*[(f"{i}.jpg", jpeg()) for i in range(4)])
    result = upload_zip(asha_client, data).json()["results"]
    assert [r["reason"] for r in result] == [archive.TOO_MANY_ENTRIES]


def test_clutter_doesnt_count_towards_the_file_limit(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "MAX_ENTRIES", 2)
    data = make_zip(("a.jpg", jpeg()), ("b.jpg", jpeg()), (".DS_Store", b"x"), ("c/", b""))
    assert upload_zip(asha_client, data).status_code == 201


def test_too_big_unpacked(asha_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(archive, "MAX_TOTAL_BYTES", 300)
    data = make_zip(("a.jpg", jpeg() + b"x" * 200), ("b.jpg", jpeg() + b"y" * 200))
    result = upload_zip(asha_client, data).json()["results"]
    assert [r["reason"] for r in result] == [archive.TOO_BIG_UNPACKED]
    assert stored_files() == set()


def test_a_zip_bomb_is_refused(asha_client: TestClient, owner_engine: Engine) -> None:
    # 5 MB of zeros packs to a few KB: far past the 100:1 limit.
    data = make_zip(("bill.jpg", jpeg()), ("bomb.jpg", b"\xff\xd8\xff" + bytes(5 * 1024 * 1024)))
    assert len(data) < 50 * 1024
    result = upload_zip(asha_client, data).json()["results"]
    assert [r["reason"] for r in result] == [archive.SUSPICIOUS_RATIO]
    assert count(owner_engine, "documents") == 0


def test_small_entries_may_compress_well(asha_client: TestClient) -> None:
    data = make_zip(("blank.jpg", b"\xff\xd8\xff" + bytes(200 * 1024)))
    assert upload_zip(asha_client, data).status_code == 201


def test_an_entry_over_the_file_size_limit_is_skipped(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_FILE_BYTES", 200)
    data = make_zip(("small.jpg", jpeg()), ("big.jpg", jpeg() + uuid.uuid4().bytes * 20))
    results = upload_zip(asha_client, data).json()["results"]
    assert [r["reason"] for r in results] == [None, service.TOO_LARGE]


def test_a_zip_over_the_archive_size_limit(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", 100)
    data = make_zip(("a.jpg", jpeg()), ("b.jpg", jpeg()))
    assert upload_zip(asha_client, data).json()["results"][0]["reason"] == (
        archive.ARCHIVE_TOO_LARGE
    )


def test_a_password_protected_zip(asha_client: TestClient) -> None:
    data = bytearray(make_zip(("a.jpg", jpeg())))
    # Set the "encrypted" flag on the entry, in its local and central headers.
    for header in (b"PK\x03\x04", b"PK\x01\x02"):
        at = data.index(header) + (6 if header == b"PK\x03\x04" else 8)
        data[at] |= 0x1
    result = upload_zip(asha_client, bytes(data)).json()["results"]
    assert [r["reason"] for r in result] == [archive.ENCRYPTED]


def test_an_empty_zip(asha_client: TestClient) -> None:
    data = make_zip(("__MACOSX/._x", b"x"), ("folder/", b""))
    result = upload_zip(asha_client, data).json()["results"]
    assert [r["reason"] for r in result] == [archive.EMPTY]


def test_a_zip_counts_as_one_file_of_a_request(
    asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "MAX_FILES", 1)
    data = make_zip(*[(f"{i}.jpg", jpeg()) for i in range(5)])
    assert upload_zip(asha_client, data).status_code == 201


def test_a_zip_cant_be_a_page_of_a_combined_document(asha_client: TestClient) -> None:
    response = post(
        asha_client, files(("a.jpg", jpeg()), ("b.zip", make_zip(("c.jpg", jpeg())))), combine=True
    )
    assert response.status_code == 422
    assert response.json()["results"][1]["reason"] == service.UNSUPPORTED_TYPE

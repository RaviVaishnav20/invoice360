"""Upload tokens for the iOS Shortcut: making, listing, revoking, uploading with one, and
isolation (S-16.4)."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE, APP_USER_ROLE
from app.db import user_session
from app.main import app
from app.models import Batch, Document, UploadToken, User, UserRole, UserStatus
from app.upload_tokens.service import MAX_TOKENS, hash_token
from tests.helpers import PASSWORD, make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_documents import files, jpeg, pdf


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


@pytest.fixture
def shortcut() -> Iterator[TestClient]:
    """A client with no session, as the Shortcut is."""
    with TestClient(app) as client:
        yield client


def make_token(client: TestClient, label: str = "iPhone") -> dict[str, str]:
    response = client.post("/upload-tokens", json={"label": label})
    assert response.status_code == 201, response.text
    body: dict[str, str] = response.json()
    return body


def upload(client: TestClient, token: str | None, *items: tuple[str, bytes]) -> Response:
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return client.post("/upload-token/documents", files=files(*items), headers=headers)


def documents_of(user_id: uuid.UUID) -> list[Document]:
    with user_session(user_id) as session:
        return list(session.scalars(select(Document)))


# --- Row-level security ---


def _make_token(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = UploadToken(user_id=user_id, label="x", token_hash=uuid.uuid4().hex * 2)
    db.add(row)
    db.flush()
    return row.id


def test_upload_tokens_are_isolated(clean_state: None) -> None:
    assert_isolated("upload_tokens", _make_token)


def test_the_owner_lookup_returns_only_an_id(owner_engine: Engine, asha: User) -> None:
    with user_session(asha.id) as session:
        session.add(UploadToken(user_id=asha.id, label="x", token_hash=hash_token("i360_t")))
        session.commit()
    with owner_engine.connect() as conn:
        found = conn.execute(text("SELECT upload_token_owner(:h)"), {"h": hash_token("i360_t")})
        assert found.all() == [(asha.id,)]
        assert conn.scalar(text("SELECT upload_token_owner('nope')")) is None
        for role, allowed in ((APP_USER_ROLE, True), (APP_ADMIN_ROLE, False), ("public", False)):
            can = conn.scalar(
                text("SELECT has_function_privilege(:r, 'upload_token_owner(text)', 'EXECUTE')"),
                {"r": role},
            )
            assert can is allowed, role


# --- Making, listing, revoking ---


def test_a_token_is_shown_once_and_only_its_hash_is_stored(
    asha: User, asha_client: TestClient
) -> None:
    made = make_token(asha_client, "  Asha's iPhone ")
    assert made["label"] == "Asha's iPhone"
    assert made["token"].startswith("i360_") and len(made["token"]) > 40
    listed = asha_client.get("/upload-tokens").json()
    assert listed == [
        {
            "id": made["id"],
            "label": "Asha's iPhone",
            "created_at": made["created_at"],
            "last_used_at": None,
        }
    ]
    with user_session(asha.id) as session:
        row = session.scalars(select(UploadToken)).one()
        assert row.token_hash == hash_token(made["token"])
        assert made["token"] not in row.token_hash


def test_a_label_is_required(asha_client: TestClient) -> None:
    assert asha_client.post("/upload-tokens", json={"label": "   "}).status_code == 422
    assert asha_client.post("/upload-tokens", json={"label": "x" * 101}).status_code == 422


def test_at_most_ten_tokens(asha_client: TestClient) -> None:
    for n in range(MAX_TOKENS):
        make_token(asha_client, f"t{n}")
    response = asha_client.post("/upload-tokens", json={"label": "one more"})
    assert response.status_code == 409
    assert "Revoke one" in response.json()["detail"]


def test_tokens_need_a_session(shortcut: TestClient) -> None:
    assert shortcut.get("/upload-tokens").status_code == 401
    assert shortcut.post("/upload-tokens", json={"label": "x"}).status_code == 401


def test_users_see_and_revoke_only_their_own_tokens(
    asha_client: TestClient, ben_client: TestClient
) -> None:
    made = make_token(asha_client)
    assert ben_client.get("/upload-tokens").json() == []
    assert ben_client.delete(f"/upload-tokens/{made['id']}").status_code == 404
    assert len(asha_client.get("/upload-tokens").json()) == 1


# --- Uploading with a token ---


def test_a_token_uploads_a_screenshot(
    asha: User, asha_client: TestClient, shortcut: TestClient
) -> None:
    token = make_token(asha_client)["token"]
    response = upload(shortcut, token, ("IMG_0001.PNG", jpeg()))
    assert response.status_code == 201, response.text
    result = response.json()["results"][0]
    assert result["status"] == "stored"
    (document,) = documents_of(asha.id)
    assert str(document.id) == result["document_id"]
    assert document.source_channel == "shortcut"
    with user_session(asha.id) as session:
        assert session.scalars(select(Batch.source_channel)).all() == ["shortcut"]
    assert asha_client.get("/upload-tokens").json()[0]["last_used_at"] is not None


def test_a_token_uploads_to_its_owner_only(
    asha: User, ben: User, ben_client: TestClient, shortcut: TestClient
) -> None:
    token = make_token(ben_client)["token"]
    assert upload(shortcut, token, ("bill.pdf", pdf())).status_code == 201
    assert len(documents_of(ben.id)) == 1
    assert documents_of(asha.id) == []


@pytest.mark.parametrize(
    "header",
    [
        None,
        "Bearer",
        "Bearer i360_not-a-real-token",
        "Bearer something-else",
        "Basic dXNlcjpwYXNz",
    ],
)
def test_no_or_a_wrong_token_is_refused(
    asha: User, shortcut: TestClient, header: str | None
) -> None:
    headers = {"Authorization": header} if header is not None else {}
    response = shortcut.post(
        "/upload-token/documents", files=files(("a.jpg", jpeg())), headers=headers
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert documents_of(asha.id) == []


def test_a_session_cookie_is_not_a_token(asha: User, asha_client: TestClient) -> None:
    response = asha_client.post("/upload-token/documents", files=files(("a.jpg", jpeg())))
    assert response.status_code == 401
    assert documents_of(asha.id) == []


def test_a_revoked_token_stops_working(
    asha: User, asha_client: TestClient, shortcut: TestClient
) -> None:
    made = make_token(asha_client)
    assert upload(shortcut, made["token"], ("a.jpg", jpeg())).status_code == 201
    assert asha_client.delete(f"/upload-tokens/{made['id']}").status_code == 204
    assert asha_client.get("/upload-tokens").json() == []
    assert upload(shortcut, made["token"], ("b.jpg", jpeg())).status_code == 401
    assert len(documents_of(asha.id)) == 1
    assert asha_client.delete(f"/upload-tokens/{made['id']}").status_code == 404


def test_revoking_one_token_leaves_the_others(
    asha_client: TestClient, shortcut: TestClient
) -> None:
    first = make_token(asha_client, "old phone")
    second = make_token(asha_client, "new phone")
    asha_client.delete(f"/upload-tokens/{first['id']}")
    assert upload(shortcut, second["token"], ("a.jpg", jpeg())).status_code == 201


def test_a_disabled_users_token_stops_working(
    db: Session, asha: User, asha_client: TestClient, shortcut: TestClient
) -> None:
    token = make_token(asha_client)["token"]
    db.get(User, asha.id).status = UserStatus.DISABLED  # type: ignore[union-attr]
    db.commit()
    assert upload(shortcut, token, ("a.jpg", jpeg())).status_code == 401
    assert documents_of(asha.id) == []


def test_an_unsupported_file_is_rejected(asha_client: TestClient, shortcut: TestClient) -> None:
    token = make_token(asha_client)["token"]
    response = upload(shortcut, token, ("notes.txt", b"hello"))
    assert response.status_code == 422
    assert response.json()["results"][0]["status"] == "rejected"


# --- An admin's password reset ---


def test_a_password_reset_revokes_the_users_tokens_only(
    db: Session, asha_client: TestClient, ben_client: TestClient, shortcut: TestClient, asha: User
) -> None:
    make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    first, second = make_token(asha_client)["token"], make_token(asha_client, "iPad")["token"]
    bens = make_token(ben_client)["token"]
    with signed_in("root@example.com") as admin:
        admins = make_token(admin)["token"]
        response = admin.post(
            f"/admin/users/{asha.id}/reset-password", json={"password": "temporary pass 1"}
        )
        assert response.status_code == 200, response.text
        assert len(admin.get("/upload-tokens").json()) == 1  # still the admin's own rows
    for token in (first, second):
        assert upload(shortcut, token, ("a.pdf", pdf())).status_code == 401
    for token in (bens, admins):
        assert upload(shortcut, token, ("a.pdf", pdf())).status_code == 201


def test_changing_your_own_password_keeps_your_tokens(
    asha_client: TestClient, shortcut: TestClient
) -> None:
    token = make_token(asha_client)["token"]
    body = {"current_password": PASSWORD, "new_password": "my own password"}
    assert asha_client.post("/auth/password", json=body).status_code == 200
    assert upload(shortcut, token, ("a.pdf", pdf())).status_code == 201

"""Request rate limits on sign-in, uploads and the token endpoints (S-33.5, architecture §15).

The LLM provider limiter is tested in test_ratelimit.py; these are the HTTP ones."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy.orm import Session
from starlette.requests import Request

from app.config import get_settings
from app.main import app
from app.models import User
from app.ratelimit import TOO_MANY, WINDOW_SECONDS, client_ip
from app.redis_client import get_redis
from tests.helpers import login, make_user, signed_in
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
def limit(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every limit is 2 a minute. List it after the signed-in clients, so their sign-in is
    counted before the limit drops."""
    settings = get_settings()
    for name in ("sign_in_failures", "upload", "tokens", "token_upload"):
        monkeypatch.setattr(settings, f"rate_limit_{name}_per_minute", 2)
    yield


def _assert_limited(response: Response) -> None:
    assert response.status_code == 429, response.text
    assert response.json()["detail"] == TOO_MANY
    retry = int(response.headers["Retry-After"])
    assert 1 <= retry <= WINDOW_SECONDS


def _request(forwarded: str | None, peer: str = "172.18.0.5") -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request({"type": "http", "headers": headers, "client": (peer, 1234)})


# --- Client IP ---


def test_the_client_ip_is_the_last_forwarded_address() -> None:
    # Cloudflare appends the real address to whatever the client sent.
    assert client_ip(_request("6.6.6.6, 203.0.113.9")) == "203.0.113.9"
    assert client_ip(_request("203.0.113.9")) == "203.0.113.9"


def test_without_a_forwarded_address_the_peer_counts() -> None:
    assert client_ip(_request(None)) == "172.18.0.5"
    assert client_ip(_request("")) == "172.18.0.5"


# --- Sign-in ---


def test_failed_sign_ins_are_limited_per_ip(asha: User, limit: None) -> None:
    with TestClient(app) as client:
        assert login(client, asha.email, "wrong").status_code == 401
        assert login(client, asha.email, "wrong").status_code == 401
        _assert_limited(login(client, asha.email))  # even the right password waits


def test_successful_sign_ins_never_use_up_the_limit(asha: User, limit: None) -> None:
    """Everyone in a household signs in from one home address."""
    with TestClient(app) as client:
        for _ in range(5):
            assert login(client, asha.email).status_code == 200


def test_forged_forwarded_addresses_dont_reset_the_limit(asha: User, limit: None) -> None:
    with TestClient(app) as client:
        for forged in ("1.1.1.1", "2.2.2.2", "3.3.3.3"):
            headers = {"X-Forwarded-For": f"{forged}, 203.0.113.9"}
            response = client.post(
                "/auth/login", json={"email": asha.email, "password": "x"}, headers=headers
            )
        _assert_limited(response)


def test_another_address_can_still_sign_in(asha: User, limit: None) -> None:
    with TestClient(app) as client:
        for _ in range(3):
            client.post(
                "/auth/login",
                json={"email": asha.email, "password": "x"},
                headers={"X-Forwarded-For": "203.0.113.9"},
            )
        response = client.post(
            "/auth/login",
            json={"email": asha.email, "password": "x"},
            headers={"X-Forwarded-For": "198.51.100.7"},
        )
        assert response.status_code == 401


def test_the_limit_ends_with_the_window(asha: User, limit: None) -> None:
    with TestClient(app) as client:
        for _ in range(3):
            login(client, asha.email, "wrong")
        for key in get_redis().scan_iter("ratelimit:sign_in:*"):
            get_redis().expire(key, 0)  # the minute is over
        assert login(client, asha.email).status_code == 200


# --- Uploads ---


def test_uploads_are_limited_per_user(
    asha_client: TestClient, ben_client: TestClient, limit: None
) -> None:
    for _ in range(2):
        assert asha_client.post("/documents", files=files(("a.pdf", pdf()))).status_code == 201
    _assert_limited(asha_client.post("/documents", files=files(("a.pdf", pdf()))))
    assert ben_client.post("/documents", files=files(("b.pdf", pdf()))).status_code == 201


def test_sharing_counts_towards_the_upload_limit(asha_client: TestClient, limit: None) -> None:
    for _ in range(2):
        asha_client.post("/documents", files=files(("a.jpg", jpeg())))
    response = asha_client.post("/share", files=files(("a.pdf", pdf())), follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/upload?shared=failed"


def test_signed_out_uploads_are_refused_before_counting(limit: None, clean_state: None) -> None:
    with TestClient(app) as client:
        for _ in range(3):
            assert client.post("/documents", files=files(("a.pdf", pdf()))).status_code == 401


# --- Tokens ---


def test_making_upload_tokens_is_limited(asha_client: TestClient, limit: None) -> None:
    for label in ("one", "two"):
        assert asha_client.post("/upload-tokens", json={"label": label}).status_code == 201
    _assert_limited(asha_client.post("/upload-tokens", json={"label": "three"}))


def test_starting_a_google_connection_is_limited(asha_client: TestClient, limit: None) -> None:
    for _ in range(2):
        assert asha_client.post("/oauth/google/start").status_code != 429
    _assert_limited(asha_client.post("/oauth/google/start"))


def test_shortcut_uploads_are_limited_per_ip(
    asha_client: TestClient, asha: User, limit: None
) -> None:
    token = asha_client.post("/upload-tokens", json={"label": "iPhone"}).json()["token"]
    with TestClient(app) as shortcut:
        headers = {"Authorization": f"Bearer {token}"}
        for _ in range(2):
            response = shortcut.post(
                "/upload-token/documents", files=files(("a.pdf", pdf())), headers=headers
            )
            assert response.status_code == 201, response.text
        _assert_limited(
            shortcut.post("/upload-token/documents", files=files(("a.pdf", pdf())), headers=headers)
        )


def test_guessing_shortcut_tokens_is_limited(limit: None, clean_state: None) -> None:
    with TestClient(app) as shortcut:
        for guess in ("i360_a", "i360_b"):
            response = shortcut.post(
                "/upload-token/documents",
                files=files(("a.pdf", pdf())),
                headers={"Authorization": f"Bearer {guess}"},
            )
            assert response.status_code == 401
        _assert_limited(
            shortcut.post(
                "/upload-token/documents",
                files=files(("a.pdf", pdf())),
                headers={"Authorization": "Bearer i360_c"},
            )
        )

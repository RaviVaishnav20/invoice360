"""Connecting Google accounts: state and PKCE, the token encrypted at rest, isolation and the admin
(S-30.2); token health, reconnect and disconnect (S-30.3). Architecture §8.2, §13, §15. Google is
never called: `FakeGoogle` answers instead."""

import base64
import datetime as dt
import email.message
import hashlib
import io
import json
import logging
import os
import re
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE, get_settings
from app.crypto import decrypt, encrypt
from app.db import get_engine, user_session
from app.documents.service import IncomingFile, upload_documents
from app.google.oauth import (
    AUTH_URL,
    GMAIL_READONLY,
    PROFILE_URL,
    REVOKE_URL,
    TOKEN_URL,
    GoogleError,
    PendingStore,
    UrllibHttp,
    code_challenge,
    new_code_verifier,
)
from app.google.router import (
    CALLBACK_PATH,
    NOT_CONFIGURED,
    REVOKE_FAILED,
    HideCallbackQuery,
    get_google_http,
    hide_callback_query_in_access_log,
)
from app.google.service import check_all
from app.google.tasks import TASK_NAME
from app.main import app
from app.models import ConnectedAccount, Document, Notification, User, UserRole
from app.redis_client import get_redis
from app.storage import get_storage
from app.worker import celery_app
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated

CLIENT_ID = "1234-test.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-test-secret"  # noqa: S105 - a test value
REDIRECT_URI = "https://invoices.example.com/api/oauth/google/callback"
# The tokens Google hands out in these tests; the refresh token must never show up anywhere.
REFRESH = "1//refresh-Zq7kPw3x"
ACCESS = "ya29.access-Mn4rTb8v"


class FakeGoogle:
    """Google's token endpoint and Gmail profile, recording what was sent."""

    def __init__(self) -> None:
        self.email = "Asha.Gmail@gmail.com"
        self.token_answer: dict[str, Any] = {
            "access_token": ACCESS,
            "refresh_token": REFRESH,
            "scope": GMAIL_READONLY,
            "token_type": "Bearer",
            "expires_in": 3599,
        }
        self.forms: list[dict[str, str]] = []  # sign-ins: authorization codes exchanged
        self.refreshes: list[dict[str, str]] = []  # refresh tokens used
        self.revoked: list[str] = []
        self.bearers: list[str] = []
        self.profile_error: GoogleError | None = None
        self.refresh_error: GoogleError | None = None
        self.revoke_error: GoogleError | None = None

    def post_form(self, url: str, form: dict[str, str]) -> dict[str, Any]:
        if url == REVOKE_URL:
            if self.revoke_error is not None:
                raise self.revoke_error
            self.revoked.append(form["token"])
            return {}
        assert url == TOKEN_URL
        if form["grant_type"] == "refresh_token":
            self.refreshes.append(form)
            if self.refresh_error is not None:
                raise self.refresh_error
            return {"access_token": ACCESS, "expires_in": 3599, "token_type": "Bearer"}
        self.forms.append(form)
        return self.token_answer

    def get_json(self, url: str, bearer: str, max_bytes: int = 0) -> dict[str, Any]:
        assert url == PROFILE_URL
        self.bearers.append(bearer)
        if self.profile_error is not None:
            raise self.profile_error
        return {"emailAddress": self.email, "messagesTotal": 10}


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGoogle]:
    monkeypatch.setenv("GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", REDIRECT_URI)
    get_settings.cache_clear()
    fake = FakeGoogle()
    app.dependency_overrides[get_google_http] = lambda: fake
    try:
        yield fake
    finally:
        app.dependency_overrides.pop(get_google_http, None)
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as client:
        yield client


@pytest.fixture
def admin_client(admin: User) -> Iterator[TestClient]:
    with signed_in(admin.email) as client:
        yield client


def start(client: TestClient) -> dict[str, str]:
    """Start a sign-in; the Google address's query, one value per name."""
    response = client.post("/oauth/google/start")
    assert response.status_code == 200, response.text
    url = urlsplit(response.json()["url"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == AUTH_URL
    return {name: values[0] for name, values in parse_qs(url.query).items()}


def come_back(client: TestClient, **params: str) -> tuple[str, dict[str, str], str]:
    """Google's redirect to the callback: where the browser is sent next, as path, query and
    fragment."""
    response = client.get("/oauth/google/callback", params=params, follow_redirects=False)
    assert response.status_code == 303, response.text
    location = urlsplit(response.headers["location"])
    query = {name: values[0] for name, values in parse_qs(location.query).items()}
    return location.path, query, location.fragment


def connect(client: TestClient) -> dict[str, str]:
    query = start(client)
    path, result, fragment = come_back(client, state=query["state"], code="4/auth-code")
    assert (path, result["google"], fragment) == ("/settings", "connected", "connected-accounts")
    return result


def rows_of(user_id: uuid.UUID) -> list[ConnectedAccount]:
    with user_session(user_id) as db:
        return list(db.scalars(select(ConnectedAccount)))


# --- The sign-in address: state, PKCE, offline access, one scope ---


def test_start_asks_for_gmail_read_only_offline_with_pkce(
    google: FakeGoogle, asha_client: TestClient
) -> None:
    query = start(asha_client)
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == REDIRECT_URI
    assert query["response_type"] == "code"
    assert query["scope"] == GMAIL_READONLY
    assert query["access_type"] == "offline"
    assert "consent" in query["prompt"].split()
    assert query["code_challenge_method"] == "S256"
    assert len(query["state"]) >= 32
    assert len(query["code_challenge"]) == 43  # base64url of a SHA-256, no padding
    assert CLIENT_SECRET not in str(query)


def test_each_start_has_its_own_state(google: FakeGoogle, asha_client: TestClient) -> None:
    first, second = start(asha_client), start(asha_client)
    assert first["state"] != second["state"]
    assert first["code_challenge"] != second["code_challenge"]


def test_code_challenge_is_s256_base64url_without_padding() -> None:
    verifier = new_code_verifier()
    assert 43 <= len(verifier) <= 128  # RFC 7636, section 4.1
    assert re.fullmatch(r"[A-Za-z0-9_-]+", verifier)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    assert code_challenge(verifier) == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert "=" not in code_challenge(verifier)


def test_the_code_is_exchanged_with_the_matching_verifier(
    google: FakeGoogle, asha_client: TestClient
) -> None:
    query = start(asha_client)
    come_back(asha_client, state=query["state"], code="4/auth-code")
    [form] = google.forms
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "4/auth-code"
    assert form["redirect_uri"] == REDIRECT_URI
    assert form["client_id"] == CLIENT_ID and form["client_secret"] == CLIENT_SECRET
    assert code_challenge(form["code_verifier"]) == query["code_challenge"]
    assert google.bearers == [ACCESS]


def test_start_without_google_settings_is_refused(
    monkeypatch: pytest.MonkeyPatch, asha_client: TestClient
) -> None:
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    get_settings.cache_clear()
    try:
        response = asha_client.post("/oauth/google/start")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert response.status_code == 503
    assert response.json() == {"detail": NOT_CONFIGURED}


def test_start_needs_sign_in(google: FakeGoogle, clean_state: None) -> None:
    assert TestClient(app).post("/oauth/google/start").status_code == 401


# --- The callback: state validation ---


def test_an_unknown_state_is_refused(google: FakeGoogle, asha_client: TestClient) -> None:
    start(asha_client)
    _, result, _ = come_back(asha_client, state="forged-state", code="4/auth-code")
    assert result == {"google": "expired"}
    assert google.forms == []


def test_a_missing_state_is_refused(google: FakeGoogle, asha_client: TestClient) -> None:
    _, result, _ = come_back(asha_client, code="4/auth-code")
    assert result == {"google": "expired"}
    assert google.forms == []


def test_a_state_works_once(google: FakeGoogle, asha: User, asha_client: TestClient) -> None:
    query = start(asha_client)
    come_back(asha_client, state=query["state"], code="4/auth-code")
    _, again, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert again == {"google": "expired"}
    assert len(google.forms) == 1
    assert len(rows_of(asha.id)) == 1


def test_an_expired_state_is_refused(google: FakeGoogle, asha: User, clean_state: None) -> None:
    store = PendingStore(get_redis(), ttl_seconds=1)
    state, _ = store.begin(asha.id)
    assert get_redis().ttl(f"oauth:google:state:{state}") in (0, 1)
    get_redis().delete(f"oauth:google:state:{state}")  # what Redis does when the TTL runs out
    assert store.take(state) is None


def test_a_state_started_by_another_user_is_refused(
    google: FakeGoogle, asha: User, ben: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    # Ben starts, then gets Asha to approve with her Gmail: her Gmail must not land in his account.
    query = start(ben_client)
    _, result, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "wrong_user"}
    assert google.forms == []
    assert rows_of(asha.id) == [] and rows_of(ben.id) == []
    # And the state is gone: Ben can't finish it either.
    _, again, _ = come_back(ben_client, state=query["state"], code="4/auth-code")
    assert again == {"google": "expired"}


def test_a_signed_out_browser_is_refused(google: FakeGoogle, asha_client: TestClient) -> None:
    query = start(asha_client)
    _, result, _ = come_back(TestClient(app), state=query["state"], code="4/auth-code")
    assert result == {"google": "wrong_user"}
    assert google.forms == []


def test_saying_no_at_google(google: FakeGoogle, asha: User, asha_client: TestClient) -> None:
    query = start(asha_client)
    _, result, _ = come_back(asha_client, state=query["state"], error="access_denied")
    assert result == {"google": "denied"}
    assert google.forms == [] and rows_of(asha.id) == []


def test_unticking_gmail_access(google: FakeGoogle, asha: User, asha_client: TestClient) -> None:
    google.token_answer["scope"] = "openid"
    query = start(asha_client)
    _, result, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "scope"}
    assert rows_of(asha.id) == []


def test_no_refresh_token_fails(google: FakeGoogle, asha: User, asha_client: TestClient) -> None:
    del google.token_answer["refresh_token"]
    query = start(asha_client)
    _, result, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "failed"}
    assert rows_of(asha.id) == []


# --- Storing the connection ---


def test_the_refresh_token_is_encrypted_at_rest(
    google: FakeGoogle, asha: User, asha_client: TestClient, owner_engine: Any
) -> None:
    result = connect(asha_client)
    [row] = rows_of(asha.id)
    assert result["account"] == str(row.id)
    assert row.email == "asha.gmail@gmail.com"
    assert row.status == "connected"
    assert row.scopes == GMAIL_READONLY
    assert REFRESH not in row.encrypted_refresh_token
    assert decrypt(row.encrypted_refresh_token) == REFRESH
    assert REFRESH not in repr(row)
    # Nothing in the table holds the token or the access token in the clear.
    with owner_engine.connect() as conn:
        dump = str(conn.execute(text("SELECT * FROM connected_accounts")).all())
    assert REFRESH not in dump and ACCESS not in dump


def test_the_list_shows_no_token(google: FakeGoogle, asha: User, asha_client: TestClient) -> None:
    connect(asha_client)
    response = asha_client.get("/connected-accounts")
    assert response.status_code == 200
    [item] = response.json()
    assert set(item) == {
        "id",
        "provider",
        "email",
        "status",
        "connected_at",
        "last_sync_at",
        "sync_status",
        "sync_error",
    }
    assert item["email"] == "asha.gmail@gmail.com"
    assert item["status"] == "connected" and item["last_sync_at"] is None
    assert "refresh" not in response.text and REFRESH not in response.text


def test_more_than_one_gmail_account(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    connect(asha_client)
    google.email = "asha.work@gmail.com"
    connect(asha_client)
    emails = [item["email"] for item in asha_client.get("/connected-accounts").json()]
    assert sorted(emails) == ["asha.gmail@gmail.com", "asha.work@gmail.com"]


def test_connecting_the_same_address_again_replaces_its_token(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    first = connect(asha_client)
    with user_session(asha.id) as db:
        db.execute(text("UPDATE connected_accounts SET status = 'needs_reconnect'"))
        db.commit()
    google.email = "ASHA.gmail@gmail.com"
    google.token_answer["refresh_token"] = "1//refresh-new"  # noqa: S105 - a test value
    second = connect(asha_client)
    assert second["account"] == first["account"]
    [row] = rows_of(asha.id)
    assert row.status == "connected"
    assert decrypt(row.encrypted_refresh_token) == "1//refresh-new"


def test_nothing_secret_is_logged(
    google: FakeGoogle, asha_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    connect(asha_client)
    google.token_answer = {}  # a broken answer is logged as a failure
    query = start(asha_client)
    come_back(asha_client, state=query["state"], code="4/auth-code")
    app_lines = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app."))
    assert "Google sign-in failed" in app_lines
    for secret in (REFRESH, ACCESS, CLIENT_SECRET, "4/auth-code", query["state"]):
        assert secret not in app_lines


def test_the_access_log_hides_the_callback_query() -> None:
    def access_line(path: str) -> str:
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("1.2.3.4:5", "GET", path, "1.1", 303),
            None,
        )
        assert HideCallbackQuery().filter(record)
        return record.getMessage()

    line = access_line(f"{CALLBACK_PATH}?state=s3cr3t&code=4%2Fauth-code")
    assert line == f'1.2.3.4:5 - "GET {CALLBACK_PATH} HTTP/1.1" 303'
    assert access_line("/auth/me?x=1") == '1.2.3.4:5 - "GET /auth/me?x=1 HTTP/1.1" 303'
    hide_callback_query_in_access_log()
    hide_callback_query_in_access_log()
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, HideCallbackQuery) for f in access.filters) == 1


# --- Isolation and the admin ---


def _make_row(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = ConnectedAccount(
        user_id=user_id,
        provider="google",
        email=f"{user_id}@gmail.com",
        encrypted_refresh_token=encrypt("x"),
        scopes=GMAIL_READONLY,
        status="connected",
    )
    db.add(row)
    db.flush()
    return row.id


def test_connected_accounts_are_isolated(clean_state: None) -> None:
    assert_isolated("connected_accounts", _make_row)


def test_another_users_accounts_are_not_listed(
    google: FakeGoogle, asha_client: TestClient, ben_client: TestClient
) -> None:
    connect(asha_client)
    assert ben_client.get("/connected-accounts").json() == []


def test_app_admin_has_no_access(asha: User) -> None:
    with user_session(asha.id) as session:
        _make_row(session, asha.id)
        session.commit()
    for statement_sql in (
        "SELECT 1 FROM connected_accounts",
        "UPDATE connected_accounts SET status = 'connected'",
        "DELETE FROM connected_accounts",
    ):
        with get_engine().connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(statement_sql))


def test_no_admin_view_reads_connected_accounts(owner_engine: Any) -> None:
    with owner_engine.connect() as conn:
        views = conn.scalars(
            text(
                "SELECT DISTINCT view_name FROM information_schema.view_table_usage "
                "WHERE table_name = 'connected_accounts'"
            )
        ).all()
    assert views == []


def test_an_admin_viewing_as_the_user_is_refused(
    google: FakeGoogle, asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    connect(asha_client)
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    assert admin_client.get("/connected-accounts").status_code == 403
    assert admin_client.post("/oauth/google/start").status_code == 403


def test_googles_return_while_viewing_as_a_user_stores_nothing(
    google: FakeGoogle, admin: User, asha: User, admin_client: TestClient
) -> None:
    # The admin starts a sign-in of their own, then views as Asha before Google sends them back.
    query = start(admin_client)
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    _, result, _ = come_back(admin_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "wrong_user"}
    assert google.forms == []
    assert rows_of(admin.id) == [] and rows_of(asha.id) == []


# --- Google's error answers ---

# Gmail's answer when the Gmail API is off in the Cloud project (its shape; the text is Google's).
GMAIL_OFF = {
    "error": {
        "code": 403,
        "message": f"Gmail API has not been used in project 123 before or it is disabled. {ACCESS}",
        "errors": [{"message": "...", "domain": "usageLimits", "reason": "accessNotConfigured"}],
        "status": "PERMISSION_DENIED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "SERVICE_DISABLED",
                "domain": "googleapis.com",
            }
        ],
    }
}


def _answering(monkeypatch: pytest.MonkeyPatch, status: int, body: dict[str, Any]) -> None:
    def urlopen(request: urllib.request.Request, timeout: float) -> Any:
        raise urllib.error.HTTPError(
            request.full_url,
            status,
            "error",
            email.message.Message(),
            io.BytesIO(json.dumps(body).encode()),
        )

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)


def test_gmails_reasons_are_read_but_not_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    _answering(monkeypatch, 403, GMAIL_OFF)
    with pytest.raises(GoogleError) as caught:
        UrllibHttp().get_json(PROFILE_URL, ACCESS)
    assert caught.value.reasons == {"SERVICE_DISABLED", "accessNotConfigured"}
    assert str(caught.value) == (
        "Google answered HTTP 403: PERMISSION_DENIED, SERVICE_DISABLED, accessNotConfigured"
    )
    assert ACCESS not in str(caught.value) and "project 123" not in str(caught.value)


def test_oauth_errors_keep_their_code(monkeypatch: pytest.MonkeyPatch) -> None:
    _answering(monkeypatch, 400, {"error": "invalid_grant", "error_description": "Bad Request"})
    with pytest.raises(GoogleError, match=r"^Google answered HTTP 400: invalid_grant$") as caught:
        UrllibHttp().post_form(TOKEN_URL, {"code": "x"})
    assert caught.value.reasons == frozenset()


def test_gmail_api_off_is_explained(
    google: FakeGoogle, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answering(monkeypatch, 403, GMAIL_OFF)
    google.profile_error = _raised(lambda: UrllibHttp().get_json(PROFILE_URL, ACCESS))
    query = start(asha_client)
    _, result, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "gmail_api_off"}
    assert rows_of(asha.id) == []


def test_another_permission_error_is_a_plain_failure(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    google.profile_error = GoogleError("Google answered HTTP 403: PERMISSION_DENIED")
    query = start(asha_client)
    _, result, _ = come_back(asha_client, state=query["state"], code="4/auth-code")
    assert result == {"google": "failed"}


def _raised(call: Any) -> GoogleError:
    try:
        call()
    except GoogleError as exc:
        return exc
    raise AssertionError("no GoogleError")


# --- Token health (S-30.3) ---

INVALID_GRANT_ERROR = GoogleError("Google answered HTTP 400: invalid_grant", code="invalid_grant")
UNREACHABLE = GoogleError("Google could not be reached: URLError")


def notifications_of(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Notification).where(Notification.user_id == user_id)))


def test_a_working_token_changes_nothing(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    connect(asha_client)
    out = check_all(google)
    assert (out.checked, out.needs_reconnect, out.failed) == (1, 0, 0)
    [form] = google.refreshes
    assert form["refresh_token"] == REFRESH
    assert form["client_id"] == CLIENT_ID and form["client_secret"] == CLIENT_SECRET
    assert [row.status for row in rows_of(asha.id)] == ["connected"]
    assert notifications_of(asha.id) == []


def test_invalid_grant_needs_reconnect_with_one_notification(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    connect(asha_client)
    google.refresh_error = INVALID_GRANT_ERROR
    assert check_all(google).needs_reconnect == 1
    [row] = rows_of(asha.id)
    assert row.status == "needs_reconnect"
    [note] = notifications_of(asha.id)
    assert note.type == "gmail_reconnect"
    assert note.title == "Reconnect Gmail"
    assert note.body is not None and "asha.gmail@gmail.com" in note.body
    assert note.link == "/settings#connected-accounts"
    assert REFRESH not in (note.body or "")
    # The next hours skip it: no second refresh, no second notification.
    assert check_all(google).checked == 0
    assert len(google.refreshes) == 1
    assert len(notifications_of(asha.id)) == 1
    item = asha_client.get("/connected-accounts").json()[0]
    assert item["status"] == "needs_reconnect"


def test_invalid_grant_from_googles_real_answer(
    google: FakeGoogle, asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    connect(asha_client)
    _answering(monkeypatch, 400, {"error": "invalid_grant", "error_description": "Token expired"})
    google.refresh_error = _raised(lambda: UrllibHttp().post_form(TOKEN_URL, {}))
    assert google.refresh_error.code == "invalid_grant"
    check_all(google)
    assert [row.status for row in rows_of(asha.id)] == ["needs_reconnect"]


def test_google_unreachable_is_not_a_reconnect(
    google: FakeGoogle, asha: User, asha_client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    connect(asha_client)
    google.refresh_error = UNREACHABLE
    out = check_all(google)
    assert (out.checked, out.needs_reconnect, out.failed) == (1, 0, 1)
    assert [row.status for row in rows_of(asha.id)] == ["connected"]
    assert notifications_of(asha.id) == []
    assert REFRESH not in caplog.text and ACCESS not in caplog.text


def test_one_users_refused_token_does_not_touch_another(
    google: FakeGoogle, asha: User, ben: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    connect(asha_client)
    google.email = "ben@gmail.com"
    google.token_answer["refresh_token"] = "1//refresh-ben"  # noqa: S105 - a test value

    connect(ben_client)

    def post_form(url: str, form: dict[str, str]) -> dict[str, Any]:
        if form.get("refresh_token") == REFRESH:
            raise INVALID_GRANT_ERROR
        return FakeGoogle.post_form(google, url, form)

    google.post_form = post_form  # type: ignore[method-assign]
    assert check_all(google).needs_reconnect == 1
    assert [row.status for row in rows_of(asha.id)] == ["needs_reconnect"]
    assert [row.status for row in rows_of(ben.id)] == ["connected"]
    assert notifications_of(ben.id) == []


def test_the_check_is_skipped_without_google_settings(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    with user_session(asha.id) as db:
        _make_row(db, asha.id)
        db.commit()
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    get_settings.cache_clear()
    try:
        assert check_all(FakeGoogle()).checked == 0
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_the_check_runs_hourly_on_the_maintenance_queue() -> None:
    entry = celery_app.conf.beat_schedule["check-google-tokens"]
    assert entry["task"] == TASK_NAME == "google.check_tokens"
    assert entry["options"] == {"queue": "maintenance"}
    assert entry["schedule"].minute == {37} and len(entry["schedule"].hour) == 24
    assert TASK_NAME in celery_app.tasks


# --- Reconnecting (S-30.3) ---


def test_reconnect_preselects_the_account_and_keeps_the_sync_position(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    first = connect(asha_client)
    synced = dt.datetime(2026, 12, 20, 8, 0, tzinfo=dt.UTC)
    with user_session(asha.id) as db:
        db.execute(text("UPDATE connected_accounts SET last_sync_at = :at"), {"at": synced})
        db.commit()
    google.refresh_error = INVALID_GRANT_ERROR
    check_all(google)

    response = asha_client.post("/oauth/google/start", params={"account": first["account"]})
    assert response.status_code == 200, response.text
    query = parse_qs(urlsplit(response.json()["url"]).query)
    assert query["login_hint"] == ["asha.gmail@gmail.com"]
    google.token_answer["refresh_token"] = "1//refresh-again"  # noqa: S105 - a test value
    _, result, _ = come_back(asha_client, state=query["state"][0], code="4/auth-code")
    assert result == {"google": "connected", "account": first["account"]}

    [row] = rows_of(asha.id)
    assert row.status == "connected"
    assert row.last_sync_at == synced
    assert decrypt(row.encrypted_refresh_token) == "1//refresh-again"
    google.refresh_error = None
    assert check_all(google).checked == 1


def test_a_plain_start_has_no_login_hint(google: FakeGoogle, asha_client: TestClient) -> None:
    assert "login_hint" not in start(asha_client)


def test_reconnecting_another_users_account_is_refused(
    google: FakeGoogle, asha_client: TestClient, ben_client: TestClient
) -> None:
    result = connect(asha_client)
    response = ben_client.post("/oauth/google/start", params={"account": result["account"]})
    assert response.status_code == 404


# --- Disconnecting (S-30.3) ---


def gmail_document(user_id: uuid.UUID, account_id: str | None) -> uuid.UUID:
    """An uploaded document marked as imported from the Gmail account (S-32.1 will do this)."""
    with user_session(user_id) as db:
        incoming = IncomingFile("bill.jpg", io.BytesIO(JPEG + os.urandom(64)))
        out = upload_documents(db, get_storage(), user_id, [incoming])
        document_id = out.results[0].document_id
        assert document_id is not None
        db.execute(
            text("UPDATE documents SET connected_account_id = :a WHERE id = :d"),
            {"a": account_id, "d": document_id},
        )
        db.commit()
        return document_id


def documents_of(user_id: uuid.UUID) -> dict[uuid.UUID, uuid.UUID | None]:
    with user_session(user_id) as db:
        rows = db.execute(select(Document.id, Document.connected_account_id))
        return {document_id: account_id for document_id, account_id in rows}


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00"


def test_disconnect_revokes_and_deletes_the_token_keeping_documents(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    imported = gmail_document(asha.id, account)
    uploaded = gmail_document(asha.id, None)
    response = asha_client.delete(f"/connected-accounts/{account}", params={"documents": "keep"})
    assert response.status_code == 204, response.text
    assert google.revoked == [REFRESH]
    assert rows_of(asha.id) == []
    assert documents_of(asha.id) == {imported: None, uploaded: None}
    assert asha_client.get(f"/documents/{imported}").status_code == 200


def test_disconnect_can_delete_the_imported_documents(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    google.email = "asha.work@gmail.com"
    other = connect(asha_client)["account"]
    imported = gmail_document(asha.id, account)
    from_other = gmail_document(asha.id, other)
    uploaded = gmail_document(asha.id, None)
    response = asha_client.delete(f"/connected-accounts/{account}", params={"documents": "delete"})
    assert response.status_code == 204, response.text
    assert documents_of(asha.id) == {from_other: uuid.UUID(other), uploaded: None}
    assert asha_client.get(f"/documents/{imported}").status_code == 404
    assert [str(row.id) for row in rows_of(asha.id)] == [other]


def test_disconnect_needs_a_documents_choice(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    assert asha_client.delete(f"/connected-accounts/{account}").status_code == 422
    bad = asha_client.delete(f"/connected-accounts/{account}", params={"documents": "maybe"})
    assert bad.status_code == 422
    assert google.revoked == [] and len(rows_of(asha.id)) == 1


def test_a_token_google_already_dropped_still_disconnects(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    google.revoke_error = GoogleError(
        "Google answered HTTP 400: invalid_token", code="invalid_token"
    )
    response = asha_client.delete(f"/connected-accounts/{account}", params={"documents": "keep"})
    assert response.status_code == 204
    assert rows_of(asha.id) == []


def test_google_unreachable_on_disconnect_changes_nothing(
    google: FakeGoogle, asha: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    imported = gmail_document(asha.id, account)
    google.revoke_error = UNREACHABLE
    response = asha_client.delete(f"/connected-accounts/{account}", params={"documents": "delete"})
    assert response.status_code == 502
    assert response.json() == {"detail": REVOKE_FAILED}
    assert len(rows_of(asha.id)) == 1
    assert imported in documents_of(asha.id)


def test_disconnecting_another_users_account_is_refused(
    google: FakeGoogle, asha: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    response = ben_client.delete(f"/connected-accounts/{account}", params={"documents": "delete"})
    assert response.status_code == 404
    assert google.revoked == [] and len(rows_of(asha.id)) == 1


def test_a_document_cannot_point_to_another_users_account(
    google: FakeGoogle, asha: User, ben: User, asha_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    with pytest.raises(IntegrityError):
        gmail_document(ben.id, account)


def test_an_admin_viewing_as_the_user_cannot_disconnect(
    google: FakeGoogle, asha: User, asha_client: TestClient, admin_client: TestClient
) -> None:
    account = connect(asha_client)["account"]
    started = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert started.status_code == 200, started.text
    response = admin_client.delete(f"/connected-accounts/{account}", params={"documents": "keep"})
    assert response.status_code == 403
    assert google.revoked == []


def test_revoke_tolerates_googles_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    class Empty(io.BytesIO):
        def __enter__(self) -> "Empty":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Empty(b""))
    assert UrllibHttp().post_form(REVOKE_URL, {"token": "x"}) == {}

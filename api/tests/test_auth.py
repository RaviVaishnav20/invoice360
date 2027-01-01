"""Sign-in API: login, logout, /auth/me, lockout and disabled users (S-2.1)."""

import time
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.auth.router import BAD_CREDENTIALS, LOCKED
from app.auth.sessions import SessionStore
from app.config import get_settings
from app.main import app
from app.models import User, UserRole, UserStatus
from app.redis_client import get_redis

PASSWORD = "correct horse battery"  # noqa: S105 - test value
COOKIE = get_settings().session_cookie_name


@pytest.fixture
def client(clean_state: None) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def make_user(
    db: Session,
    email: str = "asha@example.com",
    status: UserStatus = UserStatus.ACTIVE,
    role: UserRole = UserRole.USER,
) -> User:
    user = User(
        email=email,
        display_name="Asha",
        password_hash=hash_password(PASSWORD),
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    return user


def login(client: TestClient, email: str, password: str = PASSWORD):  # type: ignore[no-untyped-def]
    return client.post("/auth/login", json={"email": email, "password": password})


def test_login_success_sets_cookie_and_me_returns_user(client: TestClient, db: Session) -> None:
    user = make_user(db)

    response = login(client, "  Asha@Example.COM ")

    assert response.status_code == 200
    assert response.json()["email"] == "asha@example.com"
    assert "password_hash" not in response.json()
    set_cookie = response.headers["set-cookie"].lower()
    assert set_cookie.startswith(f"{COOKIE}=")
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "secure" not in set_cookie  # APP_BASE_URL is http in tests

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json() == {
        "id": str(user.id),
        "email": "asha@example.com",
        "display_name": "Asha",
        "role": "user",
        "display_currency": "AED",
        "home_country": None,
        "must_change_password": False,
        "notify_warranty_expiry": True,
        "notify_return_window": True,
        "notify_contract_end": True,
        "notify_missing_invoice": True,
        "notify_card_due": True,
        "view_as": None,
    }


def test_redis_stores_only_a_hash_of_the_token(client: TestClient, db: Session) -> None:
    make_user(db)
    login(client, "asha@example.com")
    token = client.cookies[COOKIE]
    keys = get_redis().keys("session:*")
    assert len(keys) == 1
    assert token not in keys[0]


def test_wrong_password_returns_generic_401(client: TestClient, db: Session) -> None:
    make_user(db)
    response = login(client, "asha@example.com", "wrong password")
    assert response.status_code == 401
    assert response.json() == {"detail": BAD_CREDENTIALS}
    assert "set-cookie" not in response.headers
    assert client.get("/auth/me").status_code == 401


def test_unknown_email_gets_the_same_401(client: TestClient, db: Session) -> None:
    response = login(client, "nobody@example.com")
    assert response.status_code == 401
    assert response.json() == {"detail": BAD_CREDENTIALS}


def test_me_without_cookie_or_with_bad_cookie_is_401(client: TestClient, db: Session) -> None:
    assert client.get("/auth/me").status_code == 401
    client.cookies.set(COOKIE, "made-up-token")
    assert client.get("/auth/me").status_code == 401


def test_sixth_attempt_is_locked_even_with_right_password(client: TestClient, db: Session) -> None:
    make_user(db)
    for _ in range(5):
        assert login(client, "asha@example.com", "wrong").status_code == 401

    response = login(client, "asha@example.com")
    assert response.status_code == 429
    assert response.json() == {"detail": LOCKED}
    assert "set-cookie" not in response.headers

    ttl = get_redis().ttl(next(iter(get_redis().keys("login_failures:*"))))
    assert 0 < ttl <= 15 * 60


def test_lockout_is_per_email_and_counts_case_insensitively(
    client: TestClient, db: Session
) -> None:
    make_user(db)
    make_user(db, email="ben@example.com")
    for email in ["ASHA@example.com", "asha@example.com"] * 3:
        login(client, email, "wrong")
    assert login(client, "asha@example.com").status_code == 429
    assert login(client, "ben@example.com").status_code == 200


def test_success_resets_the_failure_count(client: TestClient, db: Session) -> None:
    make_user(db)
    for _ in range(4):
        login(client, "asha@example.com", "wrong")
    assert login(client, "asha@example.com").status_code == 200
    for _ in range(4):
        login(client, "asha@example.com", "wrong")
    assert login(client, "asha@example.com").status_code == 200


def test_lock_expires(client: TestClient, db: Session) -> None:
    make_user(db)
    for _ in range(5):
        login(client, "asha@example.com", "wrong")
    assert login(client, "asha@example.com").status_code == 429
    for key in get_redis().keys("login_failures:*"):
        get_redis().delete(key)  # what Redis does after 15 minutes
    assert login(client, "asha@example.com").status_code == 200


def login_from(client: TestClient, address: str, password: str = PASSWORD) -> int:
    response = client.post(
        "/auth/login",
        json={"email": "asha@example.com", "password": password},
        headers={"X-Forwarded-For": address},
    )
    return response.status_code


def test_failures_at_one_address_dont_lock_another(client: TestClient, db: Session) -> None:
    make_user(db)
    for _ in range(6):
        login_from(client, "198.51.100.7", "wrong")
    assert login_from(client, "198.51.100.7") == 429
    assert login_from(client, "203.0.113.9") == 200
    assert login_from(client, "198.51.100.7") == 429  # the user's sign-in doesn't free it


def test_guessing_from_many_addresses_locks_the_email(client: TestClient, db: Session) -> None:
    make_user(db)
    allowed = get_settings().login_max_failures_all_ips
    assert allowed == 50
    for n in range(allowed):
        assert login_from(client, f"198.51.100.{n}", "wrong") == 401
        if n == 25:  # a sign-in by the user doesn't start the count over
            assert login_from(client, "203.0.113.9") == 200
    assert login_from(client, "203.0.113.9") == 429


def test_disabled_user_cannot_sign_in(client: TestClient, db: Session) -> None:
    make_user(db, status=UserStatus.DISABLED)
    response = login(client, "asha@example.com")
    assert response.status_code == 403
    assert "set-cookie" not in response.headers
    # A wrong password still gets the generic message, so disabled accounts can't be probed.
    assert login(client, "asha@example.com", "wrong").json() == {"detail": BAD_CREDENTIALS}


def test_disabling_a_user_ends_their_session(client: TestClient, db: Session) -> None:
    user = make_user(db)
    login(client, "asha@example.com")
    user.status = UserStatus.DISABLED
    db.commit()
    assert client.get("/auth/me").status_code == 401
    assert get_redis().keys("session:*") == []


def test_logout_clears_the_session(client: TestClient, db: Session) -> None:
    make_user(db)
    login(client, "asha@example.com")
    token = client.cookies[COOKIE]

    response = client.post("/auth/logout")
    assert response.status_code == 204
    assert f'{COOKIE}=""' in response.headers["set-cookie"]
    assert get_redis().keys("session:*") == []

    # The old token no longer works, even if a client kept it.
    client.cookies.set(COOKIE, token)
    assert client.get("/auth/me").status_code == 401


def test_logout_without_session_is_fine(client: TestClient, db: Session) -> None:
    assert client.post("/auth/logout").status_code == 204


def test_login_replaces_an_existing_session(client: TestClient, db: Session) -> None:
    make_user(db)
    login(client, "asha@example.com")
    first = client.cookies[COOKIE]
    login(client, "asha@example.com")
    assert client.cookies[COOKIE] != first
    assert len(get_redis().keys("session:*")) == 1


def test_cookie_is_secure_over_https(
    client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_user(db)
    monkeypatch.setenv("APP_BASE_URL", "https://invoice360.local")
    get_settings.cache_clear()
    try:
        response = login(client, "asha@example.com")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()
    assert "secure" in response.headers["set-cookie"].lower()


def test_email_is_stored_lower_case_only(db: Session) -> None:
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        make_user(db, email="Mixed@Example.com")


# --- The absolute session limit (S-36.7, REVIEW L1) ---


def stored_session(key: bytes | str) -> str:
    value = get_redis().get(key)
    assert value is not None
    return value.decode() if isinstance(value, bytes) else value


def test_a_session_past_the_limit_is_refused(client: TestClient, db: Session) -> None:
    """However often it is used, a session ends `SESSION_MAX_AGE_SECONDS` after sign-in."""
    make_user(db)
    login(client, "asha@example.com")
    assert client.get("/auth/me").status_code == 200
    [key] = get_redis().keys("session:*")
    user_id, _, started = stored_session(key).partition(":")
    assert int(started) <= time.time()

    # Signed in a moment longer ago than the limit (what the clock would show by then).
    old = int(time.time()) - get_settings().session_max_age_seconds - 1
    get_redis().set(key, f"{user_id}:{old}", keepttl=True)
    assert client.get("/auth/me").status_code == 401
    assert get_redis().keys("session:*") == []


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


DAY = 24 * 60 * 60


def test_use_renews_a_session_but_never_past_its_limit(clean_state: None) -> None:
    clock = Clock()
    store = SessionStore(get_redis(), 7 * DAY, 30 * DAY, clock)
    user_id = uuid.uuid4()
    token = store.create(user_id)
    [key] = get_redis().keys("session:*")
    assert 7 * DAY - 5 <= get_redis().ttl(key) <= 7 * DAY

    for _ in range(4):  # used every 6 days: the idle limit never ends it
        clock.now += 6 * DAY
        assert store.get(token) == user_id
    # Day 24: 6 days left, so the key expires then, not 7 days from now.
    assert 6 * DAY - 5 <= get_redis().ttl(key) <= 6 * DAY
    clock.now += 6 * DAY
    assert store.peek(token) is None and store.get(token) is None
    assert get_redis().keys("session:*") == []


def test_a_session_saved_before_the_limit_gets_one(clean_state: None) -> None:
    clock = Clock()
    store = SessionStore(get_redis(), 7 * DAY, 30 * DAY, clock)
    user_id = uuid.uuid4()
    token = store.create(user_id)
    [key] = get_redis().keys("session:*")
    get_redis().set(key, str(user_id), keepttl=True)  # as stored before S-36.7

    assert store.get(token) == user_id
    assert stored_session(key) == f"{user_id}:{int(clock.now)}"
    clock.now += 30 * DAY
    assert store.get(token) is None

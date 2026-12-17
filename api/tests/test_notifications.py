"""Notifications: row-level security, API and the notify script (S-2.4)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session

from app.db import get_sessionmaker, user_session
from app.main import app
from app.models import Notification, User
from app.notifications.service import NotificationError, check_link, notify
from app.scripts import notify as notify_script
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated


def make_notification(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    notification = Notification(user_id=user_id, title="Isolation check", body="Private")
    db.add(notification)
    db.flush()
    return notification.id


def add(user: User, title: str, *, read: bool = False, link: str | None = None) -> uuid.UUID:
    with user_session(user.id) as db:
        notification = notify(db, user.id, title, link=link)
        if read:
            notification.read_at = datetime.now(UTC)
        db.commit()
        return notification.id


def read_at(user: User, notification_id: uuid.UUID) -> datetime | None:
    with user_session(user.id) as db:
        notification = db.get(Notification, notification_id)
        assert notification is not None
        return notification.read_at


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


# --- Row-level security ---


def test_notifications_are_isolated(clean_state: None) -> None:
    assert_isolated("notifications", make_notification)


def test_deleting_a_user_deletes_their_notifications(asha: User, owner_engine: Engine) -> None:
    add(asha, "Hello")
    with get_sessionmaker()() as db:  # unscoped, as the admin endpoints are
        db.delete(db.get(User, asha.id))
        db.commit()
    with owner_engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM notifications")) == 0


# --- API ---


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/notifications"),
        ("POST", f"/notifications/{uuid.uuid4()}/read"),
        ("POST", "/notifications/read-all"),
    ],
)
def test_signed_out_gets_401(clean_state: None, method: str, path: str) -> None:
    with TestClient(app) as client:
        assert client.request(method, path).status_code == 401


def test_list_is_newest_first_with_unread_count(asha: User, asha_client: TestClient) -> None:
    add(asha, "First", read=True)
    add(asha, "Second", link="/invoices")
    add(asha, "Third")

    body = asha_client.get("/notifications").json()
    assert [n["title"] for n in body["items"]] == ["Third", "Second", "First"]
    assert body["unread_count"] == 2
    assert body["items"][1]["link"] == "/invoices"
    assert body["items"][2]["read_at"] is not None

    limited = asha_client.get("/notifications", params={"limit": 1}).json()
    assert len(limited["items"]) == 1
    assert limited["unread_count"] == 2


def test_mark_read_keeps_the_first_time(asha: User, asha_client: TestClient) -> None:
    first = add(asha, "Hello")
    add(asha, "Other")

    response = asha_client.post(f"/notifications/{first}/read")
    assert response.status_code == 200
    when = response.json()["read_at"]
    assert when is not None
    assert asha_client.post(f"/notifications/{first}/read").json()["read_at"] == when
    assert asha_client.get("/notifications").json()["unread_count"] == 1


def test_mark_all_read(asha: User, asha_client: TestClient) -> None:
    add(asha, "One")
    add(asha, "Two")

    assert asha_client.post("/notifications/read-all").status_code == 204
    body = asha_client.get("/notifications").json()
    assert body["unread_count"] == 0
    assert all(n["read_at"] for n in body["items"])


def test_unknown_notification_is_404(asha_client: TestClient) -> None:
    assert asha_client.post(f"/notifications/{uuid.uuid4()}/read").status_code == 404


def test_api_isolation(
    asha: User, ben: User, asha_client: TestClient, ben_client: TestClient
) -> None:
    mine = add(asha, "Asha's notification")
    add(ben, "Ben's notification")

    # Ben sees only his own; Asha's can't be marked read by him.
    body = ben_client.get("/notifications").json()
    assert [n["title"] for n in body["items"]] == ["Ben's notification"]
    assert body["unread_count"] == 1
    assert ben_client.post(f"/notifications/{mine}/read").status_code == 404
    assert ben_client.post("/notifications/read-all").status_code == 204
    assert read_at(asha, mine) is None

    # Asha still has hers, unread (and the request's scope is what lets her see it).
    body = asha_client.get("/notifications").json()
    assert [n["title"] for n in body["items"]] == ["Asha's notification"]
    assert body["unread_count"] == 1


# --- notify() and the script ---


@pytest.mark.parametrize("link", ["/invoices", "/invoices/123?tab=items#top", "  /upload  "])
def test_in_app_links_are_accepted(link: str) -> None:
    assert check_link(link) == link.strip()


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example",
        "//evil.example",
        "/\\evil.example",
        "javascript:alert(1)",
        "invoices",
        "/a b",
        "/a\nb",
        "/" + "a" * 500,
    ],
)
def test_other_links_are_refused(link: str) -> None:
    with pytest.raises(NotificationError):
        check_link(link)


def test_notify_needs_a_session_scoped_to_that_user(asha: User, ben: User) -> None:
    with get_sessionmaker()() as db, pytest.raises(NotificationError):
        notify(db, asha.id, "Hello")
    with user_session(ben.id) as db, pytest.raises(NotificationError):
        notify(db, asha.id, "Hello")


def test_notify_checks_the_title(asha: User) -> None:
    with user_session(asha.id) as db:
        for title in ("   ", "x" * 201):
            with pytest.raises(NotificationError):
                notify(db, asha.id, title)


def test_notify_script(asha: User, ben: User, capsys: pytest.CaptureFixture[str]) -> None:
    assert notify_script.main(["--email", "ASHA@example.com", "Hello", "--link", "/upload"]) == 0
    assert "Sent a notification to asha@example.com." in capsys.readouterr().out

    with user_session(asha.id) as db:
        mine = db.scalars(select(Notification)).all()
    assert [(n.title, n.link, n.read_at) for n in mine] == [("Hello", "/upload", None)]
    with user_session(ben.id) as db:
        assert db.scalars(select(Notification)).all() == []


def test_notify_script_errors(asha: User, capsys: pytest.CaptureFixture[str]) -> None:
    assert notify_script.main(["--email", "nobody@example.com", "Hello"]) == 1
    assert "no user with email nobody@example.com" in capsys.readouterr().err
    assert notify_script.main(["--email", asha.email, "Hello", "--link", "https://x.y"]) == 1
    assert "in-app path" in capsys.readouterr().err

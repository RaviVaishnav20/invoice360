"""Warranty and return reminders (S-20.3, architecture §11): the daily job sends each reminder
exactly once, inside its window, only for owned items, and only when the user wants it. No AI is
called."""

import datetime as dt
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assets import reminders
from app.assets.reminders import remind_all
from app.db import user_session
from app.models import (
    Asset,
    Document,
    DocumentStatus,
    Invoice,
    LineItem,
    Notification,
    ReminderSent,
    User,
    UserStatus,
    Warranty,
)
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated

TODAY = dt.date(2026, 12, 21)


@pytest.fixture
def user(db: Session) -> User:
    return make_user(db)


def item(
    user_id: uuid.UUID,
    ends_on: dt.date | None = None,
    return_by: dt.date | None = None,
    name: str = "Samsung Galaxy S25",
    status: DocumentStatus = DocumentStatus.PROCESSED,
) -> tuple[uuid.UUID, uuid.UUID]:
    """A bought item with a standard warranty; returns (invoice id, line item id)."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="bill.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
        )
        db.add(document)
        db.flush()
        invoice = Invoice(user_id=user_id, document_id=document.id, date=dt.date(2026, 1, 20))
        db.add(invoice)
        db.flush()
        line = LineItem(user_id=user_id, invoice_id=invoice.id, line_no=1, description_raw=name)
        db.add(line)
        db.flush()
        ends = ends_on or dt.date(2028, 1, 20)
        db.add(
            Warranty(
                user_id=user_id,
                invoice_id=invoice.id,
                line_item_id=line.id,
                kind="standard",
                source="invoice",
                period_months=12,
                starts_on=ends - dt.timedelta(days=365),
                ends_on=ends,
                return_by=return_by,
            )
        )
        db.commit()
        return invoice.id, line.id


def sent(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(
            db.scalars(
                select(Notification)
                .where(Notification.user_id == user_id)
                .order_by(Notification.created_at, Notification.title)
            )
        )


# --- the warranty reminder ---------------------------------------------------------------------


def test_a_warranty_ending_in_30_days_triggers_exactly_one_notification(user: User) -> None:
    _, line_id = item(user.id, ends_on=TODAY + dt.timedelta(days=30))
    assert remind_all(TODAY).sent == 1
    assert remind_all(TODAY).sent == 0  # the same day again
    assert remind_all(TODAY + dt.timedelta(days=1)).sent == 0  # and the next days
    assert remind_all(TODAY + dt.timedelta(days=30)).sent == 0

    [notification] = sent(user.id)
    assert notification.type == "reminder"
    assert notification.title == "Warranty ends in 30 days: Samsung Galaxy S25"
    assert notification.body == "The warranty ends on 20 Jan 2027."
    assert notification.link == f"/assets/{line_id}"


@pytest.mark.parametrize(
    ("days_left", "expected"),
    [
        (31, None),  # not yet
        (30, "Warranty ends in 30 days: Samsung Galaxy S25"),
        (10, "Warranty ends in 10 days: Samsung Galaxy S25"),  # a late upload or a missed run
        (1, "Warranty ends tomorrow: Samsung Galaxy S25"),
        (0, "Warranty ends today: Samsung Galaxy S25"),
        (-1, None),  # already ended
    ],
)
def test_the_warranty_window(user: User, days_left: int, expected: str | None) -> None:
    item(user.id, ends_on=TODAY + dt.timedelta(days=days_left))
    remind_all(TODAY)
    assert [n.title for n in sent(user.id)] == ([expected] if expected else [])


def test_the_warranty_that_ends_last_decides(user: User) -> None:
    invoice_id, line_id = item(user.id, ends_on=TODAY + dt.timedelta(days=20))
    with user_session(user.id) as db:
        db.add(
            Warranty(
                user_id=user.id,
                invoice_id=invoice_id,
                line_item_id=line_id,
                kind="extended",
                source="invoice",
                period_months=24,
                starts_on=TODAY - dt.timedelta(days=365),
                ends_on=TODAY + dt.timedelta(days=400),
            )
        )
        db.commit()
    assert remind_all(TODAY).sent == 0  # still covered by the extended warranty


def test_a_changed_end_date_gets_a_new_reminder(user: User) -> None:
    _, line_id = item(user.id, ends_on=TODAY + dt.timedelta(days=5))
    assert remind_all(TODAY).sent == 1
    with user_session(user.id) as db:
        warranty = db.scalar(select(Warranty).where(Warranty.line_item_id == line_id))
        assert warranty is not None
        warranty.ends_on = TODAY + dt.timedelta(days=25)
        warranty.source = "user"
        db.commit()
    assert remind_all(TODAY).sent == 1
    assert remind_all(TODAY).sent == 0


# --- the return reminder -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days_left", "expected"),
    [
        (3, None),
        (2, "Return window closes in 2 days: Samsung Galaxy S25"),
        (0, "Return window closes today: Samsung Galaxy S25"),
        (-1, None),
    ],
)
def test_the_return_window(user: User, days_left: int, expected: str | None) -> None:
    item(user.id, return_by=TODAY + dt.timedelta(days=days_left))
    remind_all(TODAY)
    assert [n.title for n in sent(user.id)] == ([expected] if expected else [])


def test_a_return_reminder_is_sent_once(user: User) -> None:
    item(user.id, return_by=TODAY + dt.timedelta(days=2))
    assert remind_all(TODAY).sent == 1
    assert remind_all(TODAY + dt.timedelta(days=1)).sent == 0
    [notification] = sent(user.id)
    assert notification.body == "The last day to return it is 23 Dec 2026."


# --- what is left out --------------------------------------------------------------------------


def test_sold_items_get_no_reminder(user: User) -> None:
    _, line_id = item(user.id, ends_on=TODAY + dt.timedelta(days=30), return_by=TODAY)
    with user_session(user.id) as db:
        db.add(Asset(user_id=user.id, line_item_id=line_id, status="sold"))
        db.commit()
    assert remind_all(TODAY).sent == 0


def test_documents_not_counted_get_no_reminder(user: User) -> None:
    item(user.id, ends_on=TODAY + dt.timedelta(days=30), status=DocumentStatus.FAILED)
    assert remind_all(TODAY).sent == 0


def test_disabled_users_get_no_reminder(db: Session, user: User) -> None:
    item(user.id, ends_on=TODAY + dt.timedelta(days=30))
    user.status = UserStatus.DISABLED
    db.commit()
    assert remind_all(TODAY).sent == 0


def test_each_kind_can_be_turned_off(db: Session, user: User) -> None:
    item(user.id, ends_on=TODAY + dt.timedelta(days=30), return_by=TODAY + dt.timedelta(days=1))
    user.notify_warranty_expiry = False
    db.commit()
    remind_all(TODAY)
    assert [n.title for n in sent(user.id)] == ["Return window closes tomorrow: Samsung Galaxy S25"]

    user.notify_warranty_expiry = True
    user.notify_return_window = False
    db.commit()
    remind_all(TODAY)
    assert len(sent(user.id)) == 2  # now the warranty one too


def test_each_user_gets_only_their_own(db: Session, user: User) -> None:
    other = make_user(db, email="ben@example.com", name="Ben")
    item(user.id, ends_on=TODAY + dt.timedelta(days=30))
    assert remind_all(TODAY).sent == 1
    assert sent(other.id) == []


def test_the_day_defaults_to_today(monkeypatch: pytest.MonkeyPatch, user: User) -> None:
    monkeypatch.setattr(reminders, "today", lambda *_: TODAY)
    item(user.id, ends_on=TODAY + dt.timedelta(days=30))
    assert remind_all().sent == 1


def test_the_job_is_scheduled_daily_on_the_maintenance_queue() -> None:
    from celery.schedules import crontab

    from app.assets.tasks import TASK_NAME, send_reminders
    from app.worker import celery_app

    entry = celery_app.conf.beat_schedule["send-reminders"]
    assert entry["task"] == TASK_NAME == send_reminders.name
    assert entry["options"] == {"queue": "maintenance"}
    assert entry["schedule"] == crontab(hour=4, minute=0)


# --- preferences in Settings -------------------------------------------------------------------


@pytest.fixture
def client(user: User) -> Iterator[TestClient]:
    with signed_in(user.email) as c:
        yield c


def test_preferences_are_on_by_default_and_can_be_changed(client: TestClient) -> None:
    me = client.get("/auth/me").json()
    assert (me["notify_warranty_expiry"], me["notify_return_window"]) == (True, True)

    response = client.patch("/auth/me", json={"notify_warranty_expiry": False})
    assert response.status_code == 200, response.text
    assert response.json()["notify_warranty_expiry"] is False
    assert response.json()["notify_return_window"] is True  # left out, so unchanged
    assert client.get("/auth/me").json()["notify_warranty_expiry"] is False


def test_bad_preferences_are_refused(client: TestClient) -> None:
    response = client.patch("/auth/me", json={"notify_return_window": "maybe"})
    assert response.status_code == 422


# --- isolation ---------------------------------------------------------------------------------


def make_reminder(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    row = ReminderSent(user_id=user_id, key=f"warranty:{uuid.uuid4()}:1:2027-01-20", sent_on=TODAY)
    db.add(row)
    db.flush()
    return row.id


def test_reminders_sent_are_isolated(clean_state: None) -> None:
    assert_isolated("reminders_sent", make_reminder)

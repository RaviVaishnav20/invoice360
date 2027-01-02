"""The user's today (S-36.10): "This month" turns over at the user's midnight, not UTC's."""

import datetime as dt
import uuid
from collections.abc import Iterator
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.clock import DEFAULT_TZ, TZ_HEADER, parse_time_zone, today_in
from app.models import User
from app.overview import service
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice

# 21:00 UTC on 31 January is 01:00 in Dubai (UTC+4) and 02:30 in India (UTC+5:30) on 1 February.
NOW = dt.datetime(2027, 1, 31, 21, 0, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("name", "zone"),
    [
        ("Asia/Kolkata", "Asia/Kolkata"),
        ("Europe/London", "Europe/London"),
        ("America/Argentina/Buenos_Aires", "America/Argentina/Buenos_Aires"),
        ("UTC", "UTC"),
        ("Etc/GMT+4", "Etc/GMT+4"),
        (None, "Asia/Dubai"),
        ("", "Asia/Dubai"),
        ("Mars/Olympus_Mons", "Asia/Dubai"),
        ("../../etc/passwd", "Asia/Dubai"),
        ("/etc/localtime", "Asia/Dubai"),
        ("Asia/" + "x" * 80, "Asia/Dubai"),
    ],
)
def test_parse_time_zone(name: str | None, zone: str) -> None:
    assert parse_time_zone(name).key == zone


def test_today_is_the_users_calendar_day() -> None:
    assert today_in(dt.UTC, NOW) == dt.date(2027, 1, 31)
    assert today_in(DEFAULT_TZ, NOW) == dt.date(2027, 2, 1)
    assert today_in(ZoneInfo("Asia/Kolkata"), NOW) == dt.date(2027, 2, 1)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture(autouse=True)
def at_one_in_dubai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "today_in", lambda tz: today_in(tz, NOW))


def this_month(client: TestClient, zone: str | None) -> str:
    headers = {TZ_HEADER: zone} if zone else {}
    response = client.get("/overview", headers=headers)
    assert response.status_code == 200, response.text
    return str(response.json()["cards"]["this_month"]["aed"])


def spend(user_id: uuid.UUID) -> None:
    add_invoice(user_id, date=dt.date(2027, 1, 31), total="20.00")
    add_invoice(user_id, date=dt.date(2027, 2, 1), total="10.00")


def test_at_one_in_dubai_on_the_first_this_month_is_the_new_month(
    client: TestClient, asha: User
) -> None:
    spend(asha.id)
    assert this_month(client, "Asia/Dubai") == "10.00"  # February
    assert this_month(client, "Asia/Kolkata") == "10.00"
    assert this_month(client, "UTC") == "20.00"  # still January


def test_without_a_time_zone_dubai_is_used(client: TestClient, asha: User) -> None:
    spend(asha.id)
    assert this_month(client, None) == "10.00"
    assert this_month(client, "Not/AZone") == "10.00"

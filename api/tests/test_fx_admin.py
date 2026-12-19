"""The admin's exchange rates endpoints (S-12.1, architecture §6.2, §13)."""

import datetime as dt
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.fx import ecb
from app.fx.rates import store_ecb
from app.models import AuditLog, FxRate, FxSource, User, UserRole
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in

FIXTURES = Path(__file__).parent / "fixtures" / "fx"
FRIDAY = "2024-03-08"


@pytest.fixture
def people(db: Session) -> tuple[User, User]:
    with system_session() as system:
        store_ecb(system, ecb.parse_csv((FIXTURES / "eurofxref-hist.csv").read_text()))
        system.commit()
    return (
        make_user(db, "admin@example.com", "Admin", role=UserRole.ADMIN),
        make_user(db, "asha@example.com", "Asha"),
    )


@pytest.fixture
def admin(people: tuple[User, User]) -> TestClient:
    return signed_in("admin@example.com")


def audit(db: Session) -> list[tuple[str, dict[str, object]]]:
    db.expire_all()
    return [(e.action, e.details) for e in db.scalars(select(AuditLog).order_by(AuditLog.at))]


# Permissions (403 for a user, 401 signed out) are covered with every admin route in test_admin.py.


def test_overview_shows_the_latest_ecb_day(admin: TestClient) -> None:
    body = admin.get("/admin/fx-rates").json()
    assert body == {
        "latest_ecb_date": "2024-03-11",
        "ecb_currencies": ["INR", "JPY", "USD"],
        "manual": [],
    }


def test_admin_enters_replaces_and_deletes_a_manual_rate(admin: TestClient, db: Session) -> None:
    rate = {"currency": "pkr", "rate_date": FRIDAY, "aed_per_unit": "0.0132"}
    created = admin.post("/admin/fx-rates", json=rate)
    assert created.status_code == 201, created.text
    assert created.json()["currency"] == "PKR"
    assert Decimal(created.json()["aed_per_unit"]) == Decimal("0.0132")

    again = admin.post("/admin/fx-rates", json={**rate, "aed_per_unit": "0.0131"})
    assert again.json()["id"] == created.json()["id"]
    listed = admin.get("/admin/fx-rates").json()["manual"]
    assert [(r["currency"], Decimal(r["aed_per_unit"])) for r in listed] == [
        ("PKR", Decimal("0.0131"))
    ]

    converted = admin.get("/admin/fx-rates/convert?on=2024-03-09&from=PKR").json()
    assert (Decimal(converted["rate"]), converted["source"]) == (Decimal("0.0131"), "manual")

    assert admin.delete(f"/admin/fx-rates/{created.json()['id']}").status_code == 204
    assert admin.get("/admin/fx-rates").json()["manual"] == []

    assert audit(db) == [
        (
            "fx.rate_set",
            {
                "currency": "PKR",
                "rate_date": FRIDAY,
                "aed_per_unit": "0.0132000000",
                "previous": None,
            },
        ),
        (
            "fx.rate_set",
            {
                "currency": "PKR",
                "rate_date": FRIDAY,
                "aed_per_unit": "0.0131000000",
                "previous": "0.0132000000",
            },
        ),
        (
            "fx.rate_delete",
            {"currency": "PKR", "rate_date": FRIDAY, "aed_per_unit": "0.0131000000"},
        ),
    ]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"currency": "AED", "rate_date": FRIDAY, "aed_per_unit": "1"}, 400),
        ({"currency": "USD", "rate_date": FRIDAY, "aed_per_unit": "3.67"}, 400),
        ({"currency": "PKR", "rate_date": FRIDAY, "aed_per_unit": "0"}, 422),
        ({"currency": "PK1", "rate_date": FRIDAY, "aed_per_unit": "0.01"}, 422),
        ({"currency": "PKR", "rate_date": "08/03/2024", "aed_per_unit": "0.01"}, 422),
    ],
)
def test_bad_manual_rates_are_refused(
    admin: TestClient, db: Session, body: dict[str, str], code: int
) -> None:
    response = admin.post("/admin/fx-rates", json=body)
    assert response.status_code == code
    if code == 400:
        assert "pegged" in response.json()["detail"]
    assert audit(db) == []


def test_an_ecb_rate_cant_be_deleted(admin: TestClient, db: Session) -> None:
    ecb_id = db.scalars(select(FxRate.id).where(FxRate.source == FxSource.ECB.value)).first()
    assert admin.delete(f"/admin/fx-rates/{ecb_id}").status_code == 404


def test_convert_shows_the_rate_the_app_would_use(admin: TestClient) -> None:
    body = admin.get("/admin/fx-rates/convert?on=2024-03-10&from=inr&to=aed").json()
    assert body == {
        "from_currency": "INR",
        "to_currency": "AED",
        "on": "2024-03-10",
        "rate": "0.0443843655944",
        "rate_date": FRIDAY,
        "source": "ecb",
    }
    missing = admin.get(f"/admin/fx-rates/convert?on={dt.date(2020, 1, 1)}&from=INR")
    assert missing.status_code == 404

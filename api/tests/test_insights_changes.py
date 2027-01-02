"""What changed (S-34.17): the Insights report compares a range with the period of the same length
just before it, per category and as headline figures, and maps spend over weekday and part of the
month. A heatmap cell lists exactly its invoices (`behind=when:<weekday>:<part>`).

December 2026 (31 days) is compared with 31 October to 30 November. Invoices are inserted
directly; no test calls an AI service.

| Invoice | Day                | AED   | Category                      |
|---------|--------------------|-------|-------------------------------|
| a       | Fri 4 Dec (part 1) | 100   | Groceries (Produce)           |
| b       | Fri 18 Dec (pt 3)  | 50    | Groceries                     |
| c       | Mon 7 Dec (part 1) | 30    | none                          |
| d       | Thu 24 Dec (pt 4)  | 40    | Dining, a meal                |
| e       | Tue 10 Nov         | 80    | Groceries                     |
| f       | Sat 31 Oct         | 20    | Electronics (Laptop)          |
| g       | Fri 27 Nov         | 60    | Dining, a meal                |
| h       | Fri 30 Oct         | 999   | Electronics: before both      |
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db import user_session
from app.insights.changes import percent_change, previous_period
from app.models import LineItem, User, UserRole
from app.overview import service as overview_service
from app.overview.behind import Row, slot
from app.overview.filters import BadFilter
from tests.helpers import make_user, signed_in
from tests.test_overview import add_invoice
from tests.test_spend_ledger import category, tree  # noqa: F401
from tests.test_view_as import inr_display  # noqa: F401 - fixture

D = Decimal
TODAY = dt.date(2026, 12, 15)
RANGE = {"date_from": "2026-12-01", "date_to": "2026-12-31"}


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview_service, "today", lambda *_: TODAY)


@pytest.fixture
def asha(db: Session, tree: None) -> User:  # noqa: F811
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


class Scenario:
    def __init__(self, user_id: uuid.UUID) -> None:
        self.groceries = category("Groceries")
        self.electronics = category("Electronics")
        self.dining = category("Dining")
        produce, laptop = category("Produce"), category("Laptop")

        def bill(day: dt.date, total: str, leaf: uuid.UUID | None) -> uuid.UUID:
            lines: list[tuple[str, uuid.UUID | None]] = [(total, leaf)] if leaf else []
            return add_invoice(user_id, date=day, total=total, lines=lines)

        self.a = bill(dt.date(2026, 12, 4), "100.00", produce)
        self.b = bill(dt.date(2026, 12, 18), "50.00", self.groceries)
        self.c = bill(dt.date(2026, 12, 7), "30.00", None)
        self.d = bill(dt.date(2026, 12, 24), "40.00", self.dining)
        self.e = bill(dt.date(2026, 11, 10), "80.00", self.groceries)
        self.f = bill(dt.date(2026, 10, 31), "20.00", laptop)
        self.g = bill(dt.date(2026, 11, 27), "60.00", self.dining)
        self.h = bill(dt.date(2026, 10, 30), "999.00", laptop)
        with user_session(user_id) as session:
            session.execute(
                update(LineItem)
                .where(LineItem.invoice_id.in_([self.d, self.g]))
                .values(purchase_nature="dining")
            )
            session.commit()


@pytest.fixture
def scenario(asha: User) -> Scenario:
    return Scenario(asha.id)


def changes(client: TestClient, **params: Any) -> dict[str, Any]:
    response = client.get("/insights/changes", params={**RANGE, **params})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def amounts(body: dict[str, Any]) -> dict[str | None, tuple[D, D, D, D | None]]:
    return {
        c["name"]: (
            D(c["now"]["aed"]),
            D(c["before"]["aed"]),
            D(c["change"]["aed"]),
            None if c["percent"] is None else D(c["percent"]),
        )
        for c in body["categories"]
    }


# --- The periods and the sums ---------------------------------------------------------------


def test_the_previous_period() -> None:
    assert previous_period(dt.date(2026, 12, 1), dt.date(2026, 12, 31)) == (
        dt.date(2026, 10, 31),
        dt.date(2026, 11, 30),
    )
    assert previous_period(dt.date(2026, 3, 1), dt.date(2026, 3, 1)) == (
        dt.date(2026, 2, 28),
        dt.date(2026, 2, 28),
    )
    assert percent_change(D("150"), D("80")) == D("87.5")
    assert percent_change(D("40"), D("60")) == D("-33.3")
    assert percent_change(D("30"), D("0")) is None


def test_headline_against_the_period_before(client: TestClient, scenario: Scenario) -> None:
    body = changes(client)
    assert (body["before_from"], body["before_to"]) == ("2026-10-31", "2026-11-30")
    now, before = body["now"], body["before"]
    assert (D(now["spend"]["aed"]), now["purchases"]) == (D("220.00"), 4)
    assert D(now["average"]["aed"]) == D("55.00")
    assert (D(now["dining"]["aed"]), D(now["dining_share"])) == (D("40.00"), D("18.2"))
    assert (D(before["spend"]["aed"]), before["purchases"]) == (D("160.00"), 3)
    assert D(before["average"]["aed"]) == D("53.33")
    assert (D(before["dining"]["aed"]), D(before["dining_share"])) == (D("60.00"), D("37.5"))
    change = {k: D(v) for k, v in body["change"].items()}
    assert change == {
        "spend": D("37.5"),  # 220 against 160
        "purchases": D("33.3"),  # 4 against 3
        "average": D("3.1"),  # 55.00 against 53.33
        "dining_share": D("-19.3"),  # points: 18.2 against 37.5
    }


def test_change_by_category(client: TestClient, scenario: Scenario) -> None:
    body = changes(client)
    assert amounts(body) == {
        "Groceries": (D("150.00"), D("80.00"), D("70.00"), D("87.5")),
        None: (D("30.00"), D("0.00"), D("30.00"), None),  # uncategorised, new
        "Dining": (D("40.00"), D("60.00"), D("-20.00"), D("-33.3")),
        "Electronics": (D("0.00"), D("20.00"), D("-20.00"), D("-100.0")),
    }
    assert [c["name"] for c in body["categories"][:2]] == ["Groceries", None]  # most change first
    # Each category's "now" is its amount on the Overview for the same range.
    overview = client.get("/overview", params=RANGE).json()["categories"]["items"]
    assert {c["name"]: D(c["amount"]["aed"]) for c in overview} == {
        name: now for name, (now, *_rest) in amounts(body).items() if now
    }
    # What is behind "now", as on the Overview.
    rows = {c["name"]: (c["id"], c["invoices"]) for c in body["categories"]}
    assert rows["Groceries"] == (str(scenario.groceries), 2)
    assert rows["Electronics"] == (str(scenario.electronics), 0)
    assert rows[None] == (None, 1)


def test_heatmap(client: TestClient, scenario: Scenario) -> None:
    body = changes(client)
    cells = {(c["weekday"], c["part"]): c for c in body["cells"]}
    assert len(cells) == 28
    assert [(c["weekday"], c["part"]) for c in body["cells"][:2]] == [(1, 1), (1, 2)]
    spent = {k: D(c["spend"]["aed"]) for k, c in cells.items() if D(c["spend"]["aed"])}
    assert spent == {(5, 1): D("100.00"), (5, 3): D("50.00"), (1, 1): D("30.00"), (4, 4): D("40")}
    assert cells[(5, 1)]["purchases"] == 1
    assert sum(spent.values()) == D(body["now"]["spend"]["aed"])
    assert {k: c["invoices"] for k, c in cells.items() if c["invoices"]} == {
        (5, 1): 1,
        (5, 3): 1,
        (1, 1): 1,
        (4, 4): 1,
    }


def test_display_currency(
    client: TestClient,
    scenario: Scenario,
    inr_display: None,  # noqa: F811
) -> None:
    body = changes(client)
    assert body["display_currency"] == "INR"
    assert D(body["now"]["spend"]["display"]) == D("5000.00")  # 220 / 0.044
    groceries = next(c for c in body["categories"] if c["name"] == "Groceries")
    assert D(groceries["change"]["display"]) == D("1590.91")  # 70 / 0.044


def test_bad_range(client: TestClient, scenario: Scenario) -> None:
    response = client.get(
        "/insights/changes", params={"date_from": "2026-12-31", "date_to": "2026-12-01"}
    )
    assert response.status_code == 400


# --- A heatmap cell opens its invoices --------------------------------------------------------


def test_slot() -> None:
    assert slot(dt.date(2026, 12, 4)) == (5, 1)
    assert slot(dt.date(2026, 12, 7)) == (1, 1)
    assert slot(dt.date(2026, 12, 8)) == (2, 2)
    assert slot(dt.date(2026, 12, 21)) == (1, 3)
    assert slot(dt.date(2026, 12, 22)) == (2, 4)
    assert slot(dt.date(2026, 12, 31)) == (4, 4)


def test_a_cell_lists_its_invoices(client: TestClient, scenario: Scenario) -> None:
    s = scenario
    body = changes(client)
    for cell in body["cells"]:
        selector = f"when:{cell['weekday']}:{cell['part']}"
        response = client.get("/invoices", params={**RANGE, "behind": selector})
        assert response.status_code == 200, response.text
        listed = response.json()["items"]
        assert len(listed) == cell["invoices"], selector
        assert sum((D(i["grand_total_aed"]) for i in listed), D(0)) == D(cell["spend"]["aed"])
    ids = client.get("/invoices", params={**RANGE, "behind": "when:5:1"}).json()["items"]
    assert {uuid.UUID(i["id"]) for i in ids} == {s.a}


def test_bad_when_selectors(client: TestClient, scenario: Scenario) -> None:
    for selector in ("when:8:1", "when:0:1", "when:1:5", "when:1", "when:x:1", "when:1:-1"):
        response = client.get("/invoices", params={"behind": selector})
        assert response.status_code == 422, selector
        with pytest.raises(BadFilter):
            Row.parse(selector)


# --- Isolation and the admin ------------------------------------------------------------------


def test_another_user_sees_nothing(db: Session, client: TestClient, scenario: Scenario) -> None:
    ben = make_user(db, email="ben@example.com", name="Ben")
    with signed_in(ben.email) as other:
        body = changes(other)
        assert body["categories"] == []
        assert D(body["now"]["spend"]["aed"]) == D(0)
        assert all(c["invoices"] == 0 for c in body["cells"])
        assert body["change"] == {
            "spend": None,
            "purchases": None,
            "average": None,
            "dining_share": None,
        }
        listed = other.get("/invoices", params={**RANGE, "behind": "when:5:1"}).json()
        assert listed["items"] == []


def test_view_as(db: Session, asha: User, client: TestClient, scenario: Scenario) -> None:
    admin = make_user(db, email="root@example.com", name="Root", role=UserRole.ADMIN)
    with signed_in(admin.email) as viewing:
        assert viewing.post("/admin/view-as", json={"user_id": str(asha.id)}).status_code == 200
        assert changes(viewing) == changes(client)
        listed = viewing.get("/invoices", params={**RANGE, "behind": "when:5:1"}).json()["items"]
        assert {uuid.UUID(i["id"]) for i in listed} == {scenario.a}

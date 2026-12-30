"""Travel: spend, and each traveller's share (S-34.36).

A journey's price is split evenly between its travellers, the last one taking the rounding cent;
the totals give the spend over whatever the filters show and each traveller's share of it; with
the traveller filter on, every journey carries that person's share.
"""

from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.flights.service import split
from app.models import User
from tests.test_flights import asha, client  # noqa: F401 - fixtures
from tests.test_travel import seeded  # noqa: F401 - fixture

D = Decimal

JOURNEYS: tuple[dict[str, Any], ...] = (
    {  # a flight for two: 1,000.01 can't be halved evenly
        "flight_date": "2024-03-01",
        "flight_number": "EK 501",
        "origin": "DXB",
        "destination": "BOM",
        "passengers": ["Asha Example", "EXAMPLE/RAVI MR"],
        "amount": "1000.01",
        "currency": "AED",
    },
    {
        "mode": "train",
        "flight_date": "2024-06-01",
        "origin": "NDLS",
        "destination": "Jaipur",
        "passengers": ["Asha Example"],
        "amount": "200.00",
        "currency": "AED",
    },
    {"mode": "cab", "flight_date": "2023-05-05", "amount": "50.00", "currency": "AED"},
    {  # no price: a journey, and no spend
        "flight_date": "2023-07-01",
        "flight_number": "EK 2",
        "origin": "LHR",
        "destination": "DXB",
        "passengers": ["Ravi Example"],
    },
)


@pytest.fixture
def journeys(asha: User, client: TestClient) -> None:  # noqa: F811
    for journey in JOURNEYS:
        assert client.post("/flights", json=journey).status_code == 201


def travel(client: TestClient, **filters: Any) -> dict[str, Any]:  # noqa: F811
    answer = client.get("/flights", params=filters)
    assert answer.status_code == 200, answer.text
    body: dict[str, Any] = answer.json()
    return body


@pytest.mark.parametrize(
    ("total", "people", "parts"),
    [
        ("100.00", 3, ["33.33", "33.33", "33.34"]),
        ("1000.01", 2, ["500.00", "500.01"]),
        ("0.01", 2, ["0.00", "0.01"]),
        ("90.00", 3, ["30.00", "30.00", "30.00"]),
        ("75.50", 1, ["75.50"]),
    ],
)
def test_a_price_is_split_to_the_cent_and_adds_up(
    total: str, people: int, parts: list[str]
) -> None:
    names = [f"Person {n}" for n in range(people)]
    shares = split(D(total), names)
    assert list(shares) == names
    assert list(shares.values()) == [D(p) for p in parts]
    assert sum(shares.values()) == D(total)


def test_a_price_with_nobody_named_is_not_known_and_no_price_is_no_share() -> None:
    assert split(D("50.00"), []) == {None: D("50.00")}
    assert split(None, ["Asha Example"]) == {}


def test_the_totals_give_the_spend_and_each_travellers_share(
    journeys: None,
    client: TestClient,  # noqa: F811
) -> None:
    body = travel(client)
    totals = body["totals"]
    assert totals["flights"] == 4 and totals["priced"] == 3
    assert totals["spend_aed"] == "1250.01"
    assert totals["by_person"] == [
        {"name": "Asha Example", "journeys": 2, "spend_aed": "700.00"},
        {"name": "Ravi Example", "journeys": 2, "spend_aed": "500.01"},
        {"name": None, "journeys": 1, "spend_aed": "50.00"},
    ]
    assert sum(D(p["spend_aed"]) for p in totals["by_person"]) == D(totals["spend_aed"])
    # No traveller picked: no journey has a share.
    assert {(f["share_amount"], f["share_aed"]) for f in body["flights"]} == {(None, None)}


def test_a_travellers_filter_gives_their_share_of_every_price(
    journeys: None,
    client: TestClient,  # noqa: F811
) -> None:
    ravi = travel(client, person="Ravi Example")
    assert [
        (f["flight_number"], f["amount"], f["share_amount"], f["share_aed"])
        for f in ravi["flights"]
    ] == [
        ("EK501", "1000.01", "500.01", "500.01"),  # the last traveller takes the cent
        ("EK2", None, None, None),
    ]
    assert ravi["totals"]["spend_aed"] == "500.01" and ravi["totals"]["priced"] == 1

    asha_only = travel(client, person="asha example")
    shares = {f["flight_number"]: f["share_aed"] for f in asha_only["flights"]}
    assert shares == {"EK501": "500.00", None: "200.00"}
    assert asha_only["totals"]["spend_aed"] == "700.00"
    # The two shares of the flight add up to its price.
    assert D(shares["EK501"]) + D(ravi["flights"][0]["share_aed"]) == D("1000.01")


def test_every_filter_changes_the_spend(
    journeys: None,
    client: TestClient,  # noqa: F811
) -> None:
    def spend(**filters: Any) -> str:
        spent: str = travel(client, **filters)["totals"]["spend_aed"]
        return spent

    assert spend(year=2023) == "50.00"
    assert spend(year=2024) == "1200.01"
    assert spend(mode="train") == "200.00"
    assert spend(mode="cab") == "50.00"
    assert spend(airline="Emirates") == "1000.01"
    assert spend(country="IN") == "1200.01"
    assert spend(country="GB") == "0.00"
    assert spend(person="Ravi Example", year=2024) == "500.01"
    assert spend(person="Ravi Example", year=2023) == "0.00"

    in_2024 = travel(client, year=2024)["totals"]["by_person"]
    assert in_2024 == [
        {"name": "Asha Example", "journeys": 2, "spend_aed": "700.00"},
        {"name": "Ravi Example", "journeys": 1, "spend_aed": "500.01"},
    ]

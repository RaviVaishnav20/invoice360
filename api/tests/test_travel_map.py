"""Travel: map view (S-34.37). The API gives each place the app knows its coordinates: an
airport, a station's city, a city by name and a cab ride's city. A place it doesn't know, and a
cab's pickup and drop-off, have none."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.models import User
from tests.test_flights import asha, client  # noqa: F401 - fixtures
from tests.test_travel import seeded  # noqa: F401 - fixture


def add(client: TestClient, **journey: Any) -> dict[str, Any]:  # noqa: F811
    answer = client.post("/flights", json=journey)
    assert answer.status_code == 201, answer.text
    body: dict[str, Any] = answer.json()
    return body


def at(place: dict[str, Any]) -> tuple[float | None, float | None]:
    return place["lat"], place["lon"]


def test_airports_stations_and_cities_have_coordinates(
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    flight = add(client, flight_date="2024-03-01", origin="DXB", destination="BOM")
    assert at(flight["origin_place"]) == pytest.approx((25.25, 55.36), abs=0.1)
    assert at(flight["destination_place"]) == pytest.approx((19.09, 72.87), abs=0.1)

    train = add(client, mode="train", flight_date="2024-03-02", origin="NDLS", destination="Jaipur")
    assert at(train["origin_place"]) == pytest.approx((28.6, 77.2), abs=0.2)
    assert at(train["destination_place"]) == pytest.approx((26.9, 75.8), abs=0.2)

    listed = client.get("/flights").json()["flights"]
    assert all(f["origin_place"]["lat"] is not None for f in listed)


def test_a_cab_has_its_citys_coordinates_and_its_addresses_none(
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    cab = add(
        client,
        mode="cab",
        flight_date="2024-03-03",
        city="Dubai",
        origin="Marina Mall",
        destination="Airport Terminal 3",
    )
    assert at(cab["city_place"]) == pytest.approx((25.2, 55.3), abs=0.3)
    assert at(cab["origin_place"]) == (None, None)
    assert at(cab["destination_place"]) == (None, None)


def test_a_place_the_app_doesnt_know_has_no_coordinates(
    asha: User,  # noqa: F811
    client: TestClient,  # noqa: F811
) -> None:
    bus = add(
        client, mode="bus", flight_date="2024-03-04", origin="Xyzzy Halt", destination="Dubai"
    )
    assert at(bus["origin_place"]) == (None, None)
    assert bus["destination_place"]["lat"] is not None
    bare = add(client, mode="cab", flight_date="2024-03-05")
    assert at(bare["city_place"]) == (None, None)

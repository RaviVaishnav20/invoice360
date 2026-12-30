"""Airports by IATA code: city, country and coordinates (S-22.3, S-34.20).

`airports.json` holds every large or medium airport with scheduled flights, from the public-domain
OurAirports data (`infra/scripts/build_airports.py`), as `{"DXB": [city, country, lat, lon]}`.
Trips use it to turn a printed code into a city; Travel to show each flight's cities and countries
and to add up the distance flown (great circle between the two airports).
"""

import json
import math
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Protocol

AIRPORTS_FILE = Path(__file__).with_name("airports.json")
EARTH_RADIUS_KM = 6371.0
CODE = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class Airport:
    code: str
    city: str
    country: str
    lat: float
    lon: float


@cache
def airports() -> dict[str, Airport]:
    """IATA code → airport."""
    data: dict[str, list[str | float]] = json.loads(AIRPORTS_FILE.read_text(encoding="utf-8"))
    return {
        code: Airport(code, str(city), str(country), float(lat), float(lon))
        for code, (city, country, lat, lon) in data.items()
    }


def airport(value: str | None) -> Airport | None:
    """The airport a printed value names by its IATA code, or None."""
    if not value:
        return None
    code = value.strip().upper()
    return airports().get(code) if CODE.match(code) else None


class Located(Protocol):
    """Anything with coordinates: an airport, or a city (`app.trips.places.Spot`)."""

    @property
    def lat(self) -> float: ...
    @property
    def lon(self) -> float: ...


def distance_km(origin: Located, destination: Located) -> float:
    """The great-circle distance between two airports or cities, in kilometres."""
    lat1, lat2 = math.radians(origin.lat), math.radians(destination.lat)
    dlat = lat2 - lat1
    dlon = math.radians(destination.lon - origin.lon)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))

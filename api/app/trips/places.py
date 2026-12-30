"""Cities and railway stations by name or code, with coordinates (S-34.35).

A train or bus ticket prints a station code (`NDLS`) or a place (`Bhubaneswar`, `Mumbai Central`,
`Dubai - Al Ghubaiba Bus Station`), never an airport code. `place` turns what is printed into the
city, its country and its coordinates, so Travel can show where a journey went, count its
countries and add up its distance.

`places.json` (`infra/scripts/build_places.py`): every city of 15,000 people or more from GeoNames
(CC BY 4.0), most people first, and the Indian railway station codes from DataMeet (CC0), each
named after its city.

Reading a printed place, in order: a station code alone or in brackets (`New Delhi (NDLS)`); the
whole text as a city; then its parts, split at commas, dashes and brackets, first to last, each
also without station words (`Jn`, `Central`, `Bus Stand`). Among cities of one name, the one in
the document's country wins, else the one with the most people.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

PLACES_FILE = Path(__file__).with_name("places.json")
INDIA = "IN"
_PLAIN = re.compile(r"[^a-z0-9]+")
_CODE = re.compile(r"^[A-Z]{1,5}$")
_BRACKETED = re.compile(r"[(\[]\s*([A-Z]{1,5})\s*[)\]]")
_PARTS = re.compile(r"[,()\[\]/|]| [-\u2013\u2014] ")
_STATION_WORDS = re.compile(
    r"\b(jn|junction|cantt|cantonment|city|central|terminus|terminal|road|halt|town|station|"
    r"railway|rly|bus|stand|stop|depot|airport|intl|international|metro|main|new|old|"
    r"north|south|east|west)\b\.?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Spot:
    """A city, or the city a station is in."""

    city: str
    country: str
    lat: float
    lon: float


@dataclass(frozen=True)
class _Places:
    cities: list[Spot]  # most people first
    names: dict[str, list[int]]  # plain name → places in `cities`
    stations: dict[str, Spot]


def plain(name: str) -> str:
    """The name without accents, capitals, spaces or punctuation. Keep in step with
    `infra/scripts/build_places.py`."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return _PLAIN.sub("", folded.casefold())


@cache
def _places() -> _Places:
    data = json.loads(PLACES_FILE.read_text(encoding="utf-8"))
    return _Places(
        cities=[Spot(str(n), str(c), float(lat), float(lon)) for n, c, lat, lon in data["cities"]],
        names=data["names"],
        stations={
            code: Spot(str(name), INDIA, float(lat), float(lon))
            for code, (name, lat, lon) in data["stations"].items()
        },
    )


def _city(name: str, country: str | None) -> Spot | None:
    places = _places()
    found = [places.cities[i] for i in places.names.get(plain(name), [])]
    if not found:
        return None
    return next((spot for spot in found if spot.country == country), found[0])


def _station(code: str, country: str | None) -> Spot | None:
    """Station codes are India's: not read for a document of another country."""
    if country not in (None, INDIA) or not _CODE.match(code):
        return None
    return _places().stations.get(code)


def place(value: str | None, country: str | None = None) -> Spot | None:
    """The city a printed place names, or None. `country`: the document's, to choose between
    cities of one name."""
    if not value or not value.strip():
        return None
    text = " ".join(value.split())
    bracketed = _BRACKETED.search(text)
    station = _station(bracketed.group(1), country) if bracketed else None
    if station is None and text.isupper():
        # A city printed in capitals (PUNE, GOA) is also tried as a city below; a code that
        # names a station and no city is the station.
        station = _station(text, country) if _city(text, country) is None else None
    if station is not None:
        return station
    whole = _city(text, country)
    if whole is not None:
        return whole
    for part in (p.strip() for p in _PARTS.split(text)):
        if not part:
            continue
        found = _city(part, country)
        if found is None:
            bare = " ".join(_STATION_WORDS.sub(" ", part).split())
            found = _city(bare, country) if bare and bare != part else None
        if found is not None:
            return found
    return _station(text.upper(), country)

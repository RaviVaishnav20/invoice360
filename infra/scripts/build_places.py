"""Build api/app/trips/places.json: cities and Indian railway stations (S-34.35).

Two public sources. Download them first, then run from the repository root:

    curl -sSfLo /tmp/cities15000.zip https://download.geonames.org/export/dump/cities15000.zip
    unzip -o /tmp/cities15000.zip -d /tmp
    curl -sSfLo /tmp/stations.json \
        https://raw.githubusercontent.com/datameet/railways/master/stations.json
    python3 infra/scripts/build_places.py /tmp/cities15000.txt /tmp/stations.json

- GeoNames `cities15000` (https://www.geonames.org/, CC BY 4.0): every city of 15,000 people or
  more, named without accents; a city of 100,000 or more also answers to its other names in Latin
  letters (Bombay, Bangalore, Calcutta).
- DataMeet's Indian railway stations (https://github.com/datameet/railways, CC0): each station
  code with its coordinates.

The file holds:

    {"cities":   [[name, country, latitude, longitude], ...],   most people first
     "names":    {"mumbai": [3, 811], ...},                     plain name -> places in `cities`
     "stations": {"NDLS": [name, latitude, longitude], ...}}    name: the city it is in or near

A station takes the name of the city within 25 km it is named after, else of the largest one
there, else its own name. The JSON is
committed; run this again only to refresh it.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sys
import unicodedata
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "api" / "app" / "trips" / "places.json"
NEAR_KM = 25.0
NAME_MAX = 40
OTHER_NAMES_FROM = 100_000  # people
# Picked by hand: how a city is shown, and a region printed as a place (its main city).
SHOWN = {("Al Ain City", "AE"): "Al Ain", ("Panjim", "IN"): "Panaji"}
REGIONS = {"goa": ("Panjim", "IN")}
_PLAIN = re.compile(r"[^a-z0-9]+")
_STATION_WORDS = re.compile(
    r"\b(JN|JUNCTION|CANTT|CANTONMENT|CITY|CENTRAL|TERMINUS|TERMINAL|ROAD|HALT|TOWN)\b\.?"
)


def plain(name: str) -> str:
    """The name without accents, capitals, spaces or punctuation. Keep in step with
    `app.trips.places.plain`."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return _PLAIN.sub("", folded.casefold())


def _latin(name: str) -> bool:
    return bool(name) and len(name) <= NAME_MAX and all(ord(c) < 0x250 for c in name)


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    h = (
        math.sin((b - a) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def build(cities_path: Path, stations_path: Path) -> dict[str, object]:
    rows = []
    with cities_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.reader(handle, delimiter="\t", quoting=csv.QUOTE_NONE):
            rows.append(
                (
                    int(row[14] or 0),  # population
                    row[2] or row[1],  # name, without accents
                    row[8],  # country
                    round(float(row[4]), 4),
                    round(float(row[5]), 4),
                    [row[1], *row[3].split(",")],  # name as written, other names
                )
            )
    rows.sort(key=lambda r: (-r[0], r[1], r[2]))
    cities = [
        [SHOWN.get((name, country), name), country, lat, lon]
        for _, name, country, lat, lon, _ in rows
    ]
    names: dict[str, list[int]] = {}
    for index, (people, name, _, _, _, others) in enumerate(rows):
        known = others if people >= OTHER_NAMES_FROM else others[:1]
        for other in dict.fromkeys([name, *known]):
            key = plain(other) if _latin(other) else ""
            if len(key) >= 3 and index not in names.setdefault(key, []):
                names[key].append(index)
    for region, (city, country) in REGIONS.items():
        index = next(i for i, r in enumerate(rows) if (r[1], r[2]) == (city, country))
        names[region] = [index, *(i for i in names.get(region, []) if cities[i][1] != country)]

    india = [c for c in cities if c[1] == "IN"]
    stations: dict[str, list[str | float]] = {}
    features = json.loads(stations_path.read_text(encoding="utf-8"))["features"]
    for feature in features:
        geometry, properties = feature.get("geometry"), feature.get("properties") or {}
        code = str(properties.get("code") or "").strip().upper()
        if not geometry or not re.fullmatch(r"[A-Z]{1,5}", code):
            continue
        lon, lat = (round(float(v), 4) for v in geometry["coordinates"][:2])
        own = _STATION_WORDS.sub(" ", str(properties.get("name") or code).upper())
        own = " ".join(own.split())
        reach = [c for c in india if _km(lat, lon, float(c[2]), float(c[3])) <= NEAR_KM]
        named = [cities[i] for i in names.get(plain(own), []) if cities[i] in reach]
        # Its own city when it is named after one (Cuttack, not Bhubaneswar next door); else the
        # largest in reach (`india` has the most people first); else the station's name.
        if named:
            name = str(named[0][0])
        elif reach:
            name = str(reach[0][0])
        else:
            name = own.title() or code
        stations[code] = [name, lat, lon]
    return {
        "cities": cities,
        "names": dict(sorted(names.items())),
        "stations": dict(sorted(stations.items())),
    }


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    data = build(Path(sys.argv[1]), Path(sys.argv[2]))
    OUT.write_text(
        json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    print(
        f"wrote {OUT}: {len(data['cities'])} cities, "  # type: ignore[arg-type]
        f"{len(data['names'])} names, {len(data['stations'])} stations"  # type: ignore[arg-type]
    )


if __name__ == "__main__":
    main()

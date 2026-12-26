"""Build api/app/trips/airports.json from the OurAirports data (S-34.20).

OurAirports (https://ourairports.com/data/) is public domain. Download its `airports.csv` first,
then run from the repository root:

    curl -sSfLo /tmp/airports.csv https://davidmegginson.github.io/ourairports-data/airports.csv
    python3 infra/scripts/build_airports.py /tmp/airports.csv

Every large or medium airport with an IATA code and scheduled flights is kept, as
`{"DXB": [city, country, latitude, longitude]}`. The cities already in the file are kept as they
are (they were picked by hand: Bengaluru, not Bangalore), and so are airports OurAirports lists
under another type; only their coordinates are added. The JSON is committed; run this again only
to refresh it.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[2] / "api" / "app" / "trips" / "airports.json"
TYPES = frozenset({"large_airport", "medium_airport"})
# City codes printed on tickets instead of an airport's: placed at the main airport.
CITY_CODES = {"BAK": "GYD"}


def _coordinate(value: str) -> float:
    return round(float(value), 4)


def build(csv_path: Path) -> dict[str, list[str | float]]:
    current: dict[str, list[str | float]] = json.loads(OUT.read_text(encoding="utf-8"))
    rows: dict[str, dict[str, str]] = {}
    with csv_path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            code = row["iata_code"].strip().upper()
            if len(code) != 3 or not code.isalpha():
                continue
            wanted = row["type"] in TYPES and row["scheduled_service"] == "yes"
            if wanted or code in current or code in CITY_CODES.values():
                # A code may be on several rows (a closed field and the airport): prefer the
                # bigger airport.
                held = rows.get(code)
                if held is None or (held["type"] not in TYPES and row["type"] in TYPES):
                    rows[code] = row
    for city_code, airport in CITY_CODES.items():
        if airport in rows:
            rows[city_code] = rows[airport]
    missing = sorted(code for code in current if code not in rows)
    if missing:
        raise SystemExit(f"not in the CSV, fix by hand: {', '.join(missing)}")
    result: dict[str, list[str | float]] = {}
    for code in sorted(rows):
        row = rows[code]
        lat, lon = _coordinate(row["latitude_deg"]), _coordinate(row["longitude_deg"])
        if code in current:
            city, country = current[code][0], current[code][1]
        else:
            city = row["municipality"].strip() or row["name"].strip()
            country = row["iso_country"].strip().upper()
        result[code] = [city, country, lat, lon]
    return result


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    result = build(Path(sys.argv[1]))
    lines = [
        f"  {json.dumps(code)}: {json.dumps(value, ensure_ascii=False)}"
        for code, value in result.items()
    ]
    OUT.write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    print(f"Wrote {len(result)} airports to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

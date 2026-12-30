"""Build `web/lib/country-ids.json`: the ISO numeric id of each country outline in the bundled
world map (`world-atlas`, Natural Earth) to its two-letter code, as the Travel map needs to tint
the countries visited (S-34.37).

    python infra/scripts/build_country_ids.py countryInfo.txt

`countryInfo.txt` is GeoNames' country list (https://download.geonames.org/export/dump/, CC BY
4.0). Outlines with no ISO id (Kosovo, Northern Cyprus, Somaliland) are left out: they are never
tinted.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ATLAS = ROOT / "web" / "node_modules" / "world-atlas" / "countries-50m.json"
OUT = ROOT / "web" / "lib" / "country-ids.json"


def main(source: str) -> None:
    codes: dict[str, str] = {}
    for line in Path(source).read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or not line.strip():
            continue
        fields = line.split("\t")
        codes[fields[2]] = fields[0]  # ISO numeric → ISO alpha-2
    atlas = json.loads(ATLAS.read_text(encoding="utf-8"))
    ids = sorted({g["id"] for g in atlas["objects"]["countries"]["geometries"] if g.get("id")})
    found = {i: codes[i] for i in ids if i in codes}
    missing = [i for i in ids if i not in codes]
    OUT.write_text(json.dumps(found, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(found)} countries written to {OUT.relative_to(ROOT)}; no code for: {missing}")


if __name__ == "__main__":
    main(sys.argv[1])

"""Gmail search presets and date ranges (S-31.1, architecture §8.3).

The presets live in `<schemas_path>/email/search/v1/presets.json`, so the terms and the known
sender domains can change without touching code. `build_query` turns a preset (or the user's own
query, for `custom`) and a date range into Gmail's `q` (a preset with a start date of its own, such
as "Airline emails since 2017", uses that date whatever the range, S-34.20):

    (<term> OR <term> OR from:(<domain> OR <domain>)) <NO_PROMOTIONS> after:2025/12/23

What Gmail files under Promotions is left out, whoever sent it, so a page of 50 isn't filled with
offers (S-34.29). Gmail sometimes misfiles a bill there, so one with a PDF, or that Gmail also
files under Purchases, is kept. A custom query is sent as the user typed it.
"""

import datetime as dt
import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from app.config import get_settings

PRESETS_FILE = Path("email/search/v1/presets.json")
CUSTOM = "custom"
MAX_CUSTOM_QUERY = 500
NO_PROMOTIONS = (
    "(-category:promotions OR category:purchases OR (has:attachment filename:pdf))"  # S-34.29
)


class SearchError(ValueError):
    """An unknown preset or date range, or a custom search without a query. Safe to show."""


@dataclass(frozen=True)
class Preset:
    key: str
    label: str
    terms: tuple[str, ...]
    domains: tuple[str, ...]
    after: dt.date | None = None  # a fixed start date, instead of the chosen date range (S-34.20)


@dataclass(frozen=True)
class DateRange:
    key: str
    label: str
    months: int | None  # None: all time


@dataclass(frozen=True)
class Presets:
    presets: dict[str, Preset]
    date_ranges: dict[str, DateRange]


def _unique(items: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


@cache
def load_presets(schemas_path: Path) -> Presets:
    raw = json.loads((schemas_path / PRESETS_FILE).read_text(encoding="utf-8"))
    entries = raw["presets"]
    presets: dict[str, Preset] = {}
    for key, entry in entries.items():
        terms = list(entry["terms"])
        domains = list(entry["domains"])
        for other in entry["include"]:
            terms += entries[other]["terms"]
            domains += entries[other]["domains"]
        after = dt.date.fromisoformat(entry["after"]) if entry.get("after") else None
        presets[key] = Preset(key, entry["label"], _unique(terms), _unique(domains), after)
    ranges = {
        key: DateRange(key, entry["label"], entry["months"])
        for key, entry in raw["date_ranges"].items()
    }
    return Presets(presets, ranges)


def presets() -> Presets:
    return load_presets(get_settings().schemas_path)


def months_before(day: dt.date, months: int) -> dt.date:
    """The same day `months` earlier; the month's last day when it has no such day (29 Feb)."""
    total = day.year * 12 + day.month - 1 - months
    year, month = divmod(total, 12)
    month += 1
    for candidate in (day.day, 30, 29, 28):
        try:
            return dt.date(year, month, candidate)
        except ValueError:
            continue
    raise AssertionError("unreachable")


def build_query(preset_key: str, date_range: str, custom: str | None, today: dt.date) -> str:
    """Gmail's `q` for a preset and date range. Raises `SearchError` on unknown keys, or a
    custom search without a query."""
    found = presets()
    preset = found.presets.get(preset_key)
    if preset is None:
        raise SearchError("Unknown search.")
    when = found.date_ranges.get(date_range)
    if when is None:
        raise SearchError("Unknown date range.")
    if preset.key == CUSTOM:
        text = " ".join((custom or "").split())
        if not text:
            raise SearchError("Enter what to search for.")
        if len(text) > MAX_CUSTOM_QUERY:
            raise SearchError(f"Keep the search under {MAX_CUSTOM_QUERY} characters.")
        what = f"({text})"
    else:
        parts = list(preset.terms)
        if preset.domains:
            parts.append(f"from:({' OR '.join(preset.domains)})")
        what = f"({' OR '.join(parts)}) {NO_PROMOTIONS}"
    if preset.after is not None:
        return f"{what} after:{preset.after:%Y/%m/%d}"
    if when.months is None:
        return what
    after = months_before(today, when.months)
    return f"{what} after:{after:%Y/%m/%d}"

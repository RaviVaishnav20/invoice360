"""The extraction schema layers and the composer (S-7.1, architecture §5.1, §6.1).

An invoice is extracted against up to three JSON-schema layers, joined with `allOf`:

1. **base** (`schemas/base/invoice.v<n>.json`): the core fields every extractor fills;
2. **category** (`schemas/categories/<category>.v<n>.json`): fields under `category_fields`, and
   sometimes extra line-item fields;
3. **type extension** (`schemas/types/<key>/v<n>/`, from M2): merchant- or region-specific
   fields, under `extras`.

Layer files leave their objects open (no `additionalProperties: false`), because under `allOf`
a closed base would reject the fields another layer adds. `app.llm.schema_adapter.to_strict`
merges the layers and closes every object for GPT's strict mode; Claude gets the `allOf` form.

Region rules (`schemas/regions/<country>.md`) are prompt text, not schema: they are added to the
extraction prompt for documents from that country.
"""

import json
from functools import cache
from pathlib import Path

from app.llm.base import JsonSchema, LLMConfigError

DRAFT = "https://json-schema.org/draft/2020-12/schema"

BASE_VERSION = 1

# The category layers that exist as files, and the version of each in use. ecommerce and retail
# v2 read warranties per line (S-20.1). subscription (S-21.3) reads the service, plan, period and
# renewal date. travel (S-22.1) reads the booking reference, passengers, segments, fare breakdown,
# add-ons and hotel stay; v2 (S-22.2) also reads the airline PNRs and hotel confirmation numbers a
# booking site prints, so documents of one booking can be matched; v3 (S-34.20) the airline of
# each segment, for the Travel page; v4 (S-34.35) cab rides (`booking_type` cab, the ride as a
# segment, its city) and the train number and operator of a train or bus leg.
CATEGORY_VERSIONS: dict[str, int] = {
    "ecommerce": 2,
    "grocery": 1,
    "restaurant": 1,
    "retail": 2,
    "fuel": 1,
    "pharmacy": 1,
    "utility": 1,
    "services": 1,
    "subscription": 1,
    "travel": 4,
}
CATEGORIES = frozenset(CATEGORY_VERSIONS)
REGIONS = frozenset({"AE", "IN"})

# Keys that only make sense at a schema's root, removed from layers placed under `allOf`.
_ROOT_ONLY = ("$schema", "$id")


@cache
def load_base(schemas_path: Path, version: int = BASE_VERSION) -> JsonSchema:
    """The invoice base layer, `<schemas_path>/base/invoice.v<version>.json`."""
    return _read_json(schemas_path / "base" / f"invoice.v{version}.json")


@cache
def load_category(schemas_path: Path, category: str, version: int | None = None) -> JsonSchema:
    """A category layer, `<schemas_path>/categories/<category>.v<version>.json`; by default the
    version in use (`CATEGORY_VERSIONS`).

    `category` must be one of `CATEGORIES`; anything else (including names from triage that have
    no layer, like `other`) is a `LLMConfigError`, so callers decide what to fall back to.
    """
    if category not in CATEGORIES:
        raise LLMConfigError(f"no category layer for {category!r}")
    version = CATEGORY_VERSIONS[category] if version is None else version
    return _read_json(schemas_path / "categories" / f"{category}.v{version}.json")


@cache
def load_region_rules(schemas_path: Path, country: str | None) -> str | None:
    """The region rules for an ISO country code (`AE`, `IN`), or None for any other country."""
    if country is None or country.upper() not in REGIONS:
        return None
    path = schemas_path / "regions" / f"{country.lower()}.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LLMConfigError(
            f"could not read {path} ({type(exc).__name__}); check SCHEMAS_PATH"
        ) from None


def compose_schema(
    base: JsonSchema,
    category: JsonSchema | None = None,
    type_ext: JsonSchema | None = None,
    *,
    title: str = "invoice",
) -> JsonSchema:
    """Join the layers that are given into one JSON schema with `allOf`, base first.

    The inputs are not changed. The result validates a document only if every layer does, and
    `to_strict` turns it into one closed schema for GPT.
    """
    layers = [layer for layer in (base, category, type_ext) if layer is not None]
    return {
        "$schema": DRAFT,
        "title": title,
        "type": "object",
        "allOf": [_as_layer(layer) for layer in layers],
    }


def _as_layer(schema: JsonSchema) -> JsonSchema:
    return {key: value for key, value in schema.items() if key not in _ROOT_ONLY}


def _read_json(path: Path) -> JsonSchema:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LLMConfigError(
            f"could not read {path} ({type(exc).__name__}); check SCHEMAS_PATH"
        ) from None
    if not isinstance(schema, dict):
        raise LLMConfigError(f"{path} must hold a JSON object")
    return schema

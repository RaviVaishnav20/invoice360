"""The strict-schema adapter for GPT structured outputs: pure functions, no network."""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from app.llm import LLMConfigError
from app.llm.schema_adapter import from_strict, to_strict

COMPOSED = json.loads((Path(__file__).parent / "fixtures/composed_invoice_schema.json").read_text())

# A composed-invoice document as the original schema expects it: optional fields left out.
INVOICE: dict[str, Any] = {
    "merchant": "Amazon.ae",
    "invoice_no": None,  # required but nullable: stays null
    "date": "2026-11-03",
    "currency": "AED",
    "grand_total": 52.5,
    "payment_method": "card",
    "card_last4": "4242",
    "line_items": [
        {"description": "Bananas", "line_total": 7.5, "weight_kg": 1.5, "price_per_kg": 5.0},
        {"description": "Kettle", "qty": 1, "line_total": 45.0, "tax_amount": 2.14},
    ],
    "trn": "100123456700003",
    "seller": {"name": "Cloudtail"},
}
# The same document as GPT returns it under the strict schema: every field present.
INVOICE_STRICT: dict[str, Any] = {
    "merchant": "Amazon.ae",
    "invoice_no": None,
    "order_no": None,
    "date": "2026-11-03",
    "currency": "AED",
    "subtotal": None,
    "tax_total": None,
    "discount": None,
    "shipping": None,
    "grand_total": 52.5,
    "payment_method": "card",
    "card_last4": "4242",
    "line_items": [
        {
            "description": "Bananas",
            "qty": None,
            "unit": None,
            "unit_price": None,
            "line_total": 7.5,
            "tax_rate": None,
            "tax_amount": None,
            "weight_kg": 1.5,
            "price_per_kg": 5.0,
        },
        {
            "description": "Kettle",
            "qty": 1,
            "unit": None,
            "unit_price": None,
            "line_total": 45.0,
            "tax_rate": None,
            "tax_amount": 2.14,
            "weight_kg": None,
            "price_per_kg": None,
        },
    ],
    "loyalty_points": None,
    "trn": "100123456700003",
    "seller": {"name": "Cloudtail", "trn": None},
    "vat_breakdown": None,
}


def _walk(node: Any, path: str = "<root>") -> list[tuple[str, dict[str, Any]]]:
    """Every schema node below `node`, with its path."""
    found = [(path, node)]
    for name, sub in node.get("properties", {}).items():
        found += _walk(sub, f"{path}/{name}")
    if isinstance(node.get("items"), dict):
        found += _walk(node["items"], f"{path}/items")
    for i, sub in enumerate(node.get("anyOf", [])):
        found += _walk(sub, f"{path}/anyOf/{i}")
    return found


def assert_strict(schema: dict[str, Any]) -> None:
    """What OpenAI strict mode demands of every node."""
    Draft202012Validator.check_schema(schema)
    for path, node in _walk(schema):
        assert not {"allOf", "oneOf", "$ref", "$defs", "not", "if"} & node.keys(), path
        types = node.get("type", [])
        if "object" in ([types] if isinstance(types, str) else types):
            assert node["additionalProperties"] is False, path
            assert node["required"] == list(node["properties"]), path


# --- to_strict ---------------------------------------------------------------------------------


def test_nested_objects_and_arrays_become_strict() -> None:
    schema = {
        "type": "object",
        "properties": {
            "merchant": {"type": "string"},
            "note": {"type": "string"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "tags": {"type": "array", "items": {"type": "string"}},
                        "box": {
                            "type": "object",
                            "properties": {"w": {"type": "number"}, "h": {"type": "number"}},
                            "required": ["w"],
                        },
                    },
                    "required": ["name"],
                },
            },
        },
        "required": ["merchant", "items"],
    }

    strict = to_strict(schema)

    assert_strict(strict)
    props = strict["properties"]
    assert props["merchant"] == {"type": "string"}  # required: unchanged
    assert props["note"] == {"type": ["string", "null"]}  # optional: nullable
    assert props["items"]["type"] == "array"  # required array: not nullable
    item = props["items"]["items"]
    assert item["properties"]["name"] == {"type": "string"}
    assert item["properties"]["tags"]["type"] == ["array", "null"]
    assert item["properties"]["box"]["type"] == ["object", "null"]
    assert item["properties"]["box"]["properties"]["h"] == {"type": ["number", "null"]}
    assert item["properties"]["box"]["required"] == ["w", "h"]


def test_optional_fields_become_nullable_once() -> None:
    schema = {
        "type": "object",
        "properties": {
            "already": {"type": ["string", "null"]},
            "kind": {"enum": ["a", "b"]},
            "typed_kind": {"type": "string", "enum": ["a", "b"]},
            "fixed": {"const": "x"},
            "either": {"anyOf": [{"type": "string"}, {"type": "number"}]},
        },
    }

    props = to_strict(schema)["properties"]

    assert props["already"] == {"type": ["string", "null"]}
    assert props["kind"] == {"enum": ["a", "b", None]}
    assert props["typed_kind"] == {"type": ["string", "null"], "enum": ["a", "b", None]}
    assert props["fixed"] == {"enum": ["x", None]}
    assert props["either"]["anyOf"][-1] == {"type": "null"}


def test_unsupported_keywords_are_dropped() -> None:
    schema = {
        "type": "object",
        "title": "receipt",
        "properties": {
            "name": {"type": "string", "minLength": 1, "maxLength": 9, "description": "Shop"},
            "when": {"type": "string", "format": "date"},
            "site": {"type": "string", "format": "uri"},
            "tags": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
            "pick": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "total": {"type": "number", "minimum": 0, "default": 0},
        },
        "required": ["name", "when", "site", "tags", "pick", "total"],
    }

    strict = to_strict(schema)

    props = strict["properties"]
    assert "title" not in strict
    assert props["name"] == {"type": "string", "description": "Shop"}
    assert props["when"] == {"type": "string", "format": "date"}  # a format strict mode knows
    assert props["site"] == {"type": "string"}
    assert "uniqueItems" not in props["tags"]
    assert props["pick"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert props["total"] == {"type": "number", "minimum": 0}


def test_all_of_layers_and_refs_are_merged() -> None:
    schema = {
        "type": "object",
        "$defs": {"money": {"type": "number"}},
        "allOf": [
            {
                "properties": {
                    "total": {"$ref": "#/$defs/money"},
                    "items": {
                        "type": "array",
                        "items": {"type": "object", "properties": {"name": {"type": "string"}}},
                    },
                },
                "required": ["total"],
            },
            {
                "properties": {
                    "items": {"items": {"properties": {"kg": {"type": "number"}}}},
                    "tip": {"$ref": "#/$defs/money"},
                },
                "required": ["tip"],
            },
        ],
    }

    strict = to_strict(schema)

    assert_strict(strict)
    assert list(strict["properties"]) == ["total", "items", "tip"]
    assert strict["properties"]["total"] == {"type": "number"}
    assert strict["properties"]["tip"] == {"type": "number"}
    assert list(strict["properties"]["items"]["items"]["properties"]) == ["name", "kg"]


@pytest.mark.parametrize(
    ("schema", "message"),
    [
        (
            {"type": "object", "properties": {"x": {"type": "object"}}, "required": ["x"]},
            "open object",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "m": {
                        "type": "object",
                        "properties": {"a": {"type": "string"}},
                        "additionalProperties": {"type": "string"},
                    }
                },
            },
            "additionalProperties with a schema",
        ),
        ({"type": "object", "properties": {"x": {"type": "array"}}}, "needs 'items'"),
        ({"type": "object", "properties": {"x": {}}}, "needs a type"),
        (
            {
                "type": "object",
                "allOf": [
                    {"properties": {"x": {"type": "string"}}},
                    {"properties": {"x": {"type": "number"}}},
                ],
            },
            "disagree on 'type'",
        ),
        (
            {
                "type": "object",
                "$defs": {
                    "node": {"type": "object", "properties": {"n": {"$ref": "#/$defs/node"}}}
                },
                "properties": {"root": {"$ref": "#/$defs/node"}},
            },
            "recursive",
        ),
        ({"type": "object", "properties": {"x": {"$ref": "#/$defs/missing"}}}, "does not resolve"),
        ({"type": "object", "properties": {"x": {"$ref": "other.json"}}}, "only local"),
    ],
)
def test_schemas_strict_mode_cannot_express_raise(schema: dict[str, Any], message: str) -> None:
    with pytest.raises(LLMConfigError, match=message):
        to_strict(schema)


def test_input_schema_is_not_changed() -> None:
    before = copy.deepcopy(COMPOSED)
    to_strict(COMPOSED)
    from_strict(INVOICE_STRICT, COMPOSED)
    assert before == COMPOSED


# --- from_strict -------------------------------------------------------------------------------


def test_from_strict_drops_added_nulls_in_nested_objects_and_arrays() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": ["string", "null"]},  # optional and nullable: null is a real value
            "c": {"type": ["string", "null"]},  # required and nullable
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"x": {"type": "number"}, "y": {"type": "number"}},
                    "required": ["x"],
                },
            },
            "pick": {
                "anyOf": [
                    {"type": "object", "properties": {"k": {"type": "string"}}},
                    {"type": "string"},
                ]
            },
        },
        "required": ["c", "rows"],
    }
    strict_result = {
        "a": None,
        "b": None,
        "c": None,
        "rows": [{"x": 1, "y": None}, {"x": 2, "y": 3}],
        "pick": {"k": None},
    }

    assert from_strict(strict_result, schema) == {
        "b": None,
        "c": None,
        "rows": [{"x": 1}, {"x": 2, "y": 3}],
        "pick": {},
    }


def test_composed_invoice_schema_round_trips() -> None:
    original = Draft202012Validator(COMPOSED)
    original.validate(INVOICE)  # the fixture document is valid as the composer defines it

    strict = to_strict(COMPOSED)

    assert_strict(strict)
    Draft202012Validator(strict).validate(INVOICE_STRICT)  # what GPT may return is allowed
    back = from_strict(INVOICE_STRICT, COMPOSED)
    assert back == INVOICE
    original.validate(back)


def test_composed_invoice_strict_schema_keeps_layer_fields_and_rules() -> None:
    strict = to_strict(COMPOSED)
    props = strict["properties"]

    # Base, category and type fields all present; required ones stay non-nullable.
    assert {"merchant", "loyalty_points", "trn", "seller", "vat_breakdown"} <= props.keys()
    assert props["trn"] == {"type": "string", "pattern": "^[0-9]{15}$"}
    assert props["grand_total"] == {"type": "number", "multipleOf": 0.01}
    assert props["subtotal"] == {"type": ["number", "null"], "multipleOf": 0.01}
    assert props["invoice_no"] == {"type": ["string", "null"]}
    assert props["payment_method"]["enum"][-1] is None
    assert "weight_kg" in props["line_items"]["items"]["properties"]

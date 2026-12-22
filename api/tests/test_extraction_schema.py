"""S-7.1: the base, category and region layers, the composer and the canonical model."""

import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.config import get_settings
from app.extraction.models import InvoiceExtraction
from app.extraction.schema import (
    CATEGORIES,
    CATEGORY_VERSIONS,
    compose_schema,
    load_base,
    load_category,
    load_region_rules,
)
from app.extraction.statement_schema import (
    STATEMENT_ACCOUNT_TYPES,
    compose_statement_schema,
    load_account_layer,
    load_statement_region_rules,
    statement_account_type,
)
from app.llm.base import (
    LLMConfigError,
    SchemaValidationError,
    check_request,
    validate_output,
)
from app.llm.schema_adapter import from_strict, to_strict

FIXTURES = Path(__file__).parent / "fixtures" / "extraction"
SAMPLES = sorted(FIXTURES.glob("*.expected.json"))
TYPE_EXT_IN = json.loads((FIXTURES / "type_ext_in.json").read_text())
BASE_FIELDS = [
    "merchant",
    "invoice_no",
    "order_no",
    "date",
    "currency",
    "subtotal",
    "tax_total",
    "discount",
    "shipping",
    "grand_total",
    "payment_method",
    "card_last4",
    "line_items",
]


@pytest.fixture(scope="module")
def schemas_path() -> Path:
    return get_settings().schemas_path


def _sample(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _composed_for(sample: dict[str, Any], schemas_path: Path) -> dict[str, Any]:
    category = sample["triage"]["category"]
    return compose_schema(
        load_base(schemas_path),
        load_category(schemas_path, category) if category in CATEGORIES else None,
    )


# --- Layer files ------------------------------------------------------------------------------


def test_every_category_file_exists(schemas_path: Path) -> None:
    on_disk = {p.name.split(".")[0] for p in (schemas_path / "categories").glob("*.json")}
    assert on_disk == CATEGORIES
    for category, version in CATEGORY_VERSIONS.items():
        assert (schemas_path / "categories" / f"{category}.v{version}.json").is_file(), category
        # Versions in use before stay on disk (never change a version that has been used).
        for older in range(1, version):
            assert (schemas_path / "categories" / f"{category}.v{older}.json").is_file()


@pytest.mark.parametrize("category", [None, *sorted(CATEGORIES)])
def test_layers_are_valid_json_schemas(schemas_path: Path, category: str | None) -> None:
    layer = load_base(schemas_path) if category is None else load_category(schemas_path, category)
    Draft202012Validator.check_schema(layer)
    assert layer["type"] == "object"
    # Layers stay open, or an allOf sibling's fields would be rejected.
    assert "additionalProperties" not in layer


def test_base_requires_every_base_field_and_allows_null(schemas_path: Path) -> None:
    base = load_base(schemas_path)
    assert base["required"] == BASE_FIELDS
    for name in BASE_FIELDS[:-1]:
        assert "null" in base["properties"][name]["type"], name


def test_category_fields_are_optional_and_nullable(schemas_path: Path) -> None:
    for category in CATEGORIES:
        fields = load_category(schemas_path, category)["properties"]["category_fields"]
        assert "required" not in fields
        for name, field in fields["properties"].items():
            assert "null" in field["type"], f"{category}.{name}"


def test_unknown_category_is_a_config_error(schemas_path: Path) -> None:
    for name in ("other", "insurance", "../base/invoice"):
        with pytest.raises(LLMConfigError, match="no category layer"):
            load_category(schemas_path, name)


def test_missing_layer_file_names_schemas_path(tmp_path: Path) -> None:
    with pytest.raises(LLMConfigError, match="SCHEMAS_PATH"):
        load_base(tmp_path)


def test_region_rules(schemas_path: Path) -> None:
    ae = load_region_rules(schemas_path, "AE")
    india = load_region_rules(schemas_path, "in")
    assert ae is not None and "VAT is 5%" in ae and "TRN" in ae
    assert india is not None and "GSTIN" in india and "1,00,000.00" in india
    for text in (ae, india):
        assert "day first" in text
    assert load_region_rules(schemas_path, "US") is None
    assert load_region_rules(schemas_path, None) is None


# --- Composition ------------------------------------------------------------------------------


def test_compose_joins_layers_with_all_of(schemas_path: Path) -> None:
    base = load_base(schemas_path)
    grocery = load_category(schemas_path, "grocery")
    composed = compose_schema(base, grocery, TYPE_EXT_IN)

    assert composed["type"] == "object"
    assert [layer["title"] for layer in composed["allOf"]] == [
        base["title"],
        grocery["title"],
        TYPE_EXT_IN["title"],
    ]
    # Root-only keys are stripped from the layers; the inputs are untouched.
    assert all("$schema" not in layer for layer in composed["allOf"])
    assert "$schema" in base and "$schema" in TYPE_EXT_IN
    check_request([{"role": "user", "content": "x"}], composed, "invoice")


def test_compose_skips_missing_layers(schemas_path: Path) -> None:
    composed = compose_schema(load_base(schemas_path))
    assert len(composed["allOf"]) == 1


@pytest.mark.parametrize("category", [None, *sorted(CATEGORIES)])
@pytest.mark.parametrize("with_type", [False, True], ids=["no_type", "type_ext"])
def test_every_composition_passes_the_strict_adapter(
    schemas_path: Path, category: str | None, with_type: bool
) -> None:
    composed = compose_schema(
        load_base(schemas_path),
        load_category(schemas_path, category) if category else None,
        TYPE_EXT_IN if with_type else None,
    )
    strict = to_strict(composed)

    assert strict["additionalProperties"] is False
    assert set(strict["required"]) == set(strict["properties"])
    assert set(BASE_FIELDS) <= set(strict["properties"])
    line = strict["properties"]["line_items"]["items"]
    assert line["additionalProperties"] is False
    if category:
        fields = strict["properties"]["category_fields"]
        assert fields["additionalProperties"] is False
        # Optional category fields stay nullable, so the model can say "not printed".
        assert all("null" in f["type"] for f in fields["properties"].values() if "type" in f)
    else:
        assert "category_fields" not in strict["properties"]
    if with_type:
        extras = strict["properties"]["extras"]["properties"]
        assert set(extras) == {"gstin", "cgst", "sgst", "igst"}
        assert "hsn_code" in line["properties"]["extras"]["properties"]


def test_grocery_line_fields_merge_into_base_line_items(schemas_path: Path) -> None:
    strict = to_strict(
        compose_schema(load_base(schemas_path), load_category(schemas_path, "grocery"))
    )
    line = strict["properties"]["line_items"]["items"]["properties"]
    assert {"description", "qty", "line_total", "weighed"} <= set(line)


# --- Validating samples -----------------------------------------------------------------------


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_samples_validate_against_composed_schema(schemas_path: Path, path: Path) -> None:
    sample = _sample(path)
    extraction = sample["extraction"]
    composed = _composed_for(sample, schemas_path)

    validate_output(extraction, composed, "invoice")
    # The strict form describes the same document: fill what the sample leaves out with null,
    # as GPT would, and it comes back valid.
    strict = to_strict(composed)
    Draft202012Validator.check_schema(strict)
    restored = from_strict(_as_strict_output(extraction, strict), composed)
    validate_output(restored, composed, "invoice")


def test_ecommerce_in_sample_validates_with_a_type_extension(schemas_path: Path) -> None:
    extraction = _sample(FIXTURES / "ecommerce_in.expected.json")["extraction"]
    composed = compose_schema(
        load_base(schemas_path), load_category(schemas_path, "ecommerce"), TYPE_EXT_IN
    )
    validate_output(extraction, composed, "invoice")

    bad = {**extraction, "extras": {**extraction["extras"], "gstin": "not-a-gstin"}}
    with pytest.raises(SchemaValidationError, match="extras/gstin fails 'pattern'"):
        validate_output(bad, composed, "invoice")


@pytest.mark.parametrize(
    ("change", "rule"),
    [
        ({"grand_total": 21.0}, "grand_total fails 'type'"),
        ({"grand_total": "1,234.50"}, "grand_total fails 'pattern'"),
        ({"date": "03/04/2025"}, "date fails 'pattern'"),
        ({"currency": "Dhs"}, "currency fails 'pattern'"),
        ({"payment_method": "crypto"}, "payment_method fails 'enum'"),
        ({"card_last4": "1234567812345678"}, "card_last4 fails 'pattern'"),
    ],
)
def test_bad_base_values_fail(schemas_path: Path, change: dict[str, Any], rule: str) -> None:
    sample = _sample(FIXTURES / "grocery_ae.expected.json")
    composed = _composed_for(sample, schemas_path)
    with pytest.raises(SchemaValidationError, match=rule):
        validate_output({**sample["extraction"], **change}, composed, "invoice")


def test_missing_base_field_fails(schemas_path: Path) -> None:
    sample = _sample(FIXTURES / "grocery_ae.expected.json")
    extraction = {k: v for k, v in sample["extraction"].items() if k != "grand_total"}
    with pytest.raises(SchemaValidationError, match="fails 'required'"):
        validate_output(extraction, _composed_for(sample, schemas_path), "invoice")


def test_bad_category_value_fails(schemas_path: Path) -> None:
    sample = _sample(FIXTURES / "restaurant_ae.expected.json")
    extraction = {**sample["extraction"], "category_fields": {"order_type": "drive_through"}}
    with pytest.raises(SchemaValidationError, match="category_fields/order_type fails 'enum'"):
        validate_output(extraction, _composed_for(sample, schemas_path), "invoice")


def test_private_eval_samples_validate(schemas_path: Path) -> None:
    """Real labelled samples, when this machine has them (never in CI; evals/private/ is
    git-ignored). Only paths and rule names are reported, never values."""
    root = Path(os.environ.get("EVALS_PATH", "/evals")) / "private"
    paths = sorted(root.glob("*/*/expected.json"))
    if not paths:
        pytest.skip(f"no labelled samples under {root}")
    failures = []
    for path in paths:
        sample = _sample(path)
        if sample.get("expected_status") not in ("processed", "needs_review"):
            continue
        if sample["triage"].get("doc_kind") in ("bank_statement", "card_statement"):
            continue
        try:
            validate_output(sample["extraction"], _composed_for(sample, schemas_path), "invoice")
        except SchemaValidationError as exc:
            failures.append(f"{path.relative_to(root)}: {exc}")
    assert not failures, "\n".join(failures)


# --- Canonical model --------------------------------------------------------------------------


def test_canonical_model_reads_amounts_as_decimal() -> None:
    model = InvoiceExtraction.model_validate(
        _sample(FIXTURES / "ecommerce_in.expected.json")["extraction"]
    )
    assert model.grand_total == Decimal("117500.00")
    assert isinstance(model.grand_total, Decimal)
    assert str(model.date) == "2025-10-01"
    assert model.line_items[1].line_total == Decimal("-500.00")
    assert model.line_items[0].extras == {"hsn_code": "85171300"}
    assert model.extras["gstin"] == "27AAAPA1234A1Z5"
    assert model.category_fields["seller"] == "Example Retail Pvt Ltd"


def test_canonical_model_keeps_category_line_fields() -> None:
    model = InvoiceExtraction.model_validate(
        _sample(FIXTURES / "grocery_ae.expected.json")["extraction"]
    )
    assert model.line_items[0].model_extra == {"weighed": True}
    assert model.line_items[0].qty == Decimal("1.250")


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_canonical_model_accepts_every_sample(path: Path) -> None:
    InvoiceExtraction.model_validate(_sample(path)["extraction"])


def test_canonical_model_rejects_floats() -> None:
    with pytest.raises(ValidationError, match="not floats"):
        InvoiceExtraction.model_validate({"grand_total": 21.1})
    with pytest.raises(ValidationError):
        InvoiceExtraction.model_validate({"grand_total": "21.005"})


# --- helpers ----------------------------------------------------------------------------------


def _as_strict_output(value: Any, node: dict[str, Any]) -> Any:
    """What a strict-mode model would return for `value`: every property in the strict schema
    present (missing ones as null), and nothing the strict schema doesn't name."""
    if isinstance(value, dict) and "properties" in node:
        return {
            name: _as_strict_output(value.get(name), sub)
            for name, sub in node["properties"].items()
        }
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_as_strict_output(item, node["items"]) for item in value]
    return value


# --- Statement layers (S-25.1) ---------------------------------------------------------------


@pytest.mark.parametrize("account_type", sorted(STATEMENT_ACCOUNT_TYPES))
def test_statement_layers_compose_and_pass_the_strict_adapter(
    schemas_path: Path, account_type: str
) -> None:
    composed = compose_statement_schema(schemas_path, account_type)
    assert composed["title"] == "statement"
    for layer in composed["allOf"]:
        Draft202012Validator.check_schema(layer)
    strict = to_strict(composed)
    assert set(strict["required"]) == set(strict["properties"])
    assert {"bank", "account_last4", "period_start", "opening_balance", "transactions"} <= set(
        strict["properties"]
    )
    row = strict["properties"]["transactions"]["items"]["properties"]
    columns = {"date", "posting_date", "description", "debit", "credit", "balance", "reference"}
    card_quirks = {  # base v2 (S-25.6)
        "foreign_amount",
        "foreign_currency",
        "fx_rate",
        "fx_fee",
        "instalment_no",
        "instalments_total",
    }
    assert set(row) == columns | card_quirks
    assert strict["properties"]["account_fields"]["additionalProperties"] is False


def test_a_card_statement_validates_and_a_full_card_number_doesnt(schemas_path: Path) -> None:
    validator = Draft202012Validator(compose_statement_schema(schemas_path, "credit_card"))
    statement: dict[str, Any] = {
        "bank": "Emirates NBD",
        "account_last4": "4821",
        "account_type": "credit_card",
        "period_start": "2026-11-01",
        "period_end": "2026-11-30",
        "currency": "AED",
        "opening_balance": "1200.00",
        "closing_balance": "-50.00",
        "transactions": [
            {
                "date": "2026-11-03",
                "posting_date": None,
                "description": "CARREFOUR MOE DUBAI",
                "debit": "245.10",
                "credit": None,
                "balance": None,
                "reference": None,
            }
        ],
        "account_fields": {"due_date": "2026-12-25", "minimum_due": "100.00"},
    }
    assert list(validator.iter_errors(statement)) == []
    assert list(validator.iter_errors({**statement, "account_last4": "4111111111114821"}))


def test_statement_account_types_and_region_rules(schemas_path: Path) -> None:
    from app.models import AccountType

    assert statement_account_type(AccountType.CREDIT_CARD) == "credit_card"
    for kind in (AccountType.SAVINGS, AccountType.CURRENT, AccountType.DEBIT_CARD):
        assert statement_account_type(kind) == "bank_account"
    india = load_statement_region_rules(schemas_path, "IN")
    assert india is not None and "UPI" in india and "1,00,000.00" in india and "Dr/Cr" in india
    uae = load_statement_region_rules(schemas_path, "ae")
    assert uae is not None and "Arabic" in uae and "foreign currency" in uae
    assert load_statement_region_rules(schemas_path, "GB") is None
    with pytest.raises(LLMConfigError):
        load_account_layer(schemas_path, "savings")

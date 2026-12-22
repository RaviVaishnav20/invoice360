"""The statement schema layers and their composer (S-25.1, architecture §5.1, §9).

A statement is read against up to four JSON-schema layers, joined with `allOf` like an invoice's
(`app.extraction.schema.compose_schema`):

1. **base** (`schemas/base/statement.v<n>.json`): bank, account last 4, period, currency, balances
   and the transaction rows;
2. **account type** (`schemas/statements/<account_type>.v<n>.json`): fields under
   `account_fields`, for a bank account or a credit card;
3. **type extension** (`schemas/types/<key>/v<n>/`): bank-specific fields, under `extras`;
4. **page** (`schemas/statements/page.v<n>.json`, S-25.2): the totals printed on one page, added
   when a statement is read page by page (`app.statements.extract`).

Statement types are keyed by one of two account types (`STATEMENT_ACCOUNT_TYPES`): every kind of
account the user registers (`AccountType`) is read as one of them (`statement_account_type`).

Region rules for statements (`schemas/regions/statements/<cc>.md`) are prompt text: Dr/Cr markers,
UPI/NEFT/IMPS references, lakh grouping, FX columns, Arabic descriptions.
"""

from functools import cache
from pathlib import Path

from app.extraction.schema import REGIONS, _as_layer, _read_json, compose_schema
from app.llm.base import JsonSchema, LLMConfigError
from app.models import AccountType

STATEMENT_BASE_VERSION = 2  # v2 (S-25.6): foreign currency and instalment fields per row
PAGE_LAYER_VERSION = 1

BANK_ACCOUNT = "bank_account"
CREDIT_CARD = "credit_card"

# The account-type layers that exist as files, and the version of each in use.
ACCOUNT_TYPE_VERSIONS: dict[str, int] = {BANK_ACCOUNT: 1, CREDIT_CARD: 1}
STATEMENT_ACCOUNT_TYPES = frozenset(ACCOUNT_TYPE_VERSIONS)


def statement_account_type(account_type: AccountType | str) -> str:
    """The statement type an account's statements are read with: a credit card's own layer, and the
    bank-account layer for every other kind (a debit card's rows are on its bank account's
    statement)."""
    return CREDIT_CARD if account_type == AccountType.CREDIT_CARD else BANK_ACCOUNT


@cache
def load_statement_base(schemas_path: Path, version: int = STATEMENT_BASE_VERSION) -> JsonSchema:
    """The statement base layer, `<schemas_path>/base/statement.v<version>.json`."""
    return _read_json(schemas_path / "base" / f"statement.v{version}.json")


@cache
def load_account_layer(
    schemas_path: Path, account_type: str, version: int | None = None
) -> JsonSchema:
    """An account-type layer, `<schemas_path>/statements/<account_type>.v<version>.json`; by
    default the version in use. Anything but `STATEMENT_ACCOUNT_TYPES` is a `LLMConfigError`."""
    if account_type not in STATEMENT_ACCOUNT_TYPES:
        raise LLMConfigError(f"no statement layer for {account_type!r}")
    version = ACCOUNT_TYPE_VERSIONS[account_type] if version is None else version
    return _read_json(schemas_path / "statements" / f"{account_type}.v{version}.json")


@cache
def load_page_layer(schemas_path: Path, version: int = PAGE_LAYER_VERSION) -> JsonSchema:
    """The page layer, `<schemas_path>/statements/page.v<version>.json`."""
    return _read_json(schemas_path / "statements" / f"page.v{version}.json")


@cache
def load_statement_region_rules(schemas_path: Path, country: str | None) -> str | None:
    """The statement rules for an ISO country code (`AE`, `IN`), or None for any other country."""
    if country is None or country.upper() not in REGIONS:
        return None
    path = schemas_path / "regions" / "statements" / f"{country.lower()}.md"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise LLMConfigError(
            f"could not read {path} ({type(exc).__name__}); check SCHEMAS_PATH"
        ) from None


def compose_statement_schema(
    schemas_path: Path,
    account_type: str,
    type_ext: JsonSchema | None = None,
    *,
    page: bool = False,
) -> JsonSchema:
    """The statement base, the account-type layer and the type extension, joined with `allOf`;
    with `page`, the page layer too, for reading one page at a time."""
    schema = compose_schema(
        load_statement_base(schemas_path),
        load_account_layer(schemas_path, account_type),
        type_ext,
        title="statement",
    )
    if page:
        schema["allOf"].append(_as_layer(load_page_layer(schemas_path)))
    return schema

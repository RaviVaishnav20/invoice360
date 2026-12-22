"""Type resolution (S-10.2, architecture §5.3): exact key → alias → fuzzy merchant → generic
fallback, and the extract stage reading each invoice with the version it resolved to.

No test calls an AI service: extraction answers come from recorded fixtures.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Document, Invoice, InvoiceType, InvoiceTypeVersion, TypeStatus, User
from app.registry.resolve import MatchedBy, resolve_statement_type, resolve_type
from app.registry.seed import seed_types
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    FULL_PATH,
    fake_extract,
    fake_triage,
    path_of,
    receipt,
    triage_fixture,
    upload,
)

SCHEMAS = get_settings().schemas_path
M = MatchedBy


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


def triage(
    merchant: str | None,
    country: str | None = "AE",
    *,
    platform: str | None = None,
    doc_kind: str = "tax_invoice",
    category: str | None = "ecommerce",
    currency: str | None = None,
) -> dict[str, Any]:
    """A triage answer with the fields resolution reads."""
    if currency is None:
        currency = {"AE": "AED", "IN": "INR", "GB": "GBP"}.get(country or "")
    return {
        **triage_fixture("amazon_invoice"),
        "merchant_name": merchant,
        "platform": platform,
        "country": country,
        "currency": currency,
        "doc_kind": doc_kind,
        "category": category,
    }


# Each case: (id, triage answer, expected key, how it matched).
CASES: list[tuple[str, dict[str, Any], str | None, MatchedBy | None]] = [
    # Exact key, from the platform or the merchant name.
    ("platform", triage("Amazon.ae", platform="Amazon"), "amazon.ae.tax_invoice", M.EXACT),
    ("merchant key", triage("Myntra", "IN"), "myntra.in.tax_invoice", M.EXACT),
    # Aliases, matched by normalised name.
    ("Amazon.ae", triage("Amazon.ae"), "amazon.ae.tax_invoice", M.ALIAS),
    ("AMAZON UAE", triage("AMAZON UAE"), "amazon.ae.tax_invoice", M.ALIAS),
    ("legal form", triage("Amazon.ae FZ-LLC"), "amazon.ae.tax_invoice", M.ALIAS),
    ("Amazon India", triage("Amazon India", "IN"), "amazon.in.tax_invoice", M.ALIAS),
    (
        "legal form IN",
        triage("Myntra Designs Pvt. Ltd.", "IN"),
        "myntra.in.tax_invoice",
        M.ALIAS,
    ),
    # "Amazon" is an alias in both countries: the country decides.
    ("Amazon in AE", triage("Amazon"), "amazon.ae.tax_invoice", M.EXACT),
    ("Amazon in IN", triage("Amazon", "IN"), "amazon.in.tax_invoice", M.EXACT),
    (
        "country from currency",
        triage("Amazon India", None, currency="INR"),
        "amazon.in.tax_invoice",
        M.ALIAS,
    ),
    # Fuzzy merchant match, score >= 90.
    ("typo AE", triage("Amazn.ae"), "amazon.ae.tax_invoice", M.FUZZY),
    ("typo IN", triage("Flipkrt Internet", "IN"), "flipkart.in.tax_invoice", M.FUZZY),
    ("typo alias", triage("Myntra Desgns", "IN"), "myntra.in.tax_invoice", M.FUZZY),
    # Fallbacks: unknown store, other kind, other country, category without a layer.
    (
        "unknown store",
        triage("Carrefour", doc_kind="receipt", category="grocery"),
        "generic.ae.grocery",
        M.FALLBACK,
    ),
    ("unknown in IN", triage("Croma", "IN"), "generic.in.ecommerce", M.FALLBACK),
    (
        "other kind",
        triage("Amazon.ae", platform="Amazon", doc_kind="order_screenshot"),
        "generic.ae.ecommerce",
        M.FALLBACK,
    ),
    ("other country", triage("Myntra"), "generic.ae.ecommerce", M.FALLBACK),
    ("not close enough", triage("Amazon UAE Dubai"), "generic.ae.ecommerce", M.FALLBACK),
    ("different store", triage("Amazon Fresh"), "generic.ae.ecommerce", M.FALLBACK),
    ("travel layer", triage("Emirates", category="travel"), "generic.ae.travel", M.FALLBACK),
    ("no layer", triage("Some shop", category="other"), "generic.ae.general", M.FALLBACK),
    ("no category", triage("Some shop", category=None), "generic.ae.general", M.FALLBACK),
    ("no merchant", triage(None), "generic.ae.ecommerce", M.FALLBACK),
    # No fallback types for other countries, or with no country at all.
    ("GB", triage("Tesco", "GB"), None, None),
    ("no country", triage("Amazon.ae", None, currency="USD"), None, None),
]


@pytest.mark.parametrize(
    ("answer", "key", "matched_by"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_resolution_cases(
    seeded: Session, answer: dict[str, Any], key: str | None, matched_by: MatchedBy | None
) -> None:
    result = resolve_type(seeded, answer)
    if key is None:
        assert result is None
        return
    assert result is not None
    assert (result.key, result.matched_by) == (key, matched_by)
    assert result.provisional is (matched_by == M.FALLBACK)
    active = seeded.scalars(
        select(InvoiceTypeVersion)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == key, InvoiceTypeVersion.is_active)
    ).one()
    assert (result.version_id, result.version, result.prompt) == (
        active.id,
        active.version,
        active.prompt,
    )


def test_nothing_resolves_when_the_registry_is_empty(db: Session) -> None:
    assert resolve_type(db, triage("Amazon.ae", platform="Amazon")) is None


def test_a_disabled_type_is_skipped(seeded: Session) -> None:
    seeded.execute(
        update(InvoiceType)
        .where(InvoiceType.key == "amazon.ae.tax_invoice")
        .values(status=TypeStatus.DISABLED.value)
    )
    seeded.commit()
    result = resolve_type(seeded, triage("Amazon.ae", platform="Amazon"))
    assert result is not None
    assert (result.key, result.matched_by) == ("generic.ae.ecommerce", M.FALLBACK)


def test_a_type_without_an_active_version_is_skipped(seeded: Session) -> None:
    type_id = seeded.scalar(
        select(InvoiceType.id).where(InvoiceType.key == "amazon.ae.tax_invoice")
    )
    seeded.execute(
        update(InvoiceTypeVersion)
        .where(InvoiceTypeVersion.type_id == type_id)
        .values(is_active=False)
    )
    seeded.commit()
    result = resolve_type(seeded, triage("AMAZON UAE"))
    assert result is not None and result.key == "generic.ae.ecommerce"


def test_the_prompt_version_names_the_version_folder(seeded: Session) -> None:
    merchant = resolve_type(seeded, triage("Amazon.ae"))
    fallback = resolve_type(seeded, triage("Carrefour", category="grocery"))
    assert merchant is not None and merchant.prompt_version == "types/amazon.ae.tax_invoice/v1"
    assert fallback is not None and fallback.prompt_version == "types/generic/v4"


# --- Through the extract stage ---


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


def stored(user_id: uuid.UUID, document_id: uuid.UUID) -> tuple[dict[str, Any], Invoice]:
    with user_session(user_id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        invoice = db.scalars(select(Invoice).where(Invoice.document_id == document_id)).one()
        return document.extraction or {}, invoice


def test_an_amazon_invoice_is_read_with_its_own_type(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    version = seeded.scalars(
        select(InvoiceTypeVersion)
        .join(InvoiceType, InvoiceType.id == InvoiceTypeVersion.type_id)
        .where(InvoiceType.key == "amazon.ae.tax_invoice", InvoiceTypeVersion.is_active)
    ).one()
    fake_triage(monkeypatch, triage("AMAZON UAE", category="grocery"))
    router = fake_extract(monkeypatch, "amazon_ae")
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id) == FULL_PATH
    [request] = router.requests
    assert "Merchant rules: Amazon.ae tax invoice" in request["system"]
    assert "Document category: ecommerce" in request["system"]  # the type's, not triage's
    assert "United Arab Emirates" in request["system"]
    assert "{" not in request["system"]
    assert "seller_trn" in str(request["schema"])  # the type's extension layer
    assert request["context"].prompt_version == "types/amazon.ae.tax_invoice/v1"

    extraction, invoice = stored(asha.id, document_id)
    assert extraction["type_key"] == "amazon.ae.tax_invoice"
    assert extraction["resolved_by"] == "alias"
    assert extraction["type_version_id"] == str(version.id)
    assert extraction["schema"]["category"] == "ecommerce"
    assert extraction["provisional"] is False
    assert invoice.type_version_id == version.id
    assert invoice.provisional is False


def test_an_unknown_store_is_read_with_the_fallback_and_marked_provisional(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_triage(monkeypatch, triage("Corner Bakery", doc_kind="receipt", category="grocery"))
    router = fake_extract(monkeypatch, "grocery_ae")
    document_id = upload(asha_client, receipt())

    assert path_of(asha.id, document_id) == FULL_PATH
    [request] = router.requests
    assert "Merchant rules" not in request["system"]
    assert request["context"].prompt_version == "types/generic/v4"
    extraction, invoice = stored(asha.id, document_id)
    assert (extraction["type_key"], extraction["resolved_by"]) == ("generic.ae.grocery", "fallback")
    assert extraction["provisional"] is True
    assert invoice.provisional is True
    assert invoice.type_version_id is not None


# --- Statement types (S-25.1) ---


def add_statement_type(db: Session, key: str, aliases: list[str]) -> None:
    """A bank statement type with one active version, as seeding would add it."""
    from datetime import UTC, datetime

    from app.models import InvoiceTypeAlias
    from app.pipeline.save import normalise_merchant_name

    bank, country, account_type = key.split(".")
    type_ = InvoiceType(
        key=key,
        family="statement",
        display_name=key,
        merchant_or_bank=bank,
        country=country.upper(),
        category_or_account_type=account_type,
        doc_kind=account_type,
        origin="manual",
    )
    db.add(type_)
    db.flush()
    db.add(
        InvoiceTypeVersion(
            type_id=type_.id,
            version=1,
            prompt="Read it. {region_rules}",
            is_active=True,
            activated_at=datetime.now(UTC),
            activation="manual",
        )
    )
    for alias in aliases:
        db.add(
            InvoiceTypeAlias(
                type_id=type_.id, alias=alias, normalised_alias=normalise_merchant_name(alias)
            )
        )
    db.commit()


ENBD_CARD = "emiratesnbd.ae.credit_card"
GENERIC_CARD = "generic.ae.credit_card"
CARD, BANK = "credit_card", "bank_account"

# Each case: (id, bank names, country, account type, the account's type key, key, how).
STATEMENT_CASES: list[tuple[str, list[str | None], str, str, str | None, str, MatchedBy]] = [
    ("exact", ["Emirates NBD"], "AE", CARD, None, ENBD_CARD, M.EXACT),
    ("alias", ["ENBD"], "AE", CARD, None, ENBD_CARD, M.ALIAS),
    ("fuzzy", ["Emirats NBD"], "AE", CARD, None, ENBD_CARD, M.FUZZY),
    ("account's name", [None, "ENBD"], "AE", CARD, None, ENBD_CARD, M.ALIAS),
    ("other kind", ["Emirates NBD"], "AE", BANK, None, "generic.ae.bank_account", M.FALLBACK),
    ("other country", ["Emirates NBD"], "IN", CARD, None, "generic.in.credit_card", M.FALLBACK),
    ("unknown bank", ["Mashreq"], "AE", CARD, None, "generic.ae.credit_card", M.FALLBACK),
    ("no bank", [None], "AE", CARD, None, "generic.ae.credit_card", M.FALLBACK),
    ("account's type", ["Mashreq"], "AE", CARD, ENBD_CARD, ENBD_CARD, M.EXACT),
    ("generic gives way", ["Emirates NBD"], "AE", CARD, GENERIC_CARD, ENBD_CARD, M.EXACT),
]


@pytest.mark.parametrize(
    ("banks", "country", "account_type", "preferred", "key", "matched_by"),
    [c[1:] for c in STATEMENT_CASES],
    ids=[c[0] for c in STATEMENT_CASES],
)
def test_statement_resolution_cases(
    seeded: Session,
    banks: list[str | None],
    country: str,
    account_type: str,
    preferred: str | None,
    key: str,
    matched_by: MatchedBy,
) -> None:
    add_statement_type(seeded, ENBD_CARD, ["ENBD", "Emirates NBD Bank"])
    result = resolve_statement_type(seeded, banks, country, account_type, preferred)
    assert result is not None
    assert (result.key, result.matched_by) == (key, matched_by)
    assert result.provisional is (matched_by == M.FALLBACK)


def test_statement_resolution_needs_a_country(seeded: Session) -> None:
    assert resolve_statement_type(seeded, ["Emirates NBD"], None, "credit_card") is None


def test_invoices_never_resolve_to_a_statement_type_and_back(seeded: Session) -> None:
    add_statement_type(seeded, ENBD_CARD, ["ENBD"])
    answer = triage("Emirates NBD", doc_kind="credit_card", category=None)
    result = resolve_type(seeded, answer)
    assert result is not None and result.key == "generic.ae.general"
    # And a statement never falls back to an invoice type.
    statement = resolve_statement_type(seeded, ["Amazon"], "AE", "credit_card")
    assert statement is not None and statement.key == "generic.ae.credit_card"

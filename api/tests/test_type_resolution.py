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
from app.registry.resolve import MatchedBy, resolve_type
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

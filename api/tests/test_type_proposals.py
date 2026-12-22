"""Proposals for unknown types (S-11.1, architecture §5.4 step 1): a document read with a generic
fallback is added to the proposal for its intended key, with samples counted across all users.

No test calls an AI service: triage and extraction answers come from recorded fixtures.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Document, InvoiceType, ProposalStatus, TypeProposal, TypeStatus
from app.pipeline.extract import extract_document
from app.registry.proposals import (
    IntendedType,
    add_sample,
    claim_for_generation,
    intended_statement_type,
    intended_type,
    ready_for_generation,
)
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
    doc_kind: str | None = "tax_invoice",
    category: str | None = "grocery",
) -> dict[str, Any]:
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


def proposals(db: Session) -> list[TypeProposal]:
    db.expire_all()
    return list(db.scalars(select(TypeProposal).order_by(TypeProposal.key)))


# --- The intended key ---

KEY_CASES: list[tuple[str, dict[str, Any], str | None]] = [
    ("merchant", triage("Spinneys AE"), "spinneysae.ae.tax_invoice"),
    ("same name, other spelling", triage("SPINNEYS A.E."), "spinneysae.ae.tax_invoice"),
    ("legal form dropped", triage("Spinneys Dubai LLC"), "spinneysdubai.ae.tax_invoice"),
    ("platform first", triage("ABC Trading", platform="Noon"), "noon.ae.tax_invoice"),
    ("India", triage("Croma", "IN"), "croma.in.tax_invoice"),
    ("other kind", triage("Spinneys", doc_kind="receipt"), "spinneys.ae.receipt"),
    ("no letters in platform", triage("Lulu", platform="..."), "lulu.ae.tax_invoice"),
    ("no doc kind", triage("Spinneys", doc_kind=None), None),
    ("no country", triage("Spinneys", None), None),
    ("no name", triage(None), None),
    ("name with no ASCII", triage("كارفور"), None),
]


@pytest.mark.parametrize(
    ("answer", "key"), [c[1:] for c in KEY_CASES], ids=[c[0] for c in KEY_CASES]
)
def test_intended_key(answer: dict[str, Any], key: str | None) -> None:
    result = intended_type(answer)
    assert (result.key if result is not None else None) == key


def test_intended_type_keeps_the_name_as_printed() -> None:
    result = intended_type(triage("Spinneys AE"))
    assert result == IntendedType("spinneysae.ae.tax_invoice", "Spinneys AE", "AE", "tax_invoice")


# --- Creating and counting ---

SPINNEYS = IntendedType("spinneysae.ae.tax_invoice", "Spinneys AE", "AE", "tax_invoice")


def test_a_first_sample_creates_a_collecting_proposal(db: Session) -> None:
    document_id = uuid.uuid4()
    proposal = add_sample(db, SPINNEYS, document_id)
    db.commit()

    assert proposal is not None
    [stored] = proposals(db)
    assert (stored.key, stored.merchant, stored.country, stored.doc_kind) == (
        "spinneysae.ae.tax_invoice",
        "Spinneys AE",
        "AE",
        "tax_invoice",
    )
    assert stored.sample_documents == [document_id]
    assert stored.status == ProposalStatus.COLLECTING.value
    assert stored.attempts == 0


def test_samples_are_counted_once_each(db: Session) -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    add_sample(db, SPINNEYS, first)
    add_sample(db, SPINNEYS, first)  # the stage ran again
    db.commit()
    [proposal] = proposals(db)
    assert proposal.sample_documents == [first]
    assert not ready_for_generation(proposal)

    add_sample(db, SPINNEYS, second)
    add_sample(db, SPINNEYS, second)
    db.commit()
    [proposal] = proposals(db)
    assert proposal.sample_documents == [first, second]
    assert ready_for_generation(proposal)


def test_samples_are_still_added_after_generation_failed(db: Session) -> None:
    add_sample(db, SPINNEYS, uuid.uuid4())
    db.execute(update(TypeProposal).values(status=ProposalStatus.FAILED.value, attempts=1))
    add_sample(db, SPINNEYS, uuid.uuid4())
    db.commit()
    [proposal] = proposals(db)
    assert len(proposal.sample_documents) == 2
    assert (proposal.status, proposal.attempts) == (ProposalStatus.FAILED.value, 1)


def test_samples_still_reach_a_type_drafted_from_the_proposal(db: Session) -> None:
    add_sample(db, SPINNEYS, uuid.uuid4())
    db.add(
        InvoiceType(
            key=SPINNEYS.key,
            family="invoice",
            display_name="Spinneys tax invoice",
            merchant_or_bank="spinneysae",
            country="AE",
            category_or_account_type="grocery",
            doc_kind="tax_invoice",
            origin="generated",
        )
    )
    db.flush()
    assert add_sample(db, SPINNEYS, uuid.uuid4()) is not None
    db.commit()
    [proposal] = proposals(db)
    assert len(proposal.sample_documents) == 2


def test_no_proposal_for_a_key_that_is_already_a_type(seeded: Session) -> None:
    seeded.execute(
        update(InvoiceType)
        .where(InvoiceType.key == "amazon.ae.tax_invoice")
        .values(status=TypeStatus.DISABLED.value)
    )
    amazon = IntendedType("amazon.ae.tax_invoice", "Amazon.ae", "AE", "tax_invoice")
    assert add_sample(seeded, amazon, uuid.uuid4()) is None
    seeded.commit()
    assert proposals(seeded) == []


def test_type_min_samples_setting(monkeypatch: pytest.MonkeyPatch, db: Session) -> None:
    assert get_settings().type_min_samples == 2
    proposal = add_sample(db, SPINNEYS, uuid.uuid4())
    assert proposal is not None
    monkeypatch.setattr(get_settings(), "type_min_samples", 1)
    assert ready_for_generation(proposal)
    monkeypatch.setattr(get_settings(), "type_min_samples", 3)
    assert not ready_for_generation(proposal)


def test_a_user_session_cannot_write_proposals(db: Session) -> None:
    user = make_user(db)
    with user_session(user.id) as scoped:
        with pytest.raises(Exception, match="row-level security"):
            add_sample(scoped, SPINNEYS, uuid.uuid4())
        scoped.rollback()
    assert proposals(db) == []


# --- Through the pipeline ---


def test_two_users_spinneys_invoices_make_one_proposal_with_two_samples(
    monkeypatch: pytest.MonkeyPatch, seeded: Session
) -> None:
    asha = make_user(seeded, "asha@example.com", "Asha")
    ravi = make_user(seeded, "ravi@example.com", "Ravi")
    fake_triage(monkeypatch, triage("Spinneys AE"))
    fake_extract(monkeypatch, "grocery_ae")

    documents = []
    for user in (asha, ravi):
        with signed_in(user.email) as client:
            document_id = upload(client, receipt())
        # Read once with the fallback (then again with the new type, S-11.3).
        assert path_of(user.id, document_id)[: len(FULL_PATH)] == FULL_PATH
        documents.append(document_id)

    [proposal] = proposals(seeded)
    assert proposal.key == "spinneysae.ae.tax_invoice"
    # The second sample made it ready: the type generator (S-11.2) drafted a type, and it passed
    # its background test (S-11.3).
    assert proposal.status == ProposalStatus.ACTIVE.value
    assert sorted(proposal.sample_documents) == sorted(documents)
    assert ready_for_generation(proposal)


def test_a_known_merchant_makes_no_proposal(
    monkeypatch: pytest.MonkeyPatch, seeded: Session
) -> None:
    asha = make_user(seeded)
    fake_triage(monkeypatch, triage("AMAZON UAE", category="ecommerce"))
    fake_extract(monkeypatch, "amazon_ae")
    with signed_in(asha.email) as client:
        document_id = upload(client, receipt())
    assert path_of(asha.id, document_id) == FULL_PATH
    assert proposals(seeded) == []


def test_extracting_again_adds_no_duplicate_sample(
    monkeypatch: pytest.MonkeyPatch, seeded: Session
) -> None:
    asha = make_user(seeded)
    fake_triage(monkeypatch, triage("Spinneys AE"))
    fake_extract(monkeypatch, "grocery_ae")
    with signed_in(asha.email) as client:
        document_id = upload(client, receipt())

    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        extract_document(db, document)
        db.commit()

    [proposal] = proposals(seeded)
    assert proposal.sample_documents == [document_id]


# --- Statement proposals (S-25.1) ---


@pytest.mark.parametrize(
    ("bank", "country", "account_type", "key"),
    [
        ("Emirates NBD", "AE", "credit_card", "emiratesnbd.ae.credit_card"),
        ("HDFC Bank Ltd.", "IN", "bank_account", "hdfcbank.in.bank_account"),
        (None, "AE", "credit_card", None),
        ("Emirates NBD", None, "credit_card", None),
        ("Emirates NBD", "AE", "savings", None),  # not a statement account type
        ("***", "AE", "credit_card", None),
    ],
)
def test_intended_statement_key(
    bank: str | None, country: str | None, account_type: str, key: str | None
) -> None:
    intended = intended_statement_type(bank, country, account_type)
    assert (intended.key if intended else None) == key
    if intended is not None:
        assert intended.doc_kind == account_type


def test_statement_proposals_collect_samples_but_are_never_generated(
    monkeypatch: pytest.MonkeyPatch, db: Session
) -> None:
    monkeypatch.setattr(get_settings(), "type_min_samples", 1)
    intended = intended_statement_type("Emirates NBD", "AE", "credit_card")
    assert intended is not None
    proposal = add_sample(db, intended, uuid.uuid4())
    proposal = add_sample(db, intended, uuid.uuid4())
    assert proposal is not None and len(proposal.sample_documents) == 2
    assert not ready_for_generation(proposal)
    assert not claim_for_generation(db, proposal.id)
    db.refresh(proposal)
    assert proposal.status == ProposalStatus.COLLECTING
    # An invoice proposal with the same number of samples still is.
    invoice = add_sample(db, SPINNEYS, uuid.uuid4())
    assert invoice is not None and ready_for_generation(invoice)
    assert claim_for_generation(db, invoice.id)

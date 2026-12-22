"""The statement route (S-25.1, architecture §4, §9.1): triage sends a statement on, the identify
call names its account, the account is matched (or added, with a notification), the statement
type is resolved, and the document ends `processed` with a note.

No test calls an AI service: triage and identify answers come from recorded fixtures.
"""

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Account, Document, Notification, TypeProposal, User
from app.pipeline import tasks
from app.registry.seed import seed_types
from app.statements.accounts import ADDED_TITLE
from app.statements.identify import IDENTIFY_PAGES, PROMPT_VERSION, load_prompt, parse_header
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    fake_identify,
    fake_triage,
    path_of,
    receipt,
    statement_fixture,
    upload,
)

SCHEMAS = get_settings().schemas_path


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


def add_account(user_id: uuid.UUID, **fields: str | None) -> uuid.UUID:
    values: dict[str, str | None] = {
        "bank": "ENBD",
        "country": "AE",
        "type": "credit_card",
        "last4": "4821",
        "currency": "AED",
        **fields,
    }
    with user_session(user_id) as db:
        account = Account(user_id=user_id, status="active", **values)
        db.add(account)
        db.commit()
        return account.id


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def accounts_of(user_id: uuid.UUID) -> list[Account]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Account).order_by(Account.created_at)))


def notifications_of(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Notification).where(Notification.title == ADDED_TITLE)))


def upload_statement(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    fake_triage(monkeypatch, "enbd_card_statement")
    return upload(client, receipt())


# --- The prompt files ---


def test_the_identify_schema_is_strict_and_the_prompt_asks_only_for_last_4() -> None:
    prompt = load_prompt(SCHEMAS)
    assert set(prompt.schema["required"]) == set(prompt.schema["properties"])
    assert prompt.schema["additionalProperties"] is False
    assert prompt.schema["properties"]["account_last4"]["pattern"] == "^[0-9]{4}$"
    assert "last 4 digits" in prompt.system
    assert "{page_count}" in prompt.user


def test_the_answer_is_checked_again_in_code() -> None:
    header = parse_header(
        {
            "bank": "  Emirates   NBD ",
            "account_type": "gold_card",
            "account_last4": "4111111111114821",
            "currency": "aed",
            "card_member": None,
        }
    )
    assert header.bank == "Emirates NBD"
    assert header.account_type is None
    assert header.last4 is None  # a full number never gets through
    assert header.currency is None


# --- Routing, end to end ---


def test_a_statement_from_a_registered_card_is_matched_and_uses_a_statement_type(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    account_id = add_account(asha.id)  # "ENBD" on the account, "Emirates NBD" on the statement
    identify = fake_identify(monkeypatch, "enbd_card")
    document_id = upload_statement(asha_client, monkeypatch)

    assert path_of(asha.id, document_id)[-2:] == [
        ("triage", "extracting"),
        ("extracting", "processed"),
    ]
    document = document_of(asha.id, document_id)
    assert document.account_id == account_id
    assert document.rejection_reason == (
        "Matched to ENBD credit card ••4821. Transactions are read in a later update."
    )
    assert document.extraction is not None
    statement = document.extraction["statement"]
    assert statement["account_match"] == "matched"
    assert statement["type_key"] == "generic.ae.credit_card"
    assert statement["resolved_by"] == "fallback"
    assert statement["provisional"] is True
    assert statement["header"] == {
        "bank": "Emirates NBD",
        "account_type": "credit_card",
        "last4": "4821",
        "currency": "AED",
    }
    assert document.extraction["prompt_version"] == PROMPT_VERSION
    # The account remembers its type; no account was added.
    accounts = accounts_of(asha.id)
    assert [a.id for a in accounts] == [account_id]
    assert accounts[0].type_key == "generic.ae.credit_card"
    assert notifications_of(asha.id) == []
    # One call, with its prompt version.
    [request] = identify.requests
    assert request["context"].prompt_version == PROMPT_VERSION
    assert len(request["images"]) == 1


def test_a_bank_type_is_used_when_one_exists(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    asha: User,
    asha_client: TestClient,
    tmp_path: Path,
) -> None:
    folder = tmp_path / "types" / "emiratesnbd.ae.credit_card" / "v1"
    folder.mkdir(parents=True)
    (folder / "prompt.md").write_text("Read an Emirates NBD card statement. {region_rules}")
    (folder / "hints.json").write_text(
        '{"display_name": "Emirates NBD credit card", "family": "statement",'
        ' "account_type": "credit_card", "aliases": ["ENBD"]}'
    )
    seed_types(seeded, tmp_path)
    seeded.commit()
    add_account(asha.id)
    document_id = upload_statement(asha_client, monkeypatch)

    statement = (document_of(asha.id, document_id).extraction or {})["statement"]
    assert statement["type_key"] == "emiratesnbd.ae.credit_card"
    assert statement["resolved_by"] == "exact"
    assert statement["provisional"] is False
    assert accounts_of(asha.id)[0].type_key == "emiratesnbd.ae.credit_card"


def test_an_unknown_account_is_added_with_a_notification(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_identify(monkeypatch, "enbd_card")
    document_id = upload_statement(asha_client, monkeypatch)

    [account] = accounts_of(asha.id)
    assert (account.bank, account.country, account.type, account.last4, account.currency) == (
        "Emirates NBD",
        "AE",
        "credit_card",
        "4821",
        "AED",
    )
    assert account.card_member == "ASHA MENON"
    assert account.type_key == "generic.ae.credit_card"
    document = document_of(asha.id, document_id)
    assert document.account_id == account.id
    assert document.rejection_reason == (
        "Added Emirates NBD credit card ••4821 from this statement. "
        "Transactions are read in a later update."
    )
    [notice] = notifications_of(asha.id)
    assert notice.body == (
        "Emirates NBD credit card ••4821 was added from a statement. Check its details."
    )
    assert notice.link == "/settings#accounts"


def test_running_the_stage_again_adds_nothing_more(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_statement(asha_client, monkeypatch)
    first = document_of(asha.id, document_id)

    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        document.status = "triage"
        db.commit()
    tasks.run_stage(tasks.STAGES["extract"], str(asha.id), str(document_id))

    again = document_of(asha.id, document_id)
    assert again.status == "processed"
    assert again.account_id == first.account_id
    assert again.rejection_reason == first.rejection_reason  # still "Added …"
    assert len(accounts_of(asha.id)) == 1
    assert len(notifications_of(asha.id)) == 1


def test_a_statement_without_a_last_4_stays_unmatched(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_identify(monkeypatch, {**statement_fixture("enbd_card"), "account_last4": None})
    document_id = upload_statement(asha_client, monkeypatch)

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.account_id is None
    assert document.rejection_reason == (
        "Couldn't tell which account this statement is for. "
        "Transactions are read in a later update."
    )
    assert (document.extraction or {})["statement"]["type_key"] == "generic.ae.credit_card"
    assert accounts_of(asha.id) == []


def test_a_generic_statement_becomes_a_sample_for_its_banks_type(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_identify(monkeypatch, "hdfc_savings")
    fake_triage(monkeypatch, "card_statement")  # HDFC, IN
    first = upload(asha_client, receipt())
    second = upload(asha_client, receipt((901, 1200)))  # other bytes: not an exact duplicate

    proposal = seeded.scalars(select(TypeProposal)).one()
    seeded.refresh(proposal)
    assert proposal.key == "hdfcbank.in.bank_account"
    assert proposal.doc_kind == "bank_account"
    assert set(proposal.sample_documents) == {first, second}
    assert proposal.status == "collecting"  # held until statement checks exist (S-25.3)


def test_an_invoice_read_before_is_dropped_when_it_turns_out_to_be_a_statement(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    from app.models import Invoice

    document_id = upload(asha_client, receipt())  # read as the fake invoice
    with user_session(asha.id) as db:
        assert db.scalar(select(Invoice.id).where(Invoice.document_id == document_id))
        db.scalars(select(Document).where(Document.id == document_id)).one().status = "triage"
        db.commit()
    fake_triage(monkeypatch, "enbd_card_statement")
    tasks.run_stage(tasks.STAGES["triage"], str(asha.id), str(document_id))

    with user_session(asha.id) as db:
        assert db.scalar(select(Invoice.id).where(Invoice.document_id == document_id)) is None
    assert document_of(asha.id, document_id).account_id is not None


def test_identify_sees_only_the_first_pages(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    from tests.test_preprocess_pdf import digital_pdf

    identify = fake_identify(monkeypatch, "enbd_card")
    fake_triage(monkeypatch, "enbd_card_statement")
    pages = [[f"Emirates NBD statement page {n}", "Card ending 4821"] for n in range(1, 5)]
    files = [("files", ("statement.pdf", digital_pdf(pages), "application/pdf"))]
    response = asha_client.post("/documents", files=files)
    assert response.status_code == 201, response.text

    [request] = identify.requests
    assert len(request["images"]) == IDENTIFY_PAGES
    content = request["messages"][0]["content"]
    assert "page 2" in content and "page 3" not in content

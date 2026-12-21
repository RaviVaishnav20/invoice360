"""Service contracts (S-21.4): triage v2's `contract` kind, reading the terms, the contracts row,
"It is a contract", editing with corrections, the Subscriptions list, reminders, isolation and
the admin view. Answers come from recorded fixtures; no test calls an AI service.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.assets.reminders import remind_all
from app.config import APP_ADMIN_ROLE, get_settings
from app.contracts.terms import add_months, last4, notice_by, term_end
from app.db import get_engine, user_session
from app.documents.fixes import NOT_A_BILL_ONLY_CONTRACT
from app.documents.states import transition
from app.llm.base import SchemaValidationError, check_request
from app.llm.schema_adapter import to_strict
from app.models import (
    Contract,
    ContractCorrection,
    Document,
    DocumentStatus,
    Invoice,
    Merchant,
    Notification,
    User,
)
from app.overview import service as overview
from app.pipeline import tasks
from app.pipeline.contract import PROMPT_VERSION, load_prompt, save_contract
from app.pipeline.contract import check_model as check_contract
from app.registry.admin import system_session
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    CONTRACT_FIXTURES,
    contract_fixture,
    fake_contract,
    fake_triage,
    path_of,
    status_of,
    upload,
)
from tests.test_demo import categories  # noqa: F401 - fixture
from tests.test_subscriptions import category_id, charge, merchant, monthly_from, subs
from tests.test_view_as import admin, admin_client, statements  # noqa: F401 - fixtures

S = DocumentStatus
TODAY = dt.date(2026, 12, 15)


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(overview, "today", lambda: TODAY)


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db)


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as c:
        yield c


@pytest.fixture
def ben_client(ben: User) -> Iterator[TestClient]:
    with signed_in(ben.email) as c:
        yield c


def answer(**changes: Any) -> dict[str, Any]:
    return {**contract_fixture(), **changes}


def upload_contract(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, **changes: Any
) -> uuid.UUID:
    fake_triage(monkeypatch, "contract")
    fake_contract(monkeypatch, answer(**changes))
    return upload(client)


def contracts_of(user_id: uuid.UUID) -> list[Contract]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Contract).order_by(Contract.created_at)))


def invoices_of(user_id: uuid.UUID) -> int:
    with user_session(user_id) as db:
        return len(db.scalars(select(Invoice.id)).all())


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def make_contract(
    user_id: uuid.UUID,
    *,
    provider: str = "Etisalat",
    merchant_id: uuid.UUID | None = None,
    fee: str = "389.00",
    fee_period: str = "monthly",
    start: dt.date | None = dt.date(2026, 12, 14),
    end: dt.date | None = dt.date(2027, 12, 14),
    notice_days: int | None = 30,
    auto_renews: bool | None = True,
    status: DocumentStatus = S.PROCESSED,
) -> uuid.UUID:
    """A contract row on a document in `status`, inserted as its user."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="contract.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status=status,
            doc_kind="contract",
        )
        db.add(document)
        db.flush()
        contract = Contract(
            user_id=user_id,
            document_id=document.id,
            merchant_id=merchant_id,
            provider=provider,
            service="internet",
            plan="eLife 500",
            fee=Decimal(fee),
            currency="AED",
            fee_aed=Decimal(fee),
            fx_rate=Decimal(1),
            fee_period=fee_period,
            start_date=start,
            min_term_months=12,
            end_date=end,
            notice_days=notice_days,
            auto_renews=auto_renews,
            account_last4="4821",
        )
        db.add(contract)
        db.commit()
        return contract.id


# --- The prompt files and terms ---


def test_the_contract_schema_is_valid_and_strict_mode_accepts_it() -> None:
    prompt = load_prompt(get_settings().schemas_path)
    check_request([{"role": "user", "content": prompt.user}], prompt.schema, "contract")
    strict = to_strict(prompt.schema)
    assert set(strict["required"]) == set(strict["properties"])
    assert "{page_count}" in prompt.user and "{region_rules}" in prompt.system
    assert "{errors}" in prompt.repair


@pytest.mark.parametrize("name", sorted(p.stem for p in CONTRACT_FIXTURES.glob("*.json")))
def test_every_recorded_contract_matches_the_schema(name: str) -> None:
    schema = load_prompt(get_settings().schemas_path).schema
    assert list(Draft202012Validator(schema).iter_errors(contract_fixture(name))) == []
    check_contract(contract_fixture(name))


def test_triage_v2_knows_contracts_and_v1_is_kept() -> None:
    schemas = get_settings().schemas_path
    v1 = (schemas / "triage" / "v1" / "schema.json").read_text("utf-8")
    v2 = (schemas / "triage" / "v2" / "schema.json").read_text("utf-8")
    assert '"contract"' not in v1 and '"contract"' in v2


def test_the_end_of_the_term_and_the_notice_deadline() -> None:
    assert add_months(dt.date(2026, 1, 31), 1) == dt.date(2026, 2, 28)
    assert term_end(None, dt.date(2026, 12, 14), 12) == (dt.date(2027, 12, 14), True)
    assert term_end(dt.date(2027, 6, 1), dt.date(2026, 12, 14), 12) == (dt.date(2027, 6, 1), False)
    assert term_end(None, None, 12) == (None, False)
    assert notice_by(dt.date(2027, 12, 14), 30, True) == dt.date(2027, 11, 14)
    assert notice_by(dt.date(2027, 12, 14), 30, False) is None
    assert notice_by(dt.date(2027, 12, 14), None, True) == dt.date(2027, 12, 14)


def test_only_the_last_4_digits_of_a_number_are_kept() -> None:
    assert last4("ACC-1234-5678-4821") == "4821"
    assert last4("12") is None
    assert last4(None) is None
    assert check_contract(answer(account_last4="9876543210")).account_last4 == "3210"


# --- Triage routing and the stage ---


def test_a_contract_is_read_as_terms_and_never_as_an_invoice(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    fake_triage(monkeypatch, "contract")
    router = fake_contract(monkeypatch)
    document_id = upload(client)

    assert path_of(asha.id, document_id)[-3:] == [
        ("quality", "triage"),
        ("triage", "extracting"),
        ("extracting", "processed"),
    ]
    document = document_of(asha.id, document_id)
    assert document.doc_kind == "contract" and document.rejection_reason is None
    assert invoices_of(asha.id) == 0
    [contract] = contracts_of(asha.id)
    assert contract.document_id == document_id
    assert (contract.provider, contract.service, contract.plan) == (
        "Etisalat by e&",
        "internet",
        "eLife Unlimited 500 Mbps",
    )
    assert (contract.fee, contract.currency, contract.fee_period) == (
        Decimal("389.00"),
        "AED",
        "monthly",
    )
    assert contract.fee_aed == Decimal("389.00")
    assert contract.start_date == dt.date(2026, 12, 14)
    assert (contract.end_date, contract.end_date_estimated) == (dt.date(2027, 12, 14), True)
    assert (contract.notice_days, contract.auto_renews) == (30, True)
    assert contract.early_termination_fee == Decimal("1500.00")
    assert contract.account_last4 == "4821"
    assert contract.merchant_id is not None and contract.prompt_version == PROMPT_VERSION

    [request] = router.requests
    assert request["schema_name"] == "contract"
    assert request["context"].prompt_version == PROMPT_VERSION
    assert "{region_rules}" not in request["system"]

    detail = client.get(f"/documents/{document_id}").json()
    assert detail["contract_id"] == str(contract.id)


def test_a_terms_leaflet_is_not_a_bill_and_a_bill_is_not_a_contract(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    router = fake_contract(monkeypatch)
    fake_triage(monkeypatch, "terms_leaflet")
    leaflet = upload(client)
    assert status_of(asha.id, leaflet) == S.NOT_A_BILL
    fake_triage(monkeypatch, "amazon_invoice")
    bill = upload(client)
    assert status_of(asha.id, bill) == S.PROCESSED
    assert router.requests == [] and contracts_of(asha.id) == []
    assert invoices_of(asha.id) == 1
    assert client.get(f"/documents/{bill}").json()["contract_id"] is None


def test_an_answer_that_doesnt_load_is_repaired_once(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    fake_triage(monkeypatch, "contract")
    router = fake_contract(monkeypatch, [answer(start_date="2026-13-45"), answer()])
    document_id = upload(client)

    assert status_of(asha.id, document_id) == S.PROCESSED
    assert len(router.requests) == 2
    repair = router.requests[1]["messages"][-1]["content"]
    assert "start_date" in repair and "2026-13-45" not in repair
    assert document_of(asha.id, document_id).extraction["repaired"] is True  # type: ignore[index]


def test_a_second_bad_answer_fails_the_document(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    fake_triage(monkeypatch, "contract")
    fake_contract(monkeypatch, answer(start_date="2026-13-45"))
    document_id = upload(client)
    assert status_of(asha.id, document_id) == S.FAILED
    assert contracts_of(asha.id) == []
    with pytest.raises(SchemaValidationError):
        check_contract(answer(start_date="2026-13-45"))


def _read_again(user_id: uuid.UUID, document_id: uuid.UUID, doc_kind: str) -> None:
    """Send a finished document back through extraction, as a re-read does."""
    with user_session(user_id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        transition(db, document, S.TRIAGE, {"action": "test"})
        document.doc_kind = doc_kind
        db.commit()
    tasks.run_stage(tasks.STAGES["extract"], str(user_id), str(document_id))


def test_reading_a_contract_again_updates_the_same_row(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    document_id = upload_contract(monkeypatch, client)
    [before] = contracts_of(asha.id)
    fake_contract(monkeypatch, answer(fee="399.00"))
    _read_again(asha.id, document_id, "contract")

    [after] = contracts_of(asha.id)
    assert after.id == before.id and after.fee == Decimal("399.00")
    assert status_of(asha.id, document_id) == S.PROCESSED
    assert invoices_of(asha.id) == 0
    with user_session(asha.id) as db:
        document = db.scalars(select(Document).where(Document.id == document_id)).one()
        terms = check_contract(contract_fixture())
        assert save_contract(db, document, terms, PROMPT_VERSION) == before.id
        db.commit()
    assert len(contracts_of(asha.id)) == 1


def test_a_document_read_again_as_the_other_kind_keeps_only_that_kind(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    bill = upload(client)  # the default fixtures: an invoice
    assert invoices_of(asha.id) == 1
    _read_again(asha.id, bill, "contract")
    assert invoices_of(asha.id) == 0 and len(contracts_of(asha.id)) == 1

    _read_again(asha.id, bill, "tax_invoice")
    assert invoices_of(asha.id) == 1 and contracts_of(asha.id) == []


# --- "It is a contract" ---


def test_a_not_a_bill_document_can_be_made_a_contract(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    fake_triage(monkeypatch, "terms_leaflet")
    document_id = upload(client)
    assert status_of(asha.id, document_id) == S.NOT_A_BILL

    response = client.post(f"/documents/{document_id}/is-contract")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == S.PROCESSED and body["doc_kind"] == "contract"
    assert body["contract_id"] is not None
    document = document_of(asha.id, document_id)
    assert document.triage is not None and document.triage["user_says_contract"] is True
    assert document.triage["doc_kind"] == "not_a_bill"  # the model's answer stays on record
    assert document.rejection_reason is None
    assert path_of(asha.id, document_id)[-3:] == [
        ("not_a_bill", "triage"),
        ("triage", "extracting"),
        ("extracting", "processed"),
    ]
    assert len(contracts_of(asha.id)) == 1 and invoices_of(asha.id) == 0


def test_only_a_not_a_bill_document_can_be_made_a_contract(
    asha: User, client: TestClient, ben_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    bill = upload(client)
    response = client.post(f"/documents/{bill}/is-contract")
    assert response.status_code == 409
    assert response.json()["detail"] == NOT_A_BILL_ONLY_CONTRACT
    assert status_of(asha.id, bill) == S.PROCESSED

    fake_triage(monkeypatch, "terms_leaflet")
    leaflet = upload(client)
    assert ben_client.post(f"/documents/{leaflet}/is-contract").status_code == 404
    assert status_of(asha.id, leaflet) == S.NOT_A_BILL


# --- Viewing and editing ---


def form(**changes: Any) -> dict[str, Any]:
    base = {
        "provider": "Etisalat by e&",
        "service": "internet",
        "plan": "eLife Unlimited 500 Mbps",
        "fee": "389.00",
        "currency": "AED",
        "fee_period": "monthly",
        "start_date": "2026-12-14",
        "min_term_months": 12,
        "end_date": "2027-12-14",
        "notice_days": 30,
        "auto_renews": True,
        "early_termination_fee": "1500.00",
        "account_last4": "4821",
    }
    return {**base, **changes}


def corrections_of(user_id: uuid.UUID) -> list[tuple[str, Any, Any]]:
    with user_session(user_id) as db:
        rows = db.scalars(select(ContractCorrection).order_by(ContractCorrection.at)).all()
        return [(r.field_path, r.old_value, r.new_value) for r in rows]


def test_a_contract_shows_its_terms_and_dates(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_contract(monkeypatch, client)
    [contract] = contracts_of(asha.id)
    body = client.get(f"/contracts/{contract.id}").json()
    assert body["end_date"] == "2027-12-14" and body["end_date_estimated"] is True
    assert body["notice_by"] == "2027-11-14"
    assert body["fee"] == "389.00" and body["fee_aed"] == "389.00"
    assert body["document_status"] == S.PROCESSED and body["reviewed"] is False


def test_editing_writes_one_correction_per_changed_field(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_contract(monkeypatch, client)
    [contract] = contracts_of(asha.id)
    url = f"/contracts/{contract.id}"

    same = client.put(url, json=form())
    assert same.status_code == 200, same.text
    assert corrections_of(asha.id) == []
    assert same.json()["reviewed"] is True
    # Unchanged, the worked-out end date is still worked out.
    assert same.json()["end_date_estimated"] is True

    saved = client.put(url, json=form(fee="399.00", notice_days=60)).json()
    assert saved["fee"] == "399.00" and saved["fee_aed"] == "399.00"
    assert saved["notice_by"] == "2027-10-15"
    assert sorted(corrections_of(asha.id)) == [("fee", "389.00", "399.00"), ("notice_days", 30, 60)]
    client.put(url, json=form(fee="399.00", notice_days=60))
    assert len(corrections_of(asha.id)) == 2


def test_a_worked_out_end_follows_the_start_and_a_typed_one_stays(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_contract(monkeypatch, client)
    [contract] = contracts_of(asha.id)
    url = f"/contracts/{contract.id}"

    moved = client.put(url, json=form(start_date="2027-01-01")).json()
    assert (moved["end_date"], moved["end_date_estimated"]) == ("2028-01-01", True)

    typed = client.put(url, json=form(start_date="2027-01-01", end_date="2027-06-30")).json()
    assert (typed["end_date"], typed["end_date_estimated"]) == ("2027-06-30", False)
    longer = client.put(
        url, json=form(start_date="2027-01-01", end_date="2027-06-30", min_term_months=24)
    ).json()
    assert longer["end_date"] == "2027-06-30"

    cleared = client.put(
        url, json=form(start_date="2027-01-01", end_date=None, min_term_months=24)
    ).json()
    assert (cleared["end_date"], cleared["end_date_estimated"]) == ("2029-01-01", True)


def test_a_new_provider_moves_the_contract_to_its_merchant(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient
) -> None:
    upload_contract(monkeypatch, client)
    [contract] = contracts_of(asha.id)
    client.put(f"/contracts/{contract.id}", json=form(provider="du"))
    [after] = contracts_of(asha.id)
    with system_session() as db:
        name = db.scalar(select(Merchant.normalised_name).where(Merchant.id == after.merchant_id))
    assert name == "du"


def test_a_contract_form_is_checked_and_another_users_contract_is_hidden(
    monkeypatch: pytest.MonkeyPatch, asha: User, client: TestClient, ben_client: TestClient
) -> None:
    upload_contract(monkeypatch, client)
    [contract] = contracts_of(asha.id)
    url = f"/contracts/{contract.id}"
    assert client.put(url, json=form(account_last4="12345678")).status_code == 422
    assert client.put(url, json=form(fee="-1.00")).status_code == 422
    assert client.put(url, json=form(service="satellite")).status_code == 422
    assert ben_client.get(url).status_code == 404
    assert ben_client.put(url, json=form(fee="1.00")).status_code == 404
    assert client.get(f"/contracts/{uuid.uuid4()}").status_code == 404


# --- Isolation and the admin view ---


def test_contracts_are_isolated(clean_state: None) -> None:
    def factory(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        db.commit()  # make_contract opens its own session
        return make_contract(user_id)

    assert_isolated("contracts", factory)


def test_contract_corrections_are_isolated(clean_state: None) -> None:
    def factory(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        db.commit()
        contract_id = make_contract(user_id)
        row = ContractCorrection(
            user_id=user_id, contract_id=contract_id, field_path="fee", old_value="1", new_value="2"
        )
        db.add(row)
        db.flush()
        return row.id

    assert_isolated("contract_corrections", factory)


def test_the_admin_view_shows_provider_plan_fee_and_dates_only(asha: User) -> None:
    make_contract(asha.id)
    make_contract(asha.id, status=S.EXTRACTING)  # unfinished: not shown
    with get_engine().connect() as conn, conn.begin():
        conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
        result = conn.execute(text("SELECT * FROM admin_spending_contracts"))
        columns = set(result.keys())
        rows = result.all()
    assert columns == {
        "id",
        "user_id",
        "merchant_id",
        "provider",
        "service",
        "plan",
        "fee",
        "currency",
        "fee_aed",
        "fee_period",
        "start_date",
        "end_date",
    }
    assert len(rows) == 1


# --- Spending totals and the Subscriptions list ---


TOTAL_KEYS = ("cards", "trend", "categories", "merchants", "countries", "recent")


def totals(client: TestClient) -> dict[str, Any]:
    body = client.get("/overview").json()
    recurring = client.get("/recurring").json()
    return {
        **{k: body[k] for k in TOTAL_KEYS},
        "months": recurring["months"],
        "monthly_total": recurring["subscriptions"]["monthly_total"],
        "counted": recurring["subscriptions"]["counted"],
    }


def test_a_contract_never_changes_the_totals(
    monkeypatch: pytest.MonkeyPatch,
    asha: User,
    categories: None,  # noqa: F811 - the imported fixture
    client: TestClient,
) -> None:
    """Acceptance: Etisalat's bills show as a subscription with "Contract until", and the Overview
    and Recurring totals are the same as before the upload."""
    for day in monthly_from(dt.date(2026, 9, 20), 3):
        charge(asha.id, day, "Etisalat", "420.00", category="utility")
    charge(
        asha.id,
        dt.date(2026, 12, 9),
        "Apple",
        "10.99",
        category="subscription",
        fields={"service": "iCloud+", "period": "monthly"},
    )
    before = totals(client)
    assert "Etisalat" not in [s["name"] for s in subs(client)["items"]]

    upload_contract(monkeypatch, client, provider="Etisalat")

    assert totals(client) == before
    rows = {s["name"]: s for s in subs(client)["items"]}
    etisalat = rows["Etisalat"]
    assert etisalat["contract_ends_on"] == "2027-12-14"
    assert etisalat["contract_id"] == str(contracts_of(asha.id)[0].id)
    assert etisalat["counted"] is False and etisalat["charges"] == 3
    assert rows["iCloud+"]["counted"] is True and rows["iCloud+"]["contract_id"] is None


def test_a_subscription_that_was_counted_stays_counted_with_its_contract(
    asha: User,
    categories: None,  # noqa: F811 - the imported fixture
    client: TestClient,
) -> None:
    for day in monthly_from(dt.date(2026, 10, 15), 3):
        charge(asha.id, day, "Fitness First", "250.00", line_category=category_id("Subscriptions"))
    before = subs(client)
    make_contract(asha.id, provider="Fitness First", merchant_id=merchant("Fitness First"))
    after = subs(client)
    assert after["monthly_total"] == before["monthly_total"] and after["counted"] == 1
    [row] = after["items"]
    assert row["counted"] is True and row["contract_ends_on"] == "2027-12-14"


def test_a_contract_without_bills_is_its_own_row(asha: User, client: TestClient) -> None:
    make_contract(asha.id, provider="du", merchant_id=merchant("du"), fee="299.00")
    body = subs(client)
    [row] = body["items"]
    assert row["name"] == "du" and row["charges"] == 0
    assert row["last_invoice_id"] is None and row["last_charged_on"] is None
    assert row["amount"]["aed"] == "299.00" and row["original_amount"] == "299.00"
    assert row["period"] == "monthly" and row["counted"] is False and row["active"] is True
    assert row["contract_ends_on"] == "2027-12-14"
    assert body["counted"] == 0 and body["monthly_total"]["aed"] == "0.00"


def test_an_ended_contract_that_doesnt_renew_isnt_listed(asha: User, client: TestClient) -> None:
    make_contract(asha.id, end=dt.date(2026, 6, 1), auto_renews=False)
    make_contract(asha.id, provider="Unfinished", status=S.EXTRACTING)
    assert subs(client)["items"] == []
    make_contract(asha.id, provider="Rolling", end=dt.date(2026, 6, 1), auto_renews=True)
    assert [s["name"] for s in subs(client)["items"]] == ["Rolling"]


def test_view_as_shows_the_contract_row_from_the_views(
    asha: User,
    client: TestClient,
    admin_client: TestClient,  # noqa: F811
    statements: list[str],  # noqa: F811
) -> None:
    make_contract(asha.id, provider="du", merchant_id=merchant("du"))
    own = subs(client)
    response = admin_client.post("/admin/view-as", json={"user_id": str(asha.id)})
    assert response.status_code == 200, response.text
    assert subs(admin_client) == own
    [contract] = contracts_of(asha.id)
    assert admin_client.get(f"/contracts/{contract.id}").status_code in (403, 404)


# --- Reminders ---


def notifications_of(user_id: uuid.UUID) -> list[Notification]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Notification).order_by(Notification.created_at)))


def test_a_contract_ending_in_30_days_sends_exactly_one_reminder(asha: User) -> None:
    contract_id = make_contract(
        asha.id, end=dt.date(2027, 1, 14), auto_renews=False, notice_days=None
    )
    day = dt.date(2026, 12, 15)
    assert remind_all(day).sent == 1
    assert remind_all(day).sent == 0
    assert remind_all(day + dt.timedelta(days=1)).sent == 0
    [note] = notifications_of(asha.id)
    assert note.title == "Contract ends in 30 days: Etisalat eLife 500"
    assert note.body == "The minimum term ends on 14 Jan 2027."
    assert note.link == f"/contracts/{contract_id}"


def test_a_contract_that_renews_gets_a_notice_reminder(asha: User) -> None:
    make_contract(asha.id, end=dt.date(2027, 3, 14), notice_days=60, auto_renews=True)
    # The notice deadline is 13 Jan 2027; its reminder opens 7 days before.
    assert remind_all(dt.date(2027, 1, 5)).sent == 0
    assert remind_all(dt.date(2027, 1, 6)).sent == 1
    assert remind_all(dt.date(2027, 1, 13)).sent == 0
    [note] = notifications_of(asha.id)
    assert note.title == "Notice deadline in 7 days: Etisalat eLife 500"
    assert "13 Jan 2027" in (note.body or "")


def test_no_contract_reminder_when_turned_off_or_unfinished(
    db: Session, asha: User, client: TestClient
) -> None:
    make_contract(asha.id, end=dt.date(2027, 1, 1), status=S.EXTRACTING)
    assert remind_all(TODAY).sent == 0
    make_contract(asha.id, end=dt.date(2027, 1, 1))
    assert client.patch("/auth/me", json={"notify_contract_end": False}).status_code == 200
    assert client.get("/auth/me").json()["notify_contract_end"] is False
    assert remind_all(TODAY).sent == 0
    assert client.patch("/auth/me", json={"notify_contract_end": True}).status_code == 200
    assert remind_all(TODAY).sent == 1

"""Reading a statement page by page, end to end (S-25.2, architecture §9.3): one call per page in
parallel, the pages joined and repaired, and the statement and its transactions saved.

No test calls an AI service: page answers come from recorded fixtures, per page
(`PageRouter`), whichever order the parallel calls come in.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.config import APP_ADMIN_ROLE, get_settings
from app.db import get_engine, user_session
from app.llm.base import ContentRefused, LLMProviderError, LLMRefusalError
from app.models import (
    Account,
    Document,
    Invoice,
    Statement,
    StatementPageRead,
    Transaction,
    User,
)
from app.pipeline import tasks
from app.registry.seed import seed_types
from app.statements import extract
from tests.helpers import ADMIN_LEDGER, admin_views_reading, make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    ONE_PAGE,
    fake_identify,
    fake_statement_pages,
    fake_triage,
    receipt,
    statement_fixture,
    statement_pages_fixture,
    triage_fixture,
    upload,
)
from tests.test_preprocess_pdf import digital_pdf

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


def upload_pdf(client: TestClient, monkeypatch: pytest.MonkeyPatch, pages: int) -> uuid.UUID:
    fake_triage(monkeypatch, "enbd_card_statement")
    lines = [
        [f"Emirates NBD card statement page {n} of {pages}", f"TEXT-OF-PAGE-{n}-END"]
        for n in range(1, pages + 1)
    ]
    files = [("files", ("statement.pdf", digital_pdf(lines), "application/pdf"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def statement_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Statement | None:
    with user_session(user_id) as db:
        return db.scalar(select(Statement).where(Statement.document_id == document_id))


def transactions_of(user_id: uuid.UUID) -> list[Transaction]:
    with user_session(user_id) as db:
        return list(db.scalars(select(Transaction).order_by(Transaction.row_no)))


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def run_extract_again(user_id: uuid.UUID, document_id: uuid.UUID) -> None:
    with user_session(user_id) as db:
        db.scalars(select(Document).where(Document.id == document_id)).one().status = "triage"
        db.commit()
    tasks.run_stage(tasks.STAGES["extract"], str(user_id), str(document_id))


# --- The acceptance example ---


def test_a_12_page_statement_imports_with_exactly_the_rows_the_bank_shows(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    router = fake_statement_pages(monkeypatch, list(statement_pages_fixture("enbd_card_12")))
    document_id = upload_pdf(asha_client, monkeypatch, 12)

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason == (
        "Added Emirates NBD credit card ••4821 from this statement. 58 transactions read."
    )
    statement = statement_of(asha.id, document_id)
    assert statement is not None
    assert statement.account_id == document.account_id
    assert (statement.account_type, statement.currency, statement.page_count) == (
        "credit_card",
        "AED",
        12,
    )
    assert str(statement.period_end) == "2026-11-30"
    assert statement.total_due == Decimal("11935.11")
    assert statement.purchases == Decimal("11935.11")
    assert statement.account_fields == {"card_member": "ASHA MENON"}
    assert statement.type_key == "generic.ae.credit_card"
    assert [p["check"] for p in statement.pages] == ["ok"] * 12
    assert sum(p["repaired"] for p in statement.pages) == 2

    rows = transactions_of(asha.id)
    assert [r.row_no for r in rows] == list(range(1, 59))
    assert {r.statement_id for r in rows} == {statement.id}
    assert {r.account_id for r in rows} == {document.account_id}
    assert sum(r.amount for r in rows if r.direction == "debit") == Decimal("11935.11")
    assert [r.amount for r in rows if r.direction == "credit"] == [Decimal("1500.00")]
    # AED: the amount itself, at rate 1.
    assert all(r.amount_aed == r.amount and r.fx_rate == 1 for r in rows)

    # One call per page, each with only its own page.
    assert sorted(router.calls) == list(range(1, 13))
    assert set(router.calls.values()) == {1}
    for request in router.requests:
        n = request["page"]
        [image] = request["images"]
        assert image.label == f"Page {n} of 12."
        content = request["messages"][0]["content"]
        assert f"TEXT-OF-PAGE-{n}-END" in content
        assert content.count("TEXT-OF-PAGE-") == 1
        assert request["context"].prompt_version == "types/generic_statement/v1"
        assert "page_totals" in str(request["schema"])
        assert "{region_rules}" not in request["system"]
        assert "{account_type}" not in request["system"]
        assert "credit_card" in request["system"]

    read = (document.extraction or {})["statement"]["read"]
    assert read["pages"] == 12 and read["rows"] == 58 and read["repaired"] == 2
    assert "transactions" not in str(document.extraction)  # no rows in the document's JSON


def test_running_the_stage_again_replaces_the_rows_without_duplicates(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, list(statement_pages_fixture("enbd_card_12")))
    document_id = upload_pdf(asha_client, monkeypatch, 12)
    first = statement_of(asha.id, document_id)

    run_extract_again(asha.id, document_id)

    again = statement_of(asha.id, document_id)
    assert again is not None and first is not None
    assert again.id == first.id
    assert len(transactions_of(asha.id)) == 58
    with user_session(asha.id) as db:
        assert len(list(db.scalars(select(Statement)))) == 1
        assert len(list(db.scalars(select(Account)))) == 1


def test_pages_are_read_in_parallel(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    import threading

    seen: set[str] = set()
    pages = statement_pages_fixture("enbd_card_12")[:4]
    router = fake_statement_pages(monkeypatch, list(pages))
    inner = router.complete_structured

    def record(*args: Any, **kwargs: Any) -> Any:
        seen.add(threading.current_thread().name)
        return inner(*args, **kwargs)

    monkeypatch.setattr(router, "complete_structured", record)
    upload_pdf(asha_client, monkeypatch, 4)
    assert len(router.requests) == 4
    assert seen and all(name.startswith("statement-page") for name in seen)


# --- Repair and failure ---


def test_a_page_that_fails_the_model_check_is_repaired_once(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    assert isinstance(good, dict)
    bad = {
        **good,
        "transactions": [
            {"date": "2026-11-31", "description": "X", "debit": "1.00", "credit": "2.00"}
        ],
    }
    router = fake_statement_pages(monkeypatch, [good, [bad, good]])
    document_id = upload_pdf(asha_client, monkeypatch, 2)

    assert router.calls == {1: 1, 2: 2}
    repair = next(r for r in router.requests if r["page"] == 2 and len(r["messages"]) == 2)
    message = repair["messages"][1]["content"]
    assert "transactions/0/date" in message
    assert "2026-11-31" not in message  # paths and rule names only, never values
    assert document_of(asha.id, document_id).status == "processed"
    assert len(transactions_of(asha.id)) == 2


def test_a_page_that_still_fails_the_schema_is_saved_without_it(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    assert isinstance(good, dict)
    bad = {**good, "transactions": [{"date": "not a date", "debit": "1.00", "credit": None}]}
    fake_statement_pages(monkeypatch, [good, bad, good])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"  # S-34.31: the other pages are saved
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith("Page 2 couldn't be read by the AI model.")
    assert len(transactions_of(asha.id)) == 2
    assert kept_pages(asha.id, document_id) == [1, 3]


def test_a_statement_with_no_page_read_still_fails(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    assert isinstance(good, dict)
    bad = {**good, "transactions": [{"date": "not a date", "debit": "1.00", "credit": None}]}
    fake_statement_pages(monkeypatch, [bad, bad])
    document_id = upload_pdf(asha_client, monkeypatch, 2)

    assert document_of(asha.id, document_id).status == "failed"
    assert statement_of(asha.id, document_id) is None


def test_an_ai_error_on_one_page_fails_the_document(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    fake_statement_pages(monkeypatch, [good, LLMProviderError("boom", status_code=500)])
    document_id = upload_pdf(asha_client, monkeypatch, 2)
    assert document_of(asha.id, document_id).status == "failed"
    assert statement_of(asha.id, document_id) is None


# --- A page the model refuses (S-34.23) ---


def refused(page: int) -> ContentRefused:
    return ContentRefused(
        f"GPT returned HTTP 400: invalid_prompt (page {page})",
        status_code=400,
        error_code="invalid_prompt",
    )


def kept_pages(user_id: uuid.UUID, document_id: uuid.UUID) -> list[int]:
    with user_session(user_id) as db:
        rows = db.scalars(
            select(StatementPageRead).where(StatementPageRead.document_id == document_id)
        )
        return sorted(r.page_no for r in rows)


def requeue_at_most(monkeypatch: pytest.MonkeyPatch, times: int) -> None:
    limited = get_settings().model_copy(update={"llm_requeue_max": times})
    monkeypatch.setattr(tasks, "get_settings", lambda: limited)


def test_a_refused_page_is_put_back_on_the_queue_and_read_alone(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    router = fake_statement_pages(monkeypatch, [good, [refused(2), good], good])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    assert document_of(asha.id, document_id).status == "processed"
    assert router.calls == {1: 1, 2: 2, 3: 1}  # the stage ran again for page 2 only
    assert len(transactions_of(asha.id)) == 3
    assert kept_pages(asha.id, document_id) == []  # saved: the kept answers are deleted


def test_a_page_still_refused_is_saved_without_it_and_retry_reads_only_it(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 1)
    good = ONE_PAGE[0]
    refusals: list[dict[str, Any] | Exception] = [
        refused(2),
        LLMRefusalError("GPT declined to answer (statement_page)"),
    ]
    router = fake_statement_pages(monkeypatch, [good, refusals, good])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    # S-34.31: on its last try the statement is saved from pages 1 and 3.
    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"
    assert document.rejection_reason == (
        "Added Emirates NBD credit card ••4821 from this statement. 2 transactions read. "
        "Page 2 couldn't be read by the AI model."
    )
    assert router.calls == {1: 1, 2: 2, 3: 1}
    assert kept_pages(asha.id, document_id) == [1, 3]
    assert len(transactions_of(asha.id)) == 2
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["unread_pages"] == [2]

    router.pages[1] = good  # the model reads it now
    response = asha_client.post(f"/documents/{document_id}/retry-pages")
    assert response.status_code == 200, response.text

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert "couldn't be read" not in (document.rejection_reason or "")
    assert router.calls == {1: 1, 2: 3, 3: 1}  # pages 1 and 3 were not read again
    assert len(transactions_of(asha.id)) == 3
    assert kept_pages(asha.id, document_id) == []
    assert asha_client.get(f"/documents/{document_id}").json()["unread_pages"] == []


def test_several_refused_pages_are_all_named(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 0)
    good = ONE_PAGE[0]
    fake_statement_pages(monkeypatch, [refused(1), good, refused(3), refused(4)])
    document_id = upload_pdf(asha_client, monkeypatch, 4)

    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith("Pages 1, 3 and 4 couldn't be read by the AI model.")


def test_a_statement_with_every_page_refused_fails_naming_them(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 3)
    router = fake_statement_pages(monkeypatch, [refused(1), refused(2)])
    document_id = upload_pdf(asha_client, monkeypatch, 2)

    document = document_of(asha.id, document_id)
    assert document.status == "failed"
    assert document.rejection_reason == "Pages 1 and 2 couldn't be read by the AI model"
    # Requeued STATEMENT_REFUSED_REQUEUE_MAX (2) times, not LLM_REQUEUE_MAX (3).
    assert router.calls == {1: 3, 2: 3}
    assert statement_of(asha.id, document_id) is None


# --- One failed page doesn't fail the statement (S-34.31) ---


def test_refused_pages_are_requeued_only_statement_refused_requeue_max_times(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    limited = get_settings().model_copy(
        update={"llm_requeue_max": 10, "statement_refused_requeue_max": 1}
    )
    monkeypatch.setattr(tasks, "get_settings", lambda: limited)
    good = ONE_PAGE[0]
    router = fake_statement_pages(monkeypatch, [good, good, refused(3)])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    assert router.calls == {1: 1, 2: 1, 3: 2}  # one requeue, then saved without page 3
    assert document_of(asha.id, document_id).status == "needs_review"
    assert len(transactions_of(asha.id)) == 2


def test_a_missing_middle_page_keeps_the_page_numbers(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 0)
    good = ONE_PAGE[0]
    fake_statement_pages(monkeypatch, [good, refused(2), good])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    statement = statement_of(asha.id, document_id)
    assert statement is not None
    pages = {p["page_no"]: p for p in statement.pages}
    assert sorted(pages) == [1, 2, 3]
    assert pages[2]["read_from"] == extract.UNREAD
    assert pages[2]["rows"] == 0
    assert [t.amount_page_no for t in transactions_of(asha.id)] == [1, 3]


def test_continue_without_the_page_settles_the_statement(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 0)
    good = ONE_PAGE[0]
    router = fake_statement_pages(monkeypatch, [good, good, refused(3)])
    document_id = upload_pdf(asha_client, monkeypatch, 3)
    assert document_of(asha.id, document_id).status == "needs_review"

    response = asha_client.post(f"/documents/{document_id}/skip-pages")
    assert response.status_code == 200, response.text
    assert response.json()["unread_pages"] == []

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith("2 transactions read. Page 3 left out.")
    assert (document.extraction or {})["statement"]["read"]["pages_skipped"] == [3]
    assert kept_pages(asha.id, document_id) == []
    assert router.calls == {1: 1, 2: 1, 3: 1}  # no AI call to go on without it
    assert len(transactions_of(asha.id)) == 2

    # Nothing left to retry or skip.
    assert asha_client.post(f"/documents/{document_id}/skip-pages").status_code == 409
    assert asha_client.post(f"/documents/{document_id}/retry-pages").status_code == 409


def test_a_page_still_refused_on_retry_is_listed_again_at_once(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 0)
    good = ONE_PAGE[0]
    router = fake_statement_pages(monkeypatch, [good, refused(2)])
    document_id = upload_pdf(asha_client, monkeypatch, 2)
    requeue_at_most(monkeypatch, 5)  # a retry is never requeued, however high the limit

    response = asha_client.post(f"/documents/{document_id}/retry-pages")
    assert response.status_code == 200, response.text

    assert router.calls == {1: 1, 2: 2}  # page 2 once more, page 1 reused
    assert document_of(asha.id, document_id).status == "needs_review"
    assert asha_client.get(f"/documents/{document_id}").json()["unread_pages"] == [2]
    assert len(transactions_of(asha.id)) == 1  # replaced, not added again


def test_a_page_left_out_stays_left_out_when_read_again(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    requeue_at_most(monkeypatch, 0)
    good = ONE_PAGE[0]
    fake_statement_pages(monkeypatch, [good, refused(2)])
    document_id = upload_pdf(asha_client, monkeypatch, 2)
    assert asha_client.post(f"/documents/{document_id}/skip-pages").status_code == 200

    run_extract_again(asha.id, document_id)

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith("Page 2 left out.")


def test_retry_and_skip_need_a_statement_with_unread_pages(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_statement_pages(monkeypatch, [ONE_PAGE[0]])
    document_id = upload_pdf(asha_client, monkeypatch, 1)
    assert document_of(asha.id, document_id).status == "processed"

    for action in ("retry-pages", "skip-pages"):
        response = asha_client.post(f"/documents/{document_id}/{action}")
        assert response.status_code == 409
        assert response.json()["detail"] == "This statement has no pages waiting to be read."


def test_after_another_ai_error_a_second_run_calls_only_the_failed_page(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    error = LLMProviderError("GPT returned HTTP 500", status_code=500)
    router = fake_statement_pages(monkeypatch, [good, [error, good], good])
    document_id = upload_pdf(asha_client, monkeypatch, 3)

    # Not a refusal: no requeue, the document fails as before, but pages 1 and 3 are kept.
    document = document_of(asha.id, document_id)
    assert document.status == "failed"
    assert document.rejection_reason is None
    assert kept_pages(asha.id, document_id) == [1, 3]

    run_extract_again(asha.id, document_id)

    assert router.calls == {1: 1, 2: 2, 3: 1}
    assert document_of(asha.id, document_id).status == "processed"


def test_a_kept_page_is_read_again_when_the_request_changes(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    good = ONE_PAGE[0]
    error = LLMProviderError("GPT returned HTTP 500", status_code=500)
    router = fake_statement_pages(monkeypatch, [good, [error, good]])
    document_id = upload_pdf(asha_client, monkeypatch, 2)
    assert kept_pages(asha.id, document_id) == [1]

    with user_session(asha.id) as db:  # as a new prompt version or a new file would
        row = db.scalars(select(StatementPageRead)).one()
        row.request_hash = "0" * 64
        db.commit()
    run_extract_again(asha.id, document_id)

    assert router.calls == {1: 2, 2: 2}


def _make_page_read(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    statement_id = _make_statement(db, user_id)
    statement = db.scalars(select(Statement).where(Statement.id == statement_id)).one()
    row = StatementPageRead(
        user_id=user_id,
        document_id=statement.document_id,
        page_no=1,
        prompt_version="types/generic_statement/v1",
        request_hash="a" * 64,
        answer={"transactions": []},
    )
    db.add(row)
    db.flush()
    return row.id


def test_statement_page_reads_are_isolated(clean_state: None) -> None:
    assert_isolated("statement_page_reads", _make_page_read)


# --- Currency, other readings, the prompt files ---


def test_a_foreign_currency_statement_keeps_its_amounts_and_their_aed_value(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    fake_identify(monkeypatch, {**statement_fixture("enbd_card"), "currency": "USD"})
    good = ONE_PAGE[0]
    assert isinstance(good, dict)
    fake_statement_pages(monkeypatch, [{**good, "currency": "USD"}])
    upload_pdf(asha_client, monkeypatch, 1)

    [only] = transactions_of(asha.id)
    assert (only.amount, only.currency) == (Decimal("120.50"), "USD")
    assert only.fx_rate == Decimal("3.6725")
    assert only.amount_aed == Decimal("442.54")


def test_a_statement_read_as_an_invoice_later_loses_its_rows(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_pdf(asha_client, monkeypatch, 1)
    assert statement_of(asha.id, document_id) is not None

    fake_triage(monkeypatch)  # an invoice this time
    with user_session(asha.id) as db:
        db.scalars(select(Document).where(Document.id == document_id)).one().status = "quality"
        db.commit()
    tasks.run_stage(tasks.STAGES["triage"], str(asha.id), str(document_id))

    assert statement_of(asha.id, document_id) is None
    assert transactions_of(asha.id) == []
    with user_session(asha.id) as db:
        assert db.scalar(select(Invoice.id).where(Invoice.document_id == document_id))


def test_a_statement_from_a_country_without_types_is_finished_without_rows(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    router = fake_statement_pages(monkeypatch)
    fake_identify(monkeypatch, {**statement_fixture("enbd_card"), "currency": "GBP"})
    fake_triage(
        monkeypatch,
        {**triage_fixture("enbd_card_statement"), "country": "GB", "currency": "GBP"},
    )
    document_id = upload(asha_client, receipt())

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason is not None
    assert document.rejection_reason.endswith(
        "Its transactions can't be read yet: there is no statement type for its country."
    )
    assert router.requests == []
    assert statement_of(asha.id, document_id) is None


def test_the_page_prompt_files_and_schema() -> None:
    prompt = extract.load_prompt(SCHEMAS)
    assert "{number}" in prompt.user and "{count}" in prompt.user
    assert "{errors}" in prompt.repair
    assert "{pages}" in prompt.document_text
    from app.extraction.statement_schema import compose_statement_schema
    from app.llm.schema_adapter import to_strict

    strict = to_strict(compose_statement_schema(SCHEMAS, "credit_card", page=True))
    assert "page_totals" in strict["properties"]
    assert "account_fields" in strict["properties"]
    assert strict["additionalProperties"] is False


# --- Row-level security and the admin ---


def _make_statement(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    document = Document(
        user_id=user_id,
        source_channel="upload",
        original_filename="statement.pdf",
        mime="application/pdf",
        size_bytes=1,
        sha256=uuid.uuid4().hex * 2,
        status="processed",
    )
    db.add(document)
    db.flush()
    statement = Statement(
        user_id=user_id, document_id=document.id, account_type="credit_card", page_count=1
    )
    db.add(statement)
    db.flush()
    return statement.id


def _make_transaction(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    statement_id = _make_statement(db, user_id)
    row = Transaction(
        user_id=user_id,
        statement_id=statement_id,
        row_no=1,
        page_no=1,
        amount=Decimal("10.00"),
        direction="debit",
        currency="AED",
    )
    db.add(row)
    db.flush()
    return row.id


def test_statements_are_isolated(clean_state: None) -> None:
    assert_isolated("statements", _make_statement)


def test_transactions_are_isolated(clean_state: None) -> None:
    assert_isolated("transactions", _make_transaction)


@pytest.mark.parametrize("table", ["statements", "transactions", "statement_page_reads"])
def test_app_admin_has_no_access(asha: User, table: str) -> None:
    with user_session(asha.id) as session:
        _make_transaction(session, asha.id)
        session.commit()
    for statement in (f"SELECT 1 FROM {table}", f"DELETE FROM {table}"):  # noqa: S608
        with get_engine().connect() as conn, conn.begin():
            conn.execute(text(f"SET LOCAL ROLE {APP_ADMIN_ROLE}"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(statement))


def test_no_admin_view_shows_statements_or_transactions(owner_engine: Any) -> None:
    # Only the admin ledger, which shows statement spend lines and none of their columns (S-29.4),
    # and trip items, which read a row's type only to leave out money sent to others (S-34.27).
    assert admin_views_reading(owner_engine, "statements") == []
    assert admin_views_reading(owner_engine, "transactions") == [
        *ADMIN_LEDGER,
        "admin_spending_trip_items",
    ]
    with owner_engine.connect() as conn:
        items = conn.execute(text("SELECT * FROM admin_spending_trip_items LIMIT 0"))
        assert list(items.keys()) == ["id", "user_id", "trip_id", "invoice_id", "role", "line_id"]

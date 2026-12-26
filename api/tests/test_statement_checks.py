"""Balance checks and statement review (S-25.3, architecture §9.3).

The check functions on their own, then a statement end to end: a bank statement with one misread
amount (`enbd_current_3_misread`, the partial-failure fixture) ends `needs_review` with exactly
that row and the closing balance failing, and fixing the row on the review screen clears both.

No test calls an AI service: page answers come from recorded fixtures.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.extraction.statement_schema import BANK_ACCOUNT, CREDIT_CARD
from app.models import Document, DocumentEvent, StatementCorrection, Transaction, User
from app.models.statement import Direction
from app.registry.seed import seed_types
from app.statements.checks import (
    Check,
    CheckRow,
    Header,
    PageVerdict,
    Results,
    RowResult,
    StatementCheck,
    check_page_read,
    check_rows,
    check_statement,
    run_checks,
)
from app.statements.merge import PageCheck, merge_pages
from app.statements.models import PageTotals, StatementPage
from app.statements.review import checks_note
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import (
    fake_identify,
    fake_statement_pages,
    fake_triage,
    statement_pages_fixture,
)
from tests.test_preprocess_pdf import digital_pdf
from tests.test_statement_extract import _make_statement

SCHEMAS = get_settings().schemas_path
D = Decimal
DEBIT, CREDIT = Direction.DEBIT, Direction.CREDIT

# The row the misread fixture changes: row 12 (page 2), 624.77 read as 714.77.
MISREAD_ROW = 12
TRUE_AMOUNT = D("624.77")


def row(
    amount: str,
    direction: Direction = DEBIT,
    balance: str | None = None,
    *,
    day: int | None = None,
    page: int = 1,
) -> CheckRow:
    return CheckRow(
        date=dt.date(2026, 11, day) if day else None,
        amount=D(amount),
        direction=direction,
        balance=D(balance) if balance is not None else None,
        amount_page=page,
    )


def merged_checks(answers: str | list[dict[str, Any]], account_type: str) -> Results:
    """Run every check on recorded page answers (or a page fixture's name), joined as the
    pipeline joins them."""
    if isinstance(answers, str):
        answers = statement_pages_fixture(answers)
    pages = [StatementPage.model_validate(p) for p in answers]
    merged = merge_pages(pages, account_type)
    rows = [CheckRow(r.date, r.amount, r.direction, r.balance, r.amount_page) for r in merged.rows]
    fields = merged.account_fields
    header = Header(
        account_type=account_type,
        opening_balance=merged.header["opening_balance"],
        closing_balance=merged.header["closing_balance"],
        previous_balance=fields.previous_balance,
        total_due=fields.total_due,
        purchases=fields.purchases,
        payments=fields.payments,
        fees_and_interest=fields.fees_and_interest,
        total_debits=fields.total_debits,
        total_credits=fields.total_credits,
    )
    return run_checks(rows, header, [p.totals for p in merged.pages])


def failed_rows(results: Results) -> list[int]:
    return [n for n, r in enumerate(results.rows, 1) if r.check == Check.FAILED]


def failed_checks(results: Results) -> list[str]:
    return [c.name for c in results.statement if not c.ok]


# --- Row checks ---


def test_each_balance_is_the_one_before_plus_or_minus_the_amount() -> None:
    rows = [row("100.00", DEBIT, "900.00"), row("50.00", CREDIT, "950.00")]
    results = check_rows(rows, BANK_ACCOUNT, D("1000.00"))
    assert [r.check for r in results] == [Check.OK, Check.OK]
    assert [r.expected for r in results] == [D("900.00"), D("950.00")]


def test_one_wrong_amount_fails_only_its_own_row() -> None:
    rows = [
        row("100.00", DEBIT, "900.00"),
        row("80.00", DEBIT, "850.00"),  # really 50.00
        row("50.00", CREDIT, "900.00"),
    ]
    results = check_rows(rows, BANK_ACCOUNT, D("1000.00"))
    assert [r.check for r in results] == [Check.OK, Check.FAILED, Check.OK]
    assert results[1].expected == D("820.00")


def test_a_misread_balance_fails_its_row_and_the_next() -> None:
    rows = [
        row("100.00", DEBIT, "900.00"),
        row("50.00", DEBIT, "805.00"),  # 850.00 misread
        row("10.00", DEBIT, "840.00"),
    ]
    results = check_rows(rows, BANK_ACCOUNT, D("1000.00"))
    assert [r.check for r in results] == [Check.OK, Check.FAILED, Check.FAILED]


def test_a_row_without_a_printed_balance_carries_the_worked_out_one_on() -> None:
    rows = [row("100.00"), row("50.00"), row("25.00", CREDIT, "875.00")]
    results = check_rows(rows, BANK_ACCOUNT, D("1000.00"))
    assert [r.check for r in results] == [Check.NONE, Check.NONE, Check.OK]
    assert results[1].expected == D("850.00")


def test_a_card_balance_is_what_is_owed() -> None:
    rows = [row("100.00", DEBIT, "600.00"), row("500.00", CREDIT, "100.00")]
    results = check_rows(rows, CREDIT_CARD, D("500.00"))
    assert [r.check for r in results] == [Check.OK, Check.OK]


def test_rows_printed_newest_first_are_checked_from_the_bottom() -> None:
    rows = [
        row("25.00", CREDIT, "875.00", day=3),
        row("50.00", DEBIT, "850.00", day=2),
        row("100.00", DEBIT, "900.00", day=1),
    ]
    results = check_rows(rows, BANK_ACCOUNT, D("1000.00"))
    assert [r.check for r in results] == [Check.OK, Check.OK, Check.OK]


def test_with_no_opening_balance_the_first_balance_starts_the_chain() -> None:
    rows = [row("100.00", DEBIT, "900.00"), row("50.00", DEBIT, "850.00")]
    results = check_rows(rows, BANK_ACCOUNT, None)
    assert [r.check for r in results] == [Check.NONE, Check.OK]


# --- Statement checks ---


def test_bank_opening_plus_credits_minus_debits_is_the_closing_balance() -> None:
    rows = [row("100.00"), row("40.00", CREDIT)]
    header = Header(BANK_ACCOUNT, opening_balance=D("1000.00"), closing_balance=D("940.00"))
    assert [(c.name, c.ok) for c in check_statement(rows, header)] == [("closing_balance", True)]
    wrong = Header(BANK_ACCOUNT, opening_balance=D("1000.00"), closing_balance=D("950.00"))
    [check] = check_statement(rows, wrong)
    assert (check.printed, check.expected, check.ok) == (D("950.00"), D("940.00"), False)


def test_card_total_due_from_the_rows_and_from_its_own_summary() -> None:
    rows = [row("300.00"), row("20.00"), row("500.00", CREDIT)]
    header = Header(
        CREDIT_CARD,
        previous_balance=D("500.00"),
        total_due=D("320.00"),
        purchases=D("300.00"),
        payments=D("500.00"),
        fees_and_interest=D("20.00"),
    )
    checks = check_statement(rows, header)
    assert [(c.name, c.ok) for c in checks] == [("total_due", True), ("total_due_summary", True)]
    summary_wrong = Header(**{**header.__dict__, "purchases": D("310.00")})
    assert [c.name for c in check_statement(rows, summary_wrong) if not c.ok] == [
        "total_due_summary"
    ]


def test_printed_totals_of_debits_and_credits_are_checked() -> None:
    rows = [row("100.00"), row("40.00", CREDIT)]
    header = Header(BANK_ACCOUNT, total_debits=D("100.00"), total_credits=D("45.00"))
    assert [(c.name, c.ok) for c in check_statement(rows, header)] == [
        ("total_debits", True),
        ("total_credits", False),
    ]


def test_a_page_whose_totals_disagree_fails_the_statement() -> None:
    rows = [row("100.00", page=1), row("50.00", page=2)]
    pages = [PageTotals(total_debits=D("100.00")), PageTotals(total_debits=D("55.00"))]
    results = run_checks(rows, Header(BANK_ACCOUNT), pages)
    assert results.pages == [PageCheck.OK, PageCheck.MISMATCH]
    assert failed_checks(results) == ["page_2"]
    assert results.status == Check.FAILED


def test_nothing_printed_to_check_against() -> None:
    results = run_checks([row("10.00"), row("5.00")], Header(BANK_ACCOUNT), [PageTotals()])
    assert results.status == Check.NONE


def test_what_failed_in_one_sentence() -> None:
    def results(rows: int, totals: bool) -> Results:
        return Results(
            rows=[RowResult(Check.FAILED, None) for _ in range(rows)],
            statement=[StatementCheck("closing_balance", D(1), D(2), ok=not totals)],
            pages=[],
        )

    assert checks_note(results(0, False)) is None
    assert checks_note(results(1, False)) == "1 row doesn't add up."
    assert checks_note(results(3, False)) == "3 rows don't add up."
    assert checks_note(results(0, True)) == "The totals don't add up."
    assert checks_note(results(1, True)) == "1 row and the totals don't add up."


# --- Recorded fixtures ---


def test_the_bank_fixture_passes_every_check() -> None:
    results = merged_checks("enbd_current_3", BANK_ACCOUNT)
    assert results.status == Check.OK
    assert {r.check for r in results.rows} == {Check.OK}
    assert [(c.name, c.ok) for c in results.statement] == [("closing_balance", True)]


def test_one_changed_amount_fails_exactly_that_row_and_the_statement_total() -> None:
    results = merged_checks("enbd_current_3_misread", BANK_ACCOUNT)
    assert failed_rows(results) == [MISREAD_ROW]
    assert failed_checks(results) == ["closing_balance"]


def test_the_12_page_card_fixture_passes_and_one_changed_amount_fails_its_total() -> None:
    assert merged_checks("enbd_card_12", CREDIT_CARD).status == Check.OK

    pages = statement_pages_fixture("enbd_card_12")
    pages[4]["transactions"][1]["debit"] = "999.99"
    results = merged_checks(pages, CREDIT_CARD)
    assert failed_rows(results) == []  # a card prints no running balance
    assert failed_checks(results) == ["total_due", "page_5"]


# --- End to end: the pipeline and the review screen ---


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


def upload_bank_statement(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, fixture: str
) -> uuid.UUID:
    fake_triage(monkeypatch, "bank_statement")
    fake_identify(monkeypatch, "enbd_current")
    fake_statement_pages(monkeypatch, list(statement_pages_fixture(fixture)))
    lines = [[f"Emirates NBD account statement page {n} of 3"] for n in range(1, 4)]
    files = [("files", ("statement.pdf", digital_pdf(lines), "application/pdf"))]
    response = client.post("/documents", files=files)
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def open_statement(client: TestClient, document_id: uuid.UUID) -> dict[str, Any]:
    detail = client.get(f"/documents/{document_id}")
    assert detail.status_code == 200, detail.text
    statement_id = detail.json()["statement_id"]
    assert statement_id is not None
    response = client.get(f"/statements/{statement_id}")
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


def failing(statement: dict[str, Any]) -> tuple[list[int], list[str]]:
    rows = [t["row_no"] for t in statement["transactions"] if t["check"] == "failed"]
    checks = [c["name"] for c in statement["checks"] if not c["ok"]]
    return rows, checks


def row_body(txn: dict[str, Any], **changes: Any) -> dict[str, Any]:
    body = {k: txn[k] for k in ("date", "description", "debit", "credit", "balance")}
    return {**body, **changes}


def header_body(statement: dict[str, Any], **changes: Any) -> dict[str, Any]:
    names = (
        "opening_balance",
        "closing_balance",
        "previous_balance",
        "total_due",
        "purchases",
        "payments",
        "fees_and_interest",
        "total_debits",
        "total_credits",
    )
    return {**{n: statement[n] for n in names}, **changes}


def document_of(user_id: uuid.UUID, document_id: uuid.UUID) -> Document:
    with user_session(user_id) as db:
        return db.scalars(select(Document).where(Document.id == document_id)).one()


def test_a_statement_that_adds_up_is_processed(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3")
    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason == (
        "Added Emirates NBD current account ••3301 from this statement. 24 transactions read."
    )
    statement = open_statement(asha_client, document_id)
    assert statement["check_status"] == "ok"
    assert failing(statement) == ([], [])
    assert {t["check"] for t in statement["transactions"]} == {"ok"}
    assert (document.extraction or {})["statement"]["read"]["checks"] == "ok"


def test_a_misread_row_is_caught_shown_and_cleared_when_fixed(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3_misread")

    document = document_of(asha.id, document_id)
    assert document.status == "needs_review"
    assert document.rejection_reason == (
        "Added Emirates NBD current account ••3301 from this statement. 24 transactions read. "
        "1 row and the totals don't add up."
    )
    statement = open_statement(asha_client, document_id)
    assert statement["check_status"] == "failed"
    assert statement["editable"] is True
    assert failing(statement) == ([MISREAD_ROW], ["closing_balance"])
    bad = statement["transactions"][MISREAD_ROW - 1]
    assert (bad["page_no"], bad["debit"]) == (2, "714.77")
    assert D(bad["expected_balance"]) == D(bad["balance"]) - 90

    fixed = asha_client.put(
        f"/statements/{statement['id']}/transactions/{bad['id']}",
        json=row_body(bad, debit=str(TRUE_AMOUNT)),
    )
    assert fixed.status_code == 200, fixed.text
    after = fixed.json()
    assert after["check_status"] == "ok"
    assert after["document_status"] == "processed"
    assert failing(after) == ([], [])
    assert after["transactions"][MISREAD_ROW - 1]["amount_aed"] == str(TRUE_AMOUNT)

    document = document_of(asha.id, document_id)
    assert document.status == "processed"
    assert document.rejection_reason == (
        "Added Emirates NBD current account ••3301 from this statement. 24 transactions read."
    )
    with user_session(asha.id) as db:
        corrections = db.scalars(select(StatementCorrection)).all()
        assert [(c.field_path, c.old_value, c.new_value) for c in corrections] == [
            (f"rows.{MISREAD_ROW}.amount", "714.77", "624.77")
        ]
        last = db.scalars(
            select(DocumentEvent)
            .where(DocumentEvent.document_id == document_id)
            .order_by(DocumentEvent.at.desc(), DocumentEvent.id.desc())
        ).first()
        assert last is not None and last.to_status == "processed"

    # Breaking it again sends it back to review; saving the same row twice writes nothing more.
    again = asha_client.put(
        f"/statements/{statement['id']}/transactions/{bad['id']}",
        json=row_body(bad, debit="714.77"),
    ).json()
    assert failing(again) == ([MISREAD_ROW], ["closing_balance"])
    assert again["document_status"] == "needs_review"
    asha_client.put(
        f"/statements/{statement['id']}/transactions/{bad['id']}",
        json=row_body(bad, debit="714.77"),
    )
    with user_session(asha.id) as db:
        assert len(db.scalars(select(StatementCorrection)).all()) == 2


def test_fixing_a_printed_total_reruns_the_checks(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3")
    statement = open_statement(asha_client, document_id)
    url = f"/statements/{statement['id']}"

    wrong = asha_client.put(url, json=header_body(statement, closing_balance="41508.24")).json()
    assert failing(wrong) == ([], ["closing_balance"])
    assert wrong["document_status"] == "needs_review"

    # A wrong opening balance fails the first row too.
    opening = asha_client.put(
        url, json=header_body(wrong, closing_balance="41508.42", opening_balance="12000.00")
    ).json()
    assert failing(opening) == ([1], ["closing_balance"])

    right = asha_client.put(url, json=header_body(opening, opening_balance="12500.00")).json()
    assert right["check_status"] == "ok"
    assert right["document_status"] == "processed"
    with user_session(asha.id) as db:
        paths = [c.field_path for c in db.scalars(select(StatementCorrection))]
    assert sorted(paths) == sorted(
        ["closing_balance", "closing_balance", "opening_balance", "opening_balance"]
    )


def test_a_row_has_a_debit_or_a_credit(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3")
    statement = open_statement(asha_client, document_id)
    txn = statement["transactions"][0]
    url = f"/statements/{statement['id']}/transactions/{txn['id']}"
    for body in (
        row_body(txn, debit="1.00", credit="1.00"),
        row_body(txn, debit=None, credit=None),
        row_body(txn, debit="-5.00"),
    ):
        assert asha_client.put(url, json=body).status_code == 422


def test_a_statement_being_read_again_cant_be_edited(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3")
    statement = open_statement(asha_client, document_id)
    with user_session(asha.id) as db:
        db.scalars(select(Document).where(Document.id == document_id)).one().status = "extracting"
        db.commit()
    response = asha_client.put(f"/statements/{statement['id']}", json=header_body(statement))
    assert response.status_code == 409
    assert asha_client.get(f"/statements/{statement['id']}").json()["editable"] is False


def test_another_users_statement_is_not_found(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, db: Session, asha_client: TestClient
) -> None:
    document_id = upload_bank_statement(asha_client, monkeypatch, "enbd_current_3")
    statement = open_statement(asha_client, document_id)
    txn = statement["transactions"][0]
    ben = make_user(db, email="ben@example.com", name="Ben")
    with signed_in(ben.email) as client:
        assert client.get(f"/statements/{statement['id']}").status_code == 404
        assert client.put(f"/statements/{statement['id']}", json={}).status_code == 404
        url = f"/statements/{statement['id']}/transactions/{txn['id']}"
        assert client.put(url, json=row_body(txn)).status_code == 404
    with user_session(ben.id) as session:
        assert session.scalars(select(Transaction)).all() == []


def _make_correction(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    correction = StatementCorrection(
        user_id=user_id,
        statement_id=_make_statement(db, user_id),
        field_path="closing_balance",
        old_value="1.00",
        new_value="2.00",
    )
    db.add(correction)
    db.flush()
    return correction.id


def test_statement_corrections_are_isolated(clean_state: None) -> None:
    assert_isolated("statement_corrections", _make_correction)


# --- One page as read, on its own (S-34.24) ---


def _page(rows: list[dict[str, Any]], **fields: Any) -> StatementPage:
    return StatementPage.model_validate({"transactions": rows, **fields})


def test_a_page_whose_rows_follow_its_brought_forward_balance_is_ok() -> None:
    page = _page(
        [
            {"date": "2026-11-02", "debit": "120.50", "balance": "879.50"},
            {"date": "2026-11-05", "credit": "5000.00", "balance": "5879.50"},
        ],
        page_totals={"brought_forward": "1000.00"},
    )
    assert check_page_read(page, BANK_ACCOUNT) == PageVerdict.OK


def test_a_page_with_a_debit_read_as_a_credit_fails() -> None:
    page = _page(
        [{"date": "2026-11-02", "credit": "120.50", "balance": "879.50"}],
        opening_balance="1000.00",
    )
    assert check_page_read(page, BANK_ACCOUNT) == PageVerdict.FAILED


def test_without_a_starting_balance_the_rows_are_checked_from_the_first_printed_one() -> None:
    rows = [
        {"date": "2026-11-02", "debit": "100.00", "balance": "900.00"},
        {"date": "2026-11-03", "debit": "50.00", "balance": "850.00"},
    ]
    assert check_page_read(_page(rows), BANK_ACCOUNT) == PageVerdict.OK
    rows[1]["balance"] = "805.00"
    assert check_page_read(_page(rows), BANK_ACCOUNT) == PageVerdict.FAILED


def test_rows_printed_newest_first_are_checked_from_the_bottom_up() -> None:
    page = _page(
        [
            {"date": "2026-11-05", "debit": "50.00", "balance": "850.00"},
            {"date": "2026-11-02", "debit": "100.00", "balance": "900.00"},
        ],
        opening_balance="1000.00",
    )
    assert check_page_read(page, BANK_ACCOUNT) == PageVerdict.OK


def test_on_a_card_a_charge_adds_to_the_previous_balance() -> None:
    row = {"date": "2026-11-02", "debit": "200.00", "balance": "1200.00"}
    card = _page([row], account_fields={"previous_balance": "1000.00"})
    assert check_page_read(card, CREDIT_CARD) == PageVerdict.OK
    # On a bank account the same row takes money out: 1000.00 - 200.00 isn't 1200.00.
    bank = _page([row], opening_balance="1000.00")
    assert check_page_read(bank, CREDIT_CARD) == PageVerdict.OK
    assert check_page_read(bank, BANK_ACCOUNT) == PageVerdict.FAILED


def test_printed_page_totals_that_disagree_with_the_rows_fail() -> None:
    rows = [{"date": "2026-11-02", "debit": "120.50"}, {"date": "2026-11-03", "debit": "10.00"}]
    assert (
        check_page_read(_page(rows, page_totals={"total_debits": "130.50"}), BANK_ACCOUNT)
        == PageVerdict.OK
    )
    assert (
        check_page_read(_page(rows, page_totals={"total_debits": "135.50"}), BANK_ACCOUNT)
        == PageVerdict.FAILED
    )


def test_a_page_with_nothing_to_check_against_is_unchecked() -> None:
    page = _page([{"date": "2026-11-02", "debit": "120.50"}])
    assert check_page_read(page, BANK_ACCOUNT) == PageVerdict.UNCHECKED
    summary = _page([], bank="Emirates NBD", period_end="2026-11-30")
    assert check_page_read(summary, BANK_ACCOUNT) == PageVerdict.UNCHECKED


def test_a_row_cut_by_the_page_edge_is_left_out() -> None:
    page = _page(
        [
            {"date": "2026-11-02", "debit": "100.00", "balance": "900.00"},
            {"description": "CONTINUED ON NEXT PAGE"},
        ],
        opening_balance="1000.00",
    )
    assert check_page_read(page, BANK_ACCOUNT) == PageVerdict.OK


def test_a_page_that_gave_nothing_is_empty() -> None:
    assert check_page_read(_page([]), BANK_ACCOUNT) == PageVerdict.EMPTY

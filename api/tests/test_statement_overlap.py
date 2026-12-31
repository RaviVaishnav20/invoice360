"""Overlapping statements and month coverage (S-25.5, architecture §9.1, §9.3).

The matching rules on their own, the month arithmetic on its own, then the acceptance example end
to end: January uploaded twice and a Jan-Feb statement add no duplicate, and March shows as
missing. Deleting, reading again and correcting a statement keep the marks right.

S-36.4: two equal charges a day apart on consecutive statements are two charges, "Not a repeat"
keeps a row counted, and deleting a split upload works out the accounts its parts used again.

No test calls an AI service: page answers are made up here and served by `PageRouter`.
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
from app.models import Document, Statement, Transaction, User
from app.registry.seed import seed_types
from app.statements.coverage import Gap, MonthStatus, gaps_of, months_covered
from app.statements.overlap import mark_duplicates, similar
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import fake_statement_pages, fake_triage
from tests.test_preprocess_pdf import digital_pdf
from tests.test_statement_extract import run_extract_again

SCHEMAS = get_settings().schemas_path
D = Decimal
COVERED, PARTIAL, MISSING = MonthStatus.COVERED, MonthStatus.PARTIAL, MonthStatus.MISSING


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


# --- Matching ---


def txn(
    amount: str,
    day: int,
    description: str | None = "CARREFOUR MOE",
    *,
    direction: str = "debit",
    reference: str | None = None,
    post_day: int | None = None,
    balance: str | None = None,
    not_repeat: bool = False,
) -> Transaction:
    return Transaction(
        id=uuid.uuid4(),
        amount=D(amount),
        direction=direction,
        txn_date=dt.date(2026, 1, day),
        post_date=dt.date(2026, 1, post_day) if post_day else None,
        description_raw=description,
        reference=reference,
        balance_after=D(balance) if balance else None,
        not_repeat=not_repeat,
    )


def duplicates(*statements: list[Transaction]) -> list[list[bool]]:
    found = mark_duplicates(statements)
    return [[found[r.id] is not None for r in rows] for rows in statements]


def test_a_repeated_statement_marks_every_row_of_the_later_one() -> None:
    first = [txn("120.50", 3), txn("15.00", 4, "STARBUCKS")]
    again = [txn("120.50", 3), txn("15.00", 4, "STARBUCKS")]
    assert duplicates(first, again) == [[False, False], [True, True]]
    found = mark_duplicates([first, again])
    assert [found[r.id] for r in again] == [r.id for r in first]


def with_balance(row: Transaction, balance: str) -> Transaction:
    row.balance_after = D(balance)
    return row


def test_the_same_balance_is_the_same_row_whatever_it_is_called() -> None:
    first = [with_balance(txn("5000.00", 3, "-01-2026 14:08:52 ABU DHABI AE"), "1200.00")]
    atm = [with_balance(txn("5000.00", 5, "UAE SWITCH ATM WITHDRAWAL"), "1200.00")]
    assert duplicates(first, atm) == [[False], [True]]
    other = [with_balance(txn("5000.00", 5, "UAE SWITCH ATM WITHDRAWAL"), "900.00")]
    assert duplicates(first, other) == [[False], [False]]


def test_the_same_balance_far_apart_needs_the_same_wording() -> None:
    first = [with_balance(txn("0.61", 1, "PROFIT PAID"), "19037.18")]
    later = [with_balance(txn("0.61", 15, "PROFIT PAID"), "19037.18")]
    assert duplicates(first, later) == [[False], [True]]
    reworded = [with_balance(txn("0.61", 15, "CASHBACK"), "19037.18")]
    assert duplicates(first, reworded) == [[False], [False]]


def test_equal_payments_on_one_day_pair_by_their_balance() -> None:
    first = [
        with_balance(txn("26.00", 4, "YANGO"), "100.00"),
        with_balance(txn("26.00", 4, "YANGO"), "74.00"),
    ]
    again = [with_balance(txn("26.00", 4, "YANGO"), "74.00")]
    assert mark_duplicates([first, again])[again[0].id] == first[1].id


def test_equal_rows_inside_one_statement_are_two_transactions() -> None:
    coffees = [txn("15.00", 4, "STARBUCKS"), txn("15.00", 4, "STARBUCKS")]
    again = [txn("15.00", 4, "STARBUCKS"), txn("15.00", 4, "STARBUCKS")]
    more = [txn("15.00", 4, "STARBUCKS") for _ in range(3)]
    # Each copy pairs one to one: two match two; of three, the third is new.
    assert duplicates(coffees) == [[False, False]]
    assert duplicates(coffees, again) == [[False, False], [True, True]]
    assert duplicates(coffees, more) == [[False, False], [True, True, False]]


def test_a_third_copy_repeats_the_first_too() -> None:
    assert duplicates([txn("9.00", 2)], [txn("9.00", 2)], [txn("9.00", 2)]) == [
        [False],
        [True],
        [True],
    ]


def test_amount_direction_and_date_must_agree() -> None:
    first = [txn("120.50", 3)]
    assert duplicates(first, [txn("120.51", 3)])[1] == [False]
    assert duplicates(first, [txn("120.50", 3, direction="credit")])[1] == [False]
    assert duplicates(first, [txn("120.50", 4)])[1] == [False]


def test_a_posting_date_on_one_matches_the_transaction_date_on_the_other() -> None:
    pdf = [txn("120.50", 3, post_day=5)]
    export = [txn("120.50", 5)]  # the export prints only the posting date
    assert duplicates(pdf, export)[1] == [True]


def test_two_posting_dates_must_be_the_same() -> None:
    """S-36.4: a toll on the 30th posted the 31st, and another on the 31st posted the 1st, share
    a date, but each statement printed its own posting date: two tolls."""
    first = [txn("50.00", 30, "SALIK DUBAI", post_day=31)]
    later = txn("50.00", 31, "SALIK DUBAI")
    later.post_date = dt.date(2026, 2, 1)
    assert duplicates(first, [later])[1] == [False]
    assert duplicates(first, [txn("50.00", 30, "SALIK DUBAI", post_day=31)])[1] == [True]
    # One without a posting date still matches on the other's.
    assert duplicates(first, [txn("50.00", 31, "SALIK DUBAI")])[1] == [True]


def test_a_different_running_balance_rules_a_match_out() -> None:
    first = [txn("50.00", 30, "SALIK DUBAI", balance="1000.00")]
    assert duplicates(first, [txn("50.00", 30, "SALIK DUBAI", balance="950.00")])[1] == [False]
    assert duplicates(first, [txn("50.00", 30, "SALIK DUBAI", balance="1000.00")])[1] == [True]
    assert duplicates(first, [txn("50.00", 30, "SALIK DUBAI")])[1] == [True]


def test_a_row_that_is_not_a_repeat_is_never_marked() -> None:
    first = [txn("9.00", 2)]
    kept = [txn("9.00", 2, not_repeat=True)]
    third = [txn("9.00", 2), txn("9.00", 2)]
    # The third statement's two rows repeat the first's and the kept row, one each.
    assert duplicates(first, kept, third) == [[False], [False], [True, True]]


def test_references_decide_when_both_rows_have_one() -> None:
    first = [txn("500.00", 6, "TRANSFER", reference="FT2601-0042")]
    assert duplicates(first, [txn("500.00", 6, "TRANSFER", reference="FT26010042")])[1] == [True]
    # Same amount, day and words, another transfer.
    assert duplicates(first, [txn("500.00", 6, "TRANSFER", reference="FT2601-0043")])[1] == [False]
    # Without a reference on one side, the description decides.
    assert duplicates(first, [txn("500.00", 6, "TRANSFER")])[1] == [True]


def test_descriptions_alike_match_and_different_ones_dont() -> None:
    assert similar("CARREFOUR MOE", "Carrefour  MOE")
    assert similar("POS-CARREFOUR MOE DUBAI AE", "POS CARREFOUR MOE DUBAI")  # cut short
    assert similar("NOON.COM", "NOON COM")
    assert similar(None, "")
    assert not similar("CARREFOUR MOE", "LULU HYPERMARKET")
    assert not similar("ADNOC", None)
    first = [txn("50.00", 7, "ADNOC 123")]
    assert duplicates(first, [txn("50.00", 7, "ENOC 987")])[1] == [False]


# --- Coverage ---


def day(month: int, d: int, year: int = 2026) -> dt.date:
    return dt.date(year, month, d)


def statuses(periods: list[tuple[dt.date, dt.date]], today: dt.date) -> dict[str, str]:
    return {m.month.strftime("%Y-%m"): m.status.value for m in months_covered(periods, today)}


def test_months_run_to_the_month_before_today_and_gaps_are_missing() -> None:
    periods = [(day(1, 1), day(1, 31)), (day(1, 1), day(1, 31)), (day(1, 1), day(2, 28))]
    months = months_covered(periods, day(5, 10))
    assert {m.month.month: m.status for m in months} == {
        1: COVERED,
        2: COVERED,
        3: MISSING,
        4: MISSING,
    }
    assert gaps_of(months) == [Gap(day(3, 1), day(4, 1), MISSING, 2)]


def test_the_current_month_is_never_missing_but_shows_when_covered() -> None:
    assert statuses([(day(1, 1), day(1, 31))], day(2, 10)) == {"2026-01": "covered"}
    assert statuses([(day(1, 1), day(2, 5))], day(2, 10)) == {
        "2026-01": "covered",
        "2026-02": "partial",
    }


def test_card_cycles_cover_months_between_them() -> None:
    cycles = [(day(1, 15), day(2, 14)), (day(2, 15), day(3, 14)), (day(4, 15), day(5, 14))]
    months = months_covered(cycles, day(6, 1))
    assert [(m.month.month, m.status, m.days_covered) for m in months] == [
        (1, PARTIAL, 17),
        (2, COVERED, 28),
        (3, PARTIAL, 14),
        (4, PARTIAL, 16),
        (5, PARTIAL, 14),
    ]
    assert gaps_of(months) == [
        Gap(day(1, 1), day(1, 1), PARTIAL, 1),
        Gap(day(3, 1), day(5, 1), PARTIAL, 3),
    ]


def test_coverage_crosses_a_year_and_has_nothing_without_statements() -> None:
    assert statuses([(day(12, 1, 2025), day(12, 31, 2025))], day(2, 3)) == {
        "2025-12": "covered",
        "2026-01": "missing",
    }
    assert months_covered([], day(2, 3)) == []


# --- End to end ---

JANUARY = [
    {"date": "2026-01-03", "description": "CARREFOUR MOE", "debit": "120.50"},
    {"date": "2026-01-04", "description": "STARBUCKS DXB MALL", "debit": "15.00"},
    {"date": "2026-01-04", "description": "STARBUCKS DXB MALL", "debit": "15.00"},
    {"date": "2026-01-20", "description": "PAYMENT RECEIVED THANK YOU", "credit": "1000.00"},
]
JAN = ("2026-01-01", "2026-01-31")
FEBRUARY = [
    {"date": "2026-02-02", "description": "NOON.COM", "debit": "89.00"},
    {"date": "2026-02-11", "description": "ETISALAT", "debit": "299.00"},
]


def page(start: str, end: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "bank": "Emirates NBD",
            "account_last4": "4821",
            "period_start": start,
            "period_end": end,
            "currency": "AED",
            "transactions": rows,
        }
    ]


def upload_statement(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, name: str, answer: list[dict[str, Any]]
) -> uuid.UUID:
    fake_triage(monkeypatch, "enbd_card_statement")
    fake_statement_pages(monkeypatch, list(answer))
    pdf = digital_pdf([[f"Emirates NBD card statement {name}"]])
    response = client.post("/documents", files=[("files", (f"{name}.pdf", pdf, "application/pdf"))])
    assert response.status_code == 201, response.text
    result = response.json()["results"][0]
    assert result["status"] == "stored", result
    return uuid.UUID(result["document_id"])


def rows_of(user_id: uuid.UUID, document_id: uuid.UUID) -> list[Transaction]:
    with user_session(user_id) as db:
        statement = db.scalars(select(Statement).where(Statement.document_id == document_id)).one()
        return list(
            db.scalars(
                select(Transaction)
                .where(Transaction.statement_id == statement.id)
                .order_by(Transaction.row_no)
            )
        )


def counted(user_id: uuid.UUID) -> list[tuple[dt.date | None, Decimal]]:
    """The transactions that count: every row not repeating an earlier statement's."""
    with user_session(user_id) as db:
        rows = db.scalars(
            select(Transaction)
            .where(Transaction.duplicate_of_id.is_(None))
            .order_by(Transaction.txn_date, Transaction.amount)
        )
        return [(r.txn_date, r.amount) for r in rows]


def marks(user_id: uuid.UUID, document_id: uuid.UUID) -> list[bool]:
    return [r.duplicate_of_id is not None for r in rows_of(user_id, document_id)]


@pytest.fixture
def three(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> list[uuid.UUID]:
    """January, January again (the copy prints descriptions a little differently), then Jan-Feb."""
    copy = [{**r, "description": r["description"].title()} for r in JANUARY]
    return [
        upload_statement(asha_client, monkeypatch, "jan", page(*JAN, JANUARY)),
        upload_statement(asha_client, monkeypatch, "jan-again", page(*JAN, copy)),
        upload_statement(
            asha_client,
            monkeypatch,
            "jan-feb",
            page("2026-01-01", "2026-02-28", [*JANUARY, *FEBRUARY]),
        ),
    ]


def test_january_twice_and_jan_feb_add_no_duplicates_and_march_is_missing(
    three: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    jan, again, jan_feb = three
    for document_id in three:
        with user_session(asha.id) as db:
            document = db.scalars(select(Document).where(Document.id == document_id)).one()
        assert document.status in ("processed", "needs_review"), document.rejection_reason

    # Every printed row is kept on its statement; only the first printing counts.
    assert marks(asha.id, jan) == [False] * 4
    assert marks(asha.id, again) == [True] * 4
    assert marks(asha.id, jan_feb) == [True] * 4 + [False] * 2
    assert counted(asha.id) == [
        (dt.date(2026, 1, 3), D("120.50")),
        (dt.date(2026, 1, 4), D("15.00")),
        (dt.date(2026, 1, 4), D("15.00")),
        (dt.date(2026, 1, 20), D("1000.00")),
        (dt.date(2026, 2, 2), D("89.00")),
        (dt.date(2026, 2, 11), D("299.00")),
    ]

    response = asha_client.get("/accounts/coverage")
    assert response.status_code == 200, response.text
    [account] = response.json()
    months = {m["month"]: m["status"] for m in account["months"]}
    assert months["2026-01"] == "covered" and months["2026-02"] == "covered"
    assert months["2026-03"] == "missing"
    assert account["gaps"][0]["start"] == "2026-03" and account["gaps"][0]["status"] == "missing"

    # The review screen shows a repeat, marked.
    statement_id = rows_of(asha.id, again)[0].statement_id
    review = asha_client.get(f"/statements/{statement_id}").json()
    assert [t["duplicate"] for t in review["transactions"]] == [True] * 4


def test_deleting_the_first_statement_makes_the_next_one_count(
    three: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    jan, again, jan_feb = three
    assert asha_client.delete(f"/documents/{jan}").status_code == 204

    assert marks(asha.id, again) == [False] * 4
    assert marks(asha.id, jan_feb) == [True] * 4 + [False] * 2
    assert len(counted(asha.id)) == 6


def test_reading_a_statement_again_keeps_the_marks(
    monkeypatch: pytest.MonkeyPatch, three: list[uuid.UUID], asha: User
) -> None:
    jan, again, jan_feb = three
    fake_statement_pages(monkeypatch, list(page(*JAN, JANUARY)))
    run_extract_again(asha.id, jan)  # its rows are written again, with new ids

    assert marks(asha.id, jan) == [False] * 4
    assert marks(asha.id, again) == [True] * 4
    assert marks(asha.id, jan_feb) == [True] * 4 + [False] * 2
    first = {r.id for r in rows_of(asha.id, jan)}
    assert {r.duplicate_of_id for r in rows_of(asha.id, again)} == first


def test_correcting_a_row_compares_it_again(
    three: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    _, again, _ = three
    row = rows_of(asha.id, again)[0]
    body = {"date": "2026-01-03", "description": "CARREFOUR MOE", "debit": "102.50"}
    response = asha_client.put(f"/statements/{row.statement_id}/transactions/{row.id}", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["transactions"][0]["duplicate"] is False
    assert marks(asha.id, again)[0] is False

    body["debit"] = "120.50"
    response = asha_client.put(f"/statements/{row.statement_id}/transactions/{row.id}", json=body)
    assert response.json()["transactions"][0]["duplicate"] is True


def test_coverage_is_only_the_users_own(
    db: Session, three: list[uuid.UUID], asha_client: TestClient
) -> None:
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    with signed_in(ravi.email) as client:
        response = client.get("/accounts/coverage")
    assert response.status_code == 200 and response.json() == []
    assert len(asha_client.get("/accounts/coverage").json()) == 1


def test_a_statement_without_a_period_covers_its_first_to_last_row(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    answer = page("2026-01-01", "2026-01-31", JANUARY)
    answer[0] = {**answer[0], "period_start": None, "period_end": None}
    upload_statement(asha_client, monkeypatch, "no-period", answer)
    [account] = asha_client.get("/accounts/coverage").json()
    january = account["months"][0]
    assert january == {"month": "2026-01", "status": "partial", "days_covered": 18, "days": 31}


# --- S-36.4 end to end ---


def review(client: TestClient, user_id: uuid.UUID, document_id: uuid.UUID) -> list[dict[str, Any]]:
    statement_id = rows_of(user_id, document_id)[0].statement_id
    response = client.get(f"/statements/{statement_id}")
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["transactions"]
    return rows


def test_salik_tolls_with_different_posting_dates_on_consecutive_statements_both_count(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    toll = {"description": "SALIK DUBAI AE", "debit": "50.00"}
    jan = upload_statement(
        asha_client,
        monkeypatch,
        "jan",
        page(*JAN, [{**toll, "date": "2026-01-30", "posting_date": "2026-01-31"}]),
    )
    feb = upload_statement(
        asha_client,
        monkeypatch,
        "feb",
        page(
            "2026-01-31",
            "2026-02-28",
            [{**toll, "date": "2026-01-31", "posting_date": "2026-02-01"}],
        ),
    )
    assert marks(asha.id, jan) == [False]
    assert marks(asha.id, feb) == [False]
    rows = [*review(asha_client, asha.id, jan), *review(asha_client, asha.id, feb)]
    assert sum(D(r["debit"]) for r in rows if r["counted"]) == D("100.00")


def test_not_a_repeat_counts_the_row_again_and_keeps_it_counted(
    monkeypatch: pytest.MonkeyPatch, three: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    jan, again, jan_feb = three
    row = rows_of(asha.id, again)[0]
    response = asha_client.post(f"/statements/{row.statement_id}/transactions/{row.id}/not-repeat")
    assert response.status_code == 200, response.text
    first = response.json()["transactions"][0]
    assert (first["duplicate"], first["counted"]) == (False, True)
    assert marks(asha.id, again) == [False, True, True, True]
    # The Jan-Feb statement's copy of that row repeats the kept row now, or January's: never both.
    assert marks(asha.id, jan_feb) == [True] * 4 + [False] * 2

    # Worked out again: January read again (new row ids), and a statement deleted.
    fake_statement_pages(monkeypatch, list(page(*JAN, JANUARY)))
    run_extract_again(asha.id, jan)
    assert marks(asha.id, again) == [False, True, True, True]
    assert asha_client.delete(f"/documents/{jan_feb}").status_code == 204
    assert marks(asha.id, again) == [False, True, True, True]
    assert review(asha_client, asha.id, again)[0]["counted"] is True


def test_not_a_repeat_needs_a_repeat_and_the_users_own_row(
    db: Session, three: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    jan, again, _ = three
    mine = rows_of(asha.id, jan)[0]
    url = f"/statements/{mine.statement_id}/transactions/{mine.id}/not-repeat"
    assert asha_client.post(url).status_code == 409
    repeat = rows_of(asha.id, again)[0]
    url = f"/statements/{repeat.statement_id}/transactions/{repeat.id}/not-repeat"
    other = f"/statements/{mine.statement_id}/transactions/{repeat.id}/not-repeat"
    assert asha_client.post(other).status_code == 404  # not a row of that statement
    ravi = make_user(db, email="ravi@example.com", name="Ravi")
    with signed_in(ravi.email) as client:
        assert client.post(url).status_code == 404
    assert marks(asha.id, again)[0] is True


def test_deleting_a_split_upload_makes_the_other_statements_rows_count_again(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    """#5: the statement is a part cut from an upload; deleting the upload deletes the part, and
    the account the part used is worked out again."""
    part = upload_statement(asha_client, monkeypatch, "jan", page(*JAN, JANUARY))
    counted_there = [r["counted"] for r in review(asha_client, asha.id, part)]
    assert counted_there == [True, True, True, False]  # a card payment isn't spending
    with user_session(asha.id) as db:
        upload = Document(
            user_id=asha.id,
            source_channel="upload",
            original_filename="bills.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="split",
        )
        db.add(upload)
        db.flush()
        cut = db.get(Document, part)
        assert cut is not None
        cut.split_from, cut.split_first_page, cut.split_last_page = upload.id, 1, 1
        db.commit()
        upload_id = upload.id
    again = upload_statement(asha_client, monkeypatch, "jan-again", page(*JAN, JANUARY))
    assert [r["counted"] for r in review(asha_client, asha.id, again)] == [False] * 4

    assert asha_client.delete(f"/documents/{upload_id}").status_code == 204
    with user_session(asha.id) as db:
        assert db.get(Document, part) is None
    assert marks(asha.id, again) == [False] * 4
    assert [r["counted"] for r in review(asha_client, asha.id, again)] == counted_there

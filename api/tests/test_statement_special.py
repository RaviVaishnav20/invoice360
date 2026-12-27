"""Instalments, reversals and foreign currency on statements (S-25.6, architecture §9.3, §10.1).

The rules on their own first (`link_rows`, `fee_rows`, the row model), then the acceptance example
end to end: an AED 3,600 purchase turned into 12 instalments, printed over three statements, counts
as AED 3,600 once. A reversal cancels its charge, and a foreign-currency row keeps the original
amount, currency, rate and fee.

No test calls an AI service: page answers are made up here and served by `PageRouter`.
"""

import datetime as dt
import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.models import Transaction, User
from app.registry.seed import seed_types
from app.statements.merge import Row
from app.statements.models import StatementRow
from app.statements.special import counts, fee_rows, link_rows, plan_numbers
from tests.helpers import make_user, signed_in
from tests.test_statement_overlap import page, rows_of, upload_statement

SCHEMAS = get_settings().schemas_path
D = Decimal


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


# --- The rules ---


def txn(
    amount: str,
    day: dt.date | int,
    description: str | None,
    *,
    direction: str = "debit",
    instalment: tuple[int, int] | None = None,
    duplicate_of: uuid.UUID | None = None,
) -> Transaction:
    return Transaction(
        id=uuid.uuid4(),
        amount=D(amount),
        direction=direction,
        txn_date=day if isinstance(day, dt.date) else dt.date(2026, 1, day),
        description_raw=description,
        instalment_no=instalment[0] if instalment else None,
        instalments_total=instalment[1] if instalment else None,
        duplicate_of_id=duplicate_of,
    )


def month(m: int, d: int = 5) -> dt.date:
    return dt.date(2026, m, d)


def counted_total(rows: list[Transaction]) -> Decimal:
    """What the rows add up to in spend, by the same rule as `counts()`."""
    links = link_rows(rows)
    reversed_ = {link.reversal_of_id for link in links.values()}
    total = D(0)
    for row in rows:
        link = links[row.id]
        if row.duplicate_of_id or link.reversal_of_id or row.id in reversed_:
            continue
        if link.txn_type == "instalment" and (link.instalment_of_id or row.direction == "credit"):
            continue
        total += row.amount if row.direction == "debit" else -row.amount
    return total


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("EPP 03/12 SHARAF DG", (3, 12)),
        ("SHARAF DG EASY PAYMENT PLAN 3 OF 12", (3, 12)),
        ("EMI 1/6 AMAZON IN", (1, 6)),
        ("INSTALLMENT 12/12 - EMAX", (12, 12)),
        ("SMART INSTALMENT 2 / 24", (2, 24)),
        ("POS 03/12 CARREFOUR MOE", None),  # a date, and no plan word
        ("EPP PROCESSING FEE 1/12", None),  # a cost of the plan, not an instalment
        ("EMI INTEREST 3/12", None),
        ("EPP 13/12 ODD", None),  # past the plan's count
        ("EMIRATES NBD 1/2", None),  # EMI only as a whole word
        (None, None),
    ],
)
def test_plan_numbers(description: str | None, expected: tuple[int, int] | None) -> None:
    assert plan_numbers(description) == expected


def test_twelve_instalments_link_to_the_purchase_and_it_counts_once() -> None:
    purchase = txn("3600.00", month(1, 8), "SHARAF DG MALL OF EMIRATES")
    instalments = [txn("300.00", month(n, 25), f"EPP {n:02}/12 SHARAF DG") for n in range(1, 13)]
    rows = [purchase, txn("45.00", month(1, 9), "STARBUCKS"), *instalments]
    links = link_rows(rows)

    assert links[purchase.id].txn_type is None
    for n, row in enumerate(instalments, 1):
        assert links[row.id].txn_type == "instalment"
        assert links[row.id].instalment_of_id == purchase.id
        assert (links[row.id].instalment_no, links[row.id].instalments_total) == (n, 12)
    assert counted_total(rows) == D("3645.00")


def test_the_plans_booking_credit_is_linked_and_never_counts() -> None:
    purchase = txn("3600.00", 8, "SHARAF DG MALL OF EMIRATES")
    booking = txn("3600.00", 10, "EPP BOOKING SHARAF DG", direction="credit")
    first = txn("300.00", 25, "EPP 01/12 SHARAF DG")
    rows = [purchase, booking, first]
    links = link_rows(rows)
    assert links[booking.id].txn_type == "instalment"
    assert links[booking.id].instalment_of_id == purchase.id
    assert links[first.id].instalment_of_id == purchase.id
    assert counted_total(rows) == D("3600.00")


def test_an_instalment_whose_purchase_isnt_found_counts_and_a_lone_booking_doesnt() -> None:
    later = [txn("300.00", 25, "EPP 05/12 SHARAF DG")]
    assert link_rows(later)[later[0].id].instalment_of_id is None
    assert counted_total(later) == D("300.00")
    lone = [txn("3600.00", 10, "EPP BOOKING SHARAF DG", direction="credit")]
    assert link_rows(lone)[lone[0].id].txn_type == "instalment"
    assert counted_total(lone) == D(0)


def test_the_instalment_number_the_model_read_is_enough() -> None:
    purchase = txn("1000.00", 2, "EMAX ELECTRONICS")
    rows = [purchase, txn("333.33", 25, "EMAX ELECTRONICS", instalment=(1, 3))]
    assert link_rows(rows)[rows[1].id].instalment_of_id == purchase.id  # 999.99 is within AED 1


def test_a_plan_with_interest_links_through_the_listed_plans() -> None:
    purchase = txn("3600.00", 8, "SHARAF DG")
    instalment = txn("310.00", 25, "EPP 01/12 SHARAF DG")  # 3,720 with the plan's interest
    plans = [{"original_amount": "3600.00", "instalment_amount": "310.00", "instalments_total": 12}]
    assert link_rows([purchase, instalment])[instalment.id].instalment_of_id is None
    assert link_rows([purchase, instalment], plans)[instalment.id].instalment_of_id == purchase.id


def test_the_purchase_sharing_a_word_wins_and_a_later_one_never_does() -> None:
    other = txn("1200.00", 3, "EMAX ELECTRONICS")
    mine = txn("1200.00", 2, "APPLE STORE DUBAI MALL")
    later = txn("1200.00", 28, "APPLE STORE DUBAI MALL")
    instalment = txn("100.00", 20, "EPP 01/12 APPLE STORE")
    links = link_rows([mine, other, later, instalment])
    assert links[instalment.id].instalment_of_id == mine.id


def test_plan_fees_and_interest_are_their_own_cost() -> None:
    rows = [txn("3600.00", 8, "SHARAF DG"), txn("99.00", 25, "EPP PROCESSING FEE")]
    assert link_rows(rows)[rows[1].id].txn_type is None
    assert counted_total(rows) == D("3699.00")


def test_a_reversal_cancels_its_charge() -> None:
    charge = txn("250.00", 4, "NOON.COM DUBAI")
    reversal = txn("250.00", 6, "REV NOON.COM DUBAI", direction="credit")
    rows = [charge, txn("15.00", 5, "STARBUCKS"), reversal]
    assert link_rows(rows)[reversal.id].reversal_of_id == charge.id
    assert counted_total(rows) == D("15.00")


def test_the_same_description_on_a_credit_is_a_reversal() -> None:
    charge = txn("80.00", 4, "CAREEM RIDE")
    credit = txn("80.00", 4, "Careem ride", direction="credit")
    assert link_rows([charge, credit])[credit.id].reversal_of_id == charge.id


def test_a_refund_far_away_or_without_reversal_wording_is_not_a_reversal() -> None:
    charge = txn("250.00", month(1, 4), "NOON.COM DUBAI")
    refund = txn("250.00", month(1, 12), "REFUND NOON", direction="credit")
    late = txn("250.00", month(3, 1), "REV NOON.COM DUBAI", direction="credit")
    earlier = txn("250.00", month(1, 2), "REV NOON.COM DUBAI", direction="credit")
    links = link_rows([charge, refund, late, earlier])
    assert links[refund.id].reversal_of_id is None  # a refund is negative spend (S-26.2)
    assert links[late.id].reversal_of_id is None  # more than 30 days on
    assert links[earlier.id].reversal_of_id is None  # before the charge


def test_reversals_pair_one_to_one() -> None:
    a, b = txn("50.00", 4, "ADNOC 123"), txn("50.00", 4, "ADNOC 123")
    rev = txn("50.00", 5, "REVERSAL ADNOC 123", direction="credit")
    links = link_rows([a, b, rev])
    assert links[rev.id].reversal_of_id in (a.id, b.id)
    assert counted_total([a, b, rev]) == D("50.00")


def test_repeats_of_an_earlier_statement_are_never_linked() -> None:
    purchase = txn("3600.00", 8, "SHARAF DG")
    repeat = txn("3600.00", 8, "SHARAF DG", duplicate_of=purchase.id)
    instalment = txn("300.00", 25, "EPP 01/12 SHARAF DG")
    rev = txn("3600.00", 9, "REV SHARAF DG", direction="credit", duplicate_of=uuid.uuid4())
    links = link_rows([purchase, repeat, instalment, rev])
    assert links[instalment.id].instalment_of_id == purchase.id
    assert links[rev.id].reversal_of_id is None


def merged_row(description: str, debit: str, **extra: Any) -> Row:
    return Row.of(
        StatementRow(date=dt.date(2026, 1, 4), description=description, debit=D(debit), **extra), 1
    )


def test_the_banks_fee_row_after_a_foreign_purchase_is_noted() -> None:
    usd = {"foreign_amount": D("100.00"), "foreign_currency": "USD", "fx_rate": D("3.6725")}
    rows = [
        merged_row("AMAZON.COM SEATTLE US", "367.25", **usd),
        merged_row("CROSS BORDER FEE", "7.35"),
        merged_row("APPLE.COM BILL", "18.36", fx_fee=D("0.37"), **usd),
        merged_row("FOREIGN CURRENCY FEE", "0.37"),  # already printed with the row
        merged_row("ANNUAL FEE", "300.00"),  # not after a foreign row, not foreign
    ]
    assert fee_rows(rows) == {1: 0}


def test_the_row_model_keeps_only_sensible_foreign_and_instalment_fields() -> None:
    row = StatementRow.model_validate(
        {
            "debit": "367.25",
            "foreign_amount": "100.00",
            "foreign_currency": "USD",
            "fx_rate": "3.6725",
        }
    )
    assert (row.foreign_amount, row.foreign_currency, row.fx_rate) == (
        D("100.00"),
        "USD",
        D("3.6725"),
    )
    no_currency = StatementRow.model_validate({"debit": "1.00", "foreign_amount": "100.00"})
    assert no_currency.foreign_amount is None
    past = StatementRow.model_validate(
        {"debit": "1.00", "instalment_no": 13, "instalments_total": 12}
    )
    assert past.instalment_no is None and past.instalments_total is None


# --- End to end ---


def card_page(
    start: str, end: str, rows: list[dict[str, Any]], **fields: Any
) -> list[dict[str, Any]]:
    [answer] = page(start, end, rows)
    return [{**answer, "account_type": "credit_card", "account_fields": fields}]


def epp(n: int, on: str) -> dict[str, Any]:
    return {"date": on, "description": f"EPP {n:02}/12 SHARAF DG", "debit": "300.00"}


def spend(user_id: uuid.UUID) -> Decimal:
    """What the user's transactions add up to in spend, by `counts()`."""
    signed = case((Transaction.direction == "debit", Transaction.amount), else_=-Transaction.amount)
    with user_session(user_id) as db:
        return db.scalar(select(func.coalesce(func.sum(signed), 0)).where(counts())) or D(0)


@pytest.fixture
def plan(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> list[uuid.UUID]:
    """A AED 3,600 purchase moved into a 12-month plan, printed over three statements."""
    first = [
        {"date": "2026-01-08", "description": "SHARAF DG MALL OF EMIRATES", "debit": "3600.00"},
        {"date": "2026-01-10", "description": "EPP BOOKING SHARAF DG", "credit": "3600.00"},
        epp(1, "2026-01-25"),
    ]
    second = [epp(n, f"2026-{n:02}-25") for n in range(2, 7)]
    third = [epp(n, f"2026-{n:02}-25") for n in range(7, 13)]
    return [
        upload_statement(
            asha_client, monkeypatch, "jan", card_page("2026-01-01", "2026-01-31", first)
        ),
        upload_statement(
            asha_client, monkeypatch, "h1", card_page("2026-02-01", "2026-06-30", second)
        ),
        upload_statement(
            asha_client, monkeypatch, "h2", card_page("2026-07-01", "2026-12-31", third)
        ),
    ]


def test_a_3600_purchase_in_12_instalments_counts_as_3600_once(
    plan: list[uuid.UUID], asha: User, asha_client: TestClient
) -> None:
    purchase, booking, *_ = rows_of(asha.id, plan[0])
    every = [r for d in plan for r in rows_of(asha.id, d)]
    instalments = [r for r in every if r.direction == "debit" and r.id != purchase.id]
    assert len(instalments) == 12
    assert {(r.txn_type, r.instalment_of_id) for r in instalments} == {("instalment", purchase.id)}
    assert [r.instalment_no for r in instalments] == list(range(1, 13))
    assert booking.txn_type == "instalment" and booking.instalment_of_id == purchase.id
    assert purchase.txn_type == "purchase"  # typed by S-26.2
    # Their spend status (S-26.2) agrees: the purchase counts, the plan's rows don't.
    assert (purchase.spend_status, booking.spend_status) == ("spend", "excluded")
    assert {(r.spend_status, r.excluded_reason) for r in instalments} == {
        ("excluded", "instalment")
    }
    assert spend(asha.id) == D("3600.00")

    # The review screen tags them.
    review = asha_client.get(f"/statements/{purchase.statement_id}").json()
    rows = review["transactions"]
    assert [(t["instalment"], t["counted"]) for t in rows] == [
        (None, True),
        ("booking", False),
        ("linked", False),
    ]
    assert (rows[2]["instalment_no"], rows[2]["instalments_total"]) == (1, 12)


def test_without_the_purchase_the_instalments_count_until_it_comes_back(
    plan: list[uuid.UUID], asha: User, asha_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    jan, h1, h2 = plan
    assert asha_client.delete(f"/documents/{jan}").status_code == 204
    assert all(r.instalment_of_id is None for r in rows_of(asha.id, h1) + rows_of(asha.id, h2))
    assert spend(asha.id) == D("3300.00")  # instalments 2 to 12
    statement_id = rows_of(asha.id, h1)[0].statement_id
    review = asha_client.get(f"/statements/{statement_id}").json()
    assert {(t["instalment"], t["counted"]) for t in review["transactions"]} == {
        ("not_found", True)
    }


def test_a_reversal_and_a_foreign_purchase_end_to_end(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    rows = [
        {"date": "2026-03-02", "description": "NOON.COM DUBAI", "debit": "250.00"},
        {
            "date": "2026-03-03",
            "description": "AMAZON.COM SEATTLE US",
            "debit": "367.25",
            "foreign_amount": "100.00",
            "foreign_currency": "USD",
            "fx_rate": "3.6725",
        },
        {"date": "2026-03-03", "description": "CROSS BORDER FEE", "debit": "7.35"},
        {"date": "2026-03-05", "description": "REV NOON.COM DUBAI", "credit": "250.00"},
        {
            "date": "2026-03-06",
            "description": "LULU HYPERMARKET",
            "debit": "120.00",
            "foreign_amount": "120.00",
            "foreign_currency": "AED",  # the card's own currency: not foreign
        },
    ]
    document = upload_statement(
        asha_client, monkeypatch, "mar", card_page("2026-03-01", "2026-03-31", rows)
    )
    noon, amazon, fee, rev, lulu = rows_of(asha.id, document)
    assert rev.reversal_of_id == noon.id
    assert (amazon.foreign_amount, amazon.foreign_currency, amazon.bank_fx_rate, amazon.fx_fee) == (
        D("100.00"),
        "USD",
        D("3.6725"),
        D("7.35"),
    )
    assert fee.fx_fee is None and lulu.foreign_currency is None
    # The fee row counts on its own; the reversed pair cancels out.
    assert spend(asha.id) == D("494.60")

    review = asha_client.get(f"/statements/{noon.statement_id}").json()
    out = review["transactions"]
    assert [t["reversal"] for t in out] == ["reversed", None, None, "reverses", None]
    assert [t["counted"] for t in out] == [False, True, True, False, True]
    assert (out[1]["foreign_currency"], D(out[1]["foreign_amount"]), D(out[1]["fx_fee"])) == (
        "USD",
        D("100.00"),
        D("7.35"),
    )


@pytest.mark.parametrize("description", ["LOAN EMI 03/36", "IPP CREDIT TRANSACTION IPP 1/2"])
def test_a_bank_account_has_no_instalment_plans(description: str) -> None:
    """There an EMI is a loan payment and IPP an instant payment (S-34.25)."""
    row = txn("2500.00", 5, description)
    assert link_rows([row])[row.id].txn_type == "instalment"
    links = link_rows([row], card=False)[row.id]
    assert (links.txn_type, links.instalment_no) == (None, None)

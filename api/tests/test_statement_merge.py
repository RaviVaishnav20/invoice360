"""Joining a statement's pages and repairing rows split across a page break (S-25.2, §9.3).

Pure functions: no database, no AI. The 12-page card statement is a recorded set of page answers
(`fixtures/statements/pages/enbd_card_12.json`): 58 printed transactions, one cut after its
description on page 3 (amount on page 4), one cut after its amount on page 7 (the end of its
description on page 8), and printed totals on every page.
"""

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from app.statements.merge import PageCheck, merge_pages, split_parts
from app.statements.models import StatementPage
from tests.pipeline_helpers import statement_pages_fixture

CARD = "credit_card"
ACCOUNT = "bank_account"


def row(
    date: str | None = "2026-11-03",
    description: str | None = "CARREFOUR MOE",
    debit: str | None = "10.00",
    credit: str | None = None,
    balance: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "date": date,
        "description": description,
        "debit": debit,
        "credit": credit,
        "balance": balance,
        **extra,
    }


def page(*rows: dict[str, Any], **fields: Any) -> StatementPage:
    return StatementPage.model_validate({"transactions": list(rows), **fields})


# --- The 12-page statement ---


def test_a_12_page_statement_gives_exactly_the_rows_the_bank_shows() -> None:
    pages = [StatementPage.model_validate(p) for p in statement_pages_fixture("enbd_card_12")]
    merged = merge_pages(pages, CARD)

    assert len(merged.rows) == 58
    assert merged.repaired == 2
    assert merged.dropped == 0
    assert [p.check for p in merged.pages] == [PageCheck.OK] * 12
    descriptions = [r.description for r in merged.rows]
    assert "AMAZON.AE MARKETPLACE DUBAI AE" in descriptions
    assert "IKEA DUBAI FESTIVAL CITY DUBAI AE" in descriptions
    assert "DUBAI AE" not in descriptions
    amazon = next(r for r in merged.rows if r.description == "AMAZON.AE MARKETPLACE DUBAI AE")
    assert (amazon.page_no, amazon.amount_page, amazon.date) == (3, 4, dt.date(2026, 11, 8))
    debits = sum(r.amount for r in merged.rows if r.direction == "debit")
    assert debits == merged.account_fields.purchases == Decimal("11935.11")


def test_the_header_is_taken_from_whichever_page_prints_it() -> None:
    pages = [StatementPage.model_validate(p) for p in statement_pages_fixture("enbd_card_12")]
    merged = merge_pages(pages, CARD)

    assert merged.header["bank"] == "Emirates NBD"
    assert merged.header["period_end"] == dt.date(2026, 11, 30)
    assert merged.account_fields.due_date == dt.date(2026, 12, 25)
    assert merged.account_fields.model_extra == {
        "card_member": "ASHA MENON",
        "instalment_plans": [],
    }


# --- The repair rules ---


def test_a_row_with_no_date_and_no_amount_continues_the_row_before() -> None:
    merged = merge_pages(
        [
            page(row(description="IKEA DUBAI", debit="99.00")),
            page(row(date=None, description="FESTIVAL CITY", debit=None, reference="R1")),
        ],
        ACCOUNT,
    )
    [only] = merged.rows
    assert only.description == "IKEA DUBAI FESTIVAL CITY"
    assert only.amount == Decimal("99.00")
    assert only.reference == "R1"
    assert merged.pages[1].repaired == 1


def test_an_amount_on_the_next_page_completes_the_row_cut_before_it() -> None:
    merged = merge_pages(
        [
            page(row(description="AMAZON.AE", debit=None)),
            page(row(date=None, description="DUBAI AE", debit="250.00", balance="750.00")),
        ],
        ACCOUNT,
    )
    [only] = merged.rows
    assert (only.description, only.amount, only.balance) == (
        "AMAZON.AE DUBAI AE",
        Decimal("250.00"),
        Decimal("750.00"),
    )
    assert (only.page_no, only.amount_page) == (1, 2)


def test_a_row_printed_again_at_the_top_of_the_next_page_is_dropped() -> None:
    repeated = row(debit="40.00", balance="960.00")
    merged = merge_pages([page(row(debit="5.00"), repeated), page(repeated, row())], ACCOUNT)
    assert len(merged.rows) == 3
    assert merged.pages[1].repeated == 1


def test_identical_rows_without_a_balance_are_both_kept() -> None:
    coffee = row(description="STARBUCKS", debit="18.00")
    merged = merge_pages([page(coffee), page(coffee)], CARD)
    assert len(merged.rows) == 2


def test_a_row_without_a_date_takes_the_date_of_the_row_before() -> None:
    merged = merge_pages(
        [page(row(date="2026-11-05"), row(date=None, description="TALABAT", debit="45.00"))],
        CARD,
    )
    assert [r.date for r in merged.rows] == [dt.date(2026, 11, 5)] * 2
    assert merged.pages[0].dates_filled == 1


def test_a_row_that_never_gets_an_amount_is_dropped() -> None:
    merged = merge_pages([page(row(description="CARD ENDING 4821", debit=None))], CARD)
    assert merged.rows == []
    assert merged.pages[0].dropped == 1


def test_a_wrapped_description_inside_a_page_is_joined_back() -> None:
    merged = merge_pages(
        [
            page(
                row(description="UPI/412345/SWIGGY"),
                row(date=None, description="BANGALORE", debit=None),
            )
        ],
        ACCOUNT,
    )
    assert [r.description for r in merged.rows] == ["UPI/412345/SWIGGY BANGALORE"]


def test_a_row_with_both_a_debit_and_a_credit_is_refused() -> None:
    with pytest.raises(ValueError, match="not both"):
        page(row(debit="1.00", credit="2.00"))


def test_a_zero_in_the_other_column_counts_as_not_printed() -> None:
    merged = merge_pages([page(row(debit="0.00", credit="12.00"))], ACCOUNT)
    assert merged.rows[0].direction == "credit"


# --- Page totals ---


@pytest.mark.parametrize(
    ("account_type", "totals", "expected"),
    [
        (ACCOUNT, {"brought_forward": "100.00", "carried_forward": "80.00"}, PageCheck.OK),
        (ACCOUNT, {"brought_forward": "100.00", "carried_forward": "120.00"}, PageCheck.MISMATCH),
        (CARD, {"brought_forward": "100.00", "carried_forward": "120.00"}, PageCheck.OK),
        (CARD, {"total_debits": "30.00", "total_credits": "10.00"}, PageCheck.OK),
        (CARD, {"total_debits": "31.00"}, PageCheck.MISMATCH),
        (CARD, {"brought_forward": "100.00"}, PageCheck.NONE),  # nothing to compare it with
        (CARD, {}, PageCheck.NONE),
    ],
)
def test_page_totals_are_compared_with_the_pages_rows(
    account_type: str, totals: dict[str, str], expected: PageCheck
) -> None:
    rows = [row(debit="30.00"), row(debit=None, credit="10.00")]
    merged = merge_pages([page(*rows, page_totals=totals)], account_type)
    assert merged.pages[0].check == expected


def test_instalment_plans_printed_on_every_page_are_kept_once() -> None:
    plan = {"description": "SHARAF DG", "original_amount": "3600.00", "instalments_total": 12}
    merged = merge_pages(
        [page(account_fields={"instalment_plans": [plan]})] * 2
        + [page(account_fields={"instalment_plans": None})],
        CARD,
    )
    assert merged.account_fields.model_extra == {"instalment_plans": [plan]}


# --- Statements joined in one PDF (S-34.7) ---


def month(m: int, *rows: dict[str, Any], **fields: Any) -> StatementPage:
    """A month's first page: it prints its period."""
    start = dt.date(2025, m, 1)
    end = (dt.date(2025, m + 1, 1) if m < 12 else dt.date(2026, 1, 1)) - dt.timedelta(days=1)
    return page(*rows, period_start=start.isoformat(), period_end=end.isoformat(), **fields)


def test_the_12_page_statement_is_one_part() -> None:
    pages = [StatementPage.model_validate(p) for p in statement_pages_fixture("enbd_card_12")]
    parts = split_parts(pages)
    assert [(p.first_page, len(p.pages)) for p in parts] == [(1, 12)]


def test_twelve_months_joined_are_twelve_parts_with_their_own_pages() -> None:
    pages: list[StatementPage] = []
    for m in range(1, 13):
        pages += [month(m, row()), page(row())]  # the month's second page prints no period
    parts = split_parts(pages)
    assert [(p.first_page, len(p.pages)) for p in parts] == [(1 + 2 * i, 2) for i in range(12)]
    assert [p.pages[0].period_start for p in parts] == [dt.date(2025, m, 1) for m in range(1, 13)]


def test_a_period_printed_on_every_page_or_on_none_is_one_part() -> None:
    year = {"period_start": "2025-01-01", "period_end": "2025-12-31"}
    assert len(split_parts([page(row(), **year) for _ in range(40)])) == 1
    assert len(split_parts([page(row()) for _ in range(40)])) == 1
    assert len(split_parts([page(row()), month(3, row()), page(row())])) == 1


def test_a_period_inside_or_overlapping_the_current_one_stays_in_it() -> None:
    """A yearly summary, then its months; or one misread date: the same statement."""
    year = page(row(), period_start="2025-01-01", period_end="2025-12-31")
    assert len(split_parts([year, month(1, row()), month(6, row())])) == 1
    misread = page(row(), period_start="2025-01-20", period_end="2025-02-27")
    assert len(split_parts([month(1, row()), misread])) == 1


def test_a_period_with_only_one_date_printed_still_starts_the_next_part() -> None:
    parts = split_parts([month(1, row()), page(row(), period_start="2025-02-01")])
    assert [p.first_page for p in parts] == [1, 2]


def test_each_part_is_merged_on_its_own_with_its_page_numbers() -> None:
    repeated = row(debit="40.00", balance="960.00")
    pages = [
        month(1, row(debit="5.00"), repeated, opening_balance="1000.00"),
        month(2, repeated, row(), opening_balance="960.00"),
    ]
    first, second = (merge_pages(p.pages, ACCOUNT, p.first_page) for p in split_parts(pages))
    # The row ending January and starting February is two transactions, not a page repeat.
    assert len(first.rows) == 2
    assert len(second.rows) == 2
    assert [r.page_no for r in second.rows] == [2, 2]
    assert [p.page_no for p in second.pages] == [2]
    assert (first.header["opening_balance"], second.header["opening_balance"]) == (
        Decimal("1000.00"),
        Decimal("960.00"),
    )
    assert second.header["period_start"] == dt.date(2025, 2, 1)

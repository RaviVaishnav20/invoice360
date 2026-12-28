"""The validators, one by one, on invoices built in memory (S-7.4, architecture §6.3)."""

import datetime as dt
from decimal import Decimal
from typing import Any

import pytest

from app.models import Invoice, LineItem
from app.validation.rules import (
    Context,
    check_currency,
    check_date,
    check_line_sum,
    check_tax_ids,
    check_tax_rates,
    check_totals,
    close_enough,
    repeated_lines,
    validate_invoice,
)
from app.validation.tax_ids import gstin_check_char, gstin_problem, trn_problem
from app.validation.tax_rates import GST_REFORM, period_for

D = Decimal
CONTEXT = Context(received_on=dt.date(2026, 12, 18))


def invoice(**values: Any) -> Invoice:
    defaults: dict[str, Any] = {
        "country": "AE",
        "currency": "AED",
        "date": dt.date(2026, 12, 1),
        "subtotal": D("20.00"),
        "tax_total": D("1.00"),
        "discount": None,
        "shipping": None,
        "grand_total": D("21.00"),
        "extras": {},
    }
    return Invoice(**{**defaults, **values})


def line(
    total: str | None, rate: str | None = None, description: str = "Item", qty: str | None = None
) -> LineItem:
    return LineItem(
        description_raw=description,
        qty=D(qty) if qty is not None else None,
        line_total=D(total) if total is not None else None,
        tax_rate=D(rate) if rate is not None else None,
    )


TWO_LINES = [line("10.00", "5"), line("10.00", "5")]


def fields_of(outcome: Any) -> list[str]:
    return [p.field for p in outcome.problems]


# --- Tolerance ---


def test_tolerance_is_aed_0_05_or_1_percent_whichever_is_larger() -> None:
    assert close_enough(D("1.05"), D("1.00"))
    assert not close_enough(D("1.06"), D("1.00"))
    assert close_enough(D("1009.99"), D("1000.00"))  # 1% of 1000 is 10
    assert not close_enough(D("1010.01"), D("1000.00"))


# --- Totals ---


def test_correct_totals_pass() -> None:
    assert check_totals(invoice(), TWO_LINES, CONTEXT).status == "pass"


def test_a_wrong_total_is_flagged_on_grand_total() -> None:
    outcome = check_totals(invoice(grand_total=D("31.00")), TWO_LINES, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["grand_total"]
    assert "21.00" in outcome.problems[0].message
    assert "31.00" in outcome.problems[0].message


def test_a_missing_total_is_flagged() -> None:
    outcome = check_totals(invoice(grand_total=None), TWO_LINES, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["grand_total"]


def test_shipping_and_discount_count() -> None:
    value = invoice(shipping=D("5.00"), discount=D("2.00"), grand_total=D("24.00"))
    assert check_totals(value, TWO_LINES, CONTEXT).status == "pass"


def test_a_fee_that_is_also_the_shipping_counts_once() -> None:
    # A Flipkart fee invoice: the only line is the delivery charge, copied into shipping too.
    value = invoice(
        subtotal=D("106.68"), tax_total=D("5.34"), shipping=D("112.01"), grand_total=D("112.01")
    )
    assert check_totals(value, [line("112.01")], CONTEXT).status == "pass"
    # Two fees, no subtotal, and tax inside the line totals.
    value = invoice(
        subtotal=None, tax_total=D("25.93"), shipping=D("39.00"), grand_total=D("170.00")
    )
    lines = [line("131.00"), line("39.00")]
    assert check_totals(value, lines, CONTEXT).status == "pass"
    value.grand_total = D("150.00")
    assert check_totals(value, lines, CONTEXT).status == "fail"


def test_shipping_that_is_not_a_line_is_still_needed_in_the_total() -> None:
    value = invoice(shipping=D("5.00"), grand_total=D("21.00"))
    assert check_totals(value, TWO_LINES, CONTEXT).status == "fail"


def test_a_subtotal_that_already_includes_tax_passes() -> None:
    value = invoice(subtotal=D("21.00"), tax_total=D("1.00"), grand_total=D("21.00"))
    assert check_totals(value, [], CONTEXT).status == "pass"


def test_restaurant_charges_count() -> None:
    value = invoice(
        subtotal=D("150.00"),
        tax_total=D("8.25"),
        grand_total=D("173.25"),
        extras={"category_fields": {"service_charge": "15.00", "tip": None}},
    )
    assert check_totals(value, [], CONTEXT).status == "pass"


def test_without_a_subtotal_the_lines_are_used() -> None:
    value = invoice(subtotal=None, grand_total=D("21.00"))
    assert check_totals(value, TWO_LINES, CONTEXT).status == "pass"
    wrong = invoice(subtotal=None, grand_total=D("40.00"))
    assert fields_of(check_totals(wrong, TWO_LINES, CONTEXT)) == ["grand_total"]


def test_a_discount_line_is_not_subtracted_twice() -> None:
    lines = [line("12.00"), line("-2.00")]
    value = invoice(subtotal=None, tax_total=D("0.50"), discount=D("2.00"), grand_total=D("10.50"))
    assert check_totals(value, lines, CONTEXT).status == "pass"


def test_a_subtotal_already_after_the_printed_discount_passes() -> None:
    # Amazon prints the discount, but its subtotal is already after it.
    value = invoice(subtotal=D("100.00"), tax_total=D("5.00"), discount=D("6.06"))
    value.grand_total = D("105.00")
    assert check_totals(value, [], CONTEXT).status == "pass"


def test_totals_are_skipped_without_a_subtotal_or_line_totals() -> None:
    value = invoice(subtotal=None)
    assert check_totals(value, [line(None)], CONTEXT).status == "skip"


# --- Line sum ---


def test_lines_that_add_up_to_the_subtotal_pass() -> None:
    assert check_line_sum(invoice(), TWO_LINES, CONTEXT).status == "pass"


def test_tax_inclusive_lines_pass() -> None:
    lines = [line("10.50"), line("10.50")]
    assert check_line_sum(invoice(), lines, CONTEXT).status == "pass"


def test_lines_that_dont_add_up_are_flagged() -> None:
    lines = [line("10.00"), line("30.00")]
    outcome = check_line_sum(invoice(), lines, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["line_items"]


def test_line_sum_is_skipped_when_a_line_has_no_total() -> None:
    assert check_line_sum(invoice(), [line("10.00"), line(None)], CONTEXT).status == "skip"
    assert check_line_sum(invoice(subtotal=None), TWO_LINES, CONTEXT).status == "skip"


# --- Double counting (S-7.5) ---

# A receipt read from 3 overlapping photos: milk and bread were read at the bottom of part 1 and
# again at the top of part 2; eggs at the bottom of part 2 and the top of part 3.
RECEIPT = [
    line("6.50", description="Milk 1L", qty="1"),
    line("4.25", description="Bread", qty="1"),
    line("12.00", description="Eggs 12", qty="1"),
    line("8.75", description="Apples", qty="0.85"),
]
DOUBLED = [
    RECEIPT[0],
    RECEIPT[1],
    line("6.50", description="MILK  1l", qty="1.000"),  # same line, read again
    line("4.25", description="Bread", qty="1"),
    RECEIPT[2],
    line("12.00", description="Eggs 12", qty="1"),
    RECEIPT[3],
]  # 4 real lines, 3 read twice: 54.25 instead of 31.50


def test_repeats_are_lines_equal_to_a_nearby_line() -> None:
    assert repeated_lines(RECEIPT) == []
    assert repeated_lines(DOUBLED) == [(2, 0), (3, 1), (5, 4)]


def test_a_repeat_far_from_its_twin_is_not_an_overlap() -> None:
    far = [RECEIPT[0], *[line("1.00", description=f"Item {i}") for i in range(6)], RECEIPT[0]]
    assert repeated_lines(far) == []


def test_lines_counted_twice_are_flagged_against_the_subtotal() -> None:
    outcome = check_line_sum(invoice(subtotal=D("31.50"), grand_total=D("31.50")), DOUBLED, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["line_items", "line_items/2", "line_items/3", "line_items/5"]
    assert "counted twice" in outcome.problems[0].message
    assert outcome.problems[1].message == "Looks counted twice: same as line 1."


def test_lines_counted_twice_are_flagged_against_the_total_without_a_subtotal() -> None:
    bill = invoice(subtotal=None, tax_total=D("1.50"), grand_total=D("33.00"))
    outcome = check_totals(bill, DOUBLED, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["grand_total", "line_items/2", "line_items/3", "line_items/5"]
    assert "counted twice" in outcome.problems[0].message


def test_the_same_item_bought_twice_passes() -> None:
    twice = [*RECEIPT, line("6.50", description="Milk 1L", qty="1")]
    bill = invoice(subtotal=D("38.00"), tax_total=None, grand_total=D("38.00"))
    assert check_line_sum(bill, twice, CONTEXT).status == "pass"
    assert check_totals(bill, twice, CONTEXT).status == "pass"


def test_repeats_are_not_blamed_when_they_dont_explain_the_gap() -> None:
    bill = invoice(subtotal=D("20.00"), tax_total=None, grand_total=D("20.00"))
    outcome = check_line_sum(bill, DOUBLED, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["line_items"]
    assert "counted twice" not in outcome.problems[0].message


def test_a_three_part_receipt_read_once_passes_every_check() -> None:
    bill = invoice(subtotal=D("30.00"), tax_total=D("1.50"), grand_total=D("31.50"))
    result = validate_invoice(bill, RECEIPT, CONTEXT)
    assert result["checks"]["totals"] == "pass"
    assert result["checks"]["line_sum"] == "pass"


# --- Tax rates ---


def test_uae_vat_is_5_percent_or_zero() -> None:
    lines = [line("10.00", "5.00"), line("10.00", "0"), line("10.00", "10")]
    outcome = check_tax_rates(invoice(), lines, CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["line_items/2/tax_rate"]


@pytest.mark.parametrize(
    ("day", "rate", "allowed"),
    [
        (GST_REFORM - dt.timedelta(days=1), "12", True),
        (GST_REFORM, "12", False),
        (GST_REFORM - dt.timedelta(days=1), "28", True),
        (GST_REFORM, "28", False),
        (GST_REFORM - dt.timedelta(days=1), "40", False),
        (GST_REFORM, "40", True),
        (GST_REFORM - dt.timedelta(days=1), "18", True),
        (GST_REFORM, "18", True),
        (GST_REFORM, "5", True),
        (GST_REFORM, "3", True),  # gold
        (GST_REFORM, "0.25", True),  # rough stones
        (GST_REFORM, "9", False),  # a CGST half, not the full rate
    ],
)
def test_india_gst_rates_follow_the_22_sep_2025_change(
    day: dt.date, rate: str, allowed: bool
) -> None:
    value = invoice(country="IN", currency="INR", date=day)
    outcome = check_tax_rates(value, [line("100.00", rate)], CONTEXT)
    assert outcome.status == ("pass" if allowed else "fail")


def test_the_rate_table_has_one_period_per_day() -> None:
    before = period_for("IN", GST_REFORM - dt.timedelta(days=1))
    after = period_for("IN", GST_REFORM)
    assert before is not None and after is not None and before != after
    assert period_for("AE", dt.date(2018, 1, 1)) is not None
    assert period_for("FR", GST_REFORM) is None


def test_tax_rates_are_skipped_for_other_countries_and_unrated_lines() -> None:
    abroad = invoice(country="FR", currency="EUR")
    assert check_tax_rates(abroad, [line("10.00", "20")], CONTEXT).status == "skip"
    assert check_tax_rates(invoice(), [line("10.00")], CONTEXT).status == "skip"


def test_without_a_date_the_upload_day_picks_the_rates() -> None:
    value = invoice(country="IN", currency="INR", date=None)
    assert check_tax_rates(value, [line("100.00", "40")], CONTEXT).status == "pass"


# --- Date ---


def test_a_recent_date_passes() -> None:
    assert check_date(invoice(), [], CONTEXT).status == "pass"
    assert check_date(invoice(date=CONTEXT.received_on), [], CONTEXT).status == "pass"


def test_the_day_after_the_upload_is_allowed_for_time_zones() -> None:
    tomorrow = CONTEXT.received_on + dt.timedelta(days=1)
    assert check_date(invoice(date=tomorrow), [], CONTEXT).status == "pass"


def test_a_future_date_is_flagged() -> None:
    later = CONTEXT.received_on + dt.timedelta(days=2)
    outcome = check_date(invoice(date=later), [], CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["date"]


def test_a_date_older_than_15_years_is_flagged() -> None:
    assert check_date(invoice(date=dt.date(2011, 12, 18)), [], CONTEXT).status == "pass"
    assert check_date(invoice(date=dt.date(2011, 12, 17)), [], CONTEXT).status == "fail"


def test_15_years_before_29_february_works() -> None:
    leap = Context(received_on=dt.date(2028, 2, 29))
    assert check_date(invoice(date=dt.date(2013, 2, 28)), [], leap).status == "pass"


def test_a_missing_date_is_flagged() -> None:
    assert fields_of(check_date(invoice(date=None), [], CONTEXT)) == ["date"]


# --- Currency ---


def test_the_country_currency_passes() -> None:
    assert check_currency(invoice(), [], CONTEXT).status == "pass"
    assert check_currency(invoice(country="IN", currency="INR"), [], CONTEXT).status == "pass"


def test_another_currency_for_the_country_is_flagged() -> None:
    outcome = check_currency(invoice(currency="INR"), [], CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["currency"]


def test_a_bill_from_abroad_is_taken_as_it_is() -> None:
    assert check_currency(invoice(country="FR", currency="EUR"), [], CONTEXT).status == "skip"
    assert check_currency(invoice(currency=None), [], CONTEXT).status == "skip"


# --- Tax IDs ---


@pytest.mark.parametrize("gstin", ["27AAPFU0939F1ZV", "29AAGCB7383J1Z4", "27aapfu0939f1zv"])
def test_valid_gstins_pass(gstin: str) -> None:
    assert gstin_problem(gstin) is None


@pytest.mark.parametrize(
    ("gstin", "reason"),
    [
        ("27AAPFU0939F1ZX", "check digit"),  # last character changed
        ("27AAPFU0939F1Z", "15"),  # too short
        ("40AAPFU0939F1ZV", "state code"),
        ("00AAPFU0939F1ZV", "state code"),
    ],
)
def test_invalid_gstins_are_explained(gstin: str, reason: str) -> None:
    problem = gstin_problem(gstin)
    assert problem is not None and reason in problem


def test_gstin_check_char() -> None:
    assert gstin_check_char("27AAPFU0939F1Z") == "V"


def test_trn_is_15_digits() -> None:
    assert trn_problem("100234567890003") is None
    assert trn_problem("100 2345 6789 0003") is None  # printed in groups
    assert trn_problem("10023456789000") is not None
    assert trn_problem("10023456789000A") is not None


def test_tax_ids_in_extras_are_checked() -> None:
    value = invoice(
        extras={
            "type_fields": {"seller_gstin": "27AAPFU0939F1ZX", "trn": "100234567890003"},
            "category_fields": {"seller": "Example LLC"},
        }
    )
    outcome = check_tax_ids(value, [], CONTEXT)
    assert outcome.status == "fail"
    assert fields_of(outcome) == ["extras/type_fields/seller_gstin"]


def test_tax_ids_are_skipped_when_none_are_printed() -> None:
    assert check_tax_ids(invoice(), [], CONTEXT).status == "skip"
    assert check_tax_ids(invoice(extras={"type_fields": {"gstin": None}}), [], CONTEXT).status == (
        "skip"
    )


# --- All together ---


def test_a_correct_invoice_passes_every_check() -> None:
    result = validate_invoice(invoice(), TWO_LINES, CONTEXT)
    assert result["passed"] is True
    assert result["fields"] == {}
    assert result["checks"] == {
        "totals": "pass",
        "line_sum": "pass",
        "tax_rates": "pass",
        "date": "pass",
        "currency": "pass",
        "tax_ids": "skip",
    }


def test_failures_are_grouped_by_field() -> None:
    result = validate_invoice(invoice(grand_total=D("99.00"), currency="USD"), TWO_LINES, CONTEXT)
    assert result["passed"] is False
    assert set(result["fields"]) == {"grand_total", "currency"}
    assert result["fields"]["grand_total"][0]["check"] == "totals"
    assert result["checks"]["totals"] == "fail"

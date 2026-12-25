"""Eval scoring (S-9.1): field rules, line-item F1, not-a-bill precision/recall, aggregates."""

from decimal import Decimal
from typing import Any

import pytest

from app.evaluation.metrics import (
    LineCounts,
    Outcome,
    bill_pages,
    f1,
    match_lines,
    same_amount,
    same_fuzzy,
    score_fields,
    score_sample,
    score_triage,
    summarise,
    summarise_sets,
)

ALL = ("preprocess", "quality", "triage", "extract", "validate")


def bill(**extraction: Any) -> dict[str, Any]:
    return {
        "expected_status": "processed",
        "triage": {"is_bill": True, "doc_kind": "receipt", "country": "AE", "currency": "AED"},
        "extraction": {
            "merchant": "Example Mart",
            "invoice_no": "1042",
            "date": "2025-04-03",
            "currency": "AED",
            "grand_total": "21.00",
            "discount": None,
            "line_items": [
                {"description": "BANANA", "line_total": "10.00"},
                {"description": "MILK 1L", "line_total": "10.00"},
            ],
            **extraction,
        },
    }


def non_bill() -> dict[str, Any]:
    return {
        "expected_status": "not_a_bill",
        "triage": {"is_bill": False, "doc_kind": "not_a_bill", "reason": "selfie"},
    }


TRIAGE_RECEIPT = {"is_bill": True, "doc_kind": "receipt", "country": "AE", "currency": "AED"}
TRIAGE_NAB = {"is_bill": False, "doc_kind": "not_a_bill", "not_a_bill_reason": "A person"}


def outcome(name: str = "s/1", set_: str = "s", **kw: Any) -> Outcome:
    kw.setdefault("stages", ALL)
    return Outcome(sample_id=name, set=set_, **kw)


@pytest.mark.parametrize(
    ("expected", "actual", "ok"),
    [
        ("21.00", "21.00", True),
        ("21.00", "21.01", True),
        ("21.00", "20.99", True),
        ("21.00", "21.02", False),
        ("1234.50", "1,234.50", True),
        ("21.00", 21, True),
        (None, None, True),
        (None, "0.00", False),
        ("0.00", None, False),
        ("21.00", "n/a", False),
    ],
)
def test_amounts_match_within_one_fils(expected: Any, actual: Any, ok: bool) -> None:
    assert same_amount(expected, actual) is ok


@pytest.mark.parametrize(
    ("expected", "actual", "ok"),
    [
        ("Carrefour", "CARREFOUR", True),
        ("Amazon.in", "Amazon in", True),
        ("Lulu Hypermarket", "LuLu Hyper Market", True),
        ("Carrefour", "Spinneys", False),
        (None, None, True),
        ("Carrefour", None, False),
    ],
)
def test_merchant_is_fuzzy(expected: Any, actual: Any, ok: bool) -> None:
    assert same_fuzzy(expected, actual) is ok


def test_ids_and_dates_are_exact_and_null_must_be_null() -> None:
    expected = bill()["extraction"]
    actual = {**expected, "invoice_no": "1043", "date": "2025-03-04", "discount": "0.00"}
    scores = score_fields(expected, actual)
    assert scores["invoice_no"] is False
    assert scores["date"] is False
    assert scores["discount"] is False  # labelled null, returned a value
    assert scores["merchant"] is True
    assert scores["grand_total"] is True
    assert "order_no" not in scores  # not labelled, not scored


def test_labelled_extras_and_category_fields_are_scored() -> None:
    expected = {
        "extras": {"trn": "100000000000003", "cgst": "4.50"},
        "category_fields": {"tip": None},
    }
    actual = {"extras": {"trn": "100000000000003", "cgst": "4.5"}, "category_fields": {"tip": "2"}}
    assert score_fields(expected, actual) == {
        "extras.trn": True,
        "extras.cgst": True,
        "category_fields.tip": False,
    }


def test_no_extraction_makes_every_labelled_field_wrong() -> None:
    scores = score_fields(bill()["extraction"], None)
    assert scores and not any(scores.values())


def test_line_items_pair_one_to_one() -> None:
    expected = [
        {"description": "BANANA", "line_total": "10.00"},
        {"description": "MILK 1L", "line_total": "10.00"},
        {"description": "BREAD", "line_total": "4.00"},
    ]
    actual = [
        {"description": "Banana", "line_total": "10.00"},
        {"description": "banana", "line_total": "10.00"},  # a repeat can't match twice
        {"description": "MILK 1L", "line_total": "9.00"},  # wrong total
        {"description": "BREAD", "line_total": "4.01"},
    ]
    assert match_lines(expected, actual) == 2
    counts = LineCounts(2, 3, 4)
    assert counts.f1 == pytest.approx(2 * (2 / 4) * (2 / 3) / (2 / 4 + 2 / 3))


def test_f1_edges() -> None:
    assert f1(0, 0, 0) == 1.0
    assert f1(0, 2, 0) == 0.0
    assert f1(2, 2, 2) == 1.0


def test_triage_fields_use_the_labels_words() -> None:
    expected = {
        "doc_kind": "tax_invoice",
        "merchant": "Amazon.ae",
        "receipt_count": 1,
        "source_kind": "pdf",
        "country": "AE",
        "reason": "other",
    }
    actual = {
        "doc_kind": "tax_invoice",
        "merchant_name": "AMAZON.AE",
        "receipts_in_image": 1,
        "source_kind": "digital_pdf",
        "country": "ae",
    }
    scores = score_triage(expected, actual)
    assert scores == {
        "doc_kind": True,
        "merchant": True,
        "receipt_count": True,
        "source_kind": True,
        "country": True,
    }  # `reason` is not scored


def test_bill_pages_score_the_parts_triage_cuts_the_document_into() -> None:
    four = {"bill_pages": [[1, 1], [2, 2], [3, 3], [4, 4]]}
    answer = {
        "bills": [{"first_page": n, "last_page": n} for n in (1, 2, 3, 4)],
        "receipts_per_page": [1, 1, 1, 1],
    }
    assert score_triage(four, answer) == {"bill_pages": True}
    # Read as one invoice over four pages: not split.
    whole = {"bills": [{"first_page": 1, "last_page": 4}], "receipts_per_page": [1, 0, 0, 0]}
    assert score_triage(four, whole) == {"bill_pages": False}
    assert score_triage({"bill_pages": [[1, 4]]}, whole) == {"bill_pages": True}
    assert score_triage(four, None) == {"bill_pages": False}
    assert bill_pages(
        {"bills": [{"first_page": 1, "last_page": 2}, {"first_page": 3, "last_page": 3}]}
    ) == [[1, 2], [3, 3]]


def test_a_good_sample_scores_full_marks() -> None:
    label = bill()
    result = outcome(status="processed", triage=TRIAGE_RECEIPT, extraction=label["extraction"])
    score = score_sample(result, label)
    assert score.status_ok is True
    assert score.triage_ok is True
    assert score.wrong_fields == []
    assert score.lines == LineCounts(2, 2, 2)
    assert score.expected_nab is False and score.predicted_nab is False


def test_status_is_scored_only_when_validation_ran() -> None:
    label = bill()
    result = outcome(
        stages=ALL[:4], status="extracting", triage=TRIAGE_RECEIPT, extraction=label["extraction"]
    )
    assert score_sample(result, label).status_ok is None


def test_triage_only_runs_score_no_fields() -> None:
    result = outcome(stages=ALL[:3], status="triage", triage=TRIAGE_RECEIPT)
    score = score_sample(result, bill())
    assert score.fields == {} and score.lines is None
    assert score.triage_ok is True


def test_not_a_bill_precision_and_recall() -> None:
    scores = [
        score_sample(outcome("s/1", status="not_a_bill", triage=TRIAGE_NAB), non_bill()),  # tp
        score_sample(outcome("s/2", status="processed", triage=TRIAGE_RECEIPT), non_bill()),  # fn
        score_sample(outcome("s/3", status="not_a_bill", triage=TRIAGE_NAB), bill()),  # fp
        score_sample(outcome("s/4", status="processed", triage=TRIAGE_RECEIPT), bill()),  # tn
    ]
    summary = summarise("s", scores)
    assert summary.nab_precision == 0.5
    assert summary.nab_recall == 0.5
    # A bill read as not a bill has no extraction: every labelled field is wrong.
    assert scores[2].fields and not any(scores[2].fields.values())


def test_a_failed_run_counts_against_every_score() -> None:
    result = outcome(status="failed", error="LLMProviderError", triage=None)
    score = score_sample(result, bill())
    assert score.status_ok is False
    assert score.triage_ok is False
    assert score.lines == LineCounts(0, 2, 0)


def test_summaries_per_set_and_cost() -> None:
    label = bill()
    good = outcome(
        "a/1",
        "a",
        status="processed",
        triage=TRIAGE_RECEIPT,
        extraction=label["extraction"],
        calls=2,
        priced_calls=2,
        cost_usd=Decimal("0.010000"),
        cost_aed=Decimal("0.036725"),
        latency_ms=3000,
    )
    other = outcome(
        "b/1",
        "b",
        status="needs_review",
        triage=TRIAGE_RECEIPT,
        extraction={**label["extraction"], "grand_total": "99.00"},
        calls=2,
        priced_calls=1,
        cost_usd=Decimal("0.020000"),
        cost_aed=Decimal("0.073450"),
        latency_ms=5000,
    )
    scores = [score_sample(good, label), score_sample(other, label)]
    sets, total = summarise_sets(scores)
    assert [s.name for s in sets] == ["a", "b"]
    assert sets[0].status_acc == 1.0 and sets[1].status_acc == 0.0
    assert sets[1].field_acc_by_name["grand_total"] == 0.0
    assert total.status_acc == 0.5
    assert total.cost_usd == Decimal("0.030000")
    assert total.cost_usd_per_doc == Decimal("0.015000")
    assert total.unpriced_calls == 1
    assert total.latency_ms_median == 4000
    assert total.line_f1 == 1.0

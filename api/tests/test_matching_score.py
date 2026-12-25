"""Scoring an invoice against a transaction (S-28.1, architecture §10.4). Pure, no database."""

import datetime as dt
import uuid
from dataclasses import replace
from decimal import Decimal

import pytest

from app.matching.engine import work_out
from app.matching.score import (
    InvoiceSide,
    Rules,
    TxnSide,
    amount_part,
    date_part,
    days_after,
    late_score,
    merchant_similarity,
    name_similarity,
    score,
)
from app.models.payment_link import LinkStatus

DAY = dt.date(2026, 11, 10)
RULES = Rules(max_days=5, fx_tolerance=Decimal("0.04"))
AUTO, SUGGEST = Decimal("0.9"), Decimal("0.6")

INVOICE = InvoiceSide(
    id=uuid.uuid4(),
    date=DAY,
    currency="AED",
    total=Decimal("173.25"),
    total_aed=Decimal("173.25"),
    card_last4=None,
    names=frozenset({"carrefour hypermarket"}),
)
TXN = TxnSide(
    id=uuid.uuid4(),
    txn_date=DAY + dt.timedelta(days=1),
    post_date=DAY + dt.timedelta(days=2),
    currency="AED",
    amount=Decimal("173.25"),
    amount_aed=Decimal("173.25"),
    foreign_amount=None,
    foreign_currency=None,
    account_last4="4821",
    texts=frozenset({"carrefour", "maf carrefour moe dubai ae"}),
)


# --- Date ---


@pytest.mark.parametrize(
    ("txn_day", "post_day", "gap"),
    [
        (0, None, 0),
        (1, None, 1),
        (5, None, 5),
        (6, None, None),  # too late
        (-1, None, None),  # before the invoice
        (-1, 0, 0),  # posted the invoice's day
        (6, 3, 3),  # the posting date is inside the window
        (None, None, None),
    ],
)
def test_days_after(txn_day: int | None, post_day: int | None, gap: int | None) -> None:
    def on(offset: int | None) -> dt.date | None:
        return DAY + dt.timedelta(days=offset) if offset is not None else None

    txn = replace(TXN, txn_date=on(txn_day), post_date=on(post_day))
    assert days_after(INVOICE, txn, 5) == gap


def test_date_part_falls_from_one_day_to_the_last() -> None:
    assert date_part(0, 5) == date_part(1, 5) == 1
    assert date_part(3, 5) == Decimal("0.7")
    assert date_part(5, 5) == Decimal("0.4")


# --- Amount ---


def test_same_currency_must_be_exact() -> None:
    assert amount_part(INVOICE, TXN, RULES.fx_tolerance) == 1
    assert amount_part(INVOICE, replace(TXN, amount=Decimal("173.26")), RULES.fx_tolerance) is None


def test_the_foreign_amount_printed_must_be_exact() -> None:
    inr = replace(INVOICE, currency="INR", total=Decimal("4000.00"), total_aed=Decimal("170.00"))
    charged = replace(
        TXN,
        amount=Decimal("173.40"),
        amount_aed=Decimal("173.40"),
        foreign_amount=Decimal("4000.00"),
        foreign_currency="INR",
    )
    assert amount_part(inr, charged, RULES.fx_tolerance) == 1
    off = replace(charged, foreign_amount=Decimal("4000.50"))
    assert amount_part(inr, off, RULES.fx_tolerance) is None


@pytest.mark.parametrize(
    ("charged_aed", "expected"),
    [
        ("170.00", Decimal(1)),  # the reference rate
        ("173.40", Decimal(1)),  # a 2% markup: inside half the tolerance
        ("175.10", Decimal("0.75")),  # 3%: half way down
        ("176.80", Decimal("0.5")),  # 4%: the edge
        ("176.81", None),  # past it
        ("163.20", Decimal("0.5")),  # 4% under
    ],
)
def test_across_currencies_the_aed_amounts_are_compared(
    charged_aed: str, expected: Decimal | None
) -> None:
    usd = replace(INVOICE, currency="USD", total=Decimal("46.29"), total_aed=Decimal("170.00"))
    txn = replace(TXN, amount=Decimal(charged_aed), amount_aed=Decimal(charged_aed))
    assert amount_part(usd, txn, RULES.fx_tolerance) == expected


def test_no_aed_amount_no_match_across_currencies() -> None:
    usd = replace(INVOICE, currency="USD", total=Decimal("46.29"), total_aed=None)
    assert amount_part(usd, TXN, RULES.fx_tolerance) is None


# --- Merchant ---


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("carrefour hypermarket", "carrefour", Decimal(1)),  # S-26.1's name, a subset
        ("amazon", "amazon ae amzn com bill ae", Decimal(1)),
        ("lulu hypermarket", "luluhypermarket", Decimal(1)),  # run together
        ("starbucks", "starbuck coffee", Decimal(1)),  # cut short
        ("carrefour hypermarket", "carrefour hyperma", Decimal(1)),
        ("spinneys", "spineys dubai", Decimal(1)),  # a typo away
        ("dubai duty free", "dubai mall", Decimal(0)),
        ("dubai duty free", "carrefour dubai ae", Decimal(0)),  # only a city in common
        ("etisalat", "dewa smart pay", Decimal(0)),
        ("example", "pos 123456 7788", Decimal(0)),  # codes only
        ("", "carrefour", Decimal(0)),
    ],
)
def test_name_similarity(name: str, text: str, expected: Decimal) -> None:
    assert name_similarity(name, text) == expected


def test_any_name_against_any_text_counts() -> None:
    names = {"amazon ae", "amazon"}  # the merchant's name and its platform
    assert merchant_similarity(names, {"amzn mktp", "amazon"}) == 1
    assert merchant_similarity(names, set()) == 0
    assert merchant_similarity(set(), {"amazon"}) == 0


# --- Score ---


def test_exact_amount_next_day_same_merchant_scores_in_full() -> None:
    assert score(INVOICE, TXN, RULES) == Decimal("1.000")


def test_an_unknown_merchant_is_only_a_suggestion() -> None:
    unknown = replace(TXN, texts=frozenset({"pos 4821 txn"}))
    assert score(INVOICE, unknown, RULES) == Decimal("0.650")
    with_card = replace(INVOICE, card_last4="4821")
    assert score(with_card, unknown, RULES) == Decimal("0.750")


def test_the_card_printed_on_the_invoice() -> None:
    late = replace(TXN, txn_date=DAY + dt.timedelta(days=5), post_date=None)
    plain = score(INVOICE, late, RULES)
    assert plain == Decimal("0.880")  # 0.45 + 0.20 x 0.4 + 0.35
    assert score(replace(INVOICE, card_last4="4821"), late, RULES) == Decimal("0.980")
    # Another card paid: never a candidate, however good the rest.
    assert score(replace(INVOICE, card_last4="1111"), TXN, RULES) is None
    # No account last 4 on the row: the printed card says nothing either way.
    assert score(replace(INVOICE, card_last4="1111"), replace(TXN, account_last4=None), RULES)


def test_the_account_it_was_paid_with() -> None:
    """S-34.9: an invoice the user says an account paid matches only that account's rows, and
    one of them scores as if the invoice printed the card."""
    card, other = uuid.uuid4(), uuid.uuid4()
    paid_with = replace(INVOICE, account_id=card)
    unknown = replace(TXN, texts=frozenset({"pos 4821 txn"}), account_id=card)
    assert score(paid_with, unknown, RULES) == Decimal("0.750")
    # Printing the same card too doesn't add the bonus twice.
    assert score(replace(paid_with, card_last4="4821"), unknown, RULES) == Decimal("0.750")
    assert score(paid_with, replace(TXN, account_id=other), RULES) is None
    # A row with no account says nothing either way.
    assert score(paid_with, replace(TXN, account_id=None), RULES) == Decimal("1.000")
    late = replace(TXN, txn_date=DAY + dt.timedelta(days=20), post_date=None, account_id=other)
    assert late_score(paid_with, late, replace(RULES, late_days=30)) is None
    assert late_score(paid_with, replace(late, account_id=card), replace(RULES, late_days=30))


def test_outside_the_window_or_amount_no_score() -> None:
    assert score(INVOICE, replace(TXN, amount=Decimal("1.00")), RULES) is None
    early = replace(TXN, txn_date=DAY - dt.timedelta(days=1), post_date=None)
    assert score(INVOICE, early, RULES) is None


# --- Choosing links (pure) ---


def test_unique_high_pairs_link_and_ties_are_only_suggested() -> None:
    other = replace(INVOICE, id=uuid.uuid4())  # the same amount and merchant, the same day
    links = work_out([INVOICE, other], [TXN], RULES, auto_score=AUTO, suggest_score=SUGGEST)
    assert links == {
        (INVOICE.id, TXN.id): (LinkStatus.SUGGESTED.value, Decimal("1.000")),
        (other.id, TXN.id): (LinkStatus.SUGGESTED.value, Decimal("1.000")),
    }
    twin = replace(TXN, id=uuid.uuid4())  # two such charges for one invoice
    links = work_out([INVOICE], [TXN, twin], RULES, auto_score=AUTO, suggest_score=SUGGEST)
    assert {status for status, _ in links.values()} == {LinkStatus.SUGGESTED.value}

    alone = work_out([INVOICE], [TXN], RULES, auto_score=AUTO, suggest_score=SUGGEST)
    assert alone == {(INVOICE.id, TXN.id): (LinkStatus.AUTO.value, Decimal("1.000"))}


def test_a_linked_side_takes_no_suggestions() -> None:
    weak = replace(INVOICE, id=uuid.uuid4(), names=frozenset({"someone else"}))  # 0.65
    links = work_out([INVOICE, weak], [TXN], RULES, auto_score=AUTO, suggest_score=SUGGEST)
    assert links == {(INVOICE.id, TXN.id): (LinkStatus.AUTO.value, Decimal("1.000"))}


def test_below_the_suggest_score_nothing() -> None:
    far = replace(TXN, txn_date=DAY + dt.timedelta(days=5), post_date=None, texts=frozenset())
    links = work_out([INVOICE], [far], RULES, auto_score=AUTO, suggest_score=Decimal("0.6"))
    assert links == {}  # 0.45 + 0.08 = 0.53


def test_sides_already_taken_are_left_out() -> None:
    links = work_out(
        [INVOICE],
        [TXN],
        RULES,
        auto_score=AUTO,
        suggest_score=SUGGEST,
        taken_txns=frozenset({TXN.id}),
    )
    assert links == {}

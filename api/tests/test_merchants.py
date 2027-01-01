"""Merchant names from bank descriptions (S-26.1, architecture §9.4).

A table of descriptions from both countries is read by the rules alone first. Then the naming of
saved rows: the global cache, one batched AI call for unknown texts (answers cached, never asked
twice), a failed call, and what is sent. Then end to end: an uploaded statement's rows come back
named on the review screen, a description edited there is named again, and `make name-merchants`
fills in older rows.

The merchant call is always faked (`fake_merchant`); no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMProviderError, check_request
from app.llm.schema_adapter import flatten, to_strict
from app.models import Channel, Document, MerchantAlias, Statement, Transaction, User
from app.registry.admin import system_session
from app.registry.seed import seed_types
from app.statements import merchants
from app.statements.__main__ import main as statements_cli
from app.statements.merchants import (
    Parsed,
    build_request,
    by_rule,
    item_line,
    load_prompt,
    name_rows,
    normalise,
    parse,
    read_answer,
    tidy,
)
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.pipeline_helpers import fake_merchant
from tests.test_statement_checks import open_statement, row_body
from tests.test_statement_overlap import page, rows_of, upload_statement

SCHEMAS = get_settings().schemas_path
RULES = load_prompt(SCHEMAS).rules


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


@pytest.fixture
def asha_client(asha: User) -> Iterator[TestClient]:
    with signed_in(asha.email) as client:
        yield client


@pytest.fixture
def seeded(db: Session) -> Session:
    seed_types(db, SCHEMAS)
    db.commit()
    return db


# --- The rules: a table of descriptions from both countries ---

POS, UPI, NEFT, IMPS, RTGS, ATM = (
    Channel.POS,
    Channel.UPI,
    Channel.NEFT,
    Channel.IMPS,
    Channel.RTGS,
    Channel.ATM,
)

# description → channel, merchant (by the rules) or the text left for the cache and the AI,
# location, city, country
RULE_TABLE: list[tuple[str, Channel | None, str, str | None, str | None, str | None]] = [
    # The acceptance examples.
    ("POS 4821 CARREFOUR MOE DUBAI AE", POS, "Carrefour", "Mall of the Emirates", "Dubai", "AE"),
    ("UPI/5123…/SWIGGY/…", UPI, "Swiggy", None, None, None),
    # UAE card payments, with and without a POS prefix.
    (
        "POS PURCHASE 4821 LULU HYPERMARKET AL AIN ARE",
        POS,
        "LuLu Hypermarket",
        None,
        "Al Ain",
        "AE",
    ),
    (
        "POS-PURCHASE CARD NO.4XXXXXXXXXXX1234 15/05/26 12:34 NOON.COM DUBAI AE",
        POS,
        "noon",
        None,
        "Dubai",
        "AE",
    ),
    ("AMAZON.AE                 DUBAI         ARE", POS, "Amazon", None, "Dubai", "AE"),
    ("SPINNEYS DUBAI MALL DUBAI AE", POS, "Spinneys", "The Dubai Mall", "Dubai", "AE"),
    ("FLY DUBAI DUBAI AE", POS, "flydubai", None, "Dubai", "AE"),
    ("TALABAT        SHARJAH  AE", POS, "Talabat", None, "Sharjah", "AE"),
    ("EPP 03/12 SHARAF DG", None, "Sharaf DG", None, None, None),
    (
        "CAFE NERO JBR DUBAI AE",
        POS,
        "text:cafe nero jbr",
        "Jumeirah Beach Residence",
        "Dubai",
        "AE",
    ),
    # India: card payments.
    ("SWIGGY BANGALORE IN", POS, "Swiggy", None, "Bengaluru", "IN"),
    ("POS 512345XXXXXX1234 ZOMATO GURGAON", POS, "Zomato", None, "Gurugram", "IN"),
    # India: UPI, in the orders different banks print.
    ("UPI/512345678901/SWIGGY/swiggy.in@axisbank/Payment", UPI, "Swiggy", None, None, None),
    (
        "UPI-SWIGGY-SWIGGY@ICICI-ICIC0DC0099-512345678901-PAYMENT FROM PHONE",
        UPI,
        "Swiggy",
        None,
        None,
        None,
    ),
    ("UPI/512345678901/Payment from Ph/swiggy@icici/ICICI Bank", UPI, "Swiggy", None, None, None),
    ("UPI/P2M/512345678901/ZOMATO LTD /UPI/ICICI Bank", UPI, "Zomato", None, None, None),
    (
        "UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank",
        UPI,
        "text:rahul kumar",
        None,
        None,
        None,
    ),
    # India: NEFT, IMPS and RTGS.
    (
        "NEFT CR-ICIC0000001-ACME CORP-RAVI KUMAR-ICICN52023051512345",
        NEFT,
        "text:acme corp",
        None,
        None,
        None,
    ),
    ("BY TRANSFER-NEFT*ICIC0000001*N123456789*ACME CORP", NEFT, "text:acme corp", None, None, None),
    ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", IMPS, "text:john doe", None, None, None),
    ("MMT/IMPS/312345678901/JOHN DOE/HDFC0000123", IMPS, "text:john doe", None, None, None),
    ("RTGS-HDFCR52023051500012345-ACME LTD", RTGS, "text:acme ltd", None, None, None),
    # ATMs in both countries.
    ("NWD-512345XXXXXX1234-SPCNA123-MUMBAI", ATM, "ATM", None, "Mumbai", "IN"),
    ("ATM WDL ENBD DEIRA DUBAI AE", ATM, "ATM", None, "Dubai", "AE"),
    # Anything else keeps its text for the cache and the AI.
    ("SALARY ACME TECHNOLOGIES", None, "text:salary acme technologies", None, None, None),
    ("7-ELEVEN DUBAI AE", POS, "text:7 eleven", None, "Dubai", "AE"),
]


@pytest.mark.parametrize(
    ("description", "channel", "merchant", "location", "city", "country"), RULE_TABLE
)
def test_descriptions_from_both_countries(
    description: str,
    channel: Channel | None,
    merchant: str,
    location: str | None,
    city: str | None,
    country: str | None,
) -> None:
    parsed = parse(description, RULES)
    assert (parsed.channel, parsed.city, parsed.country) == (channel, city, country)
    found = by_rule(parsed, RULES)
    if merchant.startswith("text:"):
        assert found is None  # left for the cache and the AI
        assert normalise(parsed.text or "") == merchant.removeprefix("text:")
    else:
        assert found is not None
        assert (found.merchant, found.location) == (merchant, location)
    rule_location = merchants.find(parsed.text, RULES.locations) if parsed.text else None
    assert (rule_location.name if rule_location else None) == location


@pytest.mark.parametrize(
    ("description", "vpa", "reference"),
    [
        (
            "UPI/512345678901/SWIGGY/swiggy.in@axisbank/Payment",
            "swiggy.in@axisbank",
            "512345678901",
        ),
        ("UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank", "9876543210@ybl", "512345678901"),
        (
            "NEFT CR-ICIC0000001-ACME CORP-RAVI KUMAR-ICICN52023051512345",
            None,
            "ICICN52023051512345",
        ),
        ("BY TRANSFER-NEFT*ICIC0000001*N123456789*ACME CORP", None, "N123456789"),
        ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", None, "312345678901"),
        ("RTGS-HDFCR52023051500012345-ACME LTD", None, "HDFCR52023051500012345"),
        ("POS 4821 CARREFOUR MOE DUBAI AE", None, None),
    ],
)
def test_the_vpa_and_the_payments_reference(
    description: str, vpa: str | None, reference: str | None
) -> None:
    parsed = parse(description, RULES)
    assert (parsed.vpa, parsed.reference) == (vpa, reference)


def test_a_vpa_names_the_payee_only_when_it_is_letters() -> None:
    assert by_rule(parse("UPI/512345678901/swiggy@icici/ICICI Bank", RULES), RULES) is not None
    parsed = parse("UPI/512345678901/9876543210@ybl/Payment", RULES)
    assert parsed.text is None
    found = by_rule(parsed, RULES)
    assert found is not None and found.merchant is None and found.source == "none"


def test_no_card_or_account_number_is_left_in_the_text() -> None:
    for description in (
        "POS-PURCHASE CARD NO.4XXXXXXXXXXX1234 NOON.COM DUBAI AE",
        "IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT",
        "POS 512345XXXXXX1234 ZOMATO GURGAON",
    ):
        parsed = parse(description, RULES)
        assert parsed.text is not None
        assert not any(c.isdigit() for c in parsed.text)
        assert "XXX" not in parsed.text


def test_empty_descriptions_name_nothing() -> None:
    for description in (None, "", "   "):
        assert parse(description, RULES) == Parsed()
        found = by_rule(Parsed(), RULES)
        assert found is not None and found.merchant is None


def test_the_cache_key() -> None:
    assert normalise("CARREFOUR-MOE 0042") == "carrefour moe"
    assert normalise("Café  21") == "café 21"
    assert tidy("CARREFOUR MOE") == "Carrefour Moe"


# --- The AI call ---


def test_the_schema_is_sendable_to_both_providers() -> None:
    _, user, schema = build_request(load_prompt(SCHEMAS), ["CAFE NERO JBR | Dubai, AE, pos"])
    check_request([{"role": "user", "content": user}], schema, "merchant")
    to_strict(schema)
    assert flatten(schema)["type"] == "object"


def test_answers_with_unknown_numbers_are_ignored() -> None:
    got = read_answer(
        {
            "items": [
                {"item": 1, "name": "Cafe Nero", "location": "JBR"},
                {"item": 1, "name": "Other", "location": None},  # a second answer for item 1
                {"item": 3, "name": "Nobody", "location": None},  # no item 3
                {"item": 2, "name": None, "location": "ignored"},  # names no merchant
            ]
        },
        ["cafe nero jbr", "interest paid"],
    )
    assert {k: (v.merchant, v.location, v.source.value) for k, v in got.items()} == {
        "cafe nero jbr": ("Cafe Nero", "JBR", "ai"),
        "interest paid": (None, None, "none"),
    }


def test_an_item_shows_its_city_country_and_channel() -> None:
    assert item_line(parse("CAFE NERO JBR DUBAI AE", RULES)) == "CAFE NERO JBR | Dubai, AE, pos"
    assert item_line(parse("SALARY ACME", RULES)) == "SALARY ACME"


# --- Naming saved rows ---


def statement_with(user_id: uuid.UUID, descriptions: list[str | None]) -> uuid.UUID:
    """A statement of `user_id` with one debit per description, without a document's pipeline."""
    with user_session(user_id) as db:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="s.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="processed",
            doc_kind="card_statement",
        )
        db.add(document)
        db.flush()
        statement = Statement(
            user_id=user_id, document_id=document.id, account_type="credit_card", page_count=1
        )
        db.add(statement)
        db.flush()
        for n, description in enumerate(descriptions, start=1):
            db.add(
                Transaction(
                    user_id=user_id,
                    statement_id=statement.id,
                    row_no=n,
                    page_no=1,
                    amount_page_no=1,
                    description_raw=description,
                    amount=10,
                    direction="debit",
                    currency="AED",
                )
            )
        db.commit()
        return statement.id


def name(user_id: uuid.UUID, statement_id: uuid.UUID, *, use_ai: bool = True) -> list[Any]:
    with user_session(user_id) as db:
        rows = db.scalars(
            select(Transaction)
            .where(Transaction.statement_id == statement_id)
            .order_by(Transaction.row_no)
        ).all()
        name_rows(db, user_id, rows, use_ai=use_ai)
        db.commit()
        return [
            (r.merchant, r.merchant_location, r.merchant_source)
            for r in db.scalars(
                select(Transaction)
                .where(Transaction.statement_id == statement_id)
                .order_by(Transaction.row_no)
            )
        ]


def cache(user_id: uuid.UUID) -> dict[str, tuple[str | None, str | None]]:
    """The user's cached answers, as their own session sees them."""
    with user_session(user_id) as db:
        return {a.pattern: (a.merchant, a.location) for a in db.scalars(select(MerchantAlias))}


def test_unknown_texts_go_to_one_batched_call_and_are_cached(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User
) -> None:
    router = fake_merchant(
        monkeypatch,
        {
            "items": [
                {"item": 1, "name": "Cafe Nero", "location": None},
                {"item": 2, "name": None, "location": None},
            ]
        },
    )
    statement_id = statement_with(
        asha.id,
        [
            "POS 4821 CARREFOUR MOE DUBAI AE",  # the rules know it
            "CAFE NERO 0042 DUBAI AE",
            "CAFE NERO 0077 DUBAI AE",  # the same text: asked once
            "INTEREST CHARGED",
        ],
    )
    assert name(asha.id, statement_id) == [
        ("Carrefour", "Mall of the Emirates", "rule"),
        ("Cafe Nero", None, "ai"),
        ("Cafe Nero", None, "ai"),
        (None, None, "none"),
    ]
    assert len(router.requests) == 1
    user = router.requests[0]["messages"][0]["content"]
    assert "1: CAFE NERO | Dubai, AE, pos" in user and "2: INTEREST CHARGED" in user
    assert router.requests[0]["context"].prompt_version == "merchants/v1"
    assert cache(asha.id) == {
        "cafe nero": ("Cafe Nero", None),
        "interest charged": (None, None),
    }

    # S-36.7: the cache is per user, so another user's texts are asked about for them.
    other = statement_with(ben.id, ["CAFE NERO 0099 DUBAI AE", "INTEREST CHARGED"])
    assert name(ben.id, other) == [("Cafe Nero", None, "ai"), (None, None, "none")]
    assert len(router.requests) == 2
    assert router.requests[1]["context"].user_id == ben.id
    assert cache(ben.id) == cache(asha.id)


def test_only_the_merchant_text_is_sent(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_merchant(monkeypatch)
    statement_id = statement_with(
        asha.id,
        [
            "IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT",
            "UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank",
        ],
    )
    name(asha.id, statement_id)
    user = router.requests[0]["messages"][0]["content"]
    for secret in ("312345678901", "XXXXXXX1234", "1234", "512345678901", "9876543210", "@ybl"):
        assert secret not in user
    assert "JOHN DOE" in user and "RAHUL KUMAR" in user


def test_a_failed_call_keeps_the_text_and_a_later_run_asks_again(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_merchant(monkeypatch, LLMProviderError("down"))
    statement_id = statement_with(asha.id, ["CAFE NERO JBR DUBAI AE"])
    assert name(asha.id, statement_id) == [("Cafe Nero", "Jumeirah Beach Residence", "text")]
    assert cache(asha.id) == {}

    router = fake_merchant(
        monkeypatch, {"items": [{"item": 1, "name": "Caffè Nero", "location": None}]}
    )
    assert name(asha.id, statement_id) == [("Caffè Nero", "Jumeirah Beach Residence", "ai")]
    assert len(router.requests) == 1


def test_without_ai_unknown_texts_keep_their_text(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    router = fake_merchant(monkeypatch)
    statement_id = statement_with(asha.id, ["SALARY ACME TECHNOLOGIES"])
    assert name(asha.id, statement_id, use_ai=False) == [("Salary Acme Technologies", None, "text")]
    assert router.requests == []


def test_naming_again_adds_no_rows_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_merchant(monkeypatch, {"items": [{"item": 1, "name": "Cafe Nero", "location": None}]})
    statement_id = statement_with(
        asha.id, ["POS 4821 CARREFOUR MOE DUBAI AE", "CAFE NERO DUBAI AE"]
    )
    assert name(asha.id, statement_id) == [
        ("Carrefour", "Mall of the Emirates", "rule"),
        ("Cafe Nero", None, "ai"),
    ]
    assert name(asha.id, statement_id) == [  # the AI's answer now comes from the cache
        ("Carrefour", "Mall of the Emirates", "rule"),
        ("Cafe Nero", None, "alias"),
    ]
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(Transaction)) == 2
    assert len(cache(asha.id)) == 1


def make_alias(db: Session, user_id: uuid.UUID) -> uuid.UUID:
    alias = MerchantAlias(user_id=user_id, pattern="rahul kumar", merchant="Rahul Kumar")
    db.add(alias)
    db.flush()
    return alias.id


def test_merchant_aliases_are_isolated(clean_state: None) -> None:
    assert_isolated("merchant_aliases", make_alias)


def test_a_users_payee_names_are_theirs_alone(asha: User, ben: User) -> None:
    """Isolation (S-36.7): the names a user's transfers paid are cached for that user only. Ben
    can't read, change, delete or add to Asha's cache, nor can the system session read it."""
    with user_session(asha.id) as db:
        db.add(MerchantAlias(user_id=asha.id, pattern="rahul kumar", merchant="Rahul Kumar"))
        db.commit()
    with user_session(ben.id) as db:
        assert db.scalar(select(func.count()).select_from(MerchantAlias)) == 0
        db.execute(text("DELETE FROM merchant_aliases"))  # sees no row it may delete
        db.execute(text("UPDATE merchant_aliases SET merchant = 'Evil'"))
        db.commit()
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO merchant_aliases (user_id, pattern, merchant) "
                    "VALUES (:asha, 'x', 'X')"
                ),
                {"asha": asha.id},
            )
        db.rollback()
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(MerchantAlias)) == 0
    assert cache(asha.id) == {"rahul kumar": ("Rahul Kumar", None)}


# --- End to end ---


def test_an_uploaded_statement_comes_back_named(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    router = fake_merchant(
        monkeypatch, {"items": [{"item": 1, "name": "Cafe Nero", "location": None}]}
    )
    rows = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-03-03", "description": "CAFE NERO 0042 DUBAI AE", "debit": "18.00"},
        {"date": "2026-03-04", "description": "ATM WDL ENBD DEIRA DUBAI AE", "debit": "500.00"},
    ]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    statement = open_statement(asha_client, document_id)
    got = [
        (
            t["channel"],
            t["merchant"],
            t["merchant_location"],
            t["merchant_city"],
            t["merchant_country"],
        )
        for t in statement["transactions"]
    ]
    assert got == [
        ("pos", "Carrefour", "Mall of the Emirates", "Dubai", "AE"),
        ("pos", "Cafe Nero", None, "Dubai", "AE"),
        ("atm", "ATM", None, "Dubai", "AE"),
    ]
    assert len(router.requests) == 1
    detail = asha_client.get(f"/documents/{document_id}").json()
    assert detail["status"] in ("processed", "needs_review")
    with user_session(asha.id) as db:
        extraction = db.scalars(select(Document.extraction).where(Document.id == document_id)).one()
    assert extraction["statement"]["read"]["merchants"] == {"rule": 2, "ai": 1}


def test_an_edited_description_is_named_again(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    rows = [{"date": "2026-03-02", "description": "CRF MOE DUBAI AE", "debit": "250.00"}]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    statement = open_statement(asha_client, document_id)
    txn = statement["transactions"][0]
    assert (txn["merchant"], txn["merchant_location"]) == ("Crf", "Mall of the Emirates")

    # A brand the rules know: named in the request, no AI call.
    router = fake_merchant(monkeypatch)
    url = f"/statements/{statement['id']}/transactions/{txn['id']}"
    body = row_body(txn, description="POS 4821 CARREFOUR MOE DUBAI AE")
    saved = asha_client.put(url, json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["transactions"][0]["merchant"] == "Carrefour"
    assert router.requests == []

    # A text nothing knows: the background task asks (it runs inline in tests).
    router = fake_merchant(
        monkeypatch, {"items": [{"item": 1, "name": "Kinokuniya", "location": None}]}
    )
    saved = asha_client.put(url, json=row_body(txn, description="KINOKUNIYA BOOK STORES DUBAI AE"))
    assert saved.status_code == 200, saved.text
    assert len(router.requests) == 1
    again = asha_client.get(f"/statements/{statement['id']}").json()["transactions"][0]
    assert (again["merchant"], again["merchant_city"]) == ("Kinokuniya", "Dubai")


def test_make_name_merchants_fills_in_older_rows(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    asha: User,
    asha_client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-03-03", "description": "CAFE NERO DUBAI AE", "debit": "18.00"},
    ]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    with user_session(asha.id) as db:  # as saved before this story
        db.execute(
            update(Transaction).values(
                channel=None, merchant=None, merchant_city=None, merchant_source=None
            )
        )
        db.commit()

    router = fake_merchant(
        monkeypatch, {"items": [{"item": 1, "name": "Cafe Nero", "location": None}]}
    )
    assert statements_cli(["merchants"]) == 0
    assert "Named merchants in 1 statement(s) of 1 user(s): 1 ai, 1 rule; 1 text(s) asked" in (
        capsys.readouterr().out
    )
    assert [(r.merchant, r.merchant_source) for r in rows_of(asha.id, document_id)] == [
        ("Carrefour", "rule"),
        ("Cafe Nero", "ai"),
    ]
    assert len(router.requests) == 1

    # Run again: nothing left to name.
    assert statements_cli(["merchants", "--no-ai"]) == 0
    assert "Named merchants in 0 statement(s)" in capsys.readouterr().out

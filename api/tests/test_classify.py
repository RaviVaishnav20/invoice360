"""Transaction types, categories and spend status (S-26.2, architecture §9.4, §10.1).

First the rules alone, on a table of descriptions from both countries, and the spend status of
each type. Then classifying saved rows: one batched AI call for what the rules miss, the merchant
category cache, a failed call, what is sent, and running it again. Then end to end: uploaded bank
and card statements come back typed on the review screen (the acceptance criteria: salary is
income, an ATM withdrawal is cash, an annual card fee is a fee), an edited row is typed again,
and `make classify-transactions` fills in older rows.

The merchant and txn_type calls are always faked; no test calls an AI service.
"""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.categorise.service import Tree, TreeEntry
from app.config import get_settings
from app.db import user_session
from app.llm.base import LLMProviderError, check_request
from app.llm.schema_adapter import flatten, to_strict
from app.models import (
    Category,
    Document,
    MerchantCategory,
    Statement,
    Transaction,
    TxnType,
    User,
)
from app.registry.admin import system_session
from app.registry.seed import seed_types
from app.statements import merchants
from app.statements.__main__ import main as statements_cli
from app.statements.classify import (
    Facts,
    build_request,
    category_by_rule,
    classify_rows,
    description_words,
    item_line,
    load_prompt,
    read_answer,
    type_by_rule,
)
from app.statements.merchants import by_rule, name_rows, normalise, parse
from app.statements.spend import status_of
from tests.helpers import make_user, signed_in
from tests.pipeline_helpers import (
    fake_identify,
    fake_statement_pages,
    fake_triage,
    fake_txn_type,
)
from tests.test_categories import load_migration
from tests.test_preprocess_pdf import digital_pdf
from tests.test_statement_checks import open_statement, row_body
from tests.test_statement_overlap import page, rows_of, upload_statement

SCHEMAS = get_settings().schemas_path
PROMPT = load_prompt(SCHEMAS)
MERCHANT_RULES = merchants.load_prompt(SCHEMAS).rules
CARD, BANK = "credit_card", "bank_account"
DEBIT, CREDIT = "debit", "credit"


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session, tree: None) -> User:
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


def facts(description: str, direction: str, account_type: str) -> Facts:
    """A row's facts as S-26.1 would leave them: its channel and whether its merchant is known."""
    parsed = parse(description, MERCHANT_RULES)
    found = by_rule(parsed, MERCHANT_RULES)
    return Facts(
        direction=direction,
        account_type=account_type,
        channel=parsed.channel.value if parsed.channel else None,
        merchant=found.merchant if found else parsed.text,
        merchant_known=found is not None and found.merchant is not None,
        merchant_brand=found is not None and found.source.value == "rule",
        words=tuple(normalise(description).split()),
    )


# description, direction, account type → the rules' type (None: left for the AI)
RULE_TABLE: list[tuple[str, str, str, TxnType | None]] = [
    # The acceptance examples.
    ("SALARY TRANSFER ACME TECHNOLOGIES LLC", CREDIT, BANK, TxnType.SALARY),
    ("ATM WDL ENBD DEIRA DUBAI AE", DEBIT, BANK, TxnType.CASH_WITHDRAWAL),
    ("ANNUAL FEE", DEBIT, CARD, TxnType.FEE),
    # Income.
    ("WPS SAL CREDIT NOV 2026 ACME", CREDIT, BANK, TxnType.SALARY),
    ("NEFT-HDFCN52026112012345-ACME INDIA PVT LTD-SALARY NOV", CREDIT, BANK, TxnType.SALARY),
    ("CREDIT INTEREST", CREDIT, BANK, TxnType.INTEREST),
    ("PROFIT PAID ON SAVINGS", CREDIT, BANK, TxnType.INTEREST),
    ("DIVIDEND HDFC LTD", CREDIT, BANK, TxnType.INCOME_OTHER),
    # Salary words come before a loan's (v3, S-36.3), and interest paid in before salary.
    ("SALARY DISBURSEMENT ACME TECHNOLOGIES", CREDIT, BANK, TxnType.SALARY),
    ("PAYROLL DISBURSAL NOV 2026", CREDIT, BANK, TxnType.SALARY),
    ("LOAN DISBURSEMENT 009876543210", CREDIT, BANK, TxnType.LOAN_DISBURSAL),
    ("DISBURSAL BAJAJ FINANCE", CREDIT, BANK, TxnType.LOAN_DISBURSAL),
    ("INT CR SALARY ACCOUNT", CREDIT, BANK, TxnType.INTEREST),
    ("LOAN EMI 009876543210", DEBIT, BANK, TxnType.LOAN_PAYMENT),
    ("CASH DEPOSIT CDM DEIRA", CREDIT, BANK, TxnType.INCOME_OTHER),
    # The bank's charges.
    ("VAT ON ANNUAL FEE", DEBIT, CARD, TxnType.FEE),
    ("LATE PAYMENT FEE", DEBIT, CARD, TxnType.FEE),
    ("CROSS CURRENCY TRANSACTION FEE", DEBIT, CARD, TxnType.FEE),
    ("SMS CHARGES FOR QTR", DEBIT, BANK, TxnType.FEE),
    ("GST ON SMS CHARGES", DEBIT, BANK, TxnType.FEE),
    ("ANNUAL FEE REVERSAL", CREDIT, CARD, TxnType.FEE),
    ("INTEREST CHARGED", DEBIT, CARD, TxnType.INTEREST),
    ("FINANCE CHARGES", DEBIT, CARD, TxnType.INTEREST),
    # Card bills.
    ("PAYMENT RECEIVED - THANK YOU", CREDIT, CARD, TxnType.CARD_PAYMENT),
    ("AUTOPAY PAYMENT", CREDIT, CARD, TxnType.CARD_PAYMENT),
    ("CC PAYMENT TO ENBD CARD XXXX1234", DEBIT, BANK, TxnType.CARD_PAYMENT),
    ("CRED CLUB CREDIT CARD BILL", DEBIT, BANK, TxnType.CARD_PAYMENT),
    # Cash, wallets, investments, own accounts.
    ("CASH WITHDRAWAL 0042 MUMBAI", DEBIT, BANK, TxnType.CASH_WITHDRAWAL),
    ("PAYTM WALLET ADD MONEY", DEBIT, BANK, TxnType.WALLET_TOPUP),
    ("SIP ZERODHA COIN", DEBIT, BANK, TxnType.INVESTMENT),
    ("FD BOOKED 12345678", DEBIT, BANK, TxnType.INVESTMENT),
    ("TRANSFER TO OWN ACCOUNT 7788", DEBIT, BANK, TxnType.OWN_TRANSFER),
    ("UPI/512345678901/SELF/ravi@okhdfc/HDFC Bank", DEBIT, BANK, TxnType.OWN_TRANSFER),
    # Purchases and refunds.
    ("POS 4821 CARREFOUR MOE DUBAI AE", DEBIT, CARD, TxnType.PURCHASE),
    ("POS 4821 CARREFOUR MOE DUBAI AE", DEBIT, BANK, TxnType.PURCHASE),
    ("CAFE NERO JBR DUBAI AE", DEBIT, CARD, TxnType.PURCHASE),
    ("REFUND CARREFOUR MOE DUBAI AE", CREDIT, CARD, TxnType.REFUND),
    ("AMAZON.AE                 DUBAI         ARE", CREDIT, CARD, TxnType.REFUND),
    ("CASHBACK CREDIT", CREDIT, CARD, TxnType.REFUND),
    # A debit card on a bank account, printed without a POS prefix: a brand is a business.
    ("CARREFOUR HYPERMARKET DEIRA", DEBIT, BANK, TxnType.PURCHASE),
    ("DEWA BILL PAYMENT", DEBIT, BANK, TxnType.PURCHASE),
    ("IKEA REFUND", CREDIT, BANK, TxnType.REFUND),
    ("UPI/512345678901/SWIGGY/swiggy.in@axisbank/Payment", DEBIT, BANK, TxnType.PURCHASE),
    # Left for the AI: a person by UPI or IMPS, wording no rule knows.
    ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", DEBIT, BANK, None),
    ("SELF SERVICE LAUNDRY", DEBIT, BANK, None),
    ("RAHUL KUMAR", DEBIT, BANK, None),  # a person: never a purchase by rule
    ("INWARD REMITTANCE AL ANSARI EXCHANGE", CREDIT, BANK, None),
]


@pytest.mark.parametrize(("description", "direction", "account", "expected"), RULE_TABLE)
def test_rule_table(
    description: str, direction: str, account: str, expected: TxnType | None
) -> None:
    assert type_by_rule(facts(description, direction, account), PROMPT.types) == expected


@pytest.mark.parametrize(
    ("merchant", "expected"),
    [
        ("Carrefour", ("Groceries",)),
        ("carrefour", ("Groceries",)),
        ("Talabat", ("Dining",)),
        ("Cafe Nero", ("Dining",)),
        ("Al Noor Pharmacy", ("Health and pharmacy",)),
        ("DEWA", ("Utilities and telecom",)),
        ("GEMS Wellington Academy", ("Education",)),
        ("Amazon", ("Other",)),
        ("Rahul Kumar", None),
        (None, None),
    ],
)
def test_merchant_category_rules(merchant: str | None, expected: tuple[str, ...] | None) -> None:
    assert category_by_rule(merchant, PROMPT.categories) == expected


def txn(kind: TxnType | None, direction: str = DEBIT, **links: Any) -> Transaction:
    return Transaction(txn_type=kind.value if kind else None, direction=direction, **links)


@pytest.mark.parametrize(
    ("row", "reversed_", "expected"),
    [
        (txn(TxnType.PURCHASE), False, ("spend", None)),
        (txn(TxnType.PURCHASE, CREDIT), False, ("refund", None)),
        (txn(TxnType.REFUND, CREDIT), False, ("refund", None)),
        (txn(TxnType.SALARY, CREDIT), False, ("income", None)),
        (txn(TxnType.INCOME_OTHER, CREDIT), False, ("income", None)),
        (txn(TxnType.INTEREST, CREDIT), False, ("income", None)),
        (txn(TxnType.INTEREST), False, ("spend", None)),
        (txn(TxnType.FEE), False, ("spend", None)),
        (txn(TxnType.FEE, CREDIT), False, ("refund", None)),
        (txn(TxnType.CASH_WITHDRAWAL), False, ("spend", None)),
        (txn(TxnType.WALLET_TOPUP), False, ("spend", None)),
        (txn(TxnType.SENT_TO_OTHERS), False, ("spend", None)),
        (txn(TxnType.OWN_TRANSFER), False, ("excluded", "own_transfer")),
        (txn(TxnType.OWN_TRANSFER, CREDIT), False, ("excluded", "own_transfer")),
        (txn(TxnType.CARD_PAYMENT, CREDIT), False, ("excluded", "card_payment")),
        (txn(TxnType.INVESTMENT), False, ("excluded", "investment")),
        (txn(TxnType.INSTALMENT, instalment_of_id=uuid.uuid4()), False, ("excluded", "instalment")),
        (txn(TxnType.INSTALMENT), False, ("spend", None)),  # its purchase isn't found yet
        (txn(TxnType.INSTALMENT, CREDIT), False, ("excluded", "instalment")),  # a booking credit
        (txn(TxnType.PURCHASE, duplicate_of_id=uuid.uuid4()), False, ("excluded", "duplicate")),
        (txn(TxnType.REFUND, CREDIT, reversal_of_id=uuid.uuid4()), False, ("excluded", "reversal")),
        (txn(TxnType.PURCHASE), True, ("excluded", "reversal")),
        (txn(None, duplicate_of_id=uuid.uuid4()), False, ("excluded", "duplicate")),
        (txn(None), False, (None, None)),
    ],
)
def test_spend_status_of_each_type(
    row: Transaction, reversed_: bool, expected: tuple[str | None, str | None]
) -> None:
    status, reason = status_of(row, reversed_=reversed_)
    assert (status and status.value, reason and reason.value) == expected


def test_only_words_are_sent_from_a_description() -> None:
    assert description_words("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT") == (
        "IMPS JOHN DOE HDFC RENT"
    )
    assert description_words("UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank") == (
        "UPI RAHUL KUMAR HDFC Bank"
    )
    line = item_line(
        facts("UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank", DEBIT, BANK),
        "UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank",
    )
    assert line == "debit, bank_account | upi | RAHUL KUMAR | UPI RAHUL KUMAR HDFC Bank"


TREE = Tree(
    (
        TreeEntry(uuid.uuid4(), ("Groceries",)),
        TreeEntry(uuid.uuid4(), ("Dining",)),
        TreeEntry(uuid.uuid4(), ("Other",)),
    )
)


def test_the_schema_is_sendable_to_both_providers() -> None:
    system, user, schema = build_request(PROMPT, TREE, ["debit, credit_card | pos | X | X"])
    assert "1. Groceries\n2. Dining\n3. Other" in system
    assert "1: debit, credit_card | pos | X | X" in user
    assert schema["properties"]["items"]["items"]["properties"]["category"]["enum"] == [
        1,
        2,
        3,
        None,
    ]
    check_request([{"role": "user", "content": user}], schema, "txn_type")
    to_strict(schema)
    assert flatten(schema)["type"] == "object"


def test_answers_with_unknown_numbers_types_and_categories_are_ignored() -> None:
    got = read_answer(
        {
            "items": [
                {"item": 1, "type": "purchase", "category": 2},
                {"item": 1, "type": "fee", "category": None},  # a second answer for item 1
                {"item": 2, "type": "instalment", "category": 9},  # never the AI's; no category 9
                {"item": 3, "type": "salary", "category": None},  # no item 3
            ]
        },
        TREE,
        ["a", "b"],
    )
    assert {k: (v.type, v.category_id) for k, v in got.items()} == {
        "a": (TxnType.PURCHASE, TREE.entries[1].id),
        "b": (None, None),
    }


# --- Classifying saved rows ---


def statement_with(
    user_id: uuid.UUID, rows: list[tuple[str, str]], account_type: str = CARD
) -> uuid.UUID:
    """A statement of `user_id` with one row per (description, direction), its merchants named
    by the rules and the cache, without a document's pipeline."""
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
            user_id=user_id, document_id=document.id, account_type=account_type, page_count=1
        )
        db.add(statement)
        db.flush()
        for n, (description, direction) in enumerate(rows, start=1):
            db.add(
                Transaction(
                    user_id=user_id,
                    statement_id=statement.id,
                    row_no=n,
                    page_no=1,
                    amount_page_no=1,
                    description_raw=description,
                    amount=Decimal("10.00"),
                    direction=direction,
                    currency="AED",
                )
            )
        db.flush()
        saved = db.scalars(select(Transaction).where(Transaction.statement_id == statement.id))
        name_rows(db, user_id, list(saved), use_ai=False)
        db.commit()
        return statement.id


Got = tuple[str | None, str | None, str | None, str | None, str | None]


def classify(user_id: uuid.UUID, statement_id: uuid.UUID, *, use_ai: bool = True) -> list[Got]:
    """(type, type source, category name, spend status, excluded reason) per row."""
    with user_session(user_id) as db:
        rows = db.scalars(
            select(Transaction)
            .where(Transaction.statement_id == statement_id)
            .order_by(Transaction.row_no)
        ).all()
        classify_rows(db, user_id, rows, use_ai=use_ai)
        db.commit()
        names = dict(db.execute(select(Category.id, Category.name)).all())
        return [
            (
                r.txn_type,
                r.txn_type_source,
                names.get(r.category_id) if r.category_id else None,
                r.spend_status,
                r.excluded_reason,
            )
            for r in db.scalars(
                select(Transaction)
                .where(Transaction.statement_id == statement_id)
                .order_by(Transaction.row_no)
            )
        ]


def category_number(name: str) -> int:
    """The number the prompt gives a top-level category (the seeded tree's order)."""
    with system_session() as db:
        from app.categorise.service import load_tree

        labels = [e.label for e in load_tree(db).entries]
    return labels.index(name) + 1


def merchant_cache() -> dict[str, str]:
    with system_session() as db:
        return dict(
            db.execute(
                select(MerchantCategory.pattern, Category.name).join(
                    Category, Category.id == MerchantCategory.category_id
                )
            ).all()
        )


def test_rules_first_then_one_batched_call_for_the_rest(
    monkeypatch: pytest.MonkeyPatch, asha: User, ben: User
) -> None:
    router = fake_txn_type(
        monkeypatch,
        {
            "items": [
                # Items go in sorted order: the IMPS row, then the bookshop.
                {"item": 1, "type": "sent_to_others", "category": None},
                {"item": 2, "type": "purchase", "category": category_number("Other")},
            ]
        },
    )
    statement_id = statement_with(
        asha.id,
        [
            ("SALARY TRANSFER ACME TECHNOLOGIES LLC", CREDIT),
            ("ATM WDL ENBD DEIRA DUBAI AE", DEBIT),
            ("POS 4821 CARREFOUR MOE DUBAI AE", DEBIT),
            ("KINOKUNIYA BOOK STORES DUBAI AE", DEBIT),  # a card purchase, category unknown
            ("KINOKUNIYA BOOK STORES DUBAI AE", DEBIT),  # the same item: asked once
            ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-GIFT", DEBIT),  # type unknown
            ("CC PAYMENT TO ENBD CARD XXXX1234", DEBIT),
            ("INTEREST CHARGED", DEBIT),
            ("CREDIT INTEREST", CREDIT),
        ],
        account_type=BANK,
    )
    assert classify(asha.id, statement_id) == [
        ("salary", "rule", None, "income", None),
        ("cash_withdrawal", "rule", "Cash", "spend", None),
        ("purchase", "rule", "Groceries", "spend", None),
        ("purchase", "rule", "Other", "spend", None),
        ("purchase", "rule", "Other", "spend", None),
        ("sent_to_others", "ai", "Transfers to others", "spend", None),
        ("card_payment", "rule", None, "excluded", "card_payment"),
        ("interest", "rule", "Bank and transfer fees", "spend", None),
        ("interest", "rule", None, "income", None),
    ]
    assert len(router.requests) == 1
    request = router.requests[0]
    user = request["messages"][0]["content"]
    # The two bookshop rows are one item: the merchant and the description's words.
    assert user.count("| Kinokuniya Book Stores | KINOKUNIYA BOOK STORES DUBAI AE") == 1
    assert "debit, bank_account | imps | John Doe | IMPS JOHN DOE HDFC GIFT" in user
    assert request["context"].prompt_version == "txn_type/v3"
    assert "Bank and transfer fees" in request["system"]
    assert merchant_cache() == {"kinokuniya book stores": "Other"}

    # Another user's card purchase there comes from the cache: no second call.
    other = statement_with(ben.id, [("KINOKUNIYA BOOK STORES DUBAI AE", DEBIT)])
    assert classify(ben.id, other) == [("purchase", "rule", "Other", "spend", None)]
    assert len(router.requests) == 1


def test_amounts_references_and_vpas_are_never_sent(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    router = fake_txn_type(monkeypatch)
    statement_id = statement_with(
        asha.id,
        [
            ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", DEBIT),
            ("UPI/512345678901/RAHUL KUMAR/9876543210@ybl/HDFC Bank", DEBIT),
        ],
        account_type=BANK,
    )
    classify(asha.id, statement_id)
    sent = router.requests[0]["messages"][0]["content"] + router.requests[0]["system"]
    for secret in ("312345678901", "XXXXXXX1234", "1234", "512345678901", "9876543210", "@ybl"):
        assert secret not in sent
    assert "10.00" not in sent
    assert "JOHN DOE" in sent and "RAHUL KUMAR" in sent


def test_a_failed_call_leaves_rows_untyped_and_a_later_run_asks_again(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_txn_type(monkeypatch, LLMProviderError("down"))
    statement_id = statement_with(
        asha.id,
        [("ANNUAL FEE", DEBIT), ("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", DEBIT)],
        account_type=BANK,
    )
    assert classify(asha.id, statement_id) == [
        ("fee", "rule", "Bank and transfer fees", "spend", None),
        (None, None, None, None, None),
    ]

    router = fake_txn_type(
        monkeypatch, {"items": [{"item": 1, "type": "purchase", "category": None}]}
    )
    assert classify(asha.id, statement_id) == [
        ("fee", "rule", "Bank and transfer fees", "spend", None),
        ("purchase", "ai", "Other", "spend", None),  # no category from the AI: "Other"
    ]
    assert len(router.requests) == 1

    # The AI's type is kept: a later run asks nothing.
    assert classify(asha.id, statement_id)[1] == ("purchase", "ai", "Other", "spend", None)
    assert len(router.requests) == 1


def test_without_ai_unknown_rows_stay_untyped(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    router = fake_txn_type(monkeypatch)
    statement_id = statement_with(
        asha.id, [("IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-RENT", DEBIT)], account_type=BANK
    )
    assert classify(asha.id, statement_id, use_ai=False) == [(None, None, None, None, None)]
    assert router.requests == []


def test_classifying_again_adds_no_rows_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, asha: User
) -> None:
    fake_txn_type(
        monkeypatch,
        {"items": [{"item": 1, "type": "purchase", "category": category_number("Dining")}]},
    )
    statement_id = statement_with(
        asha.id, [("POS 4821 CARREFOUR MOE DUBAI AE", DEBIT), ("KINOKUNIYA DUBAI AE", DEBIT)]
    )
    first = classify(asha.id, statement_id)
    assert first == [
        ("purchase", "rule", "Groceries", "spend", None),
        ("purchase", "rule", "Dining", "spend", None),
    ]
    assert classify(asha.id, statement_id) == first
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(Transaction)) == 2
    assert len(merchant_cache()) == 1


def test_an_instalment_stays_one(monkeypatch: pytest.MonkeyPatch, asha: User) -> None:
    fake_txn_type(monkeypatch)
    statement_id = statement_with(asha.id, [("EPP 03/12 SHARAF DG", DEBIT)])
    with user_session(asha.id) as db:
        db.execute(update(Transaction).values(txn_type="instalment", txn_type_source="rule"))
        db.commit()
    # Its purchase isn't found: it counts, under its merchant's category.
    assert classify(asha.id, statement_id) == [("instalment", "rule", "Electronics", "spend", None)]


def test_users_read_the_cache_but_cant_write_it(asha: User) -> None:
    with system_session() as db:
        groceries = db.scalars(select(Category.id).where(Category.name == "Groceries")).one()
        db.add(MerchantCategory(pattern="kinokuniya", category_id=groceries))
        db.commit()
    with user_session(asha.id) as db:
        assert db.scalar(select(func.count()).select_from(MerchantCategory)) == 1
        with pytest.raises(DBAPIError):
            db.execute(
                text("INSERT INTO merchant_categories (pattern, category_id) VALUES ('x', :c)"),
                {"c": groceries},
            )
        db.rollback()
        db.execute(text("DELETE FROM merchant_categories"))  # sees no row it may delete
        db.execute(text("UPDATE merchant_categories SET pattern = 'evil'"))
        db.commit()
    assert merchant_cache() == {"kinokuniya": "Groceries"}


def test_a_user_cant_read_anothers_types(asha: User, ben: User) -> None:
    statement_with(asha.id, [("ANNUAL FEE", DEBIT)])
    with user_session(asha.id) as db:
        classify_rows(db, asha.id, db.scalars(select(Transaction)).all(), use_ai=False)
        db.commit()
    with user_session(ben.id) as db:
        assert db.scalars(select(Transaction.spend_status)).all() == []
        assert db.execute(text("SELECT count(*) FROM transactions")).scalar_one() == 0


# --- End to end ---


def upload_bank_statement(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]
) -> uuid.UUID:
    fake_triage(monkeypatch, "bank_statement")
    fake_identify(monkeypatch, "enbd_current")
    fake_statement_pages(monkeypatch, list(page("2026-11-01", "2026-11-30", rows)))
    pdf = digital_pdf([["Emirates NBD account statement"]])
    response = client.post("/documents", files=[("files", ("bank.pdf", pdf, "application/pdf"))])
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["results"][0]["document_id"])


def shown(statement: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (t["txn_type"], t["category"], t["spend_status"], t["excluded_reason"], t["counted"])
        for t in statement["transactions"]
    ]


def test_salary_is_income_and_an_atm_withdrawal_is_cash(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    router = fake_txn_type(
        monkeypatch, {"items": [{"item": 1, "type": "sent_to_others", "category": None}]}
    )
    rows = [
        {"date": "2026-11-01", "description": "SALARY ACME TECHNOLOGIES LLC", "credit": "25000.00"},
        {"date": "2026-11-03", "description": "ATM WDL ENBD DEIRA DUBAI AE", "debit": "500.00"},
        {"date": "2026-11-05", "description": "CC PAYMENT ENBD CARD XXXX1234", "debit": "2000.00"},
        {
            "date": "2026-11-07",
            "description": "IMPS-312345678901-JOHN DOE-HDFC-XXXXXXX1234-GIFT",
            "debit": "300.00",
        },
    ]
    document_id = upload_bank_statement(asha_client, monkeypatch, rows)
    statement = open_statement(asha_client, document_id)
    assert statement["account_type"] == "bank_account"
    assert shown(statement) == [
        ("salary", None, "income", None, True),
        ("cash_withdrawal", "Cash", "spend", None, True),
        ("card_payment", None, "excluded", "card_payment", False),
        ("sent_to_others", "Transfers to others", "spend", None, True),
    ]
    assert len(router.requests) == 1
    with user_session(asha.id) as db:
        extraction = db.scalars(select(Document.extraction).where(Document.id == document_id)).one()
    assert extraction["statement"]["read"]["types"] == {"rule": 3, "ai": 1}


def test_an_annual_card_fee_is_a_fee(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    rows = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-03-03", "description": "ANNUAL FEE", "debit": "300.00"},
        {"date": "2026-03-03", "description": "VAT ON ANNUAL FEE", "debit": "15.00"},
        {"date": "2026-03-10", "description": "REFUND CARREFOUR MOE DUBAI AE", "credit": "40.00"},
        {"date": "2026-03-20", "description": "PAYMENT RECEIVED - THANK YOU", "credit": "1000.00"},
    ]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    statement = open_statement(asha_client, document_id)
    assert shown(statement) == [
        ("purchase", "Groceries", "spend", None, True),
        ("fee", "Bank and transfer fees", "spend", None, True),
        ("fee", "Bank and transfer fees", "spend", None, True),
        ("refund", "Groceries", "refund", None, True),
        ("card_payment", None, "excluded", "card_payment", False),
    ]


def test_a_reversed_charge_and_a_repeated_row_are_excluded(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    march = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-03-04", "description": "POS 4821 SHARAF DG DUBAI AE", "debit": "999.00"},
        {"date": "2026-03-05", "description": "REV SHARAF DG DUBAI AE", "credit": "999.00"},
    ]
    upload_statement(asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", march))
    # April's statement repeats March's last days.
    april = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-04-02", "description": "ANNUAL FEE", "debit": "300.00"},
    ]
    second = upload_statement(
        asha_client, monkeypatch, "apr", page("2026-03-01", "2026-04-30", april)
    )
    first_rows = rows_of(asha.id, open_statement_document(asha.id, exclude=second))
    assert [(r.spend_status, r.excluded_reason) for r in first_rows] == [
        ("spend", None),
        ("excluded", "reversal"),
        ("excluded", "reversal"),
    ]
    assert [(r.spend_status, r.excluded_reason) for r in rows_of(asha.id, second)] == [
        ("excluded", "duplicate"),
        ("spend", None),
    ]


def open_statement_document(user_id: uuid.UUID, *, exclude: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        return db.scalars(
            select(Statement.document_id).where(Statement.document_id != exclude)
        ).one()


def test_an_edited_row_is_typed_again(
    monkeypatch: pytest.MonkeyPatch, seeded: Session, asha: User, asha_client: TestClient
) -> None:
    rows = [{"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "9"}]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    statement = open_statement(asha_client, document_id)
    txn = statement["transactions"][0]
    assert (txn["txn_type"], txn["category"]) == ("purchase", "Groceries")
    url = f"/statements/{statement['id']}/transactions/{txn['id']}"

    # The rules know it: typed in the request, no AI call.
    router = fake_txn_type(monkeypatch)
    saved = asha_client.put(url, json=row_body(txn, description="ANNUAL FEE"))
    assert saved.status_code == 200, saved.text
    assert shown(saved.json()) == [("fee", "Bank and transfer fees", "spend", None, True)]
    assert router.requests == []

    # A credit now: a fee waived takes spend down.
    saved = asha_client.put(
        url, json=row_body(txn, description="ANNUAL FEE WAIVER", debit=None, credit="9")
    )
    assert saved.status_code == 200, saved.text
    assert shown(saved.json()) == [("fee", "Bank and transfer fees", "refund", None, True)]

    # Nothing knows it: the background task asks (it runs inline in tests).
    router = fake_txn_type(
        monkeypatch, {"items": [{"item": 1, "type": "income_other", "category": None}]}
    )
    saved = asha_client.put(
        url, json=row_body(txn, description="MONEY FROM DAD", debit=None, credit="9")
    )
    assert saved.status_code == 200, saved.text
    assert len(router.requests) == 1
    again = asha_client.get(f"/statements/{statement['id']}").json()
    assert shown(again) == [("income_other", None, "income", None, True)]


def test_make_classify_transactions_fills_in_older_rows(
    monkeypatch: pytest.MonkeyPatch,
    seeded: Session,
    asha: User,
    asha_client: TestClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = [
        {"date": "2026-03-02", "description": "POS 4821 CARREFOUR MOE DUBAI AE", "debit": "250.00"},
        {"date": "2026-03-03", "description": "ANNUAL FEE", "debit": "300.00"},
        {"date": "2026-03-04", "description": "MONTHLY PLAN XYZ", "debit": "30.00"},
    ]
    document_id = upload_statement(
        asha_client, monkeypatch, "mar", page("2026-03-01", "2026-03-31", rows)
    )
    with user_session(asha.id) as db:  # as saved before this story
        db.execute(
            update(Transaction).values(
                txn_type=None,
                txn_type_source=None,
                category_id=None,
                spend_status=None,
                excluded_reason=None,
            )
        )
        db.commit()

    router = fake_txn_type(
        monkeypatch,
        {"items": [{"item": 1, "type": "purchase", "category": category_number("Subscriptions")}]},
    )
    assert statements_cli(["classify"]) == 0
    out = capsys.readouterr().out
    assert "Classified transactions in 1 statement(s) of 1 user(s): 1 ai, 2 rule; 1 item(s)" in out
    assert [(r.txn_type, r.spend_status) for r in rows_of(asha.id, document_id)] == [
        ("purchase", "spend"),
        ("fee", "spend"),
        ("purchase", "spend"),
    ]
    assert len(router.requests) == 1

    # Run again: nothing left to classify.
    assert statements_cli(["classify", "--no-ai"]) == 0
    assert "Classified transactions in 0 statement(s)" in capsys.readouterr().out

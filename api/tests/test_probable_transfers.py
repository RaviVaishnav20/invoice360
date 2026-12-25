"""Probable own transfers, the add-account prompt and "Not mine" (S-27.3, architecture §10.2).

First what a description says about the other account (its last digits and its bank). Then saved
rows: a transfer to an account not in the app is left out and flagged, once; the user's name on a
transfer to others flags it too; what is never flagged; an account already in the app means the
row waits for its statement. Then the answers, through the API: "Yes" adds the account, and the
other account's statement pairs the row (the acceptance criteria: excluded until confirmed); "Not
mine" counts it under "Transfers to others" and adds its payee. The prompts are isolated per user.

No test calls an AI service.
"""

import datetime as dt
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import user_session
from app.models import (
    Account,
    Category,
    Document,
    Notification,
    Payee,
    Statement,
    Transaction,
    TransferPrompt,
    User,
)
from app.passwords.banks import KNOWN_BANKS, bank_in_text
from app.registry.admin import system_session
from app.statements.probable import last4_in
from app.statements.transfers import refresh_pairs
from tests.helpers import make_user, signed_in
from tests.isolation import assert_isolated
from tests.test_categories import load_migration
from tests.test_transfers import BANK, CREDIT, DEBIT, MOVED, NOV, Book, pairs, state

PROBABLE = ("own_transfer", "rule", None, "excluded", "probable_own_transfer")


@pytest.fixture
def tree(db: Session) -> None:
    with system_session() as system:
        load_migration().seed(system.connection())
        system.commit()


@pytest.fixture
def asha(db: Session, tree: None) -> User:
    return make_user(db, email="asha@example.com", name="Asha Menon")


@pytest.fixture
def ben(db: Session, tree: None) -> User:
    return make_user(db, email="ben@example.com", name="Ben Thomas")


# --- What a description says ---


@pytest.mark.parametrize(
    ("description", "own", "expected"),
    [
        ("OWN ACCOUNT TRANSFER TO HDFC XXXX7788", None, "7788"),
        ("SELF TRF A/C 50100012347788", None, "7788"),
        ("IB TRF TO 1012-0017788", None, "7788"),
        ("TRANSFER TO OWN ACCOUNT **7788 FROM **3301", "3301", "7788"),
        ("FROM XXXX3301 OWN ACCOUNT", "3301", None),  # only the row's own account
        ("OWN ACCOUNT TRANSFER", None, None),
        ("REF 1234567 OWN ACCOUNT", None, None),  # a reference, not an account
        (None, None, None),
    ],
)
def test_the_other_accounts_last_digits(
    description: str | None, own: str | None, expected: str | None
) -> None:
    assert last4_in(description, own) == expected


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("OWN ACCOUNT TRANSFER TO HDFC XXXX7788", "HDFC Bank"),
        ("NEFT DR-HDFC0001234-ASHA MENON-SELF", "HDFC Bank"),  # an IFSC code
        ("TRANSFER TO EMIRATES NBD 7788", "Emirates NBD"),
        ("SELF TRF ADIB XXXX7788", "Abu Dhabi Islamic Bank"),  # not Dubai Islamic Bank
        ("SELF TRANSFER FABRIC STORE", None),  # "fab" only as a whole word
        ("OWN ACCOUNT TRANSFER", None),
    ],
)
def test_the_other_accounts_bank(description: str, expected: str | None) -> None:
    assert bank_in_text(description, KNOWN_BANKS) == expected


# --- Saved rows ---


def prompts(user_id: uuid.UUID) -> list[TransferPrompt]:
    with user_session(user_id) as db:
        found = db.scalars(select(TransferPrompt).where(TransferPrompt.user_id == user_id)).all()
        db.expunge_all()
        return list(found)


def notifications(user_id: uuid.UUID) -> list[tuple[str, str | None]]:
    with user_session(user_id) as db:
        return [
            (n.title, n.link)
            for n in db.scalars(select(Notification).where(Notification.user_id == user_id))
        ]


def statement_of(user_id: uuid.UUID, txn_id: uuid.UUID) -> uuid.UUID:
    with user_session(user_id) as db:
        return db.get_one(Transaction, txn_id).statement_id


def test_a_transfer_to_an_account_not_in_the_app_is_flagged_once(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    sent, coffee = book.statement(
        current,
        [
            ("OWN ACCOUNT TRANSFER TO HDFC XXXX7788", "5000.00", DEBIT, NOV),
            ("POS CARABAO COFFEE DUBAI", "18.00", DEBIT, NOV),
        ],
    )
    assert state(asha.id, sent) == PROBABLE
    assert state(asha.id, coffee)[3] == "spend"
    (prompt,) = prompts(asha.id)
    assert (prompt.txn_id, prompt.bank, prompt.last4, prompt.account_id, prompt.status) == (
        sent,
        "HDFC Bank",
        "7788",
        None,
        "open",
    )
    link = f"/statements/{statement_of(asha.id, sent)}#transfers"
    assert notifications(asha.id) == [("Transfers to check", link)]

    with user_session(asha.id) as db:
        for _ in range(2):
            assert refresh_pairs(db, asha.id).probable == 1
        db.commit()
    assert [p.id for p in prompts(asha.id)] == [prompt.id]
    assert len(notifications(asha.id)) == 1


def test_the_users_name_on_a_transfer_to_others_flags_it(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(current, [("IMPS ASHA MENON ICICI", "900.00", DEBIT, NOV)])
    with user_session(asha.id) as db:
        row = db.get_one(Transaction, sent)
        row.txn_type, row.txn_type_source = "sent_to_others", "ai"  # as the AI would type it
        refresh_pairs(db, asha.id)
        db.commit()
    (prompt,) = prompts(asha.id)
    assert (prompt.bank, prompt.last4) == ("ICICI Bank", None)
    assert state(asha.id, sent)[3:] == ("excluded", "probable_own_transfer")


def test_never_flagged(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    card = book.account("credit_card", "4821")
    book.statement(
        current,
        [
            ("IMPS JOHN DOE", "300.00", DEBIT, NOV),  # nothing says it's the user's
            ("OWN ACCOUNT TRANSFER", "400.00", CREDIT, NOV),  # money in
            ("CC PAYMENT ENBD CARD XXXX9900", "500.00", DEBIT, NOV),  # a card payment
        ],
    )
    book.statement(card, [("OWN ACCOUNT TRANSFER", "600.00", DEBIT, NOV)])  # on a card
    assert prompts(asha.id) == []
    assert notifications(asha.id) == []


def test_an_account_already_in_the_app_waits_for_its_statement(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    savings = book.account("savings", "7788", bank="ADCB")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER TO XXXX7788", "5000.00", DEBIT, NOV)])
    (prompt,) = prompts(asha.id)
    assert (prompt.bank, prompt.last4, prompt.account_id) == ("ADCB", "7788", savings)
    assert state(asha.id, sent) == PROBABLE
    with signed_in("asha@example.com") as client:
        body = client.get(f"/statements/{statement_of(asha.id, sent)}").json()
    (out,) = body["transfer_prompts"]
    assert (out["transaction_id"], out["state"], out["account_label"]) == (
        str(sent),
        "waiting",
        "ADCB savings account ••7788",
    )


# --- The answers ---


def test_yes_adds_the_account_and_its_statement_pairs_the_row(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(
        current, [("OWN ACCOUNT TRANSFER TO ADCB XXXX7788", "5000.00", DEBIT, NOV)]
    )
    statement_id = statement_of(asha.id, sent)
    (prompt,) = prompts(asha.id)
    with signed_in("asha@example.com") as client:
        body = client.get(f"/statements/{statement_id}").json()
        assert [(p["id"], p["state"], p["bank"], p["last4"]) for p in body["transfer_prompts"]] == [
            (str(prompt.id), "ask", "Abu Dhabi Commercial Bank", "7788")
        ]
        response = client.post(
            f"/statements/{statement_id}/transfer-prompts/{prompt.id}/add-account"
        )
        assert response.status_code == 200, response.text
        (out,) = response.json()["transfer_prompts"]
        assert out["state"] == "waiting"
    with user_session(asha.id) as db:
        account = db.scalars(select(Account).where(Account.last4 == "7788")).one()
        assert (account.bank, account.country, account.currency, account.type) == (
            "Abu Dhabi Commercial Bank",
            "AE",
            "AED",
            "savings",
        )
        account_id = account.id
    # Excluded until confirmed: adding the account isn't enough.
    assert state(asha.id, sent) == PROBABLE
    assert prompts(asha.id)[0].status == "added"

    # Its statement arrives with the other side: paired, and the prompt goes.
    (got,) = book.statement(
        account_id, [("OWN ACCOUNT TRANSFER", "5000.00", CREDIT, NOV + dt.timedelta(days=1))]
    )
    assert pairs(asha.id) == {(sent, got, "own_transfer")}
    assert state(asha.id, sent) == MOVED
    assert prompts(asha.id) == []


def test_yes_needs_the_bank_and_the_digits(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER", "5000.00", DEBIT, NOV)])
    (prompt,) = prompts(asha.id)
    with signed_in("asha@example.com") as client:
        response = client.post(
            f"/statements/{statement_of(asha.id, sent)}/transfer-prompts/{prompt.id}/add-account"
        )
    assert response.status_code == 400
    assert response.json()["detail"] == (
        "The description doesn't say which account. Pick it, or add a new one."
    )
    assert state(asha.id, sent) == PROBABLE


def test_which_account_names_the_users_account_and_its_statement_pairs_the_row(
    asha: User,
) -> None:
    """S-34.8: the description names no account, so the user picks it."""
    book = Book(asha.id)
    current = book.account("current", "3301")
    nre = book.account("savings", "4410", bank="HDFC Bank")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER", "5000.00", DEBIT, NOV)])
    statement_id = statement_of(asha.id, sent)
    (prompt,) = prompts(asha.id)
    with signed_in("asha@example.com") as client:
        body = client.get(f"/statements/{statement_id}").json()
        assert body["account_id"] == str(current)
        (out,) = body["transfer_prompts"]
        assert (out["state"], out["account_id"]) == ("ask", None)
        response = client.post(
            f"/statements/{statement_id}/transfer-prompts/{prompt.id}/account",
            json={"account_id": str(nre)},
        )
        assert response.status_code == 200, response.text
        (out,) = response.json()["transfer_prompts"]
        assert (out["state"], out["account_id"], out["account_label"]) == (
            "waiting",
            str(nre),
            "HDFC Bank savings account ••4410",
        )
    # Left out of spend until its statement confirms it, and a refresh keeps the answer.
    assert state(asha.id, sent) == PROBABLE
    with user_session(asha.id) as db:
        refresh_pairs(db, asha.id)
        db.commit()
    (kept,) = prompts(asha.id)
    assert (kept.status, kept.account_id) == ("added", nre)

    (got,) = book.statement(
        nre, [("FUNDS TRANSFER CREDIT", "5000.00", CREDIT, NOV + dt.timedelta(days=1))]
    )
    assert pairs(asha.id) == {(sent, got, "own_transfer")}
    assert state(asha.id, sent) == MOVED
    assert prompts(asha.id) == []


def test_which_account_can_be_changed_while_waiting(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    first = book.account("savings", "7788", bank="ADCB")
    second = book.account("savings", "4410", bank="HDFC Bank")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER TO XXXX7788", "50.00", DEBIT, NOV)])
    (prompt,) = prompts(asha.id)
    assert prompt.account_id == first  # the description names it: waiting already
    with signed_in("asha@example.com") as client:
        response = client.post(
            f"/statements/{statement_of(asha.id, sent)}/transfer-prompts/{prompt.id}/account",
            json={"account_id": str(second)},
        )
        assert response.status_code == 200, response.text
    with user_session(asha.id) as db:
        refresh_pairs(db, asha.id)
        db.commit()
    (kept,) = prompts(asha.id)
    assert (kept.status, kept.account_id) == ("added", second)


def test_which_account_refuses_the_rows_own_account_and_another_users(
    asha: User, ben: User
) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER", "50.00", DEBIT, NOV)])
    bens = Book(ben.id).account("savings", "9911")
    (prompt,) = prompts(asha.id)
    path = f"/statements/{statement_of(asha.id, sent)}/transfer-prompts/{prompt.id}/account"
    with signed_in("asha@example.com") as client:
        own = client.post(path, json={"account_id": str(current)})
        assert own.status_code == 400
        assert own.json()["detail"] == (
            "That's the account the money left. Pick the one it went to."
        )
        theirs = client.post(path, json={"account_id": str(bens)})
        assert theirs.status_code == 404
        nothing = client.post(path, json={"account_id": str(uuid.uuid4())})
        assert nothing.status_code == 404
    with signed_in("ben@example.com") as client:
        assert client.post(path, json={"account_id": str(bens)}).status_code == 404
    (kept,) = prompts(asha.id)
    assert (kept.status, kept.account_id) == ("open", None)
    assert state(asha.id, sent) == PROBABLE


def test_not_mine_counts_under_transfers_to_others_and_adds_the_payee(asha: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(
        current, [("UPI/412345678901/RAHUL KUMAR/rahul.k@okhdfc/SELF", "700.00", DEBIT, NOV)]
    )
    statement_id = statement_of(asha.id, sent)
    (prompt,) = prompts(asha.id)
    with signed_in("asha@example.com") as client:
        response = client.post(f"/statements/{statement_id}/transfer-prompts/{prompt.id}/not-mine")
        assert response.status_code == 200, response.text
        assert response.json()["transfer_prompts"] == []
        again = client.post(f"/statements/{statement_id}/transfer-prompts/{prompt.id}/not-mine")
        assert again.status_code == 404
    with user_session(asha.id) as db:
        row = db.get_one(Transaction, sent)
        category = db.get_one(Category, row.category_id)
        assert (row.txn_type, row.txn_type_source, category.name, row.spend_status) == (
            "sent_to_others",
            "user",
            "Transfers to others",
            "spend",
        )
        payee = db.scalars(select(Payee)).one()
        assert (payee.pattern, payee.kind, payee.counts_as_spend) == (
            "rahul.k@okhdfc",
            "friend",
            True,
        )
        # The user's answer stands: never typed again, never flagged again.
        refresh_pairs(db, asha.id)
        db.commit()
    assert prompts(asha.id) == []
    assert state(asha.id, sent)[:2] == ("sent_to_others", "user")


def test_answers_only_for_the_prompts_own_statement_and_user(asha: User, ben: User) -> None:
    book = Book(asha.id)
    current = book.account("current", "3301")
    (sent,) = book.statement(current, [("OWN ACCOUNT TRANSFER TO XXXX7788", "50.00", DEBIT, NOV)])
    (other,) = book.statement(current, [("POS CARABAO COFFEE", "18.00", DEBIT, NOV)])
    (prompt,) = prompts(asha.id)
    with signed_in("asha@example.com") as client:
        wrong = client.post(
            f"/statements/{statement_of(asha.id, other)}/transfer-prompts/{prompt.id}/not-mine"
        )
        assert wrong.status_code == 404
    with signed_in("ben@example.com") as client:
        theirs = client.post(
            f"/statements/{statement_of(asha.id, sent)}/transfer-prompts/{prompt.id}/not-mine"
        )
        assert theirs.status_code == 404
    assert state(asha.id, sent) == PROBABLE


def test_transfer_prompts_are_isolated(asha: User) -> None:
    def make_prompt(db: Session, user_id: uuid.UUID) -> uuid.UUID:
        document = Document(
            user_id=user_id,
            source_channel="upload",
            original_filename="s.pdf",
            mime="application/pdf",
            size_bytes=1,
            sha256=uuid.uuid4().hex * 2,
            status="processed",
            doc_kind="bank_statement",
        )
        db.add(document)
        db.flush()
        statement = Statement(
            user_id=user_id, document_id=document.id, account_type=BANK, page_count=1
        )
        db.add(statement)
        db.flush()
        row = Transaction(
            user_id=user_id,
            statement_id=statement.id,
            row_no=1,
            page_no=1,
            amount_page_no=1,
            amount=Decimal("1.00"),
            direction=DEBIT,
            currency="AED",
        )
        db.add(row)
        db.flush()
        prompt = TransferPrompt(user_id=user_id, txn_id=row.id, last4="7788", status="open")
        db.add(prompt)
        db.flush()
        return prompt.id

    assert_isolated("transfer_prompts", make_prompt)

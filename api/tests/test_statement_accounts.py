"""Matching a statement to the user's account, and adding an unknown one (S-25.1, §9.1)."""

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.accounts.service import MAX_ACCOUNTS
from app.db import user_session
from app.models import Account, Notification, User
from app.statements.accounts import (
    ADDED_TITLE,
    AccountMatch,
    MatchedHow,
    account_label,
    match_account,
)
from app.statements.identify import StatementHeader
from tests.helpers import make_user
from tests.pipeline_helpers import make_document

ENBD_CARD = StatementHeader("Emirates NBD", "credit_card", "4821", "AED", "ASHA MENON")


@pytest.fixture
def asha(db: Session) -> User:
    return make_user(db, email="asha@example.com", name="Asha")


@pytest.fixture
def ben(db: Session) -> User:
    return make_user(db, email="ben@example.com", name="Ben")


def add_account(user_id: uuid.UUID, **fields: str) -> uuid.UUID:
    values = {
        "bank": "ENBD",
        "country": "AE",
        "type": "credit_card",
        "last4": "4821",
        "currency": "AED",
        "status": "active",
        **fields,
    }
    with user_session(user_id) as db:
        account = Account(user_id=user_id, **values)
        db.add(account)
        db.commit()
        return account.id


def match(
    user_id: uuid.UUID,
    header: StatementHeader = ENBD_CARD,
    *,
    doc_kind: str = "card_statement",
    country: str | None = "AE",
) -> tuple[uuid.UUID | None, MatchedHow]:
    with user_session(user_id) as db:
        result: AccountMatch = match_account(
            db, user_id, header, doc_kind=doc_kind, country=country
        )
        db.commit()
        return (result.account.id if result.account else None), result.how


def count_accounts(user_id: uuid.UUID) -> int:
    with user_session(user_id) as db:
        return db.scalar(select(func.count()).select_from(Account)) or 0


def notices(user_id: uuid.UUID) -> int:
    with user_session(user_id) as db:
        return len(list(db.scalars(select(Notification).where(Notification.title == ADDED_TITLE))))


# --- Matching ---


@pytest.mark.parametrize("bank", ["ENBD", "Emirates NBD", "emirates nbd", "EmiratesNBD"])
def test_the_same_bank_written_another_way_matches(asha: User, bank: str) -> None:
    account_id = add_account(asha.id, bank=bank)
    assert match(asha.id) == (account_id, MatchedHow.MATCHED)
    assert notices(asha.id) == 0


def test_the_same_last_4_at_another_bank_doesnt_match(asha: User) -> None:
    add_account(asha.id, bank="HDFC Bank")
    account_id, how = match(asha.id)
    assert how == MatchedHow.ADDED
    assert account_id is not None
    assert count_accounts(asha.id) == 2


def test_a_card_statement_prefers_the_card_and_a_bank_statement_the_account(asha: User) -> None:
    savings = add_account(asha.id, type="savings")
    card = add_account(asha.id, type="credit_card")
    assert match(asha.id) == (card, MatchedHow.MATCHED)
    bank_statement = StatementHeader("Emirates NBD", "savings", "4821", "AED", None)
    assert match(asha.id, bank_statement, doc_kind="bank_statement") == (
        savings,
        MatchedHow.MATCHED,
    )


def test_an_active_account_wins_over_an_archived_one_but_archived_still_matches(
    asha: User,
) -> None:
    archived = add_account(asha.id, bank="Emirates NBD", status="archived")
    assert match(asha.id) == (archived, MatchedHow.MATCHED)
    active = add_account(asha.id, bank="ENBD")
    assert match(asha.id) == (active, MatchedHow.MATCHED)


def test_without_a_bank_only_an_unambiguous_last_4_matches(asha: User) -> None:
    no_bank = StatementHeader(None, "credit_card", "4821", "AED", None)
    account_id = add_account(asha.id)
    assert match(asha.id, no_bank) == (account_id, MatchedHow.MATCHED)
    add_account(asha.id, bank="HDFC Bank", type="savings")
    assert match(asha.id, no_bank) == (None, MatchedHow.UNKNOWN)
    assert count_accounts(asha.id) == 2  # nothing added


# --- Adding ---


def test_an_unknown_account_is_added_once_with_a_notification(asha: User) -> None:
    account_id, how = match(asha.id)
    assert how == MatchedHow.ADDED
    with user_session(asha.id) as db:
        account = db.get(Account, account_id)
        assert account is not None
        assert account_label(account) == "Emirates NBD credit card ••4821"
        assert account.card_member == "ASHA MENON"
        assert account.status == "active"
    assert notices(asha.id) == 1

    assert match(asha.id) == (account_id, MatchedHow.MATCHED)  # the next statement finds it
    assert count_accounts(asha.id) == 1
    assert notices(asha.id) == 1


def test_a_bank_account_gets_no_card_member_and_the_countrys_currency(asha: User) -> None:
    header = StatementHeader("HDFC Bank", None, "7788", None, "SOMEONE")
    account_id, how = match(asha.id, header, doc_kind="bank_statement", country="IN")
    assert how == MatchedHow.ADDED
    with user_session(asha.id) as db:
        account = db.get(Account, account_id)
        assert account is not None
        assert (account.type, account.currency, account.card_member) == ("savings", "INR", None)


@pytest.mark.parametrize(
    ("header", "country"),
    [
        (StatementHeader("Emirates NBD", "credit_card", None, "AED", None), "AE"),  # no last 4
        (StatementHeader(None, "credit_card", "4821", "AED", None), "AE"),  # no bank
        (StatementHeader("Emirates NBD", "credit_card", "4821", None, None), None),  # no country
    ],
)
def test_nothing_is_added_without_enough_to_go_on(
    asha: User, header: StatementHeader, country: str | None
) -> None:
    assert match(asha.id, header, country=country) == (None, MatchedHow.UNKNOWN)
    assert count_accounts(asha.id) == 0
    assert notices(asha.id) == 0


def test_nothing_is_added_past_the_account_limit(asha: User) -> None:
    for n in range(MAX_ACCOUNTS):
        add_account(asha.id, bank=f"Bank {n}", last4=f"{n:04d}")
    assert match(asha.id) == (None, MatchedHow.UNKNOWN)
    assert count_accounts(asha.id) == MAX_ACCOUNTS


# --- Isolation ---


def test_another_users_identical_account_is_never_matched(asha: User, ben: User) -> None:
    bens = add_account(ben.id, bank="Emirates NBD")
    account_id, how = match(asha.id)
    assert how == MatchedHow.ADDED
    assert account_id != bens
    assert count_accounts(ben.id) == 1
    assert notices(ben.id) == 0


def test_a_document_cant_point_at_another_users_account(asha: User, ben: User) -> None:
    bens = add_account(ben.id)
    document = make_document(asha.id)
    with user_session(asha.id) as db:
        row = db.get(type(document), document.id)
        assert row is not None
        row.account_id = bens
        with pytest.raises(IntegrityError):
            db.commit()

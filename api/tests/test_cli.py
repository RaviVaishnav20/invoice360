"""`python -m app.cli create-admin` (S-2.1)."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import cli
from app.auth.passwords import verify_password
from app.models import User

PASSWORD = "a long enough password"  # noqa: S105 - test value


def answer_prompts(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies = iter(answers)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(replies))


def test_create_admin(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    answer_prompts(monkeypatch, PASSWORD, PASSWORD)
    assert cli.main(["create-admin", "--email", "You@Example.com", "--name", "You"]) == 0

    user = db.scalars(select(User)).one()
    assert user.email == "you@example.com"
    assert user.display_name == "You"
    assert user.role == "admin"
    assert user.status == "active"
    assert user.password_hash != PASSWORD
    assert verify_password(user.password_hash, PASSWORD)


def test_passwords_must_match(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answer_prompts(monkeypatch, PASSWORD, PASSWORD + "x")
    assert cli.main(["create-admin", "--email", "you@example.com", "--name", "You"]) == 1
    assert "don't match" in capsys.readouterr().err
    assert db.scalars(select(User)).first() is None


def test_short_password_and_duplicate_email_are_refused(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer_prompts(monkeypatch, "short", "short")
    assert cli.main(["create-admin", "--email", "you@example.com", "--name", "You"]) == 1

    cli.create_admin(db, "you@example.com", "You", PASSWORD)
    with pytest.raises(cli.CliError, match="already exists"):
        cli.create_admin(db, "YOU@example.com", "You again", PASSWORD)

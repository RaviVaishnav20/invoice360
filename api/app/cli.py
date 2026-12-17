"""Command-line tasks. `python -m app.cli create-admin --email … --name …`

The password is read with a hidden prompt (asked twice), never from arguments or the environment.
"""

import argparse
import getpass
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.passwords import hash_password
from app.auth.router import normalize_email
from app.db import get_sessionmaker
from app.models import User, UserRole, UserStatus

MIN_PASSWORD_LENGTH = 10


class CliError(Exception):
    """A problem to show the user; exits with status 1."""


def create_admin(db: Session, email: str, name: str, password: str) -> User:
    email = normalize_email(email)
    name = name.strip()
    if "@" not in email:
        raise CliError("EMAIL doesn't look like an email address.")
    if not name:
        raise CliError("NAME can't be empty.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CliError(f"The password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        raise CliError("A user with this email already exists.")
    user = User(
        email=email,
        display_name=name,
        password_hash=hash_password(password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    db.commit()
    return user


def _prompt_password() -> str:
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        raise CliError("The passwords don't match.")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    admin = commands.add_parser("create-admin", help="Create an admin user")
    admin.add_argument("--email", required=True)
    admin.add_argument("--name", required=True)
    args = parser.parse_args(argv)

    try:
        password = _prompt_password()
        with get_sessionmaker()() as db:
            user = create_admin(db, args.email, args.name, password)
    except CliError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"Created admin {user.email}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Statements from the command line (S-26.1, S-26.2).

python -m app.statements merchants          name the merchants of transactions without one
                                            (AI for texts the rules and the cache don't know)
python -m app.statements merchants --no-ai  the same without AI calls (unknown texts stay as
                                            printed, tidied)
python -m app.statements classify           type, categorise and set the spend status of
                                            transactions that need it (merchants first; AI for
                                            rows the rules and the caches don't know)
python -m app.statements classify --no-ai   the same without AI calls (unknown rows stay untyped)
"""

import argparse
import logging

from app.statements.backfill import backfill, classify


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.statements", description="Statements")
    commands = parser.add_subparsers(dest="command", required=True)
    merchants = commands.add_parser(
        "merchants", help="name the merchants of transactions without one"
    )
    merchants.add_argument("--no-ai", action="store_true", help="make no AI calls")
    types = commands.add_parser(
        "classify", help="type and categorise transactions, and set their spend status"
    )
    types.add_argument("--no-ai", action="store_true", help="make no AI calls")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    if args.command == "classify":
        typed = classify(use_ai=not args.no_ai)
        found = ", ".join(f"{n} {s}" for s, n in sorted(typed.by_source.items())) or "none"
        print(
            f"Classified transactions in {typed.statements} statement(s) of {typed.users} "
            f"user(s): {found}; {typed.asked} item(s) asked of the AI; "
            f"{typed.pairs} transfer pair(s)."
        )
        return 0
    done = backfill(use_ai=not args.no_ai)
    found = ", ".join(f"{n} {s}" for s, n in sorted(done.by_source.items())) or "none"
    print(
        f"Named merchants in {done.statements} statement(s) of {done.users} user(s): {found}; "
        f"{done.asked} text(s) asked of the AI."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

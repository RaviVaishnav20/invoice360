"""Statements from the command line (S-26.1).

python -m app.statements merchants          name the merchants of transactions without one
                                            (AI for texts the rules and the cache don't know)
python -m app.statements merchants --no-ai  the same without AI calls (unknown texts stay as
                                            printed, tidied)
"""

import argparse
import logging

from app.statements.backfill import backfill


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.statements", description="Statements")
    commands = parser.add_subparsers(dest="command", required=True)
    merchants = commands.add_parser(
        "merchants", help="name the merchants of transactions without one"
    )
    merchants.add_argument("--no-ai", action="store_true", help="make no AI calls")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    done = backfill(use_ai=not args.no_ai)
    found = ", ".join(f"{n} {s}" for s, n in sorted(done.by_source.items())) or "none"
    print(
        f"Named merchants in {done.statements} statement(s) of {done.users} user(s): {found}; "
        f"{done.asked} text(s) asked of the AI."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

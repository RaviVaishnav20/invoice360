"""Trips from the command line (S-22.3).

python -m app.trips group   group every user's trips again, as the nightly job does
"""

import argparse
import logging

from app.trips.grouping import regroup_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.trips", description="Trips")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("group", help="group every user's trips again")
    parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    users = regroup_all()
    print(f"Grouped the trips of {users} user(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

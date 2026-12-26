"""Flights from the command line (S-34.20, `make sync-flights`).

python -m app.flights sync   work out every user's flights from their documents again, as the
                             nightly job does: flight tickets read before Travel existed become
                             flights. No AI calls
"""

import argparse
import logging

from app.flights.sync import resync_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.flights", description="Flights")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("sync", help="work out every user's flights again (no AI)")
    parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    result = resync_all()
    print(f"{result.flights} flight(s): {result.created} new, {result.deleted} removed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

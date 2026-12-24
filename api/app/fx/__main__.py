"""Exchange rates from the command line (S-12.1).

python -m app.fx backfill --from 2015-01-01   load the ECB history from a date
python -m app.fx update                       load the latest ECB day now (as the daily job)
python -m app.fx rate 2024-03-09 INR AED      print a rate
python -m app.fx recompute                    reconvert invoices and unconverted statement rows
"""

import argparse
import datetime as dt
import sys

from app.db import get_sessionmaker
from app.fx.convert import recompute_all
from app.fx.ecb import EcbError
from app.fx.rates import NoRate, rate
from app.fx.tasks import backfill, update


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.fx", description="Exchange rates")
    commands = parser.add_subparsers(dest="command", required=True)
    fill = commands.add_parser("backfill", help="load the ECB history file from a date")
    fill.add_argument("--from", dest="since", required=True, type=dt.date.fromisoformat)
    commands.add_parser("update", help="load the latest ECB day")
    show = commands.add_parser("rate", help="print the rate between two currencies on a date")
    show.add_argument("on", type=dt.date.fromisoformat)
    show.add_argument("from_currency")
    show.add_argument("to_currency")
    commands.add_parser("recompute", help="reconvert every invoice to AED at its date's rate")
    args = parser.parse_args(argv)

    try:
        if args.command == "backfill":
            stored = backfill(args.since)
            print(f"Stored {stored} ECB rates from {args.since.isoformat()}.")
        elif args.command == "update":
            result = update()
            print(f"Latest ECB day: {result.latest}. Stored {result.stored} rates.")
        elif args.command == "recompute":
            done = recompute_all()
            print(
                f"Reconverted {done.invoices} invoices: {done.changed} changed, "
                f"{done.without_rate} without a rate."
            )
            print(f"Filled in {done.transactions} statement rows that had no AED amount.")
        else:
            with get_sessionmaker()() as db:
                found = rate(db, args.on, args.from_currency, args.to_currency)
            print(
                f"1 {found.from_currency} = {found.rate} {found.to_currency} on {found.on} "
                f"(rate of {found.rate_date}, {found.source})"
            )
    except (EcbError, NoRate, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Products from the command line (S-19.1).

python -m app.products match           match every line item without a product (AI if unclear)
python -m app.products match --no-ai   the same without AI calls (unclear names stay unmatched)
"""

import argparse
import logging

from app.products.backfill import backfill


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.products", description="Products")
    commands = parser.add_subparsers(dest="command", required=True)
    match = commands.add_parser("match", help="match line items without a product to products")
    match.add_argument("--no-ai", action="store_true", help="make no AI calls")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    done = backfill(use_ai=not args.no_ai)
    found = ", ".join(f"{n} {m}" for m, n in sorted(done.by_method.items())) or "none"
    print(
        f"Matched line items in {done.invoices} invoice(s) of {done.users} user(s): {found}; "
        f"{done.unmatched} left without a product; {done.asked} name(s) asked of the AI."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

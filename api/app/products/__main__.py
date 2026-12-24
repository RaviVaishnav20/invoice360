"""Products from the command line (S-19.1).

python -m app.products match           match every line item without a product (AI if unclear)
python -m app.products match --no-ai   the same without AI calls (unclear names stay unmatched)
python -m app.products recurring       find the products each user buys regularly (S-19.2)
python -m app.products split           undo variant merges made before the variant guard (H10)
python -m app.products split --no-ai   the same without AI calls (unclear names stay unmatched)
"""

import argparse
import logging

from app.products.backfill import backfill
from app.products.recurring import detect_all
from app.products.split import split_variants


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.products", description="Products")
    commands = parser.add_subparsers(dest="command", required=True)
    match = commands.add_parser("match", help="match line items without a product to products")
    match.add_argument("--no-ai", action="store_true", help="make no AI calls")
    commands.add_parser("recurring", help="find the products each user buys regularly")
    split = commands.add_parser("split", help="undo variant merges made before the variant guard")
    split.add_argument("--no-ai", action="store_true", help="make no AI calls")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    if args.command == "recurring":
        run = detect_all()
        print(
            f"{run.recurring} recurring product(s) for {run.users} user(s) "
            f"({run.added} new, {run.removed} no longer recurring); "
            f"{run.lines_changed} line item(s) set to consumable."
        )
        return 0
    if args.command == "split":
        cut = split_variants(use_ai=not args.no_ai)
        left = cut.matched.unmatched if cut.matched else 0
        print(
            f"Split {cut.aliases} merged name(s) off their product; "
            f"{cut.lines} line item(s) matched again, {left} left without a product. "
            "Run make detect-recurring to update recurring products now."
        )
        return 0
    done = backfill(use_ai=not args.no_ai)
    found = ", ".join(f"{n} {m}" for m, n in sorted(done.by_method.items())) or "none"
    print(
        f"Matched line items in {done.invoices} invoice(s) of {done.users} user(s): {found}; "
        f"{done.unmatched} left without a product; {done.asked} name(s) asked of the AI."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

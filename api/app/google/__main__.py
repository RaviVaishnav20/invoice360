"""Google from the command line (S-30.3).

python -m app.google check   refresh every connected account's token now, as the hourly job does
"""

import argparse
import logging

from app.google.oauth import UrllibHttp
from app.google.service import check_all


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.google", description="Google")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check every connected account's token now")
    parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING)
    out = check_all(UrllibHttp())
    print(
        f"Checked {out.checked} Google account(s): {out.needs_reconnect} need reconnecting, "
        f"{out.failed} couldn't be checked."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Backups from the command line (S-33.3); the Makefile runs these in a one-off api container.

    python -m app.backup create            # make backup: write BACKUP_DIR/invoice360-latest.backup
    python -m app.backup restore [--file F] [--yes]
                                           # make restore: replace all data with the backup

Exit codes: 0 done, 1 failed (the reason is printed), 2 restore not confirmed.
"""

import argparse
import logging
import sys
from pathlib import Path

from app.backup import LATEST_NAME, BackupError, backup_lock, create_backup, restore_backup
from app.config import get_settings


def _size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.0f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.backup")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create", help="write the backup file, replacing the previous one")
    restore = sub.add_parser("restore", help="replace all data with a backup")
    restore.add_argument("--file", type=Path, help=f"backup file (default: {LATEST_NAME})")
    restore.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    settings = get_settings()
    try:
        if args.command == "create":
            dest = settings.backup_path / LATEST_NAME
            with backup_lock():
                manifest = create_backup(dest, settings)
            print(
                f"Backup written to BACKUP_DIR/{LATEST_NAME} ({_size(dest.stat().st_size)}): "
                f"{manifest.tables.get('users', 0)} users, {manifest.tables.get('documents', 0)} "
                f"documents, {manifest.files} files."
            )
            return 0

        source = args.file or settings.backup_path / LATEST_NAME
        if not args.yes:
            print("Restore replaces every user, document and file in this app with the backup.")
            if input("Type 'restore' to continue: ").strip() != "restore":
                print("Not restored.")
                return 2
        with backup_lock():
            manifest = restore_backup(source, settings)
        print(
            f"Restored the backup made {manifest.created_at}: "
            f"{manifest.tables.get('users', 0)} users, {manifest.tables.get('documents', 0)} "
            f"documents, {manifest.files} files."
        )
        return 0
    except BackupError as exc:
        print(f"Failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

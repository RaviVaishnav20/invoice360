#!/bin/sh
# make reset: delete every volume of the stack - the database, uploaded files, Redis and Caddy's
# certificates (REVIEW C1).
#
# This is the only copy of every user's data, and the same stack the phones reach, so it asks
# first, and only someone at a terminal can answer: the project name has to be typed. It also
# wants a backup from the last hour (`make backup`, which needs BACKUP_KEY); NO_BACKUP=1 skips that
# check. To check migrations on an empty database, use `make check-migrations` instead: it never
# touches this stack.
set -eu

cd "$(dirname "$0")/.."
PROJECT="${COMPOSE_PROJECT_NAME:-invoice360}"

if [ ! -t 0 ]; then
  echo "make reset deletes every user, document and statement of \"$PROJECT\". It asks you to" >&2
  echo "type the project name, so it runs only in a terminal. Nothing deleted." >&2
  exit 1
fi

if [ "${NO_BACKUP:-}" != 1 ]; then
  # Where docker compose puts it: BACKUP_DIR from the environment, else from .env.
  dir="${BACKUP_DIR:-$(sed -n 's/^BACKUP_DIR=//p' .env 2>/dev/null | tail -n 1 | tr -d '"'"'")}"
  dir="${dir:-./backups}"
  # Any backup made in the last hour: dated files (S-36.9) or the old single file.
  recent="$(find "$dir" -maxdepth 1 -type f -name 'invoice360-*.backup' -mmin -60 2>/dev/null | sort | tail -n 1)"
  if [ -z "$recent" ]; then
    echo "There is no backup from the last hour in $dir. Make one first: make backup" >&2
    echo "(needs BACKUP_KEY, docs/setup/backup.md). To delete everything without one:" >&2
    echo "make reset NO_BACKUP=1. Nothing deleted." >&2
    exit 1
  fi
  echo "Backup: $recent"
fi

echo "This deletes the database, uploaded files, Redis and certificates of \"$PROJECT\":"
echo "every user, document and statement."
printf 'Type %s to delete them: ' "$PROJECT"
read -r answer
if [ "$answer" != "$PROJECT" ]; then
  echo "Nothing deleted."
  exit 1
fi
docker compose -p "$PROJECT" --profile phone --profile tunnel down --volumes --remove-orphans

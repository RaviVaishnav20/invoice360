#!/bin/sh
# Writes .run/settings.env: .env without its secrets (S-36.8).
#
# Every app container reads that file for its settings (sizes, thresholds, model names, ...), and
# docker-compose.yml gives each service only the secrets it needs, by name. So a container that
# parses an untrusted file never holds a secret it doesn't use. The secret names are in
# infra/secret-names.txt. The file is written again before every stack starts, so edit .env, never
# this copy.
#
#   infra/settings-env.sh [env-file]      default .env
set -eu

cd "$(dirname "$0")/.."
SOURCE="${1:-.env}"
OUT=.run/settings.env
[ -f "$SOURCE" ] || { echo "Missing $SOURCE. Run: cp .env.example .env" >&2; exit 1; }

names=$(grep -Ev '^[[:space:]]*(#|$)' infra/secret-names.txt | paste -sd'|' -)
mkdir -p .run
umask 077
tmp="$OUT.tmp"
grep -Ev "^[[:space:]]*(export[[:space:]]+)?($names)[[:space:]]*=" "$SOURCE" > "$tmp" || true
# The admin page says whether backups are set up (S-33.3) without holding the key.
if grep -Eq '^[[:space:]]*(export[[:space:]]+)?BACKUP_KEY[[:space:]]*=[[:space:]]*[^[:space:]]' "$SOURCE"; then
  echo "BACKUP_KEY_SET=true" >> "$tmp"
fi
mv "$tmp" "$OUT"
chmod 600 "$OUT"

#!/bin/sh
# make check-migrations: apply every migration to an empty database (REVIEW C1).
#
# In a Compose project of its own, `invoice360-fresh`, with its own volumes and host ports, so the
# real stack and its data are never touched (unlike `make reset && make up`). The project and its
# volumes are removed afterwards.
set -eu

cd "$(dirname "$0")/.."
PROJECT=invoice360-fresh
export DB_HOST_PORT=55433 REDIS_HOST_PORT=56380 API_HOST_PORT=58001 WEB_HOST_PORT=53001
BACKUP_DIR="$(mktemp -d)"
export BACKUP_DIR

finish() {
  status=$?
  docker compose -p "$PROJECT" down --volumes --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$BACKUP_DIR"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM

infra/settings-env.sh
# The `migrate` service: the same command the stacks run at each start (S-36.8).
docker compose -p "$PROJECT" run --rm --build --quiet-build migrate
echo "Every migration applies to an empty database."

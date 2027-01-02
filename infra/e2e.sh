#!/bin/sh
# make e2e: the Playwright tests against a stack of their own (REVIEW H1).
#
# The tests sign in as an admin and a user, and create and change accounts. So they never run in
# the real stack: this starts a second Compose project, `invoice360-e2e`, with its own database,
# Redis and files (on other host ports, so the real stack can keep running), seeds the test
# accounts with a password made up for this run and never written down, runs the tests, and
# removes the project and its volumes. Its containers run with E2E_STACK=true, the only place the
# test accounts can be seeded or sign in. Beat isn't started (no Gmail sync or scheduled jobs), and
# BACKUP_DIR is a throwaway folder, so a backup there never replaces the real one. AI calls go to
# the fake provider (LLM_FAKE), so the tests need no Foundry keys and run the same in CI (S-36.11).
#
# It runs the production stack (S-36.8): the images `make up-tunnel` runs, built by `next build`,
# as a normal user, with each service's own secrets only.
#
#   infra/e2e.sh [playwright arguments]     e.g. infra/e2e.sh e2e/admin.spec.ts
#   E2E_KEEP=1 infra/e2e.sh                 leave the stack up afterwards, to look at a failure
set -eu

cd "$(dirname "$0")/.."
PROJECT=invoice360-e2e
export E2E_STACK=true
# Every AI call is answered by the fake provider from recorded answers (S-36.11): no Foundry keys,
# no cost, and the same answers on every run. The keys in .env are never passed in.
export LLM_FAKE=true
export FOUNDRY_CLAUDE_API_KEY=
export FOUNDRY_GPT_API_KEY=
export DB_HOST_PORT="${E2E_DB_PORT:-55432}"
export REDIS_HOST_PORT="${E2E_REDIS_PORT:-56379}"
export API_HOST_PORT="${E2E_API_PORT:-58000}"
export WEB_HOST_PORT="${E2E_WEB_PORT:-53000}"
BACKUP_DIR="$(mktemp -d)"
export BACKUP_DIR
PASSWORD="$(openssl rand -hex 24)"

compose() { docker compose -p "$PROJECT" -f docker-compose.yml -f docker-compose.prod.yml "$@"; }

infra/settings-env.sh

finish() {
  status=$?
  if [ "${E2E_KEEP:-}" = 1 ]; then
    echo "E2E stack left up: http://localhost:$WEB_HOST_PORT (remove it: docker compose -p $PROJECT down --volumes)"
    echo "Its test accounts' password for this run: $PASSWORD"
  else
    compose down --volumes --remove-orphans >/dev/null 2>&1 || true
  fi
  rm -rf "$BACKUP_DIR"
  exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM

echo "Starting the e2e stack ($PROJECT)..."
compose up -d --build --quiet-build --wait db redis
compose up -d --build --quiet-build api worker worker-llm worker-maintenance renderer web

# The API applies migrations as it starts; wait until it answers.
tries=0
until compose exec -T api python -c \
  "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=5)" \
  >/dev/null 2>&1; do
  tries=$((tries + 1))
  if [ "$tries" -ge 90 ]; then
    echo "The e2e API didn't start; its log:" >&2
    compose logs --tail=50 api >&2
    exit 1
  fi
  sleep 2
done

compose exec -T -e E2E_PASSWORD="$PASSWORD" api python -m app.cli seed-e2e
compose exec -T api python -m app.registry

cd web
E2E_PASSWORD="$PASSWORD" E2E_BASE_URL="http://localhost:$WEB_HOST_PORT" pnpm exec playwright test "$@"

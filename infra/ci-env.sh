#!/bin/sh
# Writes .env for CI (S-36.11): .env.example with a new encryption key made up for the run.
#
# Every other value is the example's: no Foundry, Google or backup keys. Tests and e2e never call
# a real AI or Google API (the e2e stack uses the fake AI provider, LLM_FAKE), so none is needed.
# Never run it where a real .env exists: it refuses to replace one.
#
#   infra/ci-env.sh
set -eu

cd "$(dirname "$0")/.."
[ -e .env ] && { echo "infra/ci-env.sh: .env exists; it is never replaced" >&2; exit 1; }
key="$(python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())')"
sed "s|^APP_ENCRYPTION_KEY=.*|APP_ENCRYPTION_KEY=$key|" .env.example > .env
chmod 600 .env

.DEFAULT_GOAL := help
# The development stack (`make up`: source mounted, live reload) and the production stack
# (`make up-tunnel` and `make up-phone`: built images, S-36.8). The one started last is recorded in
# .run/stack, and the other commands (logs, backup, shell-api, down, …) use the same files.
COMPOSE_DEV := docker compose
COMPOSE_PROD := docker compose -f docker-compose.yml -f docker-compose.prod.yml
STACK := $(shell cat .run/stack 2>/dev/null)
COMPOSE := $(if $(filter prod,$(STACK)),$(COMPOSE_PROD),$(COMPOSE_DEV))
# Every profile, so down and reset also stop the phone and tunnel services (S-16.1).
COMPOSE_ALL := $(COMPOSE) --profile phone --profile tunnel
# One-off containers (the `cli` service: every app secret), rebuilt first so new dependencies are
# always present.
API_RUN := $(COMPOSE) run --rm --build --quiet-build cli
API_RUN_NODEPS := $(COMPOSE) run --rm --build --quiet-build --no-deps cli
# Lint and tests always run on the checkout, whichever stack is up.
DEV_RUN := $(COMPOSE_DEV) run --rm --build --quiet-build cli
DEV_RUN_NODEPS := $(COMPOSE_DEV) run --rm --build --quiet-build --no-deps cli
WEB_RUN := $(COMPOSE_DEV) run --rm --build --quiet-build --no-deps web

# .run/settings.env: .env without its secrets, read by every app container (S-36.8). Written again
# on every make command, so it always matches .env.
ifneq ($(wildcard .env),)
$(shell infra/settings-env.sh)
endif
# make smoke-llm: which provider (claude, openai or all) and, optionally, which model class.
PROVIDER ?= all
CLASS ?=
# Password of the two demo accounts (seeded by `make seed-demo`; local only).
DEMO_PASSWORD ?= demo-local-password
# make eval: which set (default: every set) and how far to run (triage, extract or all).
SET ?=
STAGE ?= all
# One-off api container with the eval samples mounted (read-write: reports and draft labels).
EVAL_RUN := $(COMPOSE) run --rm --build --quiet-build -v "$(CURDIR)/evals:/evals" cli

.PHONY: help up up-phone up-tunnel check-phone down reset check-migrations logs shell-api build-prod shell-db migrate check-config gen-key create-admin seed-types seed-demo clear-demo lint lint-api lint-web fmt test test-api test-web e2e e2e-install remove-e2e-users smoke-llm tune-quality eval eval-all eval-compare eval-statements eval-draft-labels fx-backfill fx-update recompute-fx match-products split-products detect-recurring group-trips sync-flights name-merchants classify-transactions detect-loans match-transactions match-report leave-out-moved google-check gmail-search gmail-next gmail-sync gen-backup-key backup restore audit audit-python audit-web audit-secrets

help: ## List commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

.env:
	@echo "Missing .env. Run: cp .env.example .env" && exit 1

up: check-config ## Build and start the development stack in the background (source mounted, live reload)
	@echo dev > .run/stack
	$(COMPOSE_DEV) up -d --build --renew-anon-volumes
	@echo "Web: http://localhost:3000   API: http://localhost:8000/health"

up-phone: check-config check-phone ## The production stack (built images, docs/setup/production.md) plus Caddy: HTTPS hostname for phones (docs/setup/phone.md, option a)
	@grep -Eq '^CLOUDFLARE_API_TOKEN=.+' .env || \
		{ echo 'Set CLOUDFLARE_API_TOKEN in .env (docs/setup/phone.md, option a)'; exit 1; }
	@echo prod > .run/stack
	$(COMPOSE_PROD) --profile phone up -d --build --renew-anon-volumes
	@echo "Web: $$(sed -n 's/^APP_BASE_URL=//p' .env)   (Caddy logs: docker compose logs -f caddy)"

up-tunnel: check-config check-phone ## The production stack (built images, docs/setup/production.md) plus a Cloudflare Tunnel to the hostname (docs/setup/phone.md, option b)
	@grep -Eq '^CLOUDFLARE_TUNNEL_TOKEN=.+' .env || \
		{ echo 'Set CLOUDFLARE_TUNNEL_TOKEN in .env (docs/setup/phone.md, option b)'; exit 1; }
	@echo prod > .run/stack
	$(COMPOSE_PROD) --profile tunnel up -d --build --renew-anon-volumes
	@echo "Web: $$(sed -n 's/^APP_BASE_URL=//p' .env)   (tunnel logs: docker compose logs -f cloudflared)"

check-phone: .env
	@grep -Eq '^APP_BASE_URL=https://[^/:]+/?$$' .env || \
		{ echo 'Set APP_BASE_URL=https://<hostname> in .env, with no port or path (docs/setup/phone.md)'; exit 1; }

down: ## Stop every service (keeps data)
	$(COMPOSE_ALL) down

reset: ## Delete every volume: all users, documents and certificates (asks you to type the project name; wants a backup from the last hour, NO_BACKUP=1 skips that)
	@NO_BACKUP="$(NO_BACKUP)" infra/reset.sh

check-migrations: .env ## Apply every migration to an empty database, in a stack of its own (never touches your data)
	@infra/check-migrations.sh

logs: ## Follow logs from every service
	$(COMPOSE_ALL) logs -f --tail=100

shell-api: ## Open a shell in the api container
	$(COMPOSE) exec api bash

build-prod: .env ## Build the production images (runs next build; CI runs this)
	$(COMPOSE_PROD) build

shell-db: ## Open psql in the db container
	$(COMPOSE) exec db sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

check-config: .env ## Check .env: names any missing or invalid variable
	@$(API_RUN_NODEPS) python -m app.config

gen-key: .env ## Print a new APP_ENCRYPTION_KEY
	@$(API_RUN_NODEPS) python -m app.crypto

gen-backup-key: .env ## Print a new BACKUP_KEY (an age secret key) for .env
	@$(API_RUN_NODEPS) sh -c 'age-keygen 2>/dev/null | grep AGE-SECRET-KEY'

backup: .env ## Back up the database and files to a new dated file in BACKUP_DIR, then prune old ones (docs/setup/backup.md)
	$(API_RUN) python -m app.backup create

restore: .env ## Replace all data with a backup (asks first): make restore [FILE=path/to/file.backup] (default: the newest in BACKUP_DIR)
	$(COMPOSE) stop api worker worker-llm worker-maintenance beat web
	$(COMPOSE) run --rm --build --quiet-build $(if $(FILE),-v "$(abspath $(dir $(FILE))):/restore:ro") \
		cli python -m app.backup restore \
		$(if $(FILE),--file "/restore/$(notdir $(FILE))") $(if $(YES),--yes)
	@echo "Start the app again: make up (or make up-tunnel)"

migrate: .env ## Set up the database roles and apply migrations to the database
	$(COMPOSE) run --rm --build --quiet-build migrate

create-admin: migrate ## Create an admin; prompts for the password: make create-admin EMAIL=you@example.com NAME=You
	@test -n "$(EMAIL)" && test -n "$(NAME)" || \
		{ echo 'Usage: make create-admin EMAIL=you@example.com NAME="Your name"'; exit 1; }
	$(API_RUN) python -m app.cli create-admin --email "$(EMAIL)" --name "$(NAME)"

seed-types: migrate ## Load invoice types from schemas/types/ into the registry (safe to run again)
	$(API_RUN) python -m app.registry

seed-demo: migrate ## Create 2 demo users with a year of synthetic invoices (replaces earlier demo data; no AI)
	$(API_RUN) env DEMO_PASSWORD="$(DEMO_PASSWORD)" python -m app.demo seed

clear-demo: migrate ## Delete the demo users, their data and demo-only merchants
	$(API_RUN) python -m app.demo clear

fx-backfill: migrate ## Load ECB exchange rates from a date (downloads the ECB history file): make fx-backfill FROM=2015-01-01
	@test -n "$(FROM)" || { echo 'Usage: make fx-backfill FROM=2015-01-01'; exit 1; }
	$(API_RUN) python -m app.fx backfill --from "$(FROM)"

fx-update: migrate ## Load the latest ECB exchange rates now (the worker does this every weekday)
	$(API_RUN) python -m app.fx update

recompute-fx: migrate ## Reconvert every invoice to AED at the rate for its date, and fill in statement rows without one (after adding rates)
	$(API_RUN) python -m app.fx recompute

match-products: migrate ## Match line items without a product to products (real AI calls for unclear names; NO_AI=1 skips them)
	$(API_RUN) python -m app.products match $(if $(NO_AI),--no-ai)

name-merchants: migrate ## Name the merchants of statement transactions without one (real AI calls for unknown texts; NO_AI=1 skips them)
	$(API_RUN) python -m app.statements merchants $(if $(NO_AI),--no-ai)

classify-transactions: migrate ## Type and categorise statement transactions, set their spend status and pair own transfers (real AI calls for unknown rows; NO_AI=1 skips them)
	$(API_RUN) python -m app.statements classify $(if $(NO_AI),--no-ai)

detect-loans: migrate ## Find loans in every user's bank statements: types existing rows again with the rules (no AI), then groups loan payments into loans (S-34.19)
	$(API_RUN) python -m app.loans detect

match-transactions: migrate ## Link every user's invoices to the card or bank transactions that paid them again (no AI)
	$(API_RUN) python -m app.matching refresh $(if $(EMAIL),--email "$(EMAIL)")

leave-out-moved: migrate ## List a user's invoices that are card bill payments or own transfers (no AI; changes nothing): make leave-out-moved EMAIL=… [APPLY=1 leaves the sure ones out] [IDS="a b" leaves those out]
	$(API_RUN) python -m app.documents leave-out-moved --email "$(EMAIL)" $(if $(IDS),--ids $(IDS),$(if $(APPLY),--apply))

match-report: migrate ## Per user, how the latest statement month's card-paid invoices matched: linked, suggested, missed, wrong (demo): make match-report [EMAIL=…]
	$(API_RUN) python -m app.matching report $(if $(EMAIL),--email "$(EMAIL)")

split-products: migrate ## Undo variant merges saved before the variant rule and match those lines again (real AI calls; NO_AI=1 skips them)
	$(API_RUN) python -m app.products split $(if $(NO_AI),--no-ai)

detect-recurring: migrate ## Find the products each user buys regularly now, as the nightly job does
	$(API_RUN) python -m app.products recurring

group-trips: migrate ## Group every user's trips again, as the nightly job does
	$(API_RUN) python -m app.trips group

sync-flights: migrate ## Work out every user's flights from their documents again, as the nightly job does: tickets read before Travel existed become flights (S-34.20, no AI)
	$(API_RUN) python -m app.flights sync

google-check: migrate ## Check every connected Gmail account's token now, as the hourly job does
	$(API_RUN) python -m app.google check

gmail-search: migrate ## Search a user's Gmail for bills, 50 a page, with the AI quick read (real Gmail and AI calls): make gmail-search EMAIL=… [PRESET=all_bills] [RANGE=12m] [PAGES=1] [QUERY=…]
	$(API_RUN) python -m app.google search --email "$(EMAIL)" --preset "$(or $(PRESET),all_bills)" --range "$(or $(RANGE),12m)" --pages "$(or $(PAGES),1)" $(if $(QUERY),--query "$(QUERY)")

gmail-next: migrate ## Load the next page of a Gmail search, with the AI quick read (real Gmail and AI calls): make gmail-next EMAIL=… SESSION=…
	$(API_RUN) python -m app.google next --email "$(EMAIL)" --session "$(SESSION)"

gmail-sync: migrate ## Sync every connected Gmail account now, as the 5-minute job does (real Gmail and AI calls, run by the workers)
	$(API_RUN) python -m app.google sync

lint: lint-api lint-web ## Lint, format-check and type-check the API and web app

lint-api: .env ## ruff, ruff format --check and mypy for the API
	$(DEV_RUN_NODEPS) sh -c "ruff check . && ruff format --check . && mypy"

lint-web: .env ## eslint, prettier --check and tsc --noEmit for the web app
	$(WEB_RUN) pnpm check

fmt: .env ## Format and auto-fix the API and web app
	$(DEV_RUN_NODEPS) sh -c "ruff check --fix . && ruff format ."
	$(WEB_RUN) sh -c "pnpm exec eslint --fix . && pnpm format"

audit: audit-python audit-web audit-secrets ## Security checks: known-vulnerable dependencies (high and critical) and a secret scan of the git history

# CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9): Pillow ImageMath divide by -1 crash. Moderate, no fixed
# release yet, and we never call ImageMath. Drop the ignore once Pillow ships a fix (docs/security.md).
PIP_AUDIT_IGNORE := --ignore-vuln CVE-2026-137940

audit-python: .env ## pip-audit on the API's locked dependencies
	$(DEV_RUN_NODEPS) sh -c "uv export --frozen --no-hashes --no-emit-project --all-groups -o /tmp/requirements.txt && uvx pip-audit@2.10.1 --disable-pip --no-deps --strict -r /tmp/requirements.txt $(PIP_AUDIT_IGNORE)"

audit-web: .env ## pnpm audit on the web app (fails on high or critical)
	$(WEB_RUN) pnpm audit --audit-level high

audit-secrets: ## gitleaks on every commit (known false positives in .gitleaksignore)
	docker run --rm -v "$(CURDIR):/repo:ro" zricethezav/gitleaks:v8.30.1 git /repo --no-banner --redact

test: test-api test-web ## Run API and web tests

test-api: .env ## API tests (pytest; uses the invoice360_test database, migrated automatically)
	$(DEV_RUN) pytest

test-web: .env ## Web unit tests (Vitest)
	$(WEB_RUN) pnpm test

e2e-install: ## Install the Playwright browser on this machine (once)
	cd web && pnpm install && pnpm exec playwright install chromium

e2e: .env ## End-to-end tests (Playwright on this machine) in a stack of their own, removed afterwards: make e2e [SPEC=e2e/admin.spec.ts]
	infra/e2e.sh $(SPEC)

remove-e2e-users: migrate ## Delete the end-to-end test accounts an older make e2e left in this database
	$(API_RUN) python -m app.cli remove-e2e-users

smoke-llm: .env ## Real AI call: send a sample receipt to Foundry: make smoke-llm [PROVIDER=claude|openai|all] [CLASS=small|mid|strong]
	$(API_RUN) python -m app.llm.smoke --provider "$(PROVIDER)" $(if $(CLASS),--model-class "$(CLASS)")

tune-quality: .env ## Grade evals/private samples with the quality checks; prints a confusion table
	$(COMPOSE) run --rm --build --quiet-build --no-deps -v "$(CURDIR)/evals:/evals:ro" cli \
		python -m app.pipeline.quality_tune /evals/private

eval: .env ## Real AI calls: score evals/private samples: make eval [SET=amazon_in] [STAGE=triage|extract|all] [PROVIDER=claude|gpt]
	$(EVAL_RUN) python -m app.evaluation run --root /evals/private --reports /evals/reports \
		--stage "$(STAGE)" $(if $(SET),--set "$(SET)") $(if $(filter-out all,$(PROVIDER)),--provider "$(PROVIDER)")

eval-all: .env ## Real AI calls: every set through every stage, one summary report (by stage, type and set): make eval-all [PROVIDER=claude|gpt]
	$(EVAL_RUN) python -m app.evaluation all --root /evals/private --reports /evals/reports \
		$(if $(filter-out all,$(PROVIDER)),--provider "$(PROVIDER)")

eval-compare: .env ## Real AI calls, once per provider: Claude against GPT on the same samples: make eval-compare [SET=amazon_in] [STAGE=triage|extract|all]
	$(EVAL_RUN) python -m app.evaluation compare --root /evals/private --reports /evals/reports \
		--stage "$(STAGE)" $(if $(SET),--set "$(SET)")

eval-statements: .env ## Real AI calls: read evals/private/statements samples from their images, then text first, and compare (S-34.24): make eval-statements [SET=hdfc]
	$(EVAL_RUN) python -m app.evaluation statements --root /evals/private --reports /evals/reports \
		$(if $(SET),--set "$(SET)")

eval-draft-labels: .env ## Real AI calls: write expected.draft.json for a set's unlabelled samples: make eval-draft-labels SET=amazon_in
	@test -n "$(SET)" || { echo 'Usage: make eval-draft-labels SET=amazon_in [PROVIDER=claude|gpt]'; exit 1; }
	$(EVAL_RUN) python -m app.evaluation draft-labels --root /evals/private --set "$(SET)" \
		$(if $(filter-out all,$(PROVIDER)),--provider "$(PROVIDER)")

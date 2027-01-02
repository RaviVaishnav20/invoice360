# Invoice 360

Invoice 360 is a local-first web app that turns invoices, receipts, screenshots, bank and card
statements, and Gmail bills into a personal spending dashboard for 1–10 users (UAE and India,
base currency AED).

- Rules for Claude Code: [`CLAUDE.md`](CLAUDE.md)
- Design and decisions: [`docs/architecture.md`](docs/architecture.md)
- Build plan (milestones, epics, stories): [`docs/plan/README.md`](docs/plan/README.md)
- Collecting and labelling evaluation samples: [`evals/README.md`](evals/README.md)

## Prerequisites

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running)
- `make` (preinstalled on macOS and most Linux systems)
- On Windows: WSL2 with Ubuntu. Run everything inside Ubuntu. See
  [docs/setup/windows.md](docs/setup/windows.md)

You need nothing else on your machine to run the app: Python, Node and pnpm all run inside the
containers. To work on the code outside Docker, install [uv](https://docs.astral.sh/uv/) and Node
24 with pnpm (`corepack enable pnpm`). The end-to-end tests (`make e2e`) also need Node and pnpm on
your machine, because Playwright drives a real browser.

## Quick start

```sh
cp .env.example .env    # then change POSTGRES_PASSWORD and the passwords in DATABASE_URL and DATABASE_OWNER_URL
make gen-key            # paste the printed key into .env as APP_ENCRYPTION_KEY
make up
make create-admin EMAIL=you@example.com NAME="Your name"   # first admin; prompts for a password
```

The first build takes a few minutes. Then open:

- Web: http://localhost:3000 (sign in with the admin you just created)
- System status: http://localhost:3000/status (API, database and Redis; no sign-in needed)
- API health: http://localhost:8000/health

The browser only talks to the web app: `http://localhost:3000/api/*` is passed through to the API,
so the session cookie belongs to the web app's address.

## Commands

| Command | What it does |
|---|---|
| `make up` | Build and start the development stack in the background: the checkout mounted, live reload, API docs at `/api/docs`. Services restart by themselves (`restart: unless-stopped`) after a crash and whenever Docker starts, until `make down` |
| `make up-phone` | The production stack (built images, no reload, no API docs; see [docs/setup/production.md](docs/setup/production.md)), plus Caddy serving `APP_BASE_URL` (an `https://` hostname) to phones on your Wi-Fi with a real certificate. Needs `ACME_EMAIL` and `CLOUDFLARE_API_TOKEN`. See [docs/setup/phone.md](docs/setup/phone.md) |
| `make up-tunnel` | The production stack, plus a Cloudflare Tunnel to the `APP_BASE_URL` hostname. Needs `CLOUDFLARE_TUNNEL_TOKEN`. See [docs/setup/phone.md](docs/setup/phone.md) |
| `make build-prod` | Build the production images, `next build` included (CI's e2e check builds them) |
| `make down` | Stop every service, Caddy and the tunnel included (keeps the database) |
| `make reset` | Stop every service and wipe all volumes: the database, uploaded files, Redis and Caddy's certificates. Runs only in a terminal, asks you to type the project name (`invoice360`), and wants a backup from the last hour (`make backup`); `NO_BACKUP=1` skips that check |
| `make check-migrations` | Applies every migration to an empty database in a stack of its own (`invoice360-fresh`), then removes it. Use it instead of `make reset && make up` to check a new migration: your data is never touched |
| `make gen-backup-key` | Print a new `BACKUP_KEY` (an age secret key) for `.env`. See [docs/setup/backup.md](docs/setup/backup.md) |
| `make backup` | Back up the database and every stored file, encrypted with `BACKUP_KEY`, to a new dated file in `BACKUP_DIR` (default `./backups`), then delete old backups beyond `BACKUP_KEEP_DAILY` (7) days and `BACKUP_KEEP_WEEKLY` (4) weeks. The `maintenance` worker also does this on its own every `BACKUP_INTERVAL_DAYS` (1) |
| `make restore [FILE=…]` | Replace every user, document and file with a backup (asks first; `YES=1` skips the question). Stops the app, loads the backup into a new database beside the live one, checks every table's row count, migrates it to head, and only then swaps it and the files in. If any step fails, the live data stays as it was. Default file: the newest in `BACKUP_DIR`. Then `make up` (or `make up-tunnel`) |
| `make logs` | Follow logs from every service (of the stack started last: development or production) |
| `make shell-api` | Open a shell in the `api` container |
| `make shell-db` | Open `psql` in the `db` container |
| `make check-config` | Check `.env`: names any missing or invalid variable (also runs first in `make up`) |
| `make gen-key` | Print a new `APP_ENCRYPTION_KEY` (Fernet) |
| `make create-admin EMAIL=… NAME=…` | Create an admin user. Prompts twice for the password (at least 10 characters) |
| `make migrate` | Set up the database roles and apply migrations (the `migrate` service also does both at each start) |
| `make lint` | ruff, `ruff format --check`, mypy (API) and eslint, prettier, `tsc --noEmit` (web). Fails on any issue |
| `make fmt` | Auto-fix and format the API and web code |
| `make test` | API tests (pytest) and web unit tests (Vitest) |
| `make test-api` / `make test-web` | Run one side only |
| `make audit` | Security checks: pip-audit on the API's locked dependencies, `pnpm audit` on the web app (high and critical), and gitleaks on every commit. Accepted findings and every other control: [docs/security.md](docs/security.md) |
| `make e2e-install` | Install the Playwright browser on this machine (once) |
| `make e2e` | Playwright end-to-end tests against the production stack (built images, as `make up-tunnel` runs them), in a stack of their own (`infra/e2e.sh`): a second Compose project, `invoice360-e2e`, with its own database, Redis and files on ports 53000 (web), 58000, 55432 and 56379, so the real stack can keep running and never holds the test accounts. Seeds `e2e-admin@example.com` and `e2e-user@example.com` with a password made up for the run, gives the user three invoices from "E2E Corner Shop", seeds the invoice types, runs the tests, then removes the project and its volumes. `SPEC=e2e/admin.spec.ts` runs one file; `E2E_KEEP=1` leaves the stack up. The test accounts can be seeded and sign in only in that stack (`E2E_STACK=true`). Every AI call goes to the fake provider (`LLM_FAKE`, recorded answers in `api/app/llm/fake_responses/`), and no Foundry key is passed in, so the tests make no real AI calls and run the same in CI |
| `make remove-e2e-users` | Deletes the end-to-end test accounts (and their data) that a `make e2e` from before REVIEW H1 left in the real database |
| `make tune-quality` | Grade the samples in `evals/private/` (bad photos under `negatives/`, good ones labelled `processed` or `needs_review`) with the quality checks and the current `QUALITY_*` settings. Prints a confusion table, metric ranges and the misgraded samples by folder name. No AI calls |
| `make seed-types` | Loads the invoice types in `schemas/types/` into the type registry: the four seeded merchant types and the `generic.{ae,in}.{category}` fallbacks. Safe to run again: adds only what is missing, never changes a saved version, and switches on a newer version file unless the admin chose another version. See `schemas/README.md` |
| `make seed-demo` | Creates two demo users, `demo-ae@example.com` (UAE, display currency AED) and `demo-in@example.com` (India, INR), password `DEMO_PASSWORD` (default `demo-local-password`), each with 12 months of made-up invoices up to today: groceries every 2–4 days, dining, fuel, pharmacy, monthly utilities and subscriptions (Netflix, iCloud+, Dropbox) plus one yearly subscription, a few durables and a trip abroad, in AED, INR, USD and EUR. About one invoice in 40 has a wrong total, so it lands in the review queue. Replaces earlier demo data. No AI calls. Each document's file is a one-page PDF marked "Demo data", so the invoice downloads (the viewer shows no pages for them). AED amounts use stored rates, or fixed fallback rates when none are loaded |
| `make clear-demo` | Deletes the demo users with all their data and files, and the merchants only demo data uses. A merchant a real invoice also uses is kept |
| `make fx-backfill FROM=2015-01-01` | Downloads the ECB history file and loads every reference rate from that date. Safe to run again: rates are updated in place, never duplicated. See [Exchange rates](#exchange-rates) |
| `make fx-update` | Loads the latest ECB day now, as the daily job does |
| `make recompute-fx` | Reconverts every invoice and statement row to AED at the rate for its date, then works transfer costs and payment links out again. Runs by itself after each rate load or change; run it by hand only to force it |
| `make match-products` | Matches line items saved before products existed (or left unmatched) to products. Makes real AI calls for unclear names; `NO_AI=1` skips them |
| `make name-merchants` | Names the merchants of statement transactions saved before merchant names existed (or left with their printed text). Makes real AI calls for texts the rules and the cache don't know; `NO_AI=1` skips them |
| `make classify-transactions` | Types and categorises statement transactions saved before types existed (or left without one), and sets their spend status. Names missing merchants first, and pairs own transfers (also across currencies and through exchange houses) and card bill payments last, flagging transfers to own accounts not in the app yet. Makes real AI calls for rows the rules and the caches don't know; `NO_AI=1` skips them |
| `make detect-loans` | Finds loans in every user's bank statements (S-34.19): types the rows saved before loans existed again with the rules (no AI calls), then groups loan disbursals and EMIs into loans, closing paid-off and settled ones. Shown under Accounts → Loans. Safe to run again |
| `make split-products` | Undoes variant merges (Galaxy S23 and S24, salted and unsalted) saved before the variant rule and matches those lines again. Makes real AI calls for unclear names; `NO_AI=1` skips them |
| `make detect-recurring` | Finds the products each user buys regularly now, as the nightly job does. See [Products](#products) |
| `make group-trips` | Groups every user's trips again, as the nightly job does. See [Trips](#trips-s-223) |
| `make sync-flights` | Works out every user's flights, and their train, bus and cab journeys, again from their tickets, receipts and travel records, as the nightly job does (S-34.20, S-34.35). Run it once after upgrading, so tickets and cab receipts read before show up on Travel. No AI calls; safe to run again |
| `make gmail-search EMAIL=… [PRESET=all_bills] [RANGE=12m] [PAGES=1] [QUERY=…]` | Searches the user's connected Gmail as the review screen does and loads pages of 50, each with its AI quick read, default ticks, order groups and markers (real Gmail and AI calls). Prints the session id and counts only |
| `make gmail-next EMAIL=… SESSION=…` | Loads the next page of that search, with its quick read |
| `make gmail-sync` | Syncs every connected Gmail account now, as the 5-minute job does: the workers read new bill emails, label them, process always-process senders' and notify (real Gmail and AI calls). Without it, sync runs every 5 minutes |
| `make google-check` | Checks every connected Gmail account's token now, as the hourly job does. An account Google no longer accepts becomes "Needs reconnecting" and its user gets one notification |
| `make match-transactions` | Links every user's invoices to the card or bank transactions that paid them again (`EMAIL=` for one user). This also runs on its own when a document finishes, an invoice is edited or a statement's rows change. No AI. See [Matching invoices and transactions](#matching-invoices-and-transactions-s-281) |
| `make leave-out-moved EMAIL=…` | Lists the user's invoices that are card bill payments or transfers to their own accounts, read before triage left these out. Changes nothing until `APPLY=1` (leaves the sure ones out) or `IDS="a b"` (exactly those). "Process anyway" counts one again. No AI. |
| `make match-report` | For each user (`EMAIL=` for one), lists the card-paid invoices of their latest statement's month: how many were linked, suggested or missed, and the ones not linked. On demo data it also counts wrong links |
| `make eval [SET=…] [STAGE=triage\|extract\|all] [PROVIDER=claude\|gpt]` | **Real AI calls.** Runs the pipeline on the samples in `evals/private/` that have an `expected.json`, in a temporary database that is dropped afterwards. Prints a per-set table (status, triage, not-a-bill precision/recall, field accuracy, line-item F1, cost, latency) and writes `evals/reports/<timestamp>.md` and `.json`, scores only. `PROVIDER` pins triage and extraction to one provider with no fallback; without it the configured routing is used. See `evals/README.md` |
| `make eval-all [PROVIDER=claude\|gpt]` | **Real AI calls.** Runs every labelled sample of every set through every stage, in a temporary database with the seeded invoice types, and writes one summary, `evals/reports/all-<timestamp>.md` and `.json`: overall scores, then by stage (triage, extract, validate, each with its AI cost and latency), by type version (`amazon.in.tax_invoice v2`) and by set. Scores only. See `evals/README.md` |
| `make eval-compare [SET=…] [STAGE=triage\|extract\|all]` | **Real AI calls, once per provider.** Runs the same labelled samples with Claude and then with GPT (each pinned for every stage, no fallback) and writes `evals/reports/compare-<timestamp>.md` and `.json`: accuracy, cost per document and latency per stage side by side, with a suggested provider and fallback for each stage as `.env` lines. See `evals/README.md` |
| `make eval-draft-labels SET=…` | **Real AI calls.** Runs the full pipeline on the set's samples that have no `expected.json` and writes `expected.draft.json` next to each, to check, fix and rename |
| `make smoke-llm [PROVIDER=claude\|openai\|all] [CLASS=small\|mid\|strong]` | **Real AI calls.** Sends the bundled sample receipt (`schemas/smoke/v1/`) to each Foundry provider and prints the JSON, tokens, latency and cost. Uses the extract stage's model class unless `CLASS` is given. Names the `.env` variable to fix on a bad key (401/403) or a missing deployment (404). Each call is logged in `llm_calls` with prompt version `smoke/v1` |

## Configuration

All settings come from `.env`; `.env.example` lists every variable with a comment. The `api`
service reads the whole file. Settings are typed in `api/app/config.py`:

- **Required:** `DATABASE_URL`, `DATABASE_OWNER_URL`, `POSTGRES_PASSWORD`, `REDIS_URL`,
  `APP_ENCRYPTION_KEY`, `APP_BASE_URL`, `STORAGE_PATH`. If one is missing, blank or invalid,
  `make up` and the API stop with a message naming it. `DATABASE_URL` must connect as `app_user`
  and `DATABASE_OWNER_URL` as `app_owner`, both to the same database (see below).
- **`APP_BASE_URL`** is the address users open: scheme, host and optional port, no path.
  `http://localhost:3000` on the laptop alone; `https://<hostname>` for phones, which also marks the
  session cookie `Secure`. Phone setup: [docs/setup/phone.md](docs/setup/phone.md).
- **Backups** (`BACKUP_KEY`, `BACKUP_DIR`, `BACKUP_INTERVAL_DAYS`, `BACKUP_KEEP_DAILY`,
  `BACKUP_KEEP_WEEKLY`): an encrypted backup file a day from the `maintenance` worker and from
  `make backup`, keeping the last 7 days and 4 weeks. Without `BACKUP_KEY` no backup is made. Setup, where to keep the keys, and restoring:
  [docs/setup/backup.md](docs/setup/backup.md).
- **Optional for now:** Azure Foundry endpoints and keys, and Google OAuth. They become required in
  the stories that use them.
- **Google OAuth** (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`) lets users
  import bills from Gmail with the `gmail.readonly` permission. Google sign-in runs only on the
  Cloudflare Tunnel hostname, so the redirect is `https://<hostname>/api/oauth/google/callback`.
  One-time setup: [docs/setup/google.md](docs/setup/google.md).
  Every hour each connected account's token is checked. When Google refuses it (`invalid_grant`,
  for example 7 days after approval while the app is in Testing mode) the account shows "Needs
  reconnecting", a banner appears on every page, and the user gets one notification. Disconnect
  (Settings → Connected accounts) revokes the access at Google, deletes the token, and keeps or
  deletes the documents imported from that account.
  "Process selected" on the Email tab turns each chosen email into documents in the background:
  its PDF and image attachments, or, for an email without one, the email itself printed to a PDF
  by headless Chromium (installed in the API image, nothing remote loaded). One batch per review
  page appears on the Upload tab, and each invoice shows the email it came from.
- **AI models per stage:** each stage picks a provider (`claude` or `gpt`) and a model class
  (`small`, `mid`, `strong`), for example `LLM_EXTRACT_PROVIDER=claude` and
  `LLM_EXTRACT_MODEL_CLASS=mid`. The class maps to a Foundry deployment name such as
  `CLAUDE_DEPLOYMENT_MID`. A stage may name a fallback (`LLM_EXTRACT_FALLBACK_PROVIDER`,
  `LLM_EXTRACT_FALLBACK_MODEL_CLASS`), tried once when the primary fails, refuses or returns
  invalid output; never on a 401/404 or a missing key.
- **AI costs:** every AI call attempt is a row in `llm_calls` (stage, provider, model, status,
  tokens, latency, cost in USD and AED). Prices come from `LLM_PRICES` (JSON, USD per million
  tokens per deployment) and `USD_AED_RATE`; a deployment without a price is logged without cost.
- **AI rate limits (S-17.2):** `LLM_RATE_LIMITS` sets requests and tokens per minute per provider
  (JSON, e.g. `{"claude": {"rpm": 50, "tpm": 200000}}`; a provider left out is not limited). Every
  worker shares the limit through Redis (`api/app/llm/ratelimit.py`). A call waits up to
  `LLM_RATE_MAX_WAIT_SECONDS` (20) for room. If the wait would be longer, or the provider still
  answers 429 after its retries, the stage goes back on the queue with a growing delay, up to
  `LLM_REQUEUE_MAX` (10) times, before the document is marked `failed`. A call our limiter holds
  back writes no `llm_calls` row.
- **Stuck documents:** every 15 minutes a job queues again the stage of any document left in a
  pipeline status (`queued` to `validating`) that nothing has touched for `PIPELINE_STUCK_MINUTES`
  (120), for example because the broker was down when it was uploaded. Stages are idempotent, so
  a job that was only slow does nothing the second time.
- **Worker concurrency:** each queue has its own worker container and process count:
  `WORKER_PIPELINE_CONCURRENCY` (2), `WORKER_LLM_CONCURRENCY` (2) and
  `WORKER_MAINTENANCE_CONCURRENCY` (1). Run `make up` again after changing them.
- **Statement pages (S-25.2):** a PDF statement is read one page per AI call, in parallel,
  `STATEMENT_PAGE_CONCURRENCY` (4) calls at a time per statement; the rate limits above still
  apply to each call. Its rows are saved in `statements` and `transactions`.
- **Unreadable statement pages (S-34.31):** a page the AI model refuses (for example Foundry's
  guardrail) is retried by putting the stage back on the queue `STATEMENT_REFUSED_REQUEUE_MAX` (2)
  times; then the statement is saved without it and waits in review with "Retry page N" and
  "Continue without it".
- **Statements read from their text (S-34.24):** with `STATEMENT_TEXT_FIRST=true` (default
  false), a bank-made (digital) PDF page is sent as markdown made from its text, with no image.
  The page's balance checks run on the answer; a page that doesn't add up (or gives nothing) is
  read again from its image. Scanned pages, and pages with more than 16,000 characters of text,
  are always read from their image, so no row is cut off. The statement's
  review screen says which pages were read which way. Turn it on once `make eval-statements`
  shows it is as accurate on your banks' statements.
- **Merchant names (S-26.1):** each transaction's description is parsed for POS, UPI, NEFT, IMPS,
  RTGS and ATM formats, then named from the brand list in `schemas/merchants/v1/rules.json`, the
  global `merchant_aliases` cache, or one batched `merchant` AI call (small model, up to 100 texts
  a call, only the merchant text sent) whose answers are cached for every user.
- **New invoice types:** a document read with a generic fallback is added to a proposal for its
  merchant's key (`type_proposals`, samples counted across all users). `TYPE_MIN_SAMPLES`
  (default 2) is how many a proposal needs before a type is generated for it. The draft is then
  tested in the background on every sample and switches on by itself only if it passes; after
  `TYPE_MAX_ATTEMPTS` (default 3) failures the proposal is `failed` and admins are notified.
  When a type switches on, admins get a notification linking to its page (with Roll back).
- **Type watchdog:** every hour (Celery beat), a type version that switched on automatically is
  rolled back when, with at least `TYPE_WATCHDOG_MIN_DOCS` (10) documents, more than
  `TYPE_WATCHDOG_MAX_BAD_PCT` (20) % of its last `TYPE_WATCHDOG_WINDOW` (20) need review or fail a
  check. It goes back to the previous version, or to the generic extractor; the rollback is in the
  version history and the audit log (actor "System"), and admins are notified.
- **Improvements from corrections:** once users have corrected `TYPE_IMPROVE_MIN_CORRECTIONS`
  (default 5) documents of a generated type, version n+1 is drafted from those corrected documents
  and compared with the current version on them (both read each document; nothing is saved). It
  switches on only if it gets more fields right and fails no more validators; otherwise it stays
  a draft. Admins are notified either way. Seeded types are not improved this way.
- **Regression gate (S-33.1):** when the admin clicks Activate on a version, it is tested first
  (in the worker, on the `llm` queue). Up to `TYPE_GATE_MAX_DOCS` (10) of the type's invoices that
  users reviewed or corrected are read with it and with the active version (2 AI calls each;
  nothing is saved). If field accuracy, line items or validators passed drops by more than
  `TYPE_GATE_TOLERANCE` (0.02, i.e. 2 points), it is refused and the page shows the failing
  metrics; otherwise it is switched on. With fewer than `TYPE_GATE_MIN_DOCS` (3) such invoices, or
  for a statement type, it is switched on untested. A refused version can be switched on with
  "Activate anyway" and a reason, which goes to the audit log (`type.activate_override`). Results
  are kept per run in `type_version_gates` (ratios, counts and field names only).
- **Prompts and schemas** are files in `schemas/`, mounted read-only in the api container at
  `SCHEMAS_PATH` (`/schemas`).
- **Secrets** (URLs with passwords, keys, client secrets) are masked as `**********` when the
  settings object is printed or logged.
- **Sign-in:** sessions live in Redis behind an httpOnly, SameSite=Lax cookie, marked Secure
  when `APP_BASE_URL` is `https`. After `LOGIN_MAX_FAILURES` (5) failed attempts from
  one address an email is locked there for `LOGIN_LOCKOUT_SECONDS` (900), and after
  `LOGIN_MAX_FAILURES_ALL_IPS` (50) from all addresses together it is locked everywhere. Sessions last `SESSION_TTL_SECONDS` (7 days) and are
  renewed on use, up to `SESSION_MAX_AGE_SECONDS` (30 days) after sign-in; then the user signs in
  again. Tests use Redis database 15, never the dev data.
- **Request rate limits (S-33.5):** per minute, then 429 until the minute is over. Failed
  sign-ins `RATE_LIMIT_SIGN_IN_FAILURES_PER_MINUTE` (10, per client IP; successful ones don't
  count, so a household sharing one address is never blocked), uploads from the Upload tab and the Android
  share `RATE_LIMIT_UPLOAD_PER_MINUTE` (60, per user), making upload tokens and starting a Google
  connection `RATE_LIMIT_TOKENS_PER_MINUTE` (10, per user), and Shortcut uploads
  `RATE_LIMIT_TOKEN_UPLOAD_PER_MINUTE` (30, per client IP). Every security control and where it's
  tested: [docs/security.md](docs/security.md).
- **Users:** admins add people under **Admin** with a temporary password; they must choose their
  own password when they first sign in. Disabling a user, resetting their password or changing
  their role ends all of their sessions at once. Every admin action is kept in the audit log
  (shown on the Admin page). Each user edits their name, display currency, home country and
  password under **Settings**.
- **Encryption:** `app.crypto.encrypt` / `decrypt` (Fernet with `APP_ENCRYPTION_KEY`) protect stored
  secrets. Back up the key: without it, those secrets can't be read. Tests use a throwaway key.

## Database roles and data isolation

The database itself keeps each user's data apart (architecture §13), so a single coding mistake
can't leak it:

| Role | Used for | Notes |
|---|---|---|
| `POSTGRES_USER` (superuser) | Creating the roles below, and the test database | Never serves requests |
| `app_owner` | Migrations (`DATABASE_OWNER_URL`) | Owns every table, so row-level security doesn't apply to it |
| `app_user` | Every API request (`DATABASE_URL`) | Row-level security applies; access granted table by table; no TRUNCATE |
| `app_admin` | Reserved for admin "view as" (S-15.2) | Can't sign in; no access yet |

- `python -m app.db_roles` creates or updates the roles, sets the two passwords from the URLs, and
  makes `app_owner` the owner of the database and its tables. The api runs it on start, and
  `make migrate` runs it too. It is safe to run again, and it moves tables from databases made
  before S-2.4 without a reset.
- Every table that holds a user's data has a `user_id` column and row-level security. Each request
  sets `app.user_id` for its transaction (`SET LOCAL`), so Postgres returns and accepts only that
  user's rows. A query with no user set sees none.
- A new user-owned table opens itself in its migration with `grant_app_user("t")` and
  `enable_user_rls("t")` (`api/app/rls.py`), and gets a test that calls
  `assert_isolated("t", factory)` (`api/tests/isolation.py`). A test fails if any table with a
  `user_id` column is missing row-level security.
- Scripts and background jobs use `user_session(user_id)` (`api/app/db.py`) to work as one user.
- **Notifications:** the bell in the shell shows unread notifications. To send one:
  `make shell-api`, then `python -m app.scripts.notify --email you@example.com "Hello"` (add
  `--body "…"` or `--link /invoices` if you like).

## Documents and file storage

Uploads are stored by `app.storage` (a `Storage` interface; `LocalStorage` writes under
`STORAGE_PATH`, the `file-data` volume) as `{user_id}/{document_id}/original.ext` (the files of a
combined upload under `originals/`), with processed page images under `pages/`. Tests use a
temporary folder instead.

| Endpoint | What it does |
|---|---|
| `POST /documents` | Multipart upload: `files` (repeat, up to 50, 25 MB each), optional `batch_id`, optional `combine=true` (several images become one document, one page each). Types jpg, png, webp, heic, pdf, txt (a bill copied as plain text, S-34.32), and csv and xlsx bank or card statements (S-25.4), checked by content; a spreadsheet, PDF or text file can't be part of `combine`. A ZIP (up to 99 MB) is unpacked into the same batch, and each file in it gets a result with `archive` set to the ZIP's name. Returns a result per file (`stored`, `duplicate` or `rejected` with a reason); 201, or 422 if nothing was stored |
| `GET /documents` | Newest first; `limit` (max 100), `offset`, `status` (repeatable), `batch_id` |
| `GET /documents/{id}` | One document with its pages and status events |
| `GET /documents/{id}/file` | The file as uploaded (404 for a combined document) |
| `GET /documents/{id}/pages/{n}` | Page `n`, from 1 |
| `DELETE /documents/{id}` | The document, its pages, events and files, and any documents merged into it |
| `POST /documents/{id}/split` | Undo the merges into a document: each merged document is its own again, and all are read again; 409 when nothing was merged into it or it is still being processed |
| `GET /batches` | The user's batches (one per upload), newest first, with document counts by status; `limit` (max 100), `offset` |
| `GET /batches/{id}` | One batch with its documents, each with the reason it stopped (or the stage it failed at), and how many invoices were read from them |
| `POST /batches/{id}/retry` | Queue the batch's `failed` documents again from the first stage; returns how many |
| `DELETE /batches/{id}` | The batch, its documents (with their invoices) and their files |
| `POST /batches/{id}/suggestions/{sid}/merge` | Merge a "Merge?" pair: the second document's pages are added to the first, which is read again; 409 if either changed meanwhile |
| `POST /batches/{id}/suggestions/{sid}/dismiss` | The pair are separate invoices: never suggest it again |

An exact repeat of a file (same SHA-256, same user) is stored as `duplicate`, pointing at the
first upload. Try it with curl (sign in first; the cookie is kept in `cookies.txt`):

```
curl -c cookies.txt -H 'content-type: application/json' -d '{"email":"you@example.com","password":"…"}' http://localhost:8000/auth/login
```

```
curl -b cookies.txt -F files=@receipt.jpg -F files=@bill.pdf http://localhost:8000/documents
```

```
curl -b cookies.txt -F files=@page1.jpg -F files=@page2.jpg -F combine=true http://localhost:8000/documents
```

```
curl -b cookies.txt http://localhost:8000/documents
```

Saved invoices have their own list endpoints (S-8.1):

| Endpoint | What it does |
|---|---|
| `GET /invoices` | Filters `date_from`, `date_to`, `merchant_id`, `country`, `category`, `status` (each list filter repeatable; filters combine with AND), `q` (merchant name, invoice or order number), `sort` (`date`, `merchant`, `country`, `category`, `total`, `status`, `source`; `total` sorts by the AED amount; blanks last; an unknown column is a 400), `order` (`asc`/`desc`), `limit` (max 100), `offset`. `category` is a top-level spending category's name, as the Overview names it: an invoice shows the one holding most of its lines' amount, and the filter finds it under each one it has a line in (S-35.8). Returns `items`, `total` and `needs_review_count` |
| `GET /invoices/facets` | The merchants, countries and categories found in your invoices, for the filter menus |

The **Invoices** tab (http://localhost:3000/invoices) shows them as a sortable, paged table. Filters
are kept in the URL, so a filtered list survives a reload. Totals are in the original currency
until AED arrives in M3.

In the app, the **Upload** tab (http://localhost:3000/upload) takes files by drag-and-drop or the
file picker. Each file goes up as its own request, with its own progress bar, and all of them join
one batch. Ticking "These are one invoice" sends them together with `combine=true`. Below, the
recent documents list shows a thumbnail, the status and when each was uploaded.

**What is it?** (S-34.21) Above the drop area, and on the Scan screen, the user picks what the
batch is: Detect automatically (the default), Invoice or receipt, Bank or card statement, Flight
or travel document, Contract or Other. The last choice is remembered on the device. It goes up as
`kind` and is saved on each document as `user_kind`. A statement or contract skips triage; any
other kind is passed to triage, and a file that clearly isn't that kind goes to review saying so.
The document panel shows the kind and offers **Read again as…** (`POST /documents/{id}/read-as`)
for a finished or stopped document.

**Folders and ZIPs.** "Choose folder", or dropping a folder, sends every file in it (subfolders
included) the same way, into one batch. Hidden files, `__MACOSX/`, `Thumbs.db` and `desktop.ini`
are left out. A ZIP goes up in one request and is unpacked on the server
(`api/app/documents/archive.py`). It is refused as a whole if any path in it is unsafe (`..`,
absolute, a drive letter, a symlink), if it is password protected, or if it is over a limit: 200
files, 500 MB unpacked, 100:1 compression on any file over 1 MB, or 99 MB packed. Otherwise each
file in it is checked like a single upload. Files that were not stored (unsupported types, a ZIP
inside the ZIP, damaged entries) are listed on the batch (`batches.skipped`, migration 0029), and
the batch shows them under "Skipped". Office files (`.docx`, `.xlsx`), which are ZIPs inside, are
not opened. They stay "not a supported file type".

**Merging pages (S-17.3).** When a document in a batch finishes processing, it is compared with
the documents just before and after it, in upload order (ZIP order for a ZIP). Two photos with the
same merchant and the same invoice or order number are merged into one document, pages in order,
and read again. The second shows as "Merged" under the first. If either invoice was already
reviewed or corrected, the pair is only suggested. Weaker signals (the first has no total, the next
has no header) show a "Merge?" card in the batch with **Merge** and **Keep separate**. **Split** on
a document undoes its merges. A pair that was kept separate or split is never merged or suggested
again. PDFs and statements are never merged. Code: `api/app/documents/merging.py`, migration 0030.

The browser reaches the API through the web app's `/api` pass-through. Next.js buffers each request
body there and cuts it at `experimental.proxyClientMaxBodySize` (set to 100 MB in
`web/next.config.ts`; the default is 10 MB). The Upload tab refuses a file over 25 MB, or a combined
upload over 99 MB in total, before sending it.

Clicking a recent document opens it in a side panel (`web/components/viewer/`). Photos can be
zoomed, rotated and dragged. A PDF is drawn page by page with pdf.js (`pdfjs-dist`, loaded only when
a PDF is opened). Its decoders, character maps and fonts are copied from `pdfjs-dist` into
`web/public/pdfjs/<version>/` (git-ignored) by `pnpm dev` and `pnpm build`, or by
`pnpm pdfjs-assets` on its own. A combined document shows each photo as a page. Every file is read through the
access-checked `/documents/{id}/file` and `/documents/{id}/pages/{n}` endpoints. After adding a web
dependency, `make up` rebuilds the web container so it has it.

## Phone app and Scan

The web app installs on Android and iOS home screens (`web/app/manifest.ts`, icons in
`web/public/icons/`) and opens on **Scan** (`/scan`), the phone's tab in place of Upload. Scan opens
the rear camera; **Choose files** takes photos, screenshots or PDFs. Photos (JPEG, WebP, HEIC the
browser can read) are shrunk in the browser to a 2000 px long edge (never below a 1000 px short
edge) at JPEG quality 0.8 before upload (`web/lib/compress.ts`); PNG screenshots and PDFs go as they
are. The service worker (`web/public/sw.js`) caches the app shell only, never pages or `/api/`
data. To redraw the icons:

```
uv run --project api python infra/scripts/make_icons.py
```

Install steps: [docs/setup/phone.md](docs/setup/phone.md#install-the-app).

**Sharing into the app** (S-16.4). On Android the installed app is a share target: the manifest's
`share_target` posts the files to `/share` (passed to the API like `/api/*`), which stores them as a
batch from the `share` channel and redirects to `/upload?shared=<n>&rejected=<n>`. On iPhone, a
Shortcut posts to `/api/upload-token/documents` with `Authorization: Bearer <token>` (channel
`shortcut`). Tokens are made and revoked in **Settings → iPhone Shortcut**; only their SHA-256 is
stored (`upload_tokens`), and `upload_token_owner(hash)` (migration 0028) finds a token's owner
without opening other users' rows. Steps: [docs/setup/ios-shortcut.md](docs/setup/ios-shortcut.md).

## Pipeline and live status

After an upload is saved, the worker runs the pipeline stages (`api/app/pipeline/tasks.py`):
preprocess → quality → triage → extract → validate → processed. Stages without real work yet are
stubs that wait about a second and move on; later stories fill them in.

**Preprocess** (`api/app/pipeline/preprocess.py`) turns each uploaded image into an upright page
image: EXIF rotation applied, HEIC/WebP/JPEG saved as JPEG (PNG stays PNG), all metadata (GPS,
camera, XMP) removed, and shrunk to a long edge of `IMAGE_MAX_LONG_EDGE` (2000) px. An image over
`IMAGE_MAX_PIXELS` (100 million) or one that can't be read is refused before decoding: the document
becomes `failed` with a `rejection_reason`. Each `document_pages` row keeps the uploaded file it
came from (`source_key`), so re-running the stage gives the same pages.

A very tall image (height more than `IMAGE_TILE_RATIO` (2.5) times its width, such as a scrolling
screenshot) is cut into the fewest equal tiles within that ratio, each overlapping the next by 10%,
before it is shrunk; the tiles are stored as pages in order. A 1080×6000 screenshot becomes 3 pages.
An image with no camera EXIF data that is a PNG or a phone screen's size gets
`document_pages.source_kind = screenshot`.

A PDF gets one page image per page, rendered at `PDF_RENDER_DPI` (200), and each page's built-in
text is stored in `document_pages.text`. A page with at least `PDF_TEXT_MIN_CHARS` (20) characters
of text is marked `digital` (saved as PNG), otherwise `scanned` (saved as JPEG), in
`document_pages.pdf_kind`. A password-protected PDF stops at `password_needed` with the reason
"Password protected — upload a copy without a password" (unlocking comes in M6). A PDF with more
than `STATEMENT_MAX_PAGES` (200) pages, or one that can't be read, becomes `failed` with a
`rejection_reason`. Only a bank or card statement may have more than `PDF_MAX_PAGES` (30): triage
fails anything else that long before any extraction call. Each statement page is one AI call (at
`STATEMENT_PAGE_CONCURRENCY` at a time), so a 200-page statement makes about 200 calls and takes
some minutes; a PDF joining several monthly statements is saved as one statement per month
(S-34.7).

**Quality** (`api/app/pipeline/quality.py`) checks every page without AI: size (shorter side),
lighting (mean brightness and contrast) and blur (Laplacian variance at a 1000px long edge). Each
check is pass, borderline or fail against the `QUALITY_*` settings. If any page fails, the document
becomes `unclear_image` with a reason such as "Too blurry — hold steady and retake" and the failing
page numbers in `documents.quality`; borderline pages continue, flagged. Screenshots and digital
PDF pages skip the blur and lighting checks. Each page's scores are in `document_pages.quality`.
`make tune-quality` grades the samples in `evals/private/` and prints a confusion table to help
set the thresholds.

**Fixing a stopped document** (S-6.3, `api/app/documents/fixes.py`): the document panel shows
why a document stopped and what to do. **Replace file** (`POST /documents/{id}/replace`) puts a new
upload in place of the file of an `unclear_image`, `not_a_bill`, `failed` or `password_needed`
document, keeps its ID and runs the pipeline again. **Retake page N**
(`POST /documents/{id}/pages/{n}/replace`) replaces one photo of a document combined from several.
**It is a bill — process anyway** (`POST /documents/{id}/process-anyway`) sends a `not_a_bill`
document on to extraction. A document in review because it isn't what the user said has **Read as
…** (what it looks like) and **It is …** (`POST /documents/{id}/keep-kind`, keep the user's kind).
A replacement with the same bytes as a file already uploaded is refused.

Every status change goes through the
state machine in `api/app/documents/states.py`. It refuses invalid moves, writes a `document_events`
row, and after the commit publishes the change to the user's Redis channel. `GET /events`
(server-sent events) streams only the signed-in user's changes, each with its document's
`batch_id`, so the batch counts and status chips on the Upload tab update without a reload. A stage that keeps failing leaves the document `failed`. Admins see
failed documents (user, stage and error type, never the file) under Admin → Failed documents, and
can retry them. A running batch shows its estimated time left, from its pace so far. `make logs`
shows the workers' messages. In tests, tasks run inline
(`task_always_eager`) and the stubs don't wait.

### AI cost and budgets (S-33.2)

Admin → AI cost shows what the AI calls cost in a month: by user, stage, provider and model, the
last 12 months, and the average cost per document. Every figure is a sum of `llm_calls` (read
through the `admin_spending_ai_costs` view as `app_admin`). Calls of a deployment missing from
`LLM_PRICES` are counted with no cost, and the page says how many.

Each user can have a monthly AI budget in AED (empty means no cap). Once a user's cost this month
(UAE calendar) reaches it, their bulk uploads (two or more files in one upload) and Gmail imports
wait as `paused` before their next AI stage, and Gmail sync stops reading new emails. Single
uploads, scans, shares and Shortcuts carry on. The user and every admin are notified once that
month. Paused documents go on by themselves when the admin raises or removes the budget, or when
a new month starts (checked every 10 minutes).

## Exchange rates

`api/app/fx/` keeps the rates used to turn other currencies into AED (architecture §6.2).

- **Source:** the ECB euro reference rates, stored as published (units per 1 EUR) in `fx_rates`.
  The worker loads the latest day each weekday at 16:30 UTC (`fx.update`, `maintenance` queue).
  After a gap it also loads the history file, so no business day is missed. On a fresh install,
  or when the stored rates start more than 5 days after `FX_HISTORY_FROM` (2015-01-01), it loads
  the history from that date once, so invoices older than the install get an AED amount too.
  `make fx-backfill FROM=2010-01-01` loads older years by hand.
- **AED** is pegged at 3.6725 per USD, so AED rates come from each day's USD rate. AED and USD are
  never stored.
- **Rate used:** `rate(db, date, from, to)` in `api/app/fx/rates.py` uses the rate of the date, or
  of the closest earlier day with one (a weekend uses Friday's), at most `FX_MAX_AGE_DAYS` (31)
  earlier. It returns the date and source of the rate it used.
- **Rates entered by hand:** the admin's **Exchange rates** tab (`/exchange-rates`) saves AED per
  1 unit for a currency ECB doesn't cover (or to correct one). A rate entered by hand wins over
  ECB on the same date; a newer ECB rate still wins over an older one entered by hand. Changes go
  to the audit log. The tab can also check the rate for a date.
- `fx_rates` is global: every session reads it, only the system writes it (row-level security).
- **Invoices in AED:** when an invoice is saved or edited, its total is converted at the rate for
  the invoice date (the upload day when it has no date). The rate used (`fx_rate`, AED per unit)
  and `grand_total_aed` are stored next to the original total and currency. With no rate yet both
  stay empty and only the original amount is shown. Statement rows are converted the same way at
  their own date. Anything without a rate is left out of spend and counted on the Overview as
  "not counted: no rate yet". It is filled in after the daily ECB update, a history backfill or an
  admin's manual rate, or by `make recompute-fx`. The same run converts again every invoice and
  statement row whose rate was corrected or removed, then works transfer costs and payment links
  out again (S-34.26).

From a shell (`make shell-api`):

```sh
python -m app.fx rate 2024-03-09 INR AED
```

### Purchase type

Each line item gets a `purchase_nature` (durable, consumable, dining, service, travel or fee) from
its category's default, whenever it is categorised, recategorised or edited. An item under
Electronics or Appliances is durable only from `DURABLE_MIN_AED` (500) in AED up; a cheaper one is
consumable. Without a category it has none. `make recompute-fx` also updates the items of any
invoice whose rate changes.

### Products

After categorising, each line item bought as a product (not a fee, service, dining or travel line)
is matched to a product (`api/app/products/`), so "Amul Taaza 1L" and "AMUL TONED MILK 1 LTR" count
as one. The description is read into a key (brand and variant, without size or pack words such as
pack, pouch or btl), a display name, and a pack size in a base unit (`L`, `kg` or `pcs`): "6 x
200ml" is 1.2 L. The line keeps its own `pack_size` and `pack_unit`, so prices per litre or per kg
can be compared across sizes. Matching tries, in order: a known alias (the same raw name, any
user), the same key, a near-identical key (rapidfuzz), then one batched `product_match` AI call
for names that only look like a known product; anything else becomes a new product. A
near-identical key that differs in a word with a digit (Galaxy S23 and S24, size 4 and size 5) or
in an opposite (salted and unsalted, with and without) is asked of the AI instead of merged. Answers are
stored as aliases in the global `product_aliases` table, so each raw name is matched once. Renamed
or added lines are matched in the background after an edit. `make match-products` fills in older
invoices. `make split-products` undoes variant merges saved before that rule and matches those
lines again.

After each processed document, and every night for every user (22:15 UTC, the `maintenance`
queue), the products each user buys often are worked out again: bought on at least
`RECURRING_MIN_PURCHASES` (3) days in the last 6 calendar months, whatever the gaps. They're
stored in `recurring_products` with the average gap and how regular it is, and those items'
purchase type is set to `consumable`. A product whose gaps have a coefficient of variation below
`RECURRING_MAX_CV` (0.5) has a steady rhythm: the Recurring tab shows "every N days" and when it's
next due. `make detect-recurring` runs it now. Product keys compare word stems, so "Tomato 1kg"
and "Tomatoes - 1 kg" are one product, and a weight range on a diaper pack ("9-14 kg") isn't read
as its size.

Each item's warranty is stored in `warranties` (`api/app/warranties/`), worked out again whenever
an invoice is read or edited. A period printed on the invoice ("1 Year Manufacturer Warranty") is
stored with source `invoice`. A durable item without one gets its category's default from
`WARRANTY_DEFAULT_MONTHS` (JSON, by category name; Electronics and Appliances 12 months) with
source `default`. An extended warranty bought as its own line is linked to the item it covers
(`line_items.parent_line_id`) and adds an `extended` warranty that starts when the item's own
ends. A warranty starts on the delivery date if printed, otherwise the invoice date. Rows with
source `user` are never replaced. `make seed-demo` gives the demo laptops and TV default warranties.

The Assets tab (`/assets`, API `api/app/assets/`) lists every durable item, or item with a
warranty, on invoices that count in totals. Its chip comes from the warranty that ends last:
active, expiring within 60 days, expired, or none. On an item's page the user can download the
invoice, edit a warranty (its source becomes `user`), add up to 10 photos of warranty cards or
serial labels, and mark it sold or disposed (`assets`, `asset_photos`). Photos are saved again as
JPEG without metadata, at most 2560 px on the long edge, next to the invoice's files. When an
invoice is read again, the user's warranties, sold or disposed mark and photos move to the new line
with the same number.

Reminders (`api/app/assets/reminders.py`): every day at 04:00 UTC (08:00 in the UAE), Celery beat
runs `assets.send_reminders`. It sends an in-app notification once per item: in the 30 days before
its warranty (the one that ends last) ends, and in the 2 days before its return window closes.
Sold or disposed items are skipped. `reminders_sent` records each one, so it is never sent twice;
a changed date sends a new one. The same job sends the missing-invoice nudge (S-28.3, below).
Users turn each kind off under Settings → Notifications. To run
it now: `docker compose exec api python -c "from app.assets.reminders import remind_all; print(remind_all())"`.

The Recurring tab (`/recurring`, API `api/app/recurring/`) shows what everyday purchases cost.
Spend is counted as on the Overview, with each invoice's AED amount split over its lines:
- **Monthly consumables spend:** the lines whose purchase type is `consumable`, for the 12 months
  ending with this one (this month, still going, is the lighter bar).
- **Next month's estimate:** the average of the last 3 full months. A user whose history starts
  inside those months is averaged over their own months only. There's no estimate before the first
  full month.
- **Bought regularly:** the products from `recurring_products` (up to 10), with how often each is
  bought and what it costs a month over the same full months. A product first bought this month
  shows "New this month".

Admins see the tab while viewing as a user; it reads `admin_spending_products` and
`admin_spending_recurring_products` (migration 0038).

Each product in "Bought regularly" opens its prices page (`/recurring/products/<id>`, API
`GET /recurring/products/{id}/prices`, `api/app/recurring/prices.py`):
- **Price over the last 12 months:** one point per invoice, in AED per litre, kg or piece. What
  was paid is the line's share of the invoice's AED amount (tax and discounts included); how much
  was bought is `qty x pack size`, else `qty` in the line's own unit (1.2 kg of bananas), else
  `qty` pieces. Lines in another unit than the product's are left out.
- **Stores, last 90 days:** per store, the AED paid divided by the quantity bought there, cheapest
  first, with how much more the others cost.

In the demo data each grocery store has its own price level (Lulu and DMart cheaper, Spinneys and
BigBasket dearer), so milk's store ranking has a clear order. Migration 0039 adds `pack_size` and
`pack_unit` to `admin_spending_line_items`, so the page also works while viewing as a user.

**Subscriptions** (S-21.3, `api/app/recurring/subscriptions.py`, part of `GET /recurring`) lists
each subscription with its amount (AED first, the original currency next to it), period, next
renewal and the monthly-equivalent total. Worked out when the tab opens; nothing is stored.
- **Found by:** document kind or category `subscription` (the category schema
  `schemas/categories/subscription.v1.json` reads service, plan, period, period dates and renewal
  date); lines mostly in the "Subscriptions" category; or a merchant whose last 3 charges are about
  a month apart, or last 2 about a year apart, at a steady amount (within 20%). Utility and telecom
  bills never count as a pattern.
- **Next renewal:** the printed renewal date, else the last charge plus one period ("Expected").
  No charge for a grace period after it was due (10 days for monthly, 30 for yearly) marks it as
  ended: listed last, greyed, left out of the total.
- **Demo data:** Netflix and iCloud+ bills with their period and renewal date, Dropbox found by its
  lines, and one yearly subscription (Microsoft 365 in the UAE, Amazon Prime in India).

Migration 0040 adds the subscription fields (service, plan, period, renewal date) to
`admin_spending_invoices`, filled for subscription bills only, so the list also shows while viewing
as a user. After pulling this, run `make seed-types` once to add the `generic.{ae,in}.subscription`
fallback types.

### Travel bookings (S-22.1)

Airline e-tickets and hotel bookings are read with the travel category layer
(`schemas/categories/travel.v1.json`): booking reference or PNR, booking channel, passengers and
their ticket numbers, each segment's route, date and flight number, the base fare, taxes and fees
(with each tax code), add-ons such as bags and seats, and a hotel's check-in, check-out and nights.
The invoice page lists them, one row per passenger and segment. Every line of a flight ticket or
hotel booking gets the purchase type `travel` (so a fare never becomes a product), unless you chose
that line's category yourself. Boarding passes and check-in reminders are "Not a bill" (triage v3).
Airline and booking-site types are generated from the travel layer like any other new merchant.
After pulling this, run `make seed-types` once to add the `generic.{ae,in}.travel` fallback types.

### One booking, several documents, and refunds (S-22.2)

A booking often arrives as several documents, such as MakeMyTrip's invoice and IndiGo's e-ticket.
Travel layer v2 (`travel.v2.json`) reads the booking site's own booking ID and, separately, the
airline PNRs and hotel confirmation numbers it prints. Documents sharing any of these references
are one booking: the one with the fuller breakdown (most lines and fare and tax details) counts,
and the others show "Same booking, counted once" and link to it. A refund or credit note (document
kind `refund`) is stored as a negative amount, so it reduces spending and its categories. It is
linked to the purchase it refunds (same booking reference, else same order number). Deleting the
document that counts hands the booking to the next one. Run `make migrate` after pulling this.

### Trips (S-22.3)

Insights lists your trips, newest first: "Mumbai, 14–17 Jan", its total in AED and how it splits
into flights, hotel and local spend. Flight tickets and hotel bookings set a trip's dates and
destination (a ticket's route, a hotel's check-in, check-out and city); bookings a day apart or
closer are one trip. Spend dated inside a trip joins it: on a trip abroad, anything in the
destination country or in a currency other than your home one, plus rides and meals away from home;
on a trip inside your own country, rides and meals only. Subscriptions, utility bills and online
orders never join. A refund follows what it refunds.

Open a trip to rename it, take an invoice out (it is never added back on its own, and can be put
back), or move some invoices to a new trip. On the list, "Merge trips" joins two or more. The
invoice page shows the trip an invoice is on, or lets you add it to one. Your changes survive
regrouping, which runs when a document finishes or is deleted, and nightly. `make group-trips` runs
it by hand. During "view as" an admin sees trips read-only, without the invoices you took out.

Run `make migrate` after pulling this, and `make seed-demo` to see the demo Mumbai trip.

### Travel (S-34.20)

The Travel tab lists every flight you have taken: date, route by city with the airport code,
airline and flight number, travellers and the price when a ticket gave one (AED first). Flights
come from flight tickets (one row per leg, each with every passenger and an even share of the
ticket's price) and from boarding passes, itineraries, booking confirmations without a price and
airline emails, which are read as travel records: their flights are kept, and they never count as
spending. The same flight from a ticket and its boarding pass is one row. Totals show flights,
countries, airlines and kilometres flown; filter by year, traveller, airline or country, or click
a year's bar. Open a flight to see its documents, edit it or remove it; "Add flight" adds one by
hand. Your changes stay when flights are worked out again. An admin never sees this tab.

To find old airline emails, open Email and search "Airline emails since 2017": boarding passes and
itineraries are ticked for you. Run `make migrate` after pulling this, then `make sync-flights`
once so tickets read before this change show up.

Trains, buses and cabs (S-34.35) are on Travel too, each with its icon: every leg of a train or
bus ticket, and every cab or ride app receipt (Uber, Careem, Ola and the like). Pick "Trains",
"Buses" or "Cabs" under "How" to see one kind; "Add journey" adds any of them by hand. A cab ride
shows its city, pickup and drop-off as printed; a ride receipt read before this change shows the
app and the country only, until it is read again ("Read again as… Invoice or receipt"). Run
`make migrate`, then `make sync-flights` once, so tickets and receipts already in the app show
up. City and station names come from GeoNames (https://www.geonames.org/, CC BY 4.0) and
DataMeet's Indian railways data (CC0), bundled in `api/app/trips/places.json`; to refresh them see
`infra/scripts/build_places.py`. Nothing is looked up online.

Travel also shows what the journeys cost (S-34.36): a "Spend" total in AED for whatever the
filters show, and under it each traveller's share. A journey's price is split evenly between its
travellers, to the cent; journeys with nobody named count under "Not known". Pick a traveller
(in the filter, or by their name in the breakdown) and the spend and every price become that
person's share. Journeys with no price (a boarding pass, a ticket with no fare) add nothing, and
the total says how many journeys it covers.

Travel has a map too (S-34.37): "Map" at the top of the page swaps the list for a world map of
the same journeys, and every filter redraws it and moves it to what is left. Flights, trains and
buses are lines between their places (thicker the more often travelled), cab rides are one bubble
for each city, and the countries visited are a shade darker. Drag to move; pinch, Ctrl + scroll
or the buttons to zoom; hover or tap a line, a dot or a bubble for its journeys, travellers and
spend. The map is drawn in the app from outlines bundled with it (Natural Earth, public domain,
through the `world-atlas` package): no map service is used and nothing is sent anywhere. The
view is kept in the URL (`/travel?view=map`). `web/lib/country-ids.json`, which tells the map
which outline is which country, is built by `infra/scripts/build_country_ids.py` from GeoNames'
country list.

### Dining, merchants and platforms (S-23.1)

Insights opens with a date range (default: the last 12 months) for three panels. **Dining** shows
what you spent eating out, the number of visits, the average bill, and the tips and service
charges printed on restaurant bills, with the same by month. A bill counts as dining when it's a
restaurant's, or when most of its lines are dining; it counts in full, tax and tip included. A
refund lowers the spend but isn't a visit. **Top merchants** lists the 10 merchants you spent most
at, with purchases, the average bill and the last visit. **Platforms** groups merchants that name
a platform (Amazon, Uber…) by country, so Amazon UAE and Amazon India sit side by side, with the
amount as printed next to the AED one. Spend is counted as on the Overview. During "view as" an
admin sees the same panels (API: `GET /insights/dining`, `GET /insights/merchants`).

Run `make migrate` after pulling this, and `make seed-demo` again: demo restaurant bills now carry
tips and service charges, and the UAE demo user has two Amazon India orders.

### Tax paid (S-23.2)

Insights also shows **Tax paid** for the same date range: GST and VAT by country and month, in AED
with the amount as printed next to it. Indian tax invoices that print their GST split (a type
extension's `cgst`, `sgst`, `igst`, `cess`) show each part; tax printed only as a total shows as
"GST, not split" for India, "VAT" for the UAE and "Tax" for other countries, so each country's
total equals the sum of its invoices' tax. A refund lowers it. **Download CSV** saves the same
figures, one row per month, country and currency. Invoices are counted as on the Overview. During
"view as" an admin sees the same (API: `GET /insights/tax`, `GET /insights/tax.csv`).

Run `make migrate` after pulling this, and `make seed-demo` again: demo Indian tax invoices now
print their GST split (IGST for Amazon India, CGST and SGST for the others).

### Matching invoices and transactions (S-28.1)

Each invoice is linked to the card or bank transaction that paid it (`payment_links`). A
transaction dated 0 to `MATCH_MAX_DAYS` (5) days after the invoice is a candidate when its amount
is the invoice's exactly (in the invoice's currency, or the foreign amount the bank printed), or
across currencies when the AED amounts are within `MATCH_FX_TOLERANCE` (4%). A different card's
last 4 rules it out. The score adds the amount, the date gap, how close the merchant names are,
and the card's last 4 when the invoice prints it. From `MATCH_AUTO_SCORE` (0.9), and only when no
other pair of either side scores as high, the pair is linked; from `MATCH_SUGGEST_SCORE` (0.6) it
is a suggestion. Payment proofs that aren't linked to an invoice are matched too. Links are worked
out again whenever a document finishes, an invoice is edited or deleted, or a statement's rows
change. Nothing on screen changes yet: "Paid with" comes with S-28.3, and the spend ledger
(S-29.1) counts a linked charge once.

Run `make migrate` after pulling this, and `make seed-demo` again: each demo user now has a demo
card (Demo Visa ••4242) with a statement for the last full month. Then `make match-report` shows
how that month's card-paid invoices matched, and lists the ones not linked.

### Split payments and manual linking (S-28.2)

A link now carries how much of the transaction went to the invoice (`allocated_amount`, in the
transaction's currency), so one charge can pay several invoices and one invoice can be paid by
several charges. The links of a transaction never add up to more than it, and those of an
invoice never to more than its total (across currencies by the AED amounts, within
`MATCH_FX_TOLERANCE`). A new link takes what is left on the smaller side; the amount can be
changed afterwards.

- **Invoice detail:** a "Paid with" panel lists the payments linked to it, with the engine's
  suggestions (Accept / Reject), "Link manually" (a search of your transactions by merchant,
  description or amount) and Unlink.
- **Statement review:** the link icon on a debit row opens the same panel for that transaction;
  rows show "Invoice linked" or "Invoice suggested". A card statement no longer shows the empty
  Balance column, and row dates leave out the year when every row is in one year.
- Rejecting a suggestion or unlinking keeps the pair as `rejected`, so it is never suggested again;
  linking it by hand still works. Links you made, accepted or changed are never touched by the
  engine.
- None of this is open to the admin's "view as".

Run `make migrate` after pulling this.

### "Paid with" and the missing-invoice nudge (S-28.3)

- **Paid with:** the invoice detail (under the total; its line items were paid the same way), the
  Assets list and an asset's detail show "Paid with Travel card ••4821 on 3 Nov 2026": the account
  nickname (else bank and type) and last 4 of each paying link (`auto` or `user`), oldest first. A
  suggestion shows nothing until it is accepted (`api/app/matching/paid_with.py`).
- **Admin "view as":** the invoice shows only the payment type (Card, Bank, Wallet or Cash), from
  `admin_spending_invoices.payment_type` (migration 0061): the account type of the transaction
  that paid (stored on the invoice as `paid_by_type` by the matching engine), else the printed
  payment method. Never the account, nickname or digits.
- **Nudge:** the daily reminder job also sends "AED 3,499 at Sharaf DG has no invoice. Upload it
  so the warranty is tracked?" once per transaction: a spend debit in Electronics or Appliances
  (or below), worth at least `NUDGE_MIN_AED` (500) in AED, made 7 to 90 days ago, with no invoice
  linked or suggested (`api/app/matching/nudge.py`). Off under Settings → Notifications →
  Missing invoices.

Run `make migrate` after pulling this.

### Accounts and statements tab (S-29.2)

The Accounts tab now shows each active account or card's spend this month and in the last 12
months. A credit card shows its latest statement's payment due date, total and minimum due and
credit limit, marked "Due in N days", "Paid" or overdue. "Show details" opens:

- the balance trend (each month's last printed balance; not for credit cards)
- income and spend per month
- bank fees, interest and FX fees
- money moved to and from the user's other accounts
- the statement coverage strip

An account's spend is its share of the spend ledger: statement rows and cash on it, and the part
of each invoice its linked charges paid. The Overview's new "Paid from" panel splits spend the
same way, so it adds up to the Overview total. Invoices paid in cash go under "Cash", those dated
after the newest statement under "No statement yet" (S-35.8), and the rest under "Not linked to an
account". Neither shows during "view as".

The daily reminder job sends "Card payment due in 3 days: …" from 3 days before a card's due
date until the day itself, unless card payments since the statement already cover the total due.
Its link opens the card on the Accounts tab, and Settings → Notifications has a switch for it.

Run `make migrate` after pulling this (migration 0063), and `make seed-demo` again. The demo
card statement now prints a due date 25 days after the month, with a fee and interest. Each demo
user also gets a current account, "Demo Current ••1111", with a salary, a cash withdrawal, a
monthly fee and the card bill payment.

## Services

| Service | Port | Notes |
|---|---|---|
| `web` | 3000 | Next.js dev server; source in `web/` is mounted, so edits reload |
| `api` | 8000 | FastAPI with uvicorn `--reload`; source in `api/` is mounted; uploaded files in the `file-data` volume at `/data/files` |
| `db` | 5432 | PostgreSQL 16; data in the `db-data` volume |
| `worker` | — | Celery worker for the `pipeline` queue (local document work), `WORKER_PIPELINE_CONCURRENCY` processes; same code and settings as `api`; restarts when a Python file in `api/app/` changes |
| `worker-llm` | — | The same for the `llm` queue (stages that call a model), `WORKER_LLM_CONCURRENCY` processes |
| `worker-maintenance` | — | The same for the `maintenance` queue (scheduled jobs), `WORKER_MAINTENANCE_CONCURRENCY` processes; writes the daily backup to `BACKUP_DIR` (mounted at `/backups`) |
| `beat` | — | Celery beat: sends scheduled jobs (the hourly type watchdog, the weekday ECB rate update, the nightly recurring detection, the nightly trip grouping, the daily warranty and return reminders, the hourly Google token check, the Gmail sync every 5 minutes, the resume of budget-paused documents every 10 minutes, the hourly check for a due backup) to the `maintenance` queue; one instance only |
| `redis` | 6379 | Redis 7: Celery broker, sessions, live status pub/sub. Kept on disk (`redis-data`), so `make down` and `make up` keep queued jobs and sessions |

`make lint`, `make fmt`, `make test` and `make migrate` run in one-off containers (rebuilt first if
a dependency changed), so they work whether or not the stack is up.

All ports bind to `127.0.0.1` only. If you add a dependency (`uv add …` in `api/` or `pnpm add …`
in `web/`), run `make up` again to rebuild.

## Tests and migrations

- API tests never touch the dev database. At the start of every run a pytest fixture drops and
  recreates `invoice360_test`, sets up the roles, and migrates it as `app_owner`. Tests then
  connect as `app_user`, like the API, so row-level security applies to them.
- Migrations live in `api/migrations/versions/` (Alembic). Create one with
  `make shell-api` then `alembic revision --autogenerate -m "what changed"`. Never edit a migration
  that is already merged to `main`.
- CI: `.github/workflows/ci.yml` runs on every push and pull request. A pull request shows three
  checks: `lint` (`make lint`, `make audit`), `test` (`make test`, `make check-migrations`) and
  `e2e` (`make e2e`). CI writes its `.env` from `.env.example` with `infra/ci-env.sh` and holds no
  Foundry, Google or backup key: tests answer from recorded fixtures and the e2e stack from the
  fake AI provider. Failed e2e runs keep their Playwright traces as a build artifact for 7 days.

## Working on it

Open Claude Code in the repository root and start a story, e.g. `Do S-1.1`.
See [`docs/plan/README.md`](docs/plan/README.md) for the full workflow.

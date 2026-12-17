# M0 — Foundation

**Goal:** the app runs locally with sign-in, users, data isolation and file uploads, and both AI
providers can be reached.

**Demo at the end:**
- `make up` → sign in as admin → create a user → that user uploads files and sees them listed
- `make smoke-llm` returns JSON from Claude and GPT on Foundry

---

## E1 — Repository and local environment

### S-1.1 Monorepo skeleton and Docker Compose
**Depends on:** — · **Size:** M · **Refs:** §3

**Story:** As the developer, I want one command to start the whole stack, so every later story runs
the same way.

**Tasks**
- [x] Create the layout from `CLAUDE.md`:
  - `api/`: FastAPI with uv
  - `web/`: Next.js App Router, TypeScript, Tailwind, shadcn/ui, pnpm
  - `schemas/`, `evals/`, `infra/`, `docs/`
- [x] Write `docker-compose.yml` with:
  - `db`: postgres:16 with a named volume
  - `redis`
  - `api`: uvicorn with reload, source mounted
  - `web`: next dev, source mounted
- [x] Add `GET /health` on the API, returning `{"api":"ok","db":"ok|error","redis":"ok|error"}`.
- [x] Home page shows the three health checks.
- [x] Add a `Makefile` with `up`, `down`, `reset`, `logs`, `shell-api`, `shell-db`.
- [x] Write `README.md`: prerequisites (Docker Desktop, make) and a quick start.

**Acceptance criteria**
- On a clean machine, `make up` starts every service, and http://localhost:3000 shows three green
  checks.
- `make down && make up` keeps database data; `make reset` wipes it.

**Automated tests:** an API test for `/health` with the database up.

**Test it**
1. `cp .env.example .env && make up`
2. Open http://localhost:3000. API, DB and Redis all show OK.
3. `make down`, then `make up`. It still works.

### S-1.2 Lint, format, tests and migrations
**Depends on:** S-1.1 · **Size:** M

**Story:** As the developer, I want lint, tests and migrations wired up before any feature, so every
story can prove it works.

**Tasks**
- [x] API tooling: ruff, mypy, and pytest with a test database (`invoice360_test`) that a fixture
  creates and migrates automatically.
- [x] Web tooling: eslint, prettier, `tsc --noEmit`, and Vitest.
- [x] Alembic set up with an empty first migration.
- [x] Makefile targets: `make lint`, `make fmt`, `make test` (API + web), `make migrate`.
- [x] A sample test in each app.
- [x] Optional: a GitHub Actions workflow running lint + test. The user can enable it.

**Acceptance criteria**
- `make lint` and `make test` pass.
- A badly formatted file makes `make lint` fail.
- `make migrate` applies to the dev database, and the test database is migrated automatically.

**Test it**
1. `make lint && make test` both pass.
2. Add a stray unused import, run `make lint` and see it fail. Revert.

### S-1.3 Configuration, secrets and encryption helper
**Depends on:** S-1.2 · **Size:** S · **Refs:** §15

**Story:** As the developer, I want typed settings and one encryption helper, so secrets are handled
the same way everywhere.

**Tasks**
- [x] Typed settings (pydantic-settings) for:
  - database, Redis, storage path, `APP_ENCRYPTION_KEY`, `APP_BASE_URL`
  - Foundry endpoints, keys and deployment names for Claude and GPT
  - provider/model per stage
  - placeholders for Google OAuth
- [x] `.env.example` with every variable, a comment for each, and placeholder values.
- [x] Startup fails fast, naming any missing required variable.
- [x] `crypto.py`: `encrypt(str) -> str` and `decrypt(str) -> str` (Fernet). `make gen-key`
  prints a new key.
- [x] The settings object's `repr` and its logging mask secret values.

**Acceptance criteria**
- Removing a required variable stops the API with a message naming it.
- Secret values never appear in logs.

**Automated tests:** encrypt/decrypt round trip; decrypting with the wrong key fails; the settings
repr masks secrets.

**Test it**
1. `make gen-key` and put the result in `.env`.
2. Blank `DATABASE_URL`, run `make up`, and see a clear error. Restore it.

### S-1.4 Evaluation folder and sample collection guide
**Depends on:** S-1.1 · **Size:** S · **Refs:** §17

**Story:** As the user, I want clear instructions for collecting real samples, so prompts can be
measured from the start.

**Tasks**
- [x] `evals/README.md` covering:
  - folder layout: `evals/private/<set>/<sample>/{original file, expected.json}`
  - labelling rules
  - privacy: real data stays private and git-ignored
- [x] `.gitignore` covers `evals/private/` and `evals/reports/*.json`.
- [x] `expected.json` templates for an invoice, a receipt, a non-bill, and (for later) a statement.
- [ ] **User task:** collect samples:
  - 10–20 each of Amazon IN, Amazon AE, Flipkart, Myntra, one UAE supermarket, an Indian grocery
    bill, and 2–3 restaurants
  - about 30 non-bills: selfies, menus, blurry, dark or cut-off photos, chat screenshots

**Acceptance criteria**
- The guide exists.
- `git check-ignore evals/private/x` confirms the folder is ignored.

**Test it**
1. Read `evals/README.md`.
2. Drop a file into `evals/private/test/` and check that `git status` doesn't show it.

---

## E2 — Users, sign-in and data isolation

### S-2.1 User model and sign-in API
**Depends on:** S-1.3 · **Size:** M · **Refs:** §13

**Story:** As a user, I want to sign in with email and password, so my data is mine.

**Tasks**
- [x] `users` table:
  - email (unique, lower-case), password_hash (argon2), display_name
  - role `user|admin`, status `active|disabled`
  - display_currency (default `AED`), home_country, timestamps
- [x] Server-side sessions in Redis, with an httpOnly, SameSite=Lax cookie (Secure when HTTPS).
- [x] `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`.
- [x] Rate limit: after 5 failed attempts for an email, lock it for 15 minutes.
- [x] `make create-admin EMAIL=… NAME=…` prompts for a password and creates the first admin.

**Acceptance criteria**
- The right password sets a cookie, and `/auth/me` returns the user.
- A wrong password returns 401 with a generic message.
- A disabled user can't sign in.
- The 6th failed attempt is locked.

**Automated tests:** login success and failure; lockout; disabled user; logout clears the session.

**Test it**
1. `make create-admin EMAIL=you@example.com NAME=You`
2. `curl -c c.txt -X POST localhost:8000/auth/login -d …` and then `curl -b c.txt
   localhost:8000/auth/me` (exact commands in the report).

### S-2.2 Sign-in page and app shell
**Depends on:** S-2.1 · **Size:** M · **Refs:** §12

**Story:** As a user, I want a sign-in page and a clear layout with tabs, so I can find my way
around.

**Tasks**
- [x] Sign-in page; protected routes that send signed-out users back to sign in.
- [x] App shell with a sidebar on desktop and a bottom bar on mobile.
- [x] Tabs: Overview, Invoices, Upload, Assets, Recurring, Insights, Settings. For admins only:
  Invoice types, Admin.
- [x] Unbuilt tabs show "Coming in Mx".
- [x] User menu with name, role and sign out.

**Acceptance criteria**
- Signed out → redirected to sign-in.
- After sign-in, the shell shows.
- A `user` doesn't see the admin tabs.
- The layout works at 380px wide.

**Automated tests:** Playwright: sign in, see the shell, sign out.

**Test it**
1. Sign in at http://localhost:3000 as the admin and check the admin tabs are visible.
2. Narrow the browser to phone width and check the bottom bar.

### S-2.3 Admin user management and audit log
**Depends on:** S-2.2 · **Size:** M · **Refs:** §13

**Story:** As the admin, I want to create and manage users, so up to 10 people can use the app.

**Tasks**
- [x] Admin API and UI:
  - list users
  - create a user (email, name, temporary password)
  - disable and enable
  - reset password
  - change role
- [x] Every user can change their own password and profile (name, display currency, home country).
- [x] `audit_log` table, recording each admin action.

**Acceptance criteria**
- A new user can sign in with the temporary password and change it.
- Disabling a user ends their sessions.
- Every admin action appears in the audit log.
- A `user` calling admin endpoints gets 403.

**Automated tests:** permissions on each admin endpoint; audit entries written.

**Test it**
1. As admin, create "Test User", then sign in as them in a private window.
2. Disable them; the private window is signed out on its next action.

### S-2.4 Data isolation framework and notifications
**Depends on:** S-2.3 · **Size:** L · **Refs:** §13, §16

**Story:** As a user, I want the database itself to stop anyone else reading my data, so a single
coding mistake can't leak it.

**Tasks**
- [x] Postgres roles:
  - `app_owner` runs migrations
  - `app_user` serves user requests
  - `app_admin` is reserved for admin view-as (used from S-15.2)
- [x] Each request opens a transaction with `SET LOCAL app.user_id = '<uuid>'`.
- [x] Migration helper `enable_user_rls(table)` adds the row-level security policy
  `user_id = current_setting('app.user_id')::uuid` for select, insert, update and delete.
- [x] Test helper `assert_isolated(table, factory)`.
- [x] `notifications` table with row-level security.
- [x] API: list, mark as read, mark all as read.
- [x] A bell icon with an unread count and a dropdown list.

**Acceptance criteria**
- User B can't read or change user A's notifications, through the API or with raw SQL as
  `app_user` with B's ID.
- The bell shows the unread count.

**Automated tests:** `assert_isolated("notifications")`; API isolation test.

**Test it**
1. `make shell-api`, then `python -m app.scripts.notify --email you@example.com "Hello"`.
2. The bell shows 1; click it and mark it as read.
3. Sign in as another user: they see no notification.

---

## E3 — Uploads and file storage

### S-3.1 Storage and documents API
**Depends on:** S-2.4 · **Size:** M · **Refs:** §4.1, §16

**Story:** As a user, I want my uploaded files stored safely and listed, so nothing gets lost.

**Tasks**
- [x] `Storage` interface with `LocalStorage` on a Docker volume, laid out as
  `{user_id}/{document_id}/original.ext` and `pages/`.
- [x] Tables, all with row-level security:
  - `batches`
  - `documents`, with status starting at `queued`
  - `document_pages`
  - `document_events`
- [x] `POST /documents`:
  - multipart, several files, optional `batch_id`, optional `combine=true` (several files make one
    document, each file becoming a page)
  - allowed types: jpg, png, webp, heic, pdf
  - limits: 25 MB per file, 50 files per request
- [x] SHA-256 check: an exact duplicate for the same user is stored as `duplicate` and points to
  the original.
- [x] Endpoints:
  - `GET /documents` (paginated, filter by status and batch)
  - `GET /documents/{id}`
  - `GET /documents/{id}/file` and `/pages/{n}` (streams, access-checked)
  - `DELETE /documents/{id}`

**Acceptance criteria**
- Uploading 3 files creates 3 documents in one batch.
- Uploading the same file again creates a `duplicate`.
- `combine=true` with 2 images creates one document with 2 pages.
- Another user gets 404 for these documents.

**Automated tests:** upload, duplicate, combine, type rejection, isolation for each new table.

**Test it:** use the curl examples in the report, or wait for S-3.2.

### S-3.2 Upload screen (laptop)
**Depends on:** S-3.1 · **Size:** M · **Refs:** §7

**Story:** As a user on a laptop, I want to drag invoices onto a page, so uploading is quick.

**Tasks**
- [x] Upload tab:
  - drag-and-drop area and file picker (multiple files)
  - progress per file
  - a result per file: stored / duplicate / rejected type
- [x] A "These are one invoice" checkbox before upload, which uses `combine=true`.
- [x] Recent documents list: thumbnail, file name, status chip, time.

**Acceptance criteria**
- Dropping 5 files shows 5 progress bars and then 5 list entries.
- A `.docx` is rejected with a friendly message.

**Automated tests:** Playwright: upload 2 sample images and check they're listed.

**Test it**
1. Drag 3 invoice photos and 1 PDF onto the Upload tab, and check all 4 are listed.
2. Drag the same photo again; it shows "Already uploaded".

### S-3.3 Document viewer
**Depends on:** S-3.2 · **Size:** S

**Story:** As a user, I want to open any uploaded document, so I can see what the app is reading.

**Tasks**
- [x] A reusable viewer for images (zoom, pan, rotate view) and PDFs (page by page with pdf.js).
- [x] Clicking a document in the list opens it in a side panel.

**Acceptance criteria**
- Images and multi-page PDFs display, and the user can move between pages.
- Files are fetched through the access-checked endpoint.

**Test it:** open a 3-page PDF and move between its pages.

---

## E4 — AI provider layer

### S-4.1 Provider interface and Claude on Foundry
**Depends on:** S-1.3 · **Size:** M · **Refs:** §14

**Story:** As the developer, I want one interface for structured AI calls, so pipeline code never
depends on a specific vendor.

**Tasks**
- [x] In `api/app/llm/base.py`, `LLMProvider.complete_structured(stage, system, messages, images,
  schema, schema_name)` returns `(data, usage)`.
- [x] `data` is validated against the schema with jsonschema.
- [x] `claude_foundry.py`:
  - Anthropic SDK with base URL `https://<resource>.services.ai.azure.com/anthropic`
  - API key auth; a hook for Entra ID
  - forced tool use, with `input_schema` = schema (built as one tool with `tool_choice: auto`:
    current Claude models reject forced tool use)
  - images as base64
- [x] Retries with exponential backoff and jitter on 429/5xx; a timeout from settings.

**Acceptance criteria:** with a mocked transport, a call returns parsed data and usage; invalid
output raises `SchemaValidationError`.

**Automated tests:** mocked success, invalid JSON, a 429 then success.

**Test it:** covered by `make smoke-llm` in S-4.4.

### S-4.2 GPT on Foundry
**Depends on:** S-4.1 · **Size:** M · **Refs:** §14

**Story:** As the developer, I want GPT behind the same interface, so the two providers can be
compared and chosen per stage.

**Tasks**
- [ ] `openai_foundry.py`: OpenAI SDK against the Azure endpoint, using structured outputs with
  `json_schema` and `strict: true`.
- [ ] `schema_adapter.py`: convert any schema to the strict format (all properties required,
  optional ones nullable, `additionalProperties: false`), and convert results back.

**Acceptance criteria:** the same test schema works through both providers with mocks; the adapter
round-trips the composed invoice schema.

**Automated tests:** adapter unit tests on nested objects and arrays; mocked provider call.

### S-4.3 Model routing, call log and cost
**Depends on:** S-4.2, S-2.4 · **Size:** M · **Refs:** §14, §16

**Story:** As the admin, I want to choose the provider and model for each stage and see what each
call cost.

**Tasks**
- [ ] Settings per stage (`triage`, `extract`, `generate_type`, `item_category`,
  `statement_extract`, `email_label`): provider + deployment.
- [ ] Prices per million input and output tokens, per deployment, in config.
- [ ] `get_provider(stage)` router.
- [ ] A fallback provider + deployment per stage (optional; e.g. `LLM_EXTRACT_FALLBACK_PROVIDER`,
  `LLM_EXTRACT_FALLBACK_MODEL_CLASS`). The router calls the fallback once when the primary still
  fails after its retries (429/5xx/connection), refuses, or returns output that fails the schema.
  Config errors (401/404) never fall back. Each attempt writes its own `llm_calls` row.
- [ ] `llm_calls` table, with row-level security and `user_id` nullable for system calls.
- [ ] A row is written for every call: success or error, tokens, latency, cost in USD and AED.

**Acceptance criteria:** every provider call writes one `llm_calls` row with its cost, changing
`.env` switches a stage's provider, and a failing primary falls back to the stage's fallback model.

**Automated tests:** a mocked call writes a row; the router picks per stage; the fallback runs on
exhausted retries, a refusal and invalid output, but not on a 401/404.

### S-4.4 Smoke test command
**Depends on:** S-4.3 · **Size:** S

**Story:** As the developer, I want a one-line check that both Foundry deployments answer, before
building on them.

**Tasks**
- [ ] `make smoke-llm [PROVIDER=claude|openai|all]` sends a small bundled sample image with a tiny
  schema (merchant, total, currency).
- [ ] It prints the JSON, tokens, latency and cost for each provider.
- [ ] A missing deployment or bad key gives a clear message.

**Acceptance criteria:** with real keys in `.env`, both providers return valid JSON.

**Test it**
1. Fill in the Foundry variables in `.env`.
2. `make smoke-llm` shows two JSON results with costs.

# Invoice 360 — instructions for Claude Code

Invoice 360 is a local-first web app. It turns invoices, receipts, screenshots, bank and card
statements, and Gmail bills into a personal spending dashboard for 1–10 users. Users and banks are
in the UAE and India, and the base currency is AED.

- Full design and every decision already made: `docs/architecture.md`
- Work plan, split into milestones, epics and stories: `docs/plan/` (start at `docs/plan/README.md`)

## How we work: one story at a time

The user names a story, for example "Do S-3.2". Then:

1. **Read.** Open the story in its milestone file under `docs/plan/` and the sections of
   `docs/architecture.md` it points to. Check the story index in `docs/plan/README.md`: every
   story listed under "Depends on" must be `Done`. If one isn't, stop and say so.
2. **Plan before coding.** Reply with: the story in 2–3 lines, the files you will add or change,
   and any questions. If the story conflicts with the architecture or the existing code, ask before
   writing code. For stories marked size L, use plan mode.
3. **Branch.** Create `story/S-3.2-short-name` from an up-to-date `main`.
4. **Build only the story.** Ideas outside its scope go as one line in `docs/plan/backlog.md`;
   don't build them.
5. **Test.** Write the automated tests the story lists. `make lint` and `make test` must pass.
   Then walk through the story's "Test it" steps yourself as far as you can (`make up`).
6. **Update and commit.** Tick the story's tasks in its milestone file, set its status to
   `Ready for test` in the story index, and commit with the message `S-3.2: <story title>`.
   **Never push and never merge.** The user tests, pushes and merges.
7. **Stop and report.** Tell the user what you built, the exact steps to test it (commands, URLs,
   which sample files to use), and anything left undone or worth knowing. Do not start the next
   story.

When the user reports a problem ("S-3.2 bug: …"), fix it on the same branch, commit, and report
again. When the user says a story is merged, set its status to `Done`.

Start each story in a fresh session (`/clear`) so the context stays small.

## Stack

| Area | Choice |
|---|---|
| API | Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, Pydantic v2, managed with `uv` |
| Worker | Celery with Redis as the broker; queues `pipeline`, `llm`, `maintenance` |
| Database | PostgreSQL 16, row-level security for every table holding user data |
| Files | Local Docker volume behind a `Storage` interface (Azure Blob can replace it later) |
| Documents | PyMuPDF (PDF pages, text, decryption), Pillow + pillow-heif, OpenCV (quality checks), openpyxl/pandas (CSV/XLSX statements), headless Chromium via Playwright (HTML email rendering) |
| AI | Azure Foundry: Claude via the Anthropic SDK (`/anthropic` endpoint, forced tool use for JSON), GPT via the OpenAI SDK (structured outputs, strict JSON schema). Only through `api/app/llm/` |
| Web | Next.js (App Router) + TypeScript, Tailwind + shadcn/ui, TanStack Query, Recharts, installable PWA, managed with `pnpm` |
| Tests | pytest (API and worker), Vitest (web units), Playwright (end-to-end) |
| Quality | ruff + mypy, eslint + prettier + `tsc --noEmit` |
| Proxy | Caddy (HTTPS hostname for phones, from M4) |

## Repository layout

```
api/            FastAPI app, Celery tasks, pipeline stages, llm/ provider layer, Alembic migrations
web/            Next.js app (PWA)
schemas/        prompts and JSON schemas, versioned files (base/, categories/, regions/, types/, triage/, generator/, statements/, email/)
evals/          evaluation runner and labelling guide; evals/private/ holds real samples (git-ignored)
infra/          Caddy config, helper scripts
docs/           architecture.md, plan/, setup guides
```

## Commands

Kept in the `Makefile`; add new ones there and document them in `README.md`.

`make up` · `make down` · `make reset` (wipe volumes; asks, never run it yourself) ·
`make check-migrations` · `make logs` · `make migrate` ·
`make lint` · `make fmt` · `make test` · `make e2e` · `make seed-types` · `make seed-demo` ·
`make eval` · `make smoke-llm`

## Rules that always apply

- **Data isolation.** Every table holding a user's data has `user_id`, has row-level security
  enabled, and is read through the request's user (`SET LOCAL app.user_id`). Every new table of
  this kind gets an isolation test showing user B can't read user A's rows.
- **Admin sees spending only.** No balances, income, transfers, savings, statements, account or
  card details, passwords or email contents. This is enforced in the database (the `app_admin` role
  can read only the `admin_spending_*` views) and in the API, not just hidden in the UI. See
  architecture §13.
- **Money.** Store `NUMERIC(14,2)` in the database and `Decimal` in Python; never floats. Keep
  original amount and currency, the AED amount, and the exchange rate used.
- **Dates.** Business dates are `DATE`; events are `timestamptz` in UTC. Read ambiguous dates with
  the document's country rules (day before month for AE and IN).
- **AI calls** go only through the provider layer. Every call is logged in `llm_calls`. Prompts and
  schemas are versioned files under `schemas/`; never inline prompt strings in code.
- **Tests never call real AI or Google APIs.** Use recorded fixtures or mocks. Real calls happen
  only in `make eval` and `make smoke-*`.
- **Secrets** live only in `.env`, which is git-ignored. Keep `.env.example` current, with
  placeholders.
- **Personal data.** Samples in `evals/private/` are never committed and never printed in full.
  Never log document contents, passwords, tokens or full account numbers. Mask account and card
  numbers to the last 4 digits everywhere. Never send any password or token to an AI model.
- **Idempotent stages.** Re-running a pipeline stage on the same document must never create
  duplicate rows.
- **Migrations** use Alembic only. Never edit a migration that is already merged to `main`.
- **UI copy** is in sentence case and short. Show AED first, with the original currency next to it.

## Definition of done (every story)

- Every acceptance criterion is met, and the automated tests listed are written and passing
- `make lint` is clean, and migrations apply on a fresh database (`make check-migrations`, which
  uses a stack of its own; never `make reset`, which deletes every user's data)
- `.env.example`, `README.md` and the docs are updated if setup or behaviour changed
- Tasks are ticked, the status is `Ready for test`, the work is committed on the story branch, and
  the report is given

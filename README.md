# Session 2 — Invoice 360

Invoice 360 is a local-first web app that turns invoices, receipts, screenshots, bank and card
statements, and Gmail bills into a personal spending dashboard for 1–10 users (UAE and India,
base currency AED).

This folder is the project root for Session 2 of the EAG-V4 course.

- Rules for Claude Code: [`CLAUDE.md`](CLAUDE.md)
- Design and decisions: [`docs/architecture.md`](docs/architecture.md)
- Build plan (milestones, epics, stories): [`docs/plan/README.md`](docs/plan/README.md)

## Prerequisites

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (running)
- `make` (preinstalled on macOS and most Linux systems)

You need nothing else on your machine to run the app: Python, Node and pnpm all run inside the
containers. To work on the code outside Docker, install [uv](https://docs.astral.sh/uv/) and Node
24 with pnpm (`corepack enable pnpm`).

## Quick start

```sh
cp .env.example .env    # then change POSTGRES_PASSWORD
make up
```

The first build takes a few minutes. Then open:

- Web: http://localhost:3000 (shows API, database and Redis status)
- API health: http://localhost:8000/health

## Commands

| Command | What it does |
|---|---|
| `make up` | Build and start every service in the background |
| `make down` | Stop every service (keeps the database) |
| `make reset` | Stop every service and wipe all volumes (deletes the database) |
| `make logs` | Follow logs from every service |
| `make shell-api` | Open a shell in the `api` container |
| `make shell-db` | Open `psql` in the `db` container |
| `make test-api` | Run the API tests in the running `api` container |

## Services

| Service | Port | Notes |
|---|---|---|
| `web` | 3000 | Next.js dev server; source in `web/` is mounted, so edits reload |
| `api` | 8000 | FastAPI with uvicorn `--reload`; source in `api/` is mounted |
| `db` | 5432 | PostgreSQL 16; data in the `db-data` volume |
| `redis` | 6379 | Redis 7 |

All ports bind to `127.0.0.1` only. If you add a dependency (`uv add …` in `api/` or `pnpm add …`
in `web/`), run `make up` again to rebuild.

## Working on it

Open Claude Code in this folder (`session-2/`) and start a story, e.g. `Do S-1.1`.
See [`docs/plan/README.md`](docs/plan/README.md) for the full workflow.

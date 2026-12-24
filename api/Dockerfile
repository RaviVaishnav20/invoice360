FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# Headless Chromium for rendering Gmail emails that have no attachment (S-32.1,
# app/google/render.py): only the headless shell, with the system libraries it needs.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
# Playwright's bundled Node needs libatomic before it can install anything.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/*

# Backups (S-33.3, app/backup.py): pg_dump and pg_restore matching the Postgres 16 server, from
# the PostgreSQL project's apt repository (Debian's own client is a newer major version), and age
# to encrypt the backup file.
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-common age \
    && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && rm -rf /var/lib/apt/lists/*

COPY . .

EXPOSE 8000
# Check settings (names any missing variable), set up the database roles, migrate the database as
# app_owner, then start the API (which connects as app_user).
CMD ["sh", "-c", "python -m app.config && python -m app.db_roles && alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload"]

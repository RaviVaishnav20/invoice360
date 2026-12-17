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

COPY . .

EXPOSE 8000
# Check settings (names any missing variable), set up the database roles, migrate the database as
# app_owner, then start the API (which connects as app_user).
CMD ["sh", "-c", "python -m app.config && python -m app.db_roles && alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload"]

"""Health checks for the API, database and Redis."""

import logging
from functools import lru_cache
from typing import Literal

import redis
from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import Engine, create_engine, text

from app.config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter()

Status = Literal["ok", "error"]


class HealthResponse(BaseModel):
    api: Status
    db: Status
    redis: Status


@lru_cache
def _engine() -> Engine:
    settings = get_settings()
    timeout = max(1, int(settings.health_timeout_seconds))
    return create_engine(
        settings.secret("database_url").get_secret_value(),
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": timeout},
    )


def check_db() -> Status:
    try:
        with _engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return "ok"
    except Exception as exc:  # noqa: BLE001 - any failure means the DB is unhealthy
        logger.warning("Database health check failed: %s", type(exc).__name__)
        return "error"


def check_redis() -> Status:
    settings = get_settings()
    try:
        client = redis.Redis.from_url(
            settings.secret("redis_url").get_secret_value(),
            socket_connect_timeout=settings.health_timeout_seconds,
            socket_timeout=settings.health_timeout_seconds,
        )
        try:
            client.ping()
        finally:
            client.close()
        return "ok"
    except Exception as exc:  # noqa: BLE001 - any failure means Redis is unhealthy
        logger.warning("Redis health check failed: %s", type(exc).__name__)
        return "error"


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(api="ok", db=check_db(), redis=check_redis())

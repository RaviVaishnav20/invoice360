"""Shared Redis client for app data (sessions, login lockout)."""

from functools import lru_cache

import redis

from app.config import get_settings


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(
        get_settings().secret("redis_url").get_secret_value(), decode_responses=True
    )

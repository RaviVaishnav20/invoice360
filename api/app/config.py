"""Application settings, read from environment variables (see .env.example)."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    database_url: str = "postgresql+psycopg://invoice360:invoice360@localhost:5432/invoice360"
    redis_url: str = "redis://localhost:6379/0"
    health_timeout_seconds: float = 2.0


@lru_cache
def get_settings() -> Settings:
    return Settings()

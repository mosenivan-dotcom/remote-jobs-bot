"""Application settings loaded from environment variables and the .env file."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Every new field must also be added to .env.example."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    # Telegram bot token from @BotFather (required from stage 1).
    bot_token: SecretStr | None = None

    database_url: PostgresDsn = PostgresDsn(
        "postgresql+asyncpg://bot:bot@localhost:5432/remote_jobs"
    )
    redis_url: RedisDsn = RedisDsn("redis://localhost:6379/0")

    # LLM provider name; chosen by the owner before stage 1 (see docs/decisions.md).
    llm_provider: str | None = None

    # Only vacancies classified as remote with at least this confidence are shown.
    remote_confidence_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()

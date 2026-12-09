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

    # Telegram bot token from @BotFather.
    bot_token: SecretStr | None = None

    database_url: PostgresDsn = PostgresDsn(
        "postgresql+asyncpg://bot:bot@localhost:5432/remote_jobs"
    )
    redis_url: RedisDsn = RedisDsn("redis://localhost:6379/0")

    # LLM provider: "groq" for real calls, "fake" for tests and offline development.
    llm_provider: Literal["groq", "fake"] = "groq"
    llm_model: str = "openai/gpt-oss-120b"
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    # Sent to reasoning models (gpt-oss, qwen); leave empty for models without it.
    llm_reasoning_effort: str | None = "low"
    # Price per 1M tokens, USD; used only for cost metrics (0 on the free tier).
    llm_price_input_per_m: float = Field(default=0.0, ge=0)
    llm_price_output_per_m: float = Field(default=0.0, ge=0)
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"

    # Privacy policy version stored with each consent; URL is optional until a domain exists.
    policy_version: str = "draft-0"
    policy_url: str | None = None

    # Max resume file size in bytes (10 MB by the spec).
    resume_max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)

    # Per-user rate limit: at most N updates per window.
    user_rate_limit: int = Field(default=30, gt=0)
    user_rate_window_seconds: int = Field(default=60, gt=0)

    # Resume parses (LLM calls) per user per window.
    resume_parse_limit: int = Field(default=10, gt=0)
    resume_parse_window_seconds: int = Field(default=3600, gt=0)

    # Lifetime of unfinished bot scenarios (FSM state and drafts) in Redis.
    fsm_ttl_seconds: int = Field(default=86400, gt=0)

    # Only vacancies classified as remote with at least this confidence are shown.
    remote_confidence_threshold: float = Field(default=0.8, ge=0.0, le=1.0)


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()

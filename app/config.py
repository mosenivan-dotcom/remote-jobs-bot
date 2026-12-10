"""Application settings loaded from environment variables and the .env file."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, field_validator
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

    # Telegram channel collector (Telethon, a separate account; see docs/decisions.md).
    telegram_api_id: int | None = None
    telegram_api_hash: SecretStr | None = None
    # Telethon session file without the ".session" suffix; the folder is git-ignored.
    telegram_session_path: str = ".secrets/telegram_collector"
    # First run of a channel reads posts this many days back.
    telegram_backfill_days: int = Field(default=14, gt=0)
    telegram_max_posts_per_channel: int = Field(default=500, gt=0)
    telegram_channel_pause_seconds: float = Field(default=3.0, ge=0)
    # FloodWait up to this many seconds is waited out; longer skips the channel this run.
    telegram_flood_wait_max_seconds: int = Field(default=120, ge=0)
    collect_interval_minutes: int = Field(default=30, gt=0, le=60)

    # extract_vacancy: own model (empty = LLM_MODEL), posts per worker tick, daily call cap.
    # Defaults fit the Groq free tier of gpt-oss-20b: 8K tokens/min, 200K tokens/day.
    llm_extract_model: str | None = "openai/gpt-oss-20b"
    extract_batch_size: int = Field(default=2, gt=0)
    extract_daily_limit: int = Field(default=60, ge=0)
    extract_max_chars: int = Field(default=4000, gt=200)

    # Vacancies older than this are deactivated and never shown.
    vacancy_ttl_days: int = Field(default=30, gt=0)
    # Texts of skipped / non-vacancy posts are blanked after this many days (third-party data).
    post_retention_days: int = Field(default=7, gt=0)

    @field_validator("collect_interval_minutes")
    @classmethod
    def _divides_hour(cls, value: int) -> int:
        if 60 % value:
            raise ValueError("must divide 60 (e.g. 10, 15, 20, 30, 60) for an even schedule")
        return value


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()

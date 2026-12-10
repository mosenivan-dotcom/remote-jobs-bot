"""Application settings loaded from environment variables and the .env file."""

from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, PostgresDsn, RedisDsn, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


@dataclass(frozen=True)
class ExtractLaneSettings:
    """One model working the extract_vacancy queue, with its own Groq quota."""

    model: str | None  # None = LLM_MODEL
    daily_limit: int
    batch_size: int


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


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
    # Several models in turn, each on its own free quota, e.g. "openai/gpt-oss-20b,
    # openai/gpt-oss-120b"; limits and batch sizes are listed in the same order.
    # Empty = the single LLM_EXTRACT_MODEL with EXTRACT_DAILY_LIMIT / EXTRACT_BATCH_SIZE.
    llm_extract_models: str = ""
    extract_daily_limits: str = ""
    extract_batch_sizes: str = ""

    # Vacancies older than this are deactivated and never shown.
    vacancy_ttl_days: int = Field(default=30, gt=0)
    # Texts of skipped / non-vacancy posts are blanked after this many days (third-party data).
    post_retention_days: int = Field(default=7, gt=0)

    # rank: own model and Groq quota (empty = LLM_MODEL), see docs/decisions.md.
    # qwen3 takes reasoning effort "none" (instruct mode); gpt-oss takes low | medium | high.
    llm_rank_model: str | None = "qwen/qwen3.8-27b"
    llm_rank_reasoning_effort: str | None = "none"
    # Candidates from full-text search, how many of them the LLM scores per search, per call.
    search_candidates: int = Field(default=50, gt=0, le=200)
    rank_per_search: int = Field(default=15, gt=0)
    rank_batch_size: int = Field(default=10, gt=0, le=50)
    # LLM wait per search; then the digest is built from full-text order (fits 15 s).
    rank_timeout_seconds: float = Field(default=10.0, gt=0)
    rank_daily_limit: int = Field(default=60, ge=0)
    # Vacancies scored below this are never shown.
    rank_min_score: int = Field(default=50, ge=0, le=100)
    # Searches (including "Ещё 5") per user per window.
    search_limit: int = Field(default=20, gt=0)
    search_window_seconds: int = Field(default=3600, gt=0)

    @field_validator("collect_interval_minutes")
    @classmethod
    def _divides_hour(cls, value: int) -> int:
        if 60 % value:
            raise ValueError("must divide 60 (e.g. 10, 15, 20, 30, 60) for an even schedule")
        return value

    @model_validator(mode="after")
    def _check_extract_lanes(self) -> Self:
        self.extract_lanes()
        return self

    def extract_lanes(self) -> list[ExtractLaneSettings]:
        """Models for extract_vacancy in priority order, each with its daily cap and batch."""
        models = _split(self.llm_extract_models)
        if not models:
            return [
                ExtractLaneSettings(
                    self.llm_extract_model or None,
                    self.extract_daily_limit,
                    self.extract_batch_size,
                )
            ]
        if len(set(models)) != len(models):
            raise ValueError("LLM_EXTRACT_MODELS lists a model twice")
        limits = _ints(self.extract_daily_limits, len(models), self.extract_daily_limit, 0)
        batches = _ints(self.extract_batch_sizes, len(models), self.extract_batch_size, 1)
        return [
            ExtractLaneSettings(model, limit, batch)
            for model, limit, batch in zip(models, limits, batches, strict=True)
        ]


def _ints(value: str, count: int, default: int, minimum: int) -> list[int]:
    """Parse a comma-separated list matching LLM_EXTRACT_MODELS; empty = default for each."""
    items = _split(value)
    if not items:
        return [default] * count
    if len(items) != count:
        raise ValueError(f"expected {count} comma-separated numbers, one per extract model")
    try:
        numbers = [int(item) for item in items]
    except ValueError:
        raise ValueError("extract limits and batch sizes must be whole numbers") from None
    if any(number < minimum for number in numbers):
        raise ValueError(f"extract limits and batch sizes must be >= {minimum}")
    return numbers


@lru_cache
def get_settings() -> Settings:
    """Return the cached settings instance."""
    return Settings()

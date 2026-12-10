"""SQLAlchemy ORM models.

Every table holding user data must reference users.id with ON DELETE CASCADE,
so /delete_me removes everything with one DELETE (checked by an integration test).
Vacancy-side tables (channel_posts, vacancies, collector_runs) hold no user data.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Stable constraint names keep Alembic autogenerate diffs clean.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def _user_fk() -> ForeignKey:
    return ForeignKey("users.id", ondelete="CASCADE")


class User(Base):
    """Telegram user. Holds consent, tier and usage counters (tiers are enforced from stage 6)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    policy_version: Mapped[str | None] = mapped_column(String(32))

    tier: Mapped[str] = mapped_column(String(16), default="free", server_default="free")
    tier_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    digests_this_week: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    ai_services_used: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    usage_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    referral_code: Mapped[str | None] = mapped_column(String(32), unique=True)
    utm_source: Mapped[str | None] = mapped_column(String(64))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Resume(Base):
    """Resume text with contacts already removed. The original file is never stored."""

    __tablename__ = "resumes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(_user_fk(), index=True)
    source: Mapped[str] = mapped_column(String(16))  # pdf | docx | text | form
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Profile(Base):
    """Current search profile of a user; version grows on every change."""

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(_user_fk(), unique=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Event(Base):
    """Analytics event for funnel metrics. props must never contain personal data."""

    __tablename__ = "events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(_user_fk(), index=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    props: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LLMCall(Base):
    """Token and cost metrics of a single LLM call."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[int | None] = mapped_column(_user_fk(), index=True)
    task: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(16))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


POST_STATUSES = ("pending", "skipped", "vacancy", "not_vacancy", "failed")
REMOTE_STATUSES = ("remote", "hybrid", "office", "unclear")
EMPLOYMENT_TYPES = ("full", "part", "project")
EXPERIENCE_LEVELS = ("intern", "junior", "middle", "senior", "lead")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(value) for value in values)})"


class ChannelPost(Base):
    """A post from a public Telegram channel; contacts are removed before it is stored."""

    __tablename__ = "channel_posts"
    __table_args__ = (
        UniqueConstraint("channel", "message_id"),
        CheckConstraint(_in("status", POST_STATUSES), name="status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    channel: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[int] = mapped_column(BigInteger)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending", index=True
    )
    skip_reason: Mapped[str | None] = mapped_column(String(32))
    extractor_version: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# Full-text search vector of a vacancy: title (weight A), skills (B), description (C).
# A wrapper function because array_to_string is not IMMUTABLE, and a generated column
# needs an immutable expression. The same DDL runs in migration 0003 and in create_all.
SEARCH_VECTOR_FUNCTION = """
CREATE OR REPLACE FUNCTION vacancy_search_vector(title text, skills text[], description text)
RETURNS tsvector LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT setweight(to_tsvector('russian', coalesce(title, '')), 'A')
        || setweight(to_tsvector('russian', coalesce(array_to_string(skills, ' '), '')), 'B')
        || setweight(to_tsvector('russian', coalesce(description, '')), 'C')
$$
"""
DROP_SEARCH_VECTOR_FUNCTION = "DROP FUNCTION IF EXISTS vacancy_search_vector(text, text[], text)"
event.listen(Base.metadata, "before_create", DDL(SEARCH_VECTOR_FUNCTION))  # type: ignore[no-untyped-call]
event.listen(Base.metadata, "after_drop", DDL(DROP_SEARCH_VECTOR_FUNCTION))  # type: ignore[no-untyped-call]


class Vacancy(Base):
    """A normalized vacancy from any source (schema from docs/TZ.md)."""

    __tablename__ = "vacancies"
    __table_args__ = (
        Index("ix_vacancies_search_tsv", "search_tsv", postgresql_using="gin"),
        UniqueConstraint("source", "source_id"),
        CheckConstraint(_in("remote_status", REMOTE_STATUSES), name="remote_status"),
        CheckConstraint(_in("employment_type", EMPLOYMENT_TYPES), name="employment_type"),
        CheckConstraint(_in("experience_level", EXPERIENCE_LEVELS), name="experience_level"),
        CheckConstraint("remote_confidence BETWEEN 0 AND 1", name="remote_confidence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()")
    )
    source: Mapped[str] = mapped_column(String(32))
    source_id: Mapped[str] = mapped_column(String(128))
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str | None] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    salary_from: Mapped[int | None] = mapped_column(Integer)
    salary_to: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str | None] = mapped_column(String(3))
    salary_gross: Mapped[bool | None] = mapped_column(Boolean)
    employment_type: Mapped[str | None] = mapped_column(String(16))
    experience_level: Mapped[str | None] = mapped_column(String(16))
    skills: Mapped[list[str]] = mapped_column(
        ARRAY(Text), default=list, server_default=text("'{}'::text[]")
    )
    remote_status: Mapped[str] = mapped_column(String(16))
    remote_confidence: Mapped[float] = mapped_column(Float)
    remote_quote: Mapped[str | None] = mapped_column(Text)
    geo_restriction: Mapped[str | None] = mapped_column(String(200))
    extractor_version: Mapped[str | None] = mapped_column(String(64))
    post_id: Mapped[int | None] = mapped_column(
        ForeignKey("channel_posts.id", ondelete="SET NULL"), index=True
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dedup_key: Mapped[str] = mapped_column(String(64), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    raw: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Generated by Postgres; deferred so ordinary loads do not carry it.
    search_tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed("vacancy_search_vector(title, skills, description)", persisted=True),
        nullable=True,
        deferred=True,
    )


class VacancyRanking(Base):
    """Cached rank answer: score and reason for a vacancy under one profile version.

    rank_version names the prompt and the model, so changing either re-ranks.
    """

    __tablename__ = "vacancy_rankings"
    __table_args__ = (CheckConstraint("score BETWEEN 0 AND 100", name="score"),)

    user_id: Mapped[int] = mapped_column(_user_fk(), primary_key=True)
    profile_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    vacancy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vacancies.id", ondelete="CASCADE"), primary_key=True
    )
    rank_version: Mapped[str] = mapped_column(String(160), primary_key=True)
    score: Mapped[int] = mapped_column(SmallInteger)
    reason: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserVacancy(Base):
    """What a user has been shown and how they rated it (feedback: 1 = 👍, -1 = 👎)."""

    __tablename__ = "user_vacancies"
    __table_args__ = (CheckConstraint("feedback IN (-1, 1)", name="feedback"),)

    user_id: Mapped[int] = mapped_column(_user_fk(), primary_key=True)
    vacancy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vacancies.id", ondelete="CASCADE"), primary_key=True
    )
    shown_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    feedback: Mapped[int | None] = mapped_column(SmallInteger)
    feedback_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CollectorRun(Base):
    """One run of a collector: how much it fetched and whether it failed."""

    __tablename__ = "collector_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched: Mapped[int] = mapped_column(Integer, default=0)
    new: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500))

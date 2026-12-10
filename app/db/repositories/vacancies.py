"""Channel posts, vacancies and collector runs."""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChannelPost, CollectorRun, LLMCall, Vacancy


def showable_clause(threshold: float) -> ColumnElement[bool]:
    """SQL twin of app.core.vacancies.is_showable: active, remote, confident enough."""
    return and_(
        Vacancy.is_active.is_(True),
        Vacancy.remote_status == "remote",
        Vacancy.remote_confidence >= threshold,
    )


async def last_message_ids(session: AsyncSession, channels: Sequence[str]) -> dict[str, int]:
    """Newest stored message id per channel: the cursor of the next collection."""
    rows = await session.execute(
        select(ChannelPost.channel, func.max(ChannelPost.message_id))
        .where(ChannelPost.channel.in_(channels))
        .group_by(ChannelPost.channel)
    )
    return {channel: int(message_id) for channel, message_id in rows.all()}


async def add_posts(session: AsyncSession, posts: Sequence[dict[str, Any]]) -> int:
    """Insert posts, skipping ones already stored; return how many are new."""
    if not posts:
        return 0
    statement = (
        insert(ChannelPost)
        .values(list(posts))
        .on_conflict_do_nothing(index_elements=["channel", "message_id"])
        .returning(ChannelPost.id)
    )
    return len((await session.execute(statement)).all())


async def pending_posts(session: AsyncSession, limit: int) -> list[ChannelPost]:
    """Newest-first queue of posts waiting for the pre-filter and the LLM."""
    result = await session.execute(
        select(ChannelPost)
        .where(ChannelPost.status == "pending")
        .order_by(ChannelPost.posted_at.desc(), ChannelPost.id.desc())
        .limit(limit)
    )
    return list(result.scalars())


async def set_post_status(
    session: AsyncSession,
    post_id: int,
    status: str,
    *,
    now: datetime,
    skip_reason: str | None = None,
    extractor_version: str | None = None,
    count_attempt: bool = False,
) -> None:
    values: dict[str, Any] = {
        "status": status,
        "skip_reason": skip_reason,
        "extractor_version": extractor_version,
        "processed_at": now,
    }
    if count_attempt:
        values["attempts"] = ChannelPost.attempts + 1
    await session.execute(update(ChannelPost).where(ChannelPost.id == post_id).values(**values))


async def upsert_vacancy(session: AsyncSession, data: dict[str, Any]) -> bool:
    """Insert or refresh a vacancy by (source, source_id); return True if it is new."""
    insert_stmt = insert(Vacancy).values(**data)
    refreshed: dict[str, Any] = {
        key: insert_stmt.excluded[key]
        # is_active is never set back to true: a deactivated vacancy stays hidden.
        for key in data
        if key not in {"source", "source_id", "collected_at", "is_active"}
    }
    refreshed["updated_at"] = func.now()
    # xmax = 0 marks a row created by this statement, not updated by ON CONFLICT.
    statement: Any = insert_stmt.on_conflict_do_update(
        index_elements=["source", "source_id"], set_=refreshed
    ).returning(literal_column("xmax = 0"))
    return bool((await session.execute(statement)).scalar_one())


async def deactivate_post_leftovers(session: AsyncSession, post_id: int, keep: int) -> None:
    """Hide vacancies of a post whose index is no longer among its first `keep` items."""
    rows = await session.execute(
        select(Vacancy.id, Vacancy.source_id).where(
            Vacancy.post_id == post_id, Vacancy.is_active.is_(True)
        )
    )
    leftovers = [vid for vid, source_id in rows.all() if int(source_id.rsplit("/", 1)[1]) >= keep]
    if leftovers:
        await session.execute(
            update(Vacancy).where(Vacancy.id.in_(leftovers)).values(is_active=False)
        )


async def purge_post_texts(session: AsyncSession, now: datetime, days: int, ttl_days: int) -> int:
    """Blank texts of posts nobody needs any more; rows stay as the collection cursor.

    Skipped, non-vacancy and failed posts lose their text after `days`; vacancy posts
    after `ttl_days`, when their vacancies are retired anyway.
    """
    done = ChannelPost.status.in_(["skipped", "not_vacancy", "failed"])
    result = await session.execute(
        update(ChannelPost)
        .where(
            ChannelPost.text != "",
            or_(
                and_(done, ChannelPost.posted_at < now - timedelta(days=days)),
                ChannelPost.posted_at < now - timedelta(days=ttl_days),
            ),
        )
        .values(text="")
        .returning(ChannelPost.id)
    )
    # Retired vacancies keep only what analytics needs: no post text, no raw extraction.
    await session.execute(
        update(Vacancy)
        .where(
            Vacancy.is_active.is_(False),
            Vacancy.description != "",
            func.coalesce(Vacancy.published_at, Vacancy.collected_at)
            < now - timedelta(days=ttl_days),
        )
        .values(description="", raw={})
    )
    return len(result.all())


async def deactivate_stale(session: AsyncSession, now: datetime, ttl_days: int) -> int:
    """Vacancies older than ttl_days (by publication, else collection) are hidden for good."""
    cutoff = now - timedelta(days=ttl_days)
    result = await session.execute(
        update(Vacancy)
        .where(
            Vacancy.is_active.is_(True),
            func.coalesce(Vacancy.published_at, Vacancy.collected_at) < cutoff,
        )
        .values(is_active=False)
        .returning(Vacancy.id)
    )
    return len(result.all())


async def count_llm_calls_since(
    session: AsyncSession, task: str, since: datetime, model: str | None = None
) -> int:
    """LLM calls of a task since a moment; with model, only that model's (its own quota)."""
    query = (
        select(func.count())
        .select_from(LLMCall)
        .where(LLMCall.task == task, LLMCall.created_at >= since)
    )
    if model is not None:
        query = query.where(LLMCall.model == model)
    return int((await session.execute(query)).scalar_one())


async def count_vacancies(session: AsyncSession, threshold: float | None = None) -> int:
    query = select(func.count()).select_from(Vacancy)
    if threshold is not None:
        query = query.where(showable_clause(threshold))
    return int((await session.execute(query)).scalar_one())


async def start_run(session: AsyncSession, source: str, now: datetime) -> CollectorRun:
    run = CollectorRun(source=source, started_at=now, ok=False, fetched=0, new=0, errors=0)
    session.add(run)
    await session.flush()
    return run

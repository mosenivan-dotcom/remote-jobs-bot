"""Background jobs: collect channel posts, turn them into vacancies, retire old vacancies.

Each job takes the arq context dict built in app.workers.startup.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.collectors.channels import CHANNELS
from app.collectors.telegram import SOURCE, PostSource, TelethonSource, collect, create_client
from app.config import Settings
from app.core.posts import ExtractLane, NewPost, PostProcessor, store_posts
from app.core.service import make_metrics_sink
from app.db.models import CollectorRun
from app.db.repositories import vacancies as repo
from app.db.session import create_engine, create_session_factory
from app.llm.client import build_llm_client

logger = logging.getLogger(__name__)


async def run_collection(
    sessions: async_sessionmaker[AsyncSession], source: PostSource, settings: Settings
) -> dict[str, int]:
    """One collection run over all channels, recorded in collector_runs."""
    now = datetime.now(UTC)
    async with sessions.begin() as session:
        run = await repo.start_run(session, SOURCE, now)
        last_ids = await repo.last_message_ids(session, CHANNELS)
    try:
        result = await collect(
            source,
            CHANNELS,
            last_ids,
            since=now - timedelta(days=settings.telegram_backfill_days),
            max_posts_per_channel=settings.telegram_max_posts_per_channel,
            pause_seconds=settings.telegram_channel_pause_seconds,
        )
        posts = [
            NewPost(p.channel, p.message_id, p.posted_at, p.edited_at, p.text) for p in result.posts
        ]
        async with sessions.begin() as session:
            new = await store_posts(session, posts, settings.extract_max_chars)
    except Exception as exc:
        await _finish_run(sessions, run.id, error=type(exc).__name__)
        raise
    await _finish_run(
        sessions,
        run.id,
        fetched=len(posts),
        new=new,
        errors=result.errors,
        error="flood wait" if result.stopped_by_flood_wait else None,
    )
    logger.info("collect telegram: fetched=%d new=%d errors=%d", len(posts), new, result.errors)
    return {"fetched": len(posts), "new": new, "errors": result.errors}


async def _finish_run(
    sessions: async_sessionmaker[AsyncSession],
    run_id: int,
    *,
    fetched: int = 0,
    new: int = 0,
    errors: int = 0,
    error: str | None = None,
) -> None:
    async with sessions.begin() as session:
        run = await session.get(CollectorRun, run_id)
        if run is not None:
            run.finished_at = datetime.now(UTC)
            run.fetched, run.new, run.errors = fetched, new, errors
            run.error = error
            run.ok = errors == 0 and error is None


async def startup(ctx: dict[str, Any]) -> None:
    settings: Settings = ctx["settings"]
    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    metrics = make_metrics_sink(sessions)
    lanes = [
        ExtractLane(
            build_llm_client(settings, metrics=metrics, model=lane.model),
            lane.daily_limit,
            lane.batch_size,
        )
        for lane in settings.extract_lanes()
    ]
    for lane in lanes:
        logger.info(
            "extract lane: model=%s daily_limit=%d batch=%d",
            lane.llm.model,
            lane.daily_limit,
            lane.batch_size,
        )
    ctx.update(engine=engine, sessions=sessions)
    ctx["processor"] = PostProcessor(sessions, lanes, settings.vacancy_ttl_days)


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["engine"].dispose()


async def collect_telegram(ctx: dict[str, Any]) -> dict[str, int]:
    settings: Settings = ctx["settings"]
    if settings.telegram_api_id is None or settings.telegram_api_hash is None:
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH are not set")
    client = create_client(
        settings.telegram_session_path,
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(),
        settings.telegram_flood_wait_max_seconds,
    )
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram session is not authorized: run `make tg-login`")
        return await run_collection(ctx["sessions"], TelethonSource(client), settings)
    finally:
        await client.disconnect()


async def process_posts(ctx: dict[str, Any]) -> dict[str, int]:
    stats = await ctx["processor"].process_pending()
    return {
        "skipped": stats.skipped,
        "not_vacancy": stats.not_vacancy,
        "vacancy_posts": stats.vacancy_posts,
        "vacancies_new": stats.vacancies_new,
        "failed": stats.failed,
        "unavailable": stats.unavailable,
        "stopped_by_limit": int(stats.stopped_by_limit),
    }


async def deactivate_vacancies(ctx: dict[str, Any]) -> int:
    """Retire vacancies older than the TTL and blank post texts nobody needs any more."""
    settings: Settings = ctx["settings"]
    now = datetime.now(UTC)
    async with ctx["sessions"].begin() as session:
        count = await repo.deactivate_stale(session, now, settings.vacancy_ttl_days)
        purged = await repo.purge_post_texts(
            session, now, settings.post_retention_days, settings.vacancy_ttl_days
        )
    logger.info("deactivated %d stale vacancies, purged %d post texts", count, purged)
    return count

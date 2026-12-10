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
from app.core.posts import NewPost, PostProcessor, store_posts
from app.core.service import make_metrics_sink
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
        stored = await session.get(type(run), run.id)
        if stored is not None:
            stored.finished_at = datetime.now(UTC)
            stored.fetched = len(posts)
            stored.new = new
            stored.errors = result.errors
            stored.ok = result.errors == 0
            stored.error = "flood wait" if result.stopped_by_flood_wait else None
    logger.info("collect telegram: fetched=%d new=%d errors=%d", len(posts), new, result.errors)
    return {"fetched": len(posts), "new": new, "errors": result.errors}


async def startup(ctx: dict[str, Any]) -> None:
    settings: Settings = ctx["settings"]
    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    llm = build_llm_client(
        settings, metrics=make_metrics_sink(sessions), model=settings.llm_extract_model or None
    )
    ctx.update(engine=engine, sessions=sessions, llm=llm)
    ctx["processor"] = PostProcessor(
        sessions, llm, settings.extract_daily_limit, settings.vacancy_ttl_days
    )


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
    settings: Settings = ctx["settings"]
    stats = await ctx["processor"].process_pending(settings.extract_batch_size)
    return {
        "skipped": stats.skipped,
        "not_vacancy": stats.not_vacancy,
        "vacancy_posts": stats.vacancy_posts,
        "vacancies_new": stats.vacancies_new,
        "failed": stats.failed,
    }


async def deactivate_vacancies(ctx: dict[str, Any]) -> int:
    settings: Settings = ctx["settings"]
    async with ctx["sessions"].begin() as session:
        count = await repo.deactivate_stale(session, datetime.now(UTC), settings.vacancy_ttl_days)
    logger.info("deactivated %d stale vacancies", count)
    return count

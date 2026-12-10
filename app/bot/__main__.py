"""Bot entry point: `python -m app.bot` (long polling)."""

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import BotCommand
from redis.asyncio import Redis

from app.bot import texts
from app.bot.dispatcher import create_dispatcher
from app.config import get_settings
from app.core.limits import RateLimiter
from app.core.search import SearchService, SearchSettings
from app.core.service import ProfileService, make_metrics_sink
from app.db.session import create_engine, create_session_factory
from app.llm.client import build_llm_client


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # aiogram logs full updates at DEBUG; keep message texts out of the logs.
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    if settings.bot_token is None:
        raise SystemExit("BOT_TOKEN is not set in .env")

    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    llm = build_llm_client(settings, metrics=make_metrics_sink(sessions))
    redis = Redis.from_url(str(settings.redis_url))
    service = ProfileService(
        sessions,
        llm,
        policy_version=settings.policy_version,
        resume_max_bytes=settings.resume_max_bytes,
        parse_limiter=RateLimiter(
            redis, settings.resume_parse_limit, settings.resume_parse_window_seconds
        ),
    )
    rank_llm = build_llm_client(
        settings,
        metrics=make_metrics_sink(sessions),
        model=settings.llm_rank_model or None,
        reasoning_effort=settings.llm_rank_reasoning_effort or None,
    )
    search_service = SearchService(
        sessions,
        rank_llm,
        SearchSettings(
            threshold=settings.remote_confidence_threshold,
            candidates=settings.search_candidates,
            rank_per_search=settings.rank_per_search,
            rank_batch_size=settings.rank_batch_size,
            rank_timeout_seconds=settings.rank_timeout_seconds,
            rank_daily_limit=settings.rank_daily_limit,
            min_score=settings.rank_min_score,
        ),
        policy_version=settings.policy_version,
        limiter=RateLimiter(redis, settings.search_limit, settings.search_window_seconds),
    )
    limiter = RateLimiter(redis, settings.user_rate_limit, settings.user_rate_window_seconds)
    # Drafts of unfinished scenarios expire instead of living in Redis forever.
    storage = RedisStorage(
        redis, state_ttl=settings.fsm_ttl_seconds, data_ttl=settings.fsm_ttl_seconds
    )
    dp = create_dispatcher(
        storage,
        service,
        search_service,
        limiter,
        policy_url=settings.policy_url or None,
        resume_max_bytes=settings.resume_max_bytes,
    )
    bot = Bot(
        settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    await bot.set_my_commands(
        [BotCommand(command=name, description=text) for name, text in texts.COMMANDS.items()]
    )
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await bot.session.close()
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())

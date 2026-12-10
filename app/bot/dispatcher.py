"""Dispatcher assembly, shared by the entry point and the tests."""

import logging

from aiogram import Dispatcher, F
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import ErrorEvent

from app.bot import texts
from app.bot.handlers import common, onboarding, profile, search
from app.bot.middlewares import RateLimitMiddleware
from app.core.limits import RateLimiter
from app.core.search import SearchService
from app.core.service import ProfileService

logger = logging.getLogger(__name__)


async def on_error(event: ErrorEvent) -> None:
    # Only the exception type and traceback go to the log: no message texts, no user data.
    logger.error(
        "update handling failed: %s", type(event.exception).__name__, exc_info=event.exception
    )
    update = event.update
    if update.message is not None:
        await update.message.answer(texts.INTERNAL_ERROR)
    elif update.callback_query is not None:
        await update.callback_query.answer(texts.INTERNAL_ERROR, show_alert=True)


def create_dispatcher(
    storage: BaseStorage,
    service: ProfileService,
    search_service: SearchService,
    limiter: RateLimiter,
    *,
    policy_url: str | None,
    resume_max_bytes: int,
) -> Dispatcher:
    dp = Dispatcher(
        storage=storage,
        service=service,
        search=search_service,
        policy_url=policy_url,
        resume_max_bytes=resume_max_bytes,
    )
    # Private chats only: the bot handles personal data.
    dp.message.filter(F.chat.type == "private")
    dp.callback_query.filter(F.message.chat.type == "private")
    middleware = RateLimitMiddleware(limiter)
    dp.message.outer_middleware(middleware)
    dp.callback_query.outer_middleware(middleware)
    # Command routers go first so commands work in any FSM state.
    dp.include_routers(
        common.create_router(),
        search.create_router(),
        onboarding.create_router(),
        profile.create_router(),
        common.create_fallback_router(),
    )
    dp.errors.register(on_error)
    return dp

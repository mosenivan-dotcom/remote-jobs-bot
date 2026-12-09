"""Dispatcher middlewares."""

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.bot import texts
from app.core.limits import RateLimiter


class RateLimitMiddleware(BaseMiddleware):
    """Drop updates of a user who exceeds the per-user rate limit (asks core.limits)."""

    def __init__(self, limiter: RateLimiter) -> None:
        self._limiter = limiter

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        message = event.message if isinstance(event, CallbackQuery) else event
        chat = getattr(message, "chat", None)
        if chat is not None and chat.type != "private":
            return None  # the bot works in private chats only; do not count these
        user = getattr(event, "from_user", None)
        if user is None or await self._limiter.allow(str(user.id)):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(texts.TOO_MANY_REQUESTS, show_alert=True)
        elif isinstance(event, Message):
            await event.answer(texts.TOO_MANY_REQUESTS)
        return None

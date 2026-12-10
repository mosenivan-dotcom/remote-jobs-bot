"""/search, vacancy cards, 👍 / 👎 and "Ещё 5"."""

import uuid

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, LinkPreviewOptions, Message

from app.bot import keyboards, texts
from app.bot.keyboards import DigestCb, VacancyCb
from app.core.search import NoProfileError, SearchBusyError, SearchLimitError, SearchService

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


async def run_search(user_id: int, search: SearchService, bot: Bot, *, first: bool) -> None:
    """Show a "searching" status, then up to 5 cards and the actions under them."""
    status = await bot.send_message(user_id, texts.SEARCHING)
    try:
        digest = await search.search(user_id)
    except NoProfileError:
        await status.edit_text(texts.SEARCH_NO_PROFILE)
        return
    except SearchLimitError:
        await status.edit_text(texts.SEARCH_LIMIT)
        return
    except SearchBusyError:
        await status.edit_text(texts.SEARCH_BUSY)
        return
    await status.delete()
    for card in digest.cards:
        await bot.send_message(
            user_id,
            texts.vacancy_card(card),
            reply_markup=keyboards.vacancy(card.url, card.vacancy_id),
            link_preview_options=NO_PREVIEW,
        )
    await bot.send_message(
        user_id,
        texts.digest_footer(len(digest.cards), digest.has_more, first),
        reply_markup=keyboards.digest_actions(digest.has_more),
    )


async def cmd_search(message: Message, search: SearchService, bot: Bot) -> None:
    await run_search(message.from_user.id, search, bot, first=True)  # type: ignore[union-attr]


async def on_more(callback: CallbackQuery, search: SearchService, bot: Bot) -> None:
    await callback.answer()
    await run_search(callback.from_user.id, search, bot, first=False)


async def on_subscribe(callback: CallbackQuery) -> None:
    await callback.answer(texts.SUBSCRIBE_SOON, show_alert=True)


def _card_url(markup: InlineKeyboardMarkup | None) -> str | None:
    if markup is None:
        return None
    for row in markup.inline_keyboard:
        for button in row:
            if button.url:
                return button.url
    return None


async def on_feedback(
    callback: CallbackQuery, callback_data: VacancyCb, search: SearchService
) -> None:
    try:
        vacancy_id = uuid.UUID(hex=callback_data.vid)
    except ValueError:
        await callback.answer(texts.SESSION_EXPIRED)
        return
    value = 1 if callback_data.action == "like" else -1
    stored = await search.feedback(callback.from_user.id, vacancy_id, value)
    if not stored:
        await callback.answer(texts.SESSION_EXPIRED)
        return
    await callback.answer(texts.FEEDBACK_LIKE if value == 1 else texts.FEEDBACK_DISLIKE)
    message = callback.message
    url = _card_url(message.reply_markup) if isinstance(message, Message) else None
    if isinstance(message, Message) and url is not None:
        await message.edit_reply_markup(
            reply_markup=keyboards.vacancy(url, vacancy_id, chosen=callback_data.action)
        )


def create_router() -> Router:
    """Build a fresh router (aiogram routers attach to one dispatcher only)."""
    router = Router(name="search")
    router.message.register(cmd_search, Command("search"))
    router.callback_query.register(on_more, DigestCb.filter(F.action == "more"))
    router.callback_query.register(on_subscribe, DigestCb.filter(F.action == "subscribe"))
    router.callback_query.register(on_feedback, VacancyCb.filter(F.action.in_({"like", "dislike"})))
    return router

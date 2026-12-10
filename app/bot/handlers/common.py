"""/privacy, /delete_me, /help, /search and the fallback for anything else."""

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot import keyboards, texts
from app.bot.handlers.onboarding import parse_resume_message
from app.bot.handlers.profile import keyboard_for_state, send
from app.bot.keyboards import DeleteCb
from app.core.service import ProfileService, looks_like_resume


async def cmd_privacy(message: Message, service: ProfileService, policy_url: str | None) -> None:
    data = await service.stored_data(message.from_user.id)  # type: ignore[union-attr]
    markup = (
        InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=texts.BTN_POLICY_FULL, url=policy_url)]]
        )
        if policy_url
        else None
    )
    await message.answer(texts.stored_data(data), reply_markup=markup)


async def cmd_delete_me(message: Message) -> None:
    await message.answer(texts.DELETE_CONFIRM, reply_markup=keyboards.delete_confirm())


async def on_delete_yes(
    callback: CallbackQuery, state: FSMContext, service: ProfileService
) -> None:
    deleted = await service.delete_user(callback.from_user.id)
    await state.clear()  # the FSM may hold a draft profile in Redis
    await send(callback, texts.DELETED if deleted else texts.NOTHING_TO_DELETE)


async def on_delete_no(callback: CallbackQuery) -> None:
    await send(callback, texts.DELETE_CANCELLED)


async def cmd_help(message: Message) -> None:
    await message.answer(texts.HELP)


async def cmd_search(message: Message) -> None:
    await message.answer(texts.SEARCH_SOON)


async def on_unknown_message(
    message: Message, state: FSMContext, service: ProfileService, bot: Bot
) -> None:
    """Anything no scenario handled: a pasted resume, text instead of a button, or noise."""
    text = message.text
    if text is None or text.startswith("/"):
        await message.answer(texts.UNKNOWN)
        return
    if looks_like_resume(text):
        # A resume can be pasted as text at any point, just like a file can be sent,
        # but only after consent: personal data is not processed without it.
        if not await service.has_consent(message.from_user.id):  # type: ignore[union-attr]
            await message.answer(texts.CONSENT_REQUIRED)
            return
        await parse_resume_message(message, state, service, bot, data=None, text=text)
        return
    markup = await keyboard_for_state(state)
    if markup is not None:
        await message.answer(texts.USE_BUTTONS, reply_markup=markup)
    else:
        await message.answer(texts.UNKNOWN)


async def on_unknown_callback(callback: CallbackQuery) -> None:
    await send(callback, texts.SESSION_EXPIRED)


def create_router() -> Router:
    """Build a fresh router (aiogram routers attach to one dispatcher only)."""
    router = Router(name="common")
    router.message.register(cmd_privacy, Command("privacy"))
    router.message.register(cmd_delete_me, Command("delete_me"))
    router.callback_query.register(on_delete_yes, DeleteCb.filter(F.action == "yes"))
    router.callback_query.register(on_delete_no, DeleteCb.filter(F.action == "no"))
    router.message.register(cmd_help, Command("help"))
    router.message.register(cmd_search, Command("search"))
    return router


def create_fallback_router() -> Router:
    """Catch-all handlers; must be included last."""
    fallback_router = Router(name="fallback")
    fallback_router.message.register(on_unknown_message)
    fallback_router.callback_query.register(on_unknown_callback)
    return fallback_router

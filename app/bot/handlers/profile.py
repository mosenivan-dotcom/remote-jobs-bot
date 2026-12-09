"""Profile confirmation, clarifying questions, manual edits and /profile."""

from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot import keyboards, texts
from app.bot.keyboards import AnswerCb, ChoiceCb, FieldCb, ProfileCb
from app.bot.states import (
    DATA_AFTER_EDIT,
    DATA_EDIT_FIELD,
    DATA_PROFILE,
    DATA_QUESTIONS,
    Onboarding,
)
from app.core.clarify import QuestionKey, apply_answer, pending_questions
from app.core.profile_edit import CHOICE_FIELDS, LIST_FIELDS, EditableField, EditError
from app.core.profile_edit import apply_choice as edit_choice
from app.core.profile_edit import apply_text as edit_text
from app.core.service import ProfileService
from app.llm.schemas import Profile

AFTER_CONFIRM = "confirm"
AFTER_PROFILE = "profile"


async def send(
    event: Message | CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None
) -> None:
    """Send a message to the user's private chat from a message or a button press."""
    if isinstance(event, CallbackQuery):
        await event.answer()
        if event.bot is None:  # pragma: no cover - always set by the dispatcher
            return
        await event.bot.send_message(event.from_user.id, text, reply_markup=markup)
    else:
        await event.answer(text, reply_markup=markup)


async def draft(state: FSMContext) -> Profile | None:
    data: dict[str, Any] = await state.get_data()
    raw = data.get(DATA_PROFILE)
    return Profile.model_validate(raw) if raw is not None else None


async def show_confirmation(
    event: Message | CallbackQuery, state: FSMContext, profile: Profile
) -> None:
    """Step after parsing: "Понял так: …" with [Верно] [Исправить]."""
    await state.set_state(Onboarding.confirm)
    await state.update_data(
        {DATA_PROFILE: profile.model_dump(mode="json"), DATA_AFTER_EDIT: AFTER_CONFIRM}
    )
    await send(event, texts.understood(profile), keyboards.confirm_profile())


async def ask_next_question_or_finish(
    event: Message | CallbackQuery, state: FSMContext, service: ProfileService, profile: Profile
) -> None:
    data = await state.get_data()
    questions: list[str] = data.get(DATA_QUESTIONS, [])
    if questions:
        key = QuestionKey(questions[0])
        await state.set_state(Onboarding.clarify)
        await send(event, texts.QUESTIONS[key], keyboards.question(key))
        return
    await service.confirm(event.from_user.id, profile)  # type: ignore[union-attr]
    await state.clear()
    await send(event, texts.PROFILE_READY)


async def start_clarify(
    event: Message | CallbackQuery, state: FSMContext, service: ProfileService, profile: Profile
) -> None:
    await state.update_data(
        {
            DATA_PROFILE: profile.model_dump(mode="json"),
            DATA_QUESTIONS: [key.value for key in pending_questions(profile)],
        }
    )
    await ask_next_question_or_finish(event, state, service, profile)


async def show_edit_menu(
    event: Message | CallbackQuery, state: FSMContext, profile: Profile
) -> None:
    await state.set_state(Onboarding.edit_field)
    await state.update_data({DATA_PROFILE: profile.model_dump(mode="json")})
    await send(
        event, f"{texts.format_profile(profile)}\n\n{texts.CHOOSE_FIELD}", keyboards.edit_fields()
    )


async def on_right(callback: CallbackQuery, state: FSMContext, service: ProfileService) -> None:
    profile = await draft(state)
    if profile is None:
        await send(callback, texts.SESSION_EXPIRED)
        return
    await start_clarify(callback, state, service, profile)


async def on_fix(callback: CallbackQuery, state: FSMContext) -> None:
    profile = await draft(state)
    if profile is None:
        await send(callback, texts.SESSION_EXPIRED)
        return
    await state.update_data({DATA_AFTER_EDIT: AFTER_CONFIRM})
    await show_edit_menu(callback, state, profile)


async def on_answer(
    callback: CallbackQuery, callback_data: AnswerCb, state: FSMContext, service: ProfileService
) -> None:
    profile = await draft(state)
    data = await state.get_data()
    questions: list[str] = data.get(DATA_QUESTIONS, [])
    if profile is None or not questions or questions[0] != callback_data.key.value:
        await send(callback, texts.SESSION_EXPIRED)
        return
    try:
        profile = apply_answer(profile, callback_data.key, callback_data.value)
    except ValueError:
        await send(callback, texts.SESSION_EXPIRED)
        return
    await state.update_data(
        {DATA_PROFILE: profile.model_dump(mode="json"), DATA_QUESTIONS: questions[1:]}
    )
    await ask_next_question_or_finish(callback, state, service, profile)


async def on_field(callback: CallbackQuery, callback_data: FieldCb, state: FSMContext) -> None:
    field = callback_data.field
    await state.update_data({DATA_EDIT_FIELD: field.value})
    await state.set_state(Onboarding.edit_value)
    if field in CHOICE_FIELDS:
        await send(callback, texts.CHOOSE_VALUE, keyboards.field_choices(field))
    elif field in LIST_FIELDS:
        await send(callback, texts.ENTER_LIST)
    elif field is EditableField.TIMEZONE:
        await send(callback, texts.ENTER_TIMEZONE)
    else:
        await send(callback, texts.ENTER_VALUE)


async def _apply_edit(
    event: Message | CallbackQuery, state: FSMContext, value: str, choice: bool
) -> None:
    profile = await draft(state)
    data = await state.get_data()
    field_name = data.get(DATA_EDIT_FIELD)
    if profile is None or field_name is None:
        await send(event, texts.SESSION_EXPIRED)
        return
    field = EditableField(field_name)
    try:
        profile = edit_choice(profile, field, value) if choice else edit_text(profile, field, value)
    except EditError:
        await send(event, texts.EDIT_FAILED)
        return
    await show_edit_menu(event, state, profile)


async def on_edit_text(message: Message, state: FSMContext) -> None:
    await _apply_edit(message, state, message.text or "", choice=False)


async def on_edit_choice(
    callback: CallbackQuery, callback_data: ChoiceCb, state: FSMContext
) -> None:
    data = await state.get_data()
    if data.get(DATA_EDIT_FIELD) != callback_data.field.value:
        await send(callback, texts.SESSION_EXPIRED)
        return
    await _apply_edit(callback, state, callback_data.value, choice=True)


async def on_done(callback: CallbackQuery, state: FSMContext, service: ProfileService) -> None:
    profile = await draft(state)
    data = await state.get_data()
    if profile is None:
        await send(callback, texts.SESSION_EXPIRED)
        return
    if data.get(DATA_AFTER_EDIT) == AFTER_PROFILE:
        await service.confirm(callback.from_user.id, profile)
        await state.clear()
        await send(callback, texts.PROFILE_SAVED)
        return
    await start_clarify(callback, state, service, profile)


async def cmd_profile(message: Message, state: FSMContext, service: ProfileService) -> None:
    await state.clear()
    stored = await service.get_profile(message.from_user.id)  # type: ignore[union-attr]
    if stored is None:
        await message.answer(texts.NO_PROFILE)
        return
    await message.answer(texts.my_profile(stored.profile), reply_markup=keyboards.profile_actions())


async def on_edit(callback: CallbackQuery, state: FSMContext, service: ProfileService) -> None:
    stored = await service.get_profile(callback.from_user.id)
    if stored is None:
        await send(callback, texts.NO_PROFILE)
        return
    # A stale "Изменить" button must not mix the saved profile into another scenario.
    await state.clear()
    await state.update_data({DATA_AFTER_EDIT: AFTER_PROFILE})
    await show_edit_menu(callback, state, stored.profile)


def create_router() -> Router:
    """Build a fresh router (aiogram routers attach to one dispatcher only)."""
    router = Router(name="profile")
    router.callback_query.register(
        on_right, ProfileCb.filter(F.action == "right"), StateFilter(Onboarding.confirm)
    )
    router.callback_query.register(
        on_fix, ProfileCb.filter(F.action == "fix"), StateFilter(Onboarding.confirm)
    )
    router.callback_query.register(on_answer, AnswerCb.filter(), StateFilter(Onboarding.clarify))
    router.callback_query.register(on_field, FieldCb.filter(), StateFilter(Onboarding.edit_field))
    router.message.register(
        on_edit_text, StateFilter(Onboarding.edit_value), F.text, ~F.text.startswith("/")
    )
    router.callback_query.register(
        on_edit_choice, ChoiceCb.filter(), StateFilter(Onboarding.edit_value)
    )
    router.callback_query.register(
        on_done,
        ProfileCb.filter(F.action == "done"),
        StateFilter(Onboarding.edit_field, Onboarding.edit_value),
    )
    router.message.register(cmd_profile, Command("profile"))
    router.callback_query.register(on_edit, ProfileCb.filter(F.action == "edit"))
    return router

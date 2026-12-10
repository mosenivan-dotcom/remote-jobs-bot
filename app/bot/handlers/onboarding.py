"""/start, consent, resume upload (file or text), the "no resume" form and /resume."""

import io
import logging

from aiogram import Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import keyboards, texts
from app.bot.handlers.profile import send, show_confirmation
from app.bot.keyboards import ConsentCb, FormCb, ProfileCb, ResumeCb
from app.bot.states import DATA_FORM, Onboarding
from app.core.clarify import ANY, QUESTIONS, QuestionKey
from app.core.profile_edit import split_list
from app.core.service import (
    ConsentRequiredError,
    ParseLimitError,
    ProfileService,
    looks_like_resume,
)
from app.llm.client import LLMError
from app.llm.schemas import Profile
from app.resume.extract import ResumeError, ResumeErrorCode

logger = logging.getLogger(__name__)


async def ask_resume(event: Message | CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(Onboarding.waiting_resume)
    await send(event, texts.ASK_RESUME, keyboards.no_resume())


async def cmd_start(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    service: ProfileService,
    policy_url: str | None,
) -> None:
    await state.clear()
    # Deep-link payload (t.me/bot?start=<source>) is the acquisition source.
    utm = (command.args or "")[:64] or None
    user_state = await service.start(message.from_user.id, utm_source=utm)  # type: ignore[union-attr]
    if not user_state.has_consent:
        await message.answer(texts.WELCOME, reply_markup=keyboards.consent(policy_url))
    elif user_state.has_profile:
        await message.answer(texts.WELCOME_BACK)
    else:
        await ask_resume(message, state)


async def on_agree(callback: CallbackQuery, state: FSMContext, service: ProfileService) -> None:
    await service.give_consent(callback.from_user.id)
    await send(callback, texts.CONSENT_THANKS)
    await ask_resume(callback, state)


async def on_policy(callback: CallbackQuery) -> None:
    await send(callback, texts.POLICY_SUMMARY)


async def cmd_resume(message: Message, state: FSMContext, service: ProfileService) -> None:
    if not await service.has_consent(message.from_user.id):  # type: ignore[union-attr]
        await message.answer(texts.CONSENT_REQUIRED)
        return
    await ask_resume(message, state)


async def on_new_resume(callback: CallbackQuery, state: FSMContext) -> None:
    await ask_resume(callback, state)


async def parse_resume_message(
    message: Message,
    state: FSMContext,
    service: ProfileService,
    bot: Bot,
    *,
    data: bytes | None,
    text: str | None,
) -> None:
    user_id = message.from_user.id  # type: ignore[union-attr]
    # One parse at a time: further texts or files wait until this one ends.
    await state.set_state(Onboarding.parsing)
    status = await message.answer(texts.PARSING)
    await bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    try:
        if data is not None:
            profile = await service.resume_from_file(user_id, data)
        else:
            profile = await service.resume_from_text(user_id, text or "")
    except ConsentRequiredError:
        await state.clear()
        await status.edit_text(texts.CONSENT_REQUIRED)
        return
    except ParseLimitError:
        await state.clear()
        await status.edit_text(texts.PARSE_LIMIT)
        return
    except ResumeError as exc:
        await state.set_state(Onboarding.waiting_resume)
        await status.edit_text(texts.RESUME_ERRORS[exc.code], reply_markup=keyboards.no_resume())
        return
    except LLMError:
        await state.set_state(Onboarding.waiting_resume)
        await status.edit_text(texts.LLM_FAILED, reply_markup=keyboards.no_resume())
        return
    except BaseException:
        await state.set_state(Onboarding.waiting_resume)
        raise
    await status.delete()
    await show_confirmation(message, state, profile)


async def on_document(
    message: Message, state: FSMContext, service: ProfileService, bot: Bot, resume_max_bytes: int
) -> None:
    """A file is a resume in any state, as long as consent is given."""
    document = message.document
    if document is None:  # pragma: no cover - guaranteed by the filter
        return
    if not await service.has_consent(message.from_user.id):  # type: ignore[union-attr]
        await message.answer(texts.CONSENT_REQUIRED)
        return
    if await state.get_state() == Onboarding.parsing.state:
        await message.answer(texts.ALREADY_PARSING)
        return
    if document.file_size is not None and document.file_size > resume_max_bytes:
        await message.answer(texts.RESUME_ERRORS[ResumeErrorCode.TOO_LARGE])
        return
    buffer = io.BytesIO()
    await bot.download(document, destination=buffer)
    await parse_resume_message(message, state, service, bot, data=buffer.getvalue(), text=None)


async def on_resume_text(
    message: Message, state: FSMContext, service: ProfileService, bot: Bot
) -> None:
    await parse_resume_message(message, state, service, bot, data=None, text=message.text)


async def on_text_while_parsing(message: Message) -> None:
    await message.answer(texts.ALREADY_PARSING)


# --- "no resume" form -----------------------------------------------------------


async def on_no_resume(callback: CallbackQuery, state: FSMContext, service: ProfileService) -> None:
    if not await service.has_consent(callback.from_user.id):
        await send(callback, texts.CONSENT_REQUIRED)
        return
    await state.clear()
    await state.set_state(Onboarding.form_role)
    await send(callback, texts.FORM_ROLE)


async def on_form_role(message: Message, state: FSMContext) -> None:
    if looks_like_resume(message.text or ""):
        raise SkipHandler  # a pasted resume instead of a job title: parse it as a resume
    role = " ".join((message.text or "").split())[:80]
    if not role or role.startswith("/"):
        await message.answer(texts.FORM_ROLE_EMPTY)
        return
    await state.update_data({DATA_FORM: {"role": role}})
    await state.set_state(Onboarding.form_experience)
    await message.answer(texts.FORM_EXPERIENCE, reply_markup=keyboards.form_experience())


async def on_form_experience(
    callback: CallbackQuery, callback_data: FormCb, state: FSMContext
) -> None:
    if callback_data.value not in texts.FORM_EXPERIENCE_OPTIONS:
        await send(callback, texts.SESSION_EXPIRED)
        return
    form = (await state.get_data()).get(DATA_FORM, {})
    await state.update_data({DATA_FORM: {**form, "experience": float(callback_data.value)}})
    await state.set_state(Onboarding.form_skills)
    await send(callback, texts.FORM_SKILLS)


async def on_form_skills(message: Message, state: FSMContext) -> None:
    form = (await state.get_data()).get(DATA_FORM, {})
    await state.update_data({DATA_FORM: {**form, "skills": split_list(message.text or "")}})
    await state.set_state(Onboarding.form_salary)
    await message.answer(texts.FORM_SALARY, reply_markup=keyboards.form_salary())


async def on_form_salary(
    callback: CallbackQuery, callback_data: FormCb, state: FSMContext, service: ProfileService
) -> None:
    form = (await state.get_data()).get(DATA_FORM, {})
    valid = callback_data.value in QUESTIONS[QuestionKey.SALARY_MIN].options
    if not valid or "role" not in form or "experience" not in form:
        await send(callback, texts.SESSION_EXPIRED)
        return
    salary = 0 if callback_data.value == ANY else int(callback_data.value)
    try:
        profile: Profile = await service.profile_from_form(
            callback.from_user.id,
            role=form["role"],
            experience_years=form["experience"],
            skills=form.get("skills", []),
            salary_min=salary,
        )
    except ConsentRequiredError:
        await send(callback, texts.CONSENT_REQUIRED)
        return
    await show_confirmation(callback, state, profile)


def create_router() -> Router:
    """Build a fresh router (aiogram routers attach to one dispatcher only)."""
    router = Router(name="onboarding")
    router.message.register(cmd_start, CommandStart())
    router.callback_query.register(on_agree, ConsentCb.filter(F.action == "agree"))
    router.callback_query.register(on_policy, ConsentCb.filter(F.action == "policy"))
    router.message.register(cmd_resume, Command("resume"))
    router.callback_query.register(on_new_resume, ProfileCb.filter(F.action == "new_resume"))
    router.message.register(on_document, F.document)
    router.message.register(
        on_text_while_parsing, StateFilter(Onboarding.parsing), F.text, ~F.text.startswith("/")
    )
    router.message.register(
        on_resume_text, StateFilter(Onboarding.waiting_resume), F.text, ~F.text.startswith("/")
    )
    router.callback_query.register(on_no_resume, ResumeCb.filter(F.action == "none"))
    router.message.register(
        on_form_role, StateFilter(Onboarding.form_role), F.text, ~F.text.startswith("/")
    )
    router.callback_query.register(
        on_form_experience,
        FormCb.filter(F.step == "experience"),
        StateFilter(Onboarding.form_experience),
    )
    router.message.register(
        on_form_skills, StateFilter(Onboarding.form_skills), F.text, ~F.text.startswith("/")
    )
    router.callback_query.register(
        on_form_salary, FormCb.filter(F.step == "salary"), StateFilter(Onboarding.form_salary)
    )
    return router

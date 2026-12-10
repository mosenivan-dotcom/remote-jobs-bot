"""Bot scenarios end to end: dispatcher + real ProfileService + database, fake LLM and Telegram."""

import json

import pytest
from aiogram.fsm.storage.base import StorageKey
from aiogram.methods import AnswerCallbackQuery, DeleteMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import texts
from app.bot.states import Onboarding
from app.core.clarify import QuestionKey
from app.core.profile_edit import EditableField
from app.core.search import SearchService, SearchSettings
from app.core.service import ProfileService, make_metrics_sink
from app.db.models import Profile, User
from app.llm.client import LLMClient
from app.llm.providers.fake import FakeProvider
from app.resume.extract import ResumeErrorCode
from tests.integration.bot_harness import USER_ID, BotHarness
from tests.unit.test_resume import make_pdf

RESUME = "Главный бухгалтер, опыт 8 лет. Веду 1С, НДС, УСН, отчётность в ФНС и банки. " * 3
PARSED = json.dumps(
    {
        "roles": ["Главный бухгалтер"],
        "skills": ["1С", "НДС"],
        "experience_years": 8,
        "level": "senior",
    },
    ensure_ascii=False,
)


def make_harness(
    session_factory: async_sessionmaker[AsyncSession],
    responses: list[str] | None = None,
    **kwargs: object,
) -> tuple[BotHarness, FakeProvider]:
    provider = FakeProvider(responses if responses is not None else [PARSED])
    llm = LLMClient(provider, "m", metrics=make_metrics_sink(session_factory))
    service = ProfileService(session_factory, llm, policy_version="v1", resume_max_bytes=10_000)
    rank_llm = LLMClient(FakeProvider(default='{"items": []}'), "rank-model")
    search = SearchService(
        session_factory, rank_llm, SearchSettings(threshold=0.8), policy_version="v1"
    )
    return BotHarness(service, search, **kwargs), provider  # type: ignore[arg-type]


async def onboard(harness: BotHarness) -> None:
    await harness.send_text("/start")
    await harness.press(harness.buttons()[texts.BTN_AGREE])
    harness.replies()


async def stored_profile(session_factory: async_sessionmaker[AsyncSession]) -> Profile | None:
    async with session_factory() as session:
        return (await session.execute(select(Profile))).scalar_one_or_none()


async def fsm_state(harness: BotHarness) -> str | None:
    key = StorageKey(bot_id=42, chat_id=USER_ID, user_id=USER_ID)
    return await harness.storage.get_state(key)


async def test_start_requires_consent(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, provider = make_harness(session_factory)
    await harness.send_text("/start")
    assert harness.replies() == [texts.WELCOME]
    assert set(harness.buttons()) == {texts.BTN_AGREE, texts.BTN_POLICY}

    await harness.send_document(make_pdf("x" * 200))
    assert harness.replies() == [texts.CONSENT_REQUIRED]
    await harness.press("consent:policy")
    assert harness.replies() == [texts.POLICY_SUMMARY]
    assert provider.calls == []


async def test_policy_url_becomes_link(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory, policy_url="https://example.com/privacy")
    await harness.send_text("/start")
    assert harness.buttons()[texts.BTN_POLICY] == "https://example.com/privacy"


async def test_text_resume_to_ready_profile(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory)
    await harness.send_text("/start")
    harness.replies()
    await harness.press(harness.buttons()[texts.BTN_AGREE])
    assert harness.replies() == [texts.CONSENT_THANKS, texts.ASK_RESUME]

    await harness.send_text(RESUME)
    requests = harness.new_requests()
    assert any(isinstance(r, DeleteMessage) for r in requests)  # "Разбираю резюме…" removed
    sent = [r.text for r in requests if hasattr(r, "text") and isinstance(r.text, str)]
    assert sent[0] == texts.PARSING
    assert sent[-1].startswith(texts.UNDERSTOOD) and "Главный бухгалтер" in sent[-1]
    assert len(provider.calls) == 1

    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.SALARY_MIN]]
    await harness.press(harness.buttons()["от 150 000 ₽"])
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.EMPLOYMENT_FORM]]
    await harness.press(harness.buttons()[texts.CHOICE_LABELS["contractor"]])
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.TIMEZONE]]
    await harness.press(harness.buttons()["МСК"])
    # The first digest follows right away; the test database has no vacancies.
    assert harness.replies() == [texts.PROFILE_READY, texts.SEARCHING, texts.NO_VACANCIES]

    row = await stored_profile(session_factory)
    assert row is not None and row.confirmed_at is not None
    assert row.data["salary_min"] == 150000
    assert row.data["employment_form"] == "contractor"
    assert row.data["timezone"] == "UTC+3"
    assert await fsm_state(harness) is None


async def test_fix_before_confirming(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    harness.replies()

    await harness.press(harness.buttons()[texts.BTN_FIX])
    assert harness.replies()[-1].endswith(texts.CHOOSE_FIELD)
    await harness.press(harness.buttons()[texts.FIELD_NAMES[EditableField.SKILLS]])
    assert harness.replies() == [texts.ENTER_LIST]
    await harness.send_text("Excel, 1С, налоговый учёт")
    assert "налоговый учёт" in harness.replies()[0]

    await harness.press(harness.buttons()[texts.FIELD_NAMES[EditableField.EXPERIENCE_YEARS]])
    harness.replies()
    await harness.send_text("много")
    assert harness.replies() == [texts.EDIT_FAILED]
    await harness.send_text("10")
    assert "10 лет" in harness.replies()[0]

    await harness.press(harness.buttons()[texts.FIELD_NAMES[EditableField.LEVEL]])
    assert harness.replies() == [texts.CHOOSE_VALUE]
    await harness.press(harness.buttons()[texts.CHOICE_LABELS["lead"]])
    harness.replies()

    await harness.press(harness.buttons()[texts.BTN_DONE])
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.SALARY_MIN]]
    row = await stored_profile(session_factory)
    assert row is not None and row.confirmed_at is None  # confirmed only after questions


async def test_pdf_resume(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    await harness.send_document(make_pdf("Accountant with 8 years of experience. " * 5))
    assert harness.replies()[-1].startswith(texts.UNDERSTOOD)
    assert "Accountant" in provider.calls[0][1]["content"]


async def test_bad_files(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    await harness.send_document(b"x", size=50_000)
    assert harness.replies() == [texts.FILE_TOO_LARGE]
    await harness.send_document(b"MZ not a resume", name="cv.exe")
    assert harness.replies()[-1] == texts.RESUME_ERRORS[ResumeErrorCode.UNSUPPORTED]
    await harness.send_text("Бухгалтер")
    assert harness.replies()[-1] == texts.RESUME_ERRORS[ResumeErrorCode.TOO_SHORT]
    assert provider.calls == []


async def test_llm_failure_is_explained(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory, ["broken", "broken"])
    await onboard(harness)
    await harness.send_text(RESUME)
    assert harness.replies()[-1] == texts.LLM_FAILED
    assert texts.BTN_NO_RESUME in harness.buttons()


async def test_form_without_resume(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    await harness.press(harness.buttons()[texts.BTN_NO_RESUME])
    assert harness.replies() == [texts.FORM_ROLE]
    await harness.send_text("Менеджер по продажам")
    assert harness.replies() == [texts.FORM_EXPERIENCE]
    await harness.press(harness.buttons()[texts.FORM_EXPERIENCE_OPTIONS["3"]])
    assert harness.replies() == [texts.FORM_SKILLS]
    await harness.send_text("холодные звонки, CRM, переговоры")
    assert harness.replies() == [texts.FORM_SALARY]
    await harness.press(harness.buttons()["от 100 000 ₽"])
    summary = harness.replies()[-1]
    assert summary.startswith(texts.UNDERSTOOD)
    assert "Менеджер по продажам" in summary and "Middle" in summary
    assert provider.calls == []


async def test_profile_command_and_edit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text("/profile")
    assert harness.replies() == [texts.NO_PROFILE]

    await harness.send_text("/resume")
    await harness.send_text(RESUME)
    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    for label in ("Не важно", texts.CHOICE_LABELS["any"], texts.TIMEZONE_LABELS["any"]):
        await harness.press(harness.buttons()[label])
    harness.replies()
    version = (await stored_profile(session_factory)).version  # type: ignore[union-attr]

    await harness.send_text("/profile")
    assert harness.replies()[0].startswith("<b>Ваш профиль</b>")
    await harness.press(harness.buttons()[texts.BTN_EDIT])
    await harness.press(harness.buttons()[texts.FIELD_NAMES[EditableField.TIMEZONE]])
    await harness.send_text("МСК+4")
    await harness.press(harness.buttons()[texts.BTN_DONE])
    assert harness.replies()[-1] == texts.PROFILE_SAVED

    row = await stored_profile(session_factory)
    assert row is not None and row.data["timezone"] == "UTC+7" and row.version == version + 1


async def test_commands_work_inside_scenarios(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    assert await fsm_state(harness) == Onboarding.waiting_resume.state
    await harness.send_text("/help")
    assert harness.replies() == [texts.HELP]
    await harness.send_text("/search")
    assert harness.replies() == [texts.SEARCHING, texts.SEARCH_NO_PROFILE]
    assert provider.calls == []


async def test_delete_me(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    harness.replies()
    assert await fsm_state(harness) == Onboarding.confirm.state

    await harness.send_text("/delete_me")
    assert harness.replies() == [texts.DELETE_CONFIRM]
    await harness.press(harness.buttons()[texts.BTN_DELETE_NO])
    assert harness.replies() == [texts.DELETE_CANCELLED]

    await harness.send_text("/delete_me")
    await harness.press(harness.buttons()[texts.BTN_DELETE_YES])
    assert harness.replies()[-1] == texts.DELETED
    assert await fsm_state(harness) is None
    async with session_factory() as session:
        assert (await session.execute(select(func.count()).select_from(User))).scalar_one() == 0

    await harness.send_text("/privacy")
    assert "ничего не хранится" in harness.replies()[0]


async def test_privacy_lists_stored_data(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    await harness.send_text("/privacy")
    reply = harness.replies()[-1]
    assert "версия политики v1" in reply and "резюме (текст без контактов): 1" in reply


async def test_rate_limit(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory, rate_limit=2)
    await harness.send_text("/help")
    await harness.send_text("/help")
    await harness.send_text("/help")
    assert harness.replies() == [texts.HELP, texts.HELP, texts.TOO_MANY_REQUESTS]
    await harness.press("delete:no")
    assert any(
        isinstance(r, AnswerCallbackQuery) and r.text == texts.TOO_MANY_REQUESTS
        for r in harness.new_requests()
    )


async def test_group_chats_are_ignored(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory)
    await harness.send_text("/start", chat_type="group")
    assert harness.replies() == []


async def test_stale_button(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory)
    await harness.press("answer:salary_min:150000")
    assert harness.replies() == [texts.SESSION_EXPIRED]


@pytest.mark.parametrize("text", ["привет", "что умеешь?"])
async def test_unknown_message(
    session_factory: async_sessionmaker[AsyncSession], text: str
) -> None:
    harness, _ = make_harness(session_factory)
    await harness.send_text(text)
    assert harness.replies() == [texts.UNKNOWN]


async def test_second_resume_while_parsing_is_refused(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    key = StorageKey(bot_id=42, chat_id=USER_ID, user_id=USER_ID)
    await harness.storage.set_state(key, Onboarding.parsing)
    await harness.send_text(RESUME)
    assert harness.replies() == [texts.ALREADY_PARSING]
    await harness.send_document(make_pdf("Accountant with 8 years of experience. " * 5))
    assert harness.replies() == [texts.ALREADY_PARSING]
    assert provider.calls == []


async def test_failed_parse_returns_to_waiting(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory, ["broken", "broken", PARSED])
    await onboard(harness)
    await harness.send_text(RESUME)
    assert harness.replies()[-1] == texts.LLM_FAILED
    assert await fsm_state(harness) == Onboarding.waiting_resume.state
    await harness.send_text(RESUME)
    assert harness.replies()[-1].startswith(texts.UNDERSTOOD)


async def test_stale_edit_button_resets_scenario(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    for label in ("Не важно", texts.CHOICE_LABELS["any"], texts.TIMEZONE_LABELS["any"]):
        await harness.press(harness.buttons()[label])
    await harness.send_text("/resume")
    await harness.send_text(RESUME)  # a new draft is waiting for confirmation
    await harness.press("profile:edit")  # old button from /profile
    await harness.press(harness.buttons()[texts.BTN_DONE])
    assert harness.replies()[-1] == texts.PROFILE_SAVED
    assert await fsm_state(harness) is None


async def test_group_callbacks_are_not_counted(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory, rate_limit=1)
    await harness.send_text("/help", chat_type="group")
    await harness.send_text("/help", chat_type="group")
    await harness.send_text("/help")
    assert harness.replies() == [texts.HELP]


async def finish_onboarding(harness: BotHarness) -> None:
    await onboard(harness)
    await harness.send_text(RESUME)
    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    for label in ("Не важно", texts.CHOICE_LABELS["any"], texts.TIMEZONE_LABELS["any"]):
        await harness.press(harness.buttons()[label])
    harness.replies()


async def test_resume_text_after_profile_is_ready(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory, [PARSED, PARSED])
    await finish_onboarding(harness)
    await harness.send_text(RESUME)
    assert harness.replies()[-1].startswith(texts.UNDERSTOOD)
    assert len(provider.calls) == 2


async def test_resume_text_instead_of_buttons(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory, [PARSED, PARSED])
    await onboard(harness)
    await harness.send_text(RESUME)
    harness.replies()
    await harness.send_text("ок")  # short text on the confirmation screen
    assert harness.replies() == [texts.USE_BUTTONS]
    assert set(harness.buttons()) == {texts.BTN_RIGHT, texts.BTN_FIX}
    await harness.send_text(RESUME)  # a whole resume is parsed again
    assert harness.replies()[-1].startswith(texts.UNDERSTOOD)
    assert len(provider.calls) == 2


async def test_resume_text_instead_of_form_role(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory)
    await onboard(harness)
    await harness.press(harness.buttons()[texts.BTN_NO_RESUME])
    await harness.send_text(RESUME)
    assert harness.replies()[-1].startswith(texts.UNDERSTOOD)
    assert len(provider.calls) == 1


async def test_clarifying_questions_answered_by_text(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    harness.replies()

    await harness.send_text("от 120 тыс")
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.EMPLOYMENT_FORM]]
    await harness.send_text("фриланс?")
    assert harness.replies() == [texts.USE_BUTTONS]
    await harness.send_text("ИП")
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.TIMEZONE]]
    await harness.send_text("где-нибудь")
    assert harness.replies() == [texts.TYPED_ANSWER_FAILED]
    await harness.send_text("МСК+2")
    assert harness.replies() == [texts.PROFILE_READY, texts.SEARCHING, texts.NO_VACANCIES]

    row = await stored_profile(session_factory)
    assert row is not None
    assert (row.data["salary_min"], row.data["employment_form"], row.data["timezone"]) == (
        120000,
        "contractor",
        "UTC+5",
    )


async def test_salary_any_by_text(session_factory: async_sessionmaker[AsyncSession]) -> None:
    harness, _ = make_harness(session_factory)
    await onboard(harness)
    await harness.send_text(RESUME)
    await harness.press(harness.buttons()[texts.BTN_RIGHT])
    harness.replies()
    await harness.send_text("Не важно")
    assert harness.replies() == [texts.QUESTIONS[QuestionKey.EMPLOYMENT_FORM]]


async def test_resume_text_without_consent_is_not_parsed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness, provider = make_harness(session_factory)
    await harness.send_text(RESUME)
    assert harness.replies() == [texts.CONSENT_REQUIRED]
    assert provider.calls == []

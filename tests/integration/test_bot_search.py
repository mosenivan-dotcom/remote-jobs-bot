"""Digest in the bot: /search cards, 👍 / 👎, "Ещё 5" (real database, fake LLM and Telegram)."""

from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import LinkPreviewOptions
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot import texts
from app.bot.keyboards import DigestCb, VacancyCb
from app.core.service import ProfileService
from app.db.models import UserVacancy
from app.llm.client import LLMClient
from app.llm.providers.fake import FakeProvider
from tests.integration.bot_harness import USER_ID, BotHarness
from tests.integration.test_search import PROFILE, RankProvider, add_vacancy, make_search, onboard


async def make_harness(
    session_factory: async_sessionmaker[AsyncSession], provider: RankProvider
) -> BotHarness:
    service = ProfileService(
        session_factory, LLMClient(FakeProvider(), "m"), policy_version="v1", resume_max_bytes=1
    )
    return BotHarness(service, make_search(session_factory, provider))


def cards(harness: BotHarness) -> list[SendMessage]:
    return [
        request
        for request in harness.new_requests()
        if isinstance(request, SendMessage) and request.text.startswith("<b>")
    ]


async def test_search_sends_cards_with_feedback_and_more(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory, PROFILE, tg_id=USER_ID)
    for index in range(7):
        await add_vacancy(
            session_factory,
            f"Python-разработчик {index}",
            company="Спикли & Co",
            salary_from=200_000,
            salary_to=250_000,
            currency="RUB",
            geo_restriction="только РФ",
        )
    harness = await make_harness(session_factory, RankProvider())

    await harness.send_text("/search")
    requests = harness.session.requests
    assert isinstance(requests[0], SendMessage) and requests[0].text == texts.SEARCHING
    sent = [r for r in requests if isinstance(r, SendMessage) and r.text.startswith("<b>")]
    assert len(sent) == 5
    first = sent[0]
    assert "Спикли &amp; Co" in first.text
    assert "200 000–250 000 ₽" in first.text
    assert "Ограничение: только РФ" in first.text
    assert "@ch" in first.text
    assert "<i>Подходит: Python-разработчик" in first.text
    preview = first.link_preview_options
    assert isinstance(preview, LinkPreviewOptions) and preview.is_disabled
    markup = first.reply_markup
    assert markup is not None and markup.inline_keyboard[0][0].text == texts.BTN_OPEN  # type: ignore[union-attr]
    like = markup.inline_keyboard[1][0].callback_data  # type: ignore[union-attr]
    assert like is not None and len(like.encode()) <= 64
    assert set(harness.buttons()) == {texts.BTN_MORE, texts.BTN_SUBSCRIBE, texts.BTN_EDIT_PROFILE}
    harness.new_requests()

    await harness.press(like)
    answers = [r for r in harness.new_requests() if isinstance(r, AnswerCallbackQuery)]
    assert answers and answers[0].text == texts.FEEDBACK_LIKE
    vacancy_id = VacancyCb.unpack(like).vid
    async with session_factory() as session:
        rows = (await session.execute(select(UserVacancy))).scalars().all()
        assert [row.feedback for row in rows if row.vacancy_id.hex == vacancy_id] == [1]

    await harness.press(DigestCb(action="more").pack())
    more = cards(harness)
    assert len(more) == 2
    shown = {r.text.split("\n", 1)[0] for r in sent} | {r.text.split("\n", 1)[0] for r in more}
    assert len(shown) == 7  # no repeats
    assert texts.BTN_MORE not in harness.buttons()

    await harness.press(DigestCb(action="more").pack())
    assert texts.NO_MORE_VACANCIES in harness.replies()


async def test_search_without_vacancies_or_profile(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness = await make_harness(session_factory, RankProvider())
    await harness.send_text("/search")
    assert harness.replies() == [texts.SEARCHING, texts.SEARCH_NO_PROFILE]
    assert isinstance(harness.session.requests[-1], EditMessageText)

    await onboard(session_factory, PROFILE, tg_id=USER_ID)
    await harness.send_text("/search")
    assert harness.replies() == [texts.SEARCHING, texts.NO_VACANCIES]


async def test_subscribe_is_a_stub_and_stale_feedback_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    harness = await make_harness(session_factory, RankProvider())
    await harness.press(DigestCb(action="subscribe").pack())
    answers = [r for r in harness.new_requests() if isinstance(r, AnswerCallbackQuery)]
    assert answers[0].text == texts.SUBSCRIBE_SOON and answers[0].show_alert

    await harness.press(VacancyCb(action="like", vid="not-a-uuid").pack())
    answers = [r for r in harness.new_requests() if isinstance(r, AnswerCallbackQuery)]
    assert answers[0].text == texts.SESSION_EXPIRED

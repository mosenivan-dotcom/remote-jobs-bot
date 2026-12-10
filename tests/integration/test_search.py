"""Vacancy digest against a real database: pre-filter, full-text search, rank cache, feedback."""

import asyncio
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limits import RateLimiter
from app.core.search import (
    Digest,
    NoProfileError,
    SearchBusyError,
    SearchLimitError,
    SearchService,
    SearchSettings,
)
from app.core.service import ProfileService, make_metrics_sink
from app.db.models import Event, LLMCall, User, UserVacancy, Vacancy, VacancyRanking
from app.llm.client import LLMClient
from app.llm.providers.base import ProviderError, ProviderResponse
from app.llm.providers.fake import FakeProvider
from app.llm.schemas import Profile
from tests.integration.bot_harness import MemoryCounters

TG_ID = 4242
NOW = datetime.now(UTC)
PROFILE = Profile(
    roles=["Python-разработчик"],
    skills=["Python", "Django", "PostgreSQL"],
    level="middle",
    salary_min=150_000,
    salary_currency="RUB",
)
_ITEM = re.compile(r"^\[(\d+)\] (.+?)(?: — .*)?$", re.MULTILINE)


class RankProvider:
    """Answers rank by the vacancy titles in the prompt; records every call."""

    name = "fake"

    def __init__(
        self, scores: dict[str, int] | None = None, default: int = 90, delay: float = 0.0
    ) -> None:
        self.scores = scores or {}
        self.default = default
        self.delay = delay
        self.calls: list[str] = []

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        schema_name: str,
        json_schema: dict[str, Any],
    ) -> ProviderResponse:
        user = messages[1]["content"]
        self.calls.append(user)
        if self.delay:
            await asyncio.sleep(self.delay)
        listing = user.split("<vacancies>", 1)[1]
        items = [
            {
                "id": int(number),
                "score": self.scores.get(title.strip(), self.default),
                "reason": f"Подходит: {title.strip()}",
            }
            for number, title in _ITEM.findall(listing)
        ]
        return ProviderResponse(
            content=json.dumps({"items": items}, ensure_ascii=False),
            prompt_tokens=100,
            completion_tokens=50,
            model=model,
        )


class FailingProvider:
    name = "fake"

    async def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> ProviderResponse:
        raise ProviderError("down")


async def add_vacancy(
    sessions: async_sessionmaker[AsyncSession], title: str, **overrides: Any
) -> uuid.UUID:
    number = abs(hash((title, str(overrides)))) % 10**9
    data: dict[str, Any] = {
        "source": "telegram",
        "source_id": f"ch/{number}/0",
        "url": f"https://t.me/ch/{number}",
        "title": title,
        "company": "Компания",
        "description": "Разработка сервисов, удалённая работа.",
        "skills": ["Python", "Django"],
        "remote_status": "remote",
        "remote_confidence": 0.95,
        "published_at": NOW - timedelta(days=1),
        "dedup_key": uuid.uuid4().hex,
        "is_active": True,
    } | overrides
    vacancy = Vacancy(**data)
    async with sessions.begin() as session:
        session.add(vacancy)
    return vacancy.id


async def onboard(
    sessions: async_sessionmaker[AsyncSession], profile: Profile = PROFILE, tg_id: int = TG_ID
) -> ProfileService:
    service = ProfileService(
        sessions, LLMClient(FakeProvider(), "m"), policy_version="v1", resume_max_bytes=10_000
    )
    await service.start(tg_id)
    await service.give_consent(tg_id)
    await service.confirm(tg_id, profile)
    return service


def make_search(
    sessions: async_sessionmaker[AsyncSession],
    provider: Any,
    limiter: RateLimiter | None = None,
    **settings: Any,
) -> SearchService:
    llm = LLMClient(provider, "rank-model", metrics=make_metrics_sink(sessions))
    return SearchService(
        sessions,
        llm,
        SearchSettings(threshold=0.8, **settings),
        policy_version="v1",
        limiter=limiter,
    )


def titles(digest: Digest) -> list[str]:
    return [card.title for card in digest.cards]


async def test_only_showable_matching_vacancies_reach_the_digest(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик")
    await add_vacancy(session_factory, "Django developer", salary_from=3000, currency="USD")
    await add_vacancy(session_factory, "Backend Python", salary_to=200_000, currency="RUB")
    await add_vacancy(session_factory, "Python гибрид", remote_status="hybrid")
    await add_vacancy(session_factory, "Python неуверенно", remote_confidence=0.7)
    await add_vacancy(session_factory, "Python старая", is_active=False)
    await add_vacancy(session_factory, "Python дёшево", salary_to=50_000)
    await add_vacancy(
        session_factory,
        "Главный бухгалтер",
        skills=["1С"],
        description="Бухгалтерия на удалёнке.",
    )
    provider = RankProvider()

    digest = await make_search(session_factory, provider).search(TG_ID)

    assert set(titles(digest)) == {"Python-разработчик", "Django developer", "Backend Python"}
    assert all(card.reason and card.score == 90 for card in digest.cards)
    assert digest.has_more is False
    # Only the three candidates went to the LLM, in one call.
    assert len(provider.calls) == 1
    assert "Главный бухгалтер" not in provider.calls[0]
    assert "гибрид" not in provider.calls[0]


async def test_digest_is_sorted_by_score_and_low_scores_are_hidden(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    for title in ("Python A", "Python B", "Python C"):
        await add_vacancy(session_factory, title)
    provider = RankProvider({"Python A": 60, "Python B": 95, "Python C": 20})
    search = make_search(session_factory, provider)

    digest = await search.search(TG_ID)
    assert titles(digest) == ["Python B", "Python A"]
    assert digest.has_more is False

    # The low-scored vacancy is never sent to the LLM again for this profile version.
    again = await search.search(TG_ID)
    assert again.cards == []
    assert len(provider.calls) == 1


async def test_more_uses_cached_scores_and_never_repeats(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    for index in range(8):
        await add_vacancy(session_factory, f"Python {index}")
    provider = RankProvider()
    search = make_search(session_factory, provider, rank_per_search=15, rank_batch_size=10)

    first = await search.search(TG_ID)
    assert len(first.cards) == 5 and first.has_more
    assert len(provider.calls) == 1

    second = await search.search(TG_ID)
    assert len(second.cards) == 3 and not second.has_more
    assert not set(titles(first)) & set(titles(second))
    assert len(provider.calls) == 1  # all from the cache

    third = await search.search(TG_ID)
    assert third.cards == []


async def test_ranks_in_parallel_batches_until_five_pass(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    for index in range(12):
        published = NOW - timedelta(hours=index)  # fixes the full-text order of equal matches
        await add_vacancy(session_factory, f"Python {index:02d}", published_at=published)
    # Only the last ones fit: the first round of 4 is not enough, a second round runs.
    scores = {f"Python {index:02d}": 10 for index in range(12)}
    provider = RankProvider(scores | {f"Python {i:02d}": 80 for i in range(4, 12)})
    search = make_search(session_factory, provider, rank_per_search=4, rank_batch_size=2)

    digest = await search.search(TG_ID)

    assert len(digest.cards) == 5
    assert all(card.score == 80 for card in digest.cards)
    assert len(provider.calls) == 6  # three rounds of two batches


async def test_timeout_falls_back_to_full_text_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик", skills=["Python", "Django"])
    await add_vacancy(session_factory, "Data engineer", skills=["PostgreSQL"])
    search = make_search(session_factory, RankProvider(delay=5), rank_timeout_seconds=0.2)

    digest = await search.search(TG_ID)

    assert titles(digest)[0] == "Python-разработчик"  # best text match first
    assert all(card.score is None and card.reason is None for card in digest.cards)
    assert digest.cards[0].matched_skills == ["Python", "Django"]
    async with session_factory() as session:
        assert (
            await session.execute(select(func.count()).select_from(VacancyRanking))
        ).scalar_one() == 0


async def test_llm_failure_and_daily_limit_fall_back(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик")
    failed = await make_search(session_factory, FailingProvider()).search(TG_ID)
    assert titles(failed) == ["Python-разработчик"] and failed.cards[0].score is None

    await add_vacancy(session_factory, "Django developer")
    provider = RankProvider()
    limited = await make_search(session_factory, provider, rank_daily_limit=0).search(TG_ID)
    assert titles(limited) == ["Django developer"]
    assert provider.calls == []


async def test_feedback_is_stored_and_feeds_the_prompt(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    liked = await add_vacancy(session_factory, "Python Django разработчик")
    disliked = await add_vacancy(session_factory, "Python QA автоматизатор")
    provider = RankProvider()
    search = make_search(session_factory, provider)
    await search.search(TG_ID)

    assert await search.feedback(TG_ID, liked, 1)
    assert await search.feedback(TG_ID, disliked, -1)
    assert not await search.feedback(TG_ID, uuid.uuid4(), 1)
    assert not await search.feedback(999, liked, 1)
    with pytest.raises(ValueError, match="feedback"):
        await search.feedback(TG_ID, liked, 0)

    await add_vacancy(session_factory, "Python backend")
    await search.search(TG_ID)
    prompt = provider.calls[-1]
    assert "<liked>\nPython Django разработчик\n</liked>" in prompt
    assert "<disliked>\nPython QA автоматизатор\n</disliked>" in prompt
    async with session_factory() as session:
        rows = (await session.execute(select(UserVacancy))).scalars().all()
        assert {row.feedback for row in rows} == {1, -1, None}
        events = (await session.execute(select(Event.name, Event.props))).all()
        assert ("vacancy_feedback", {"value": -1}) in [(n, p) for n, p in events]
        assert any(name == "digest_shown" for name, _ in events)


async def test_profile_change_reranks_and_drops_old_cache(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service = await onboard(session_factory)
    for index in range(7):
        await add_vacancy(session_factory, f"Python {index}")
    provider = RankProvider()
    search = make_search(session_factory, provider)
    await search.search(TG_ID)
    assert len(provider.calls) == 1

    await service.confirm(TG_ID, PROFILE.model_copy(update={"level": "senior"}))
    digest = await search.search(TG_ID)

    assert len(digest.cards) == 2
    assert len(provider.calls) == 2  # the cache of the old version is not used
    async with session_factory() as session:
        versions = (await session.execute(select(VacancyRanking.profile_version))).scalars()
        assert set(versions) == {2}


async def test_one_card_per_duplicate(session_factory: async_sessionmaker[AsyncSession]) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик", dedup_key="same")
    await add_vacancy(session_factory, "Python-разработчик ", dedup_key="same", source_id="x/1/0")
    digest = await make_search(session_factory, RankProvider()).search(TG_ID)
    assert len(digest.cards) == 1


async def test_search_needs_a_confirmed_profile_and_respects_the_limit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    provider = RankProvider()
    with pytest.raises(NoProfileError):
        await make_search(session_factory, provider).search(TG_ID)
    service = ProfileService(
        session_factory, LLMClient(FakeProvider(), "m"), policy_version="v1", resume_max_bytes=1
    )
    await service.give_consent(TG_ID)
    await service.save_draft(TG_ID, PROFILE)
    with pytest.raises(NoProfileError):
        await make_search(session_factory, provider).search(TG_ID)

    await service.confirm(TG_ID, PROFILE)
    limited = make_search(session_factory, provider, RateLimiter(MemoryCounters(), 1, 60))
    await limited.search(TG_ID)
    with pytest.raises(SearchLimitError):
        await limited.search(TG_ID)


async def test_delete_me_removes_rankings_and_feedback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service = await onboard(session_factory)
    vacancy_id = await add_vacancy(session_factory, "Python-разработчик")
    search = make_search(session_factory, RankProvider())
    await search.search(TG_ID)
    await search.feedback(TG_ID, vacancy_id, 1)

    assert await service.delete_user(TG_ID)

    async with session_factory() as session:
        for model in (User, VacancyRanking, UserVacancy):
            count = await session.execute(select(func.count()).select_from(model))
            assert count.scalar_one() == 0, model.__tablename__
        assert await session.get(Vacancy, vacancy_id) is not None


async def test_double_tap_runs_one_search(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик")
    provider = RankProvider(delay=0.3)
    search = make_search(session_factory, provider, RateLimiter(MemoryCounters(), 10, 60))
    results = await asyncio.gather(
        search.search(TG_ID), search.search(TG_ID), return_exceptions=True
    )
    assert sum(isinstance(r, SearchBusyError) for r in results) == 1
    assert len(provider.calls) == 1


async def test_copies_of_a_shown_vacancy_are_not_shown_again(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик", dedup_key="same")
    search = make_search(session_factory, RankProvider())
    assert len((await search.search(TG_ID)).cards) == 1
    await add_vacancy(session_factory, "Python-разработчик", dedup_key="same", source_id="y/2/0")
    assert (await search.search(TG_ID)).cards == []


class SilentProvider(RankProvider):
    """Answers with no items at all."""

    async def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> ProviderResponse:
        self.calls.append(messages[1]["content"])
        return ProviderResponse(
            content='{"items": []}', prompt_tokens=1, completion_tokens=1, model="m"
        )


async def test_silent_model_costs_one_call_and_falls_back(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    for index in range(3):
        await add_vacancy(session_factory, f"Python {index}")
    provider = SilentProvider()
    digest = await make_search(session_factory, provider).search(TG_ID)
    assert len(provider.calls) == 1
    assert len(digest.cards) == 3 and all(card.score is None for card in digest.cards)


async def test_fallback_still_shows_only_showable(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик")
    await add_vacancy(session_factory, "Python гибрид", remote_status="hybrid")
    await add_vacancy(session_factory, "Python офис", remote_status="office")
    await add_vacancy(session_factory, "Python неуверенно", remote_confidence=0.79)
    await add_vacancy(session_factory, "Python старая", is_active=False)
    for provider in (FailingProvider(), RankProvider(delay=5)):
        async with session_factory.begin() as session:
            await session.execute(delete(UserVacancy))
        search = make_search(session_factory, provider, rank_timeout_seconds=0.2)
        assert titles(await search.search(TG_ID)) == ["Python-разработчик"]


async def test_has_more_when_candidates_are_cut(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    for index in range(3):
        published = NOW - timedelta(hours=index)
        await add_vacancy(session_factory, f"Python {index}", published_at=published)
    provider = RankProvider({"Python 0": 10, "Python 1": 10}, default=90)
    search = make_search(session_factory, provider, candidates=2)
    first = await search.search(TG_ID)
    assert first.cards == [] and first.has_more
    second = await search.search(TG_ID)
    assert titles(second) == ["Python 2"]


async def test_feedback_only_for_shown_and_reasons_lose_contacts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    hidden = await add_vacancy(session_factory, "Главный бухгалтер", skills=["1С"])
    await add_vacancy(session_factory, "Python-разработчик")

    class ContactProvider(RankProvider):
        async def chat(self, messages: list[dict[str, str]], **kwargs: Any) -> ProviderResponse:
            answer = {"items": [{"id": 1, "score": 90, "reason": "Пишите hr@spam.example сразу"}]}
            return ProviderResponse(
                content=json.dumps(answer), prompt_tokens=1, completion_tokens=1, model="m"
            )

    search = make_search(session_factory, ContactProvider())
    digest = await search.search(TG_ID)
    assert digest.cards[0].reason is not None and "@" not in digest.cards[0].reason
    assert not await search.feedback(TG_ID, hidden, 1)  # never shown to this user


async def test_cancelled_calls_count_towards_the_daily_limit(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await onboard(session_factory)
    await add_vacancy(session_factory, "Python-разработчик")
    search = make_search(session_factory, RankProvider(delay=5), rank_timeout_seconds=0.2)
    await search.search(TG_ID)
    async with session_factory() as session:
        calls = (await session.execute(select(LLMCall.task, LLMCall.ok))).all()
    assert [(task, ok) for task, ok in calls] == [("rank", False)]

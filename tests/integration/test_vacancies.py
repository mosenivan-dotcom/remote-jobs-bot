"""Posts, vacancies and the collection run against a real database (FakeProvider LLM)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.collectors.telegram import RawPost
from app.config import Settings
from app.core.posts import (
    EXTRACTOR_VERSION,
    ExtractLane,
    NewPost,
    PostProcessor,
    ProcessStats,
    store_posts,
)
from app.core.service import make_metrics_sink
from app.core.vacancies import is_showable
from app.db.models import ChannelPost, CollectorRun, Vacancy
from app.db.repositories import vacancies as repo
from app.llm.client import LLMClient
from app.llm.providers.base import ProviderError
from app.llm.providers.fake import FakeProvider
from app.workers.jobs import run_collection

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)
FILLER = " Задачи: ведение соцсетей, контент-план, отчёты, работа с дизайнером и копирайтером."
REMOTE_POST = "SMM-менеджер в «Спикли». Формат: полностью удалённо. Пиши @spikly_hr." + FILLER
DIGEST_POST = (
    "Подборка: 1) Product Manager — удалённо; 2) QA — офис в Казани; 3) Аналитик — гибрид." + FILLER
)


def vacancy(**overrides: Any) -> dict[str, Any]:
    return {
        "title": "SMM-менеджер",
        "company": "Спикли",
        "summary": "Соцсети онлайн-школы.",
        "remote_status": "remote",
        "remote_confidence": 0.95,
        "remote_quote": "Формат: полностью удалённо",
    } | overrides


def answer(*items: dict[str, Any], is_vacancy: bool = True) -> str:
    return json.dumps({"is_vacancy_post": is_vacancy, "vacancies": list(items)}, ensure_ascii=False)


def new_post(message_id: int, text: str, channel: str = "zdemcv") -> NewPost:
    return NewPost(channel, message_id, NOW - timedelta(hours=message_id), None, text)


async def add(sessions: async_sessionmaker[AsyncSession], *posts: NewPost) -> int:
    async with sessions.begin() as session:
        return await store_posts(session, posts, 4000)


def lane(
    sessions: async_sessionmaker[AsyncSession],
    provider: Any,
    model: str = "m",
    daily_limit: int = 100,
    batch_size: int = 5,
) -> ExtractLane:
    llm = LLMClient(provider, model, metrics=make_metrics_sink(sessions))
    return ExtractLane(llm, daily_limit, batch_size)


def processor(
    sessions: async_sessionmaker[AsyncSession],
    responses: list[str],
    daily_limit: int = 100,
    batch_size: int = 5,
) -> tuple[PostProcessor, FakeProvider]:
    provider = FakeProvider(responses)
    lanes = [lane(sessions, provider, daily_limit=daily_limit, batch_size=batch_size)]
    return PostProcessor(sessions, lanes, ttl_days=30, clock=lambda: NOW), provider


async def all_rows[T](sessions: async_sessionmaker[AsyncSession], model: type[T]) -> list[T]:
    async with sessions() as session:
        return list((await session.execute(select(model))).scalars())


async def test_posts_are_cleaned_and_stored_once(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    assert await add(session_factory, new_post(1, REMOTE_POST), new_post(2, REMOTE_POST)) == 2
    assert await add(session_factory, new_post(2, REMOTE_POST), new_post(3, REMOTE_POST)) == 1
    posts = await all_rows(session_factory, ChannelPost)
    assert len(posts) == 3
    assert all("@spikly_hr" not in p.text for p in posts)
    async with session_factory() as session:
        assert await repo.last_message_ids(session, ["zdemcv", "other"]) == {"zdemcv": 3}


async def test_processing_creates_vacancies_and_marks_posts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(
        session_factory,
        new_post(4, REMOTE_POST),
        new_post(3, "Кладовщик на склад, смены 2/2, питание." + FILLER),
        new_post(2, DIGEST_POST),
        new_post(1, "Курс таргетолога на удалёнке, скидка 50%!" + FILLER),
    )
    digest = answer(
        vacancy(title="Product Manager", remote_quote="Product Manager — удалённо", company=None),
        vacancy(title="QA", remote_status="office", remote_quote="QA — офис в Казани"),
        vacancy(title="Аналитик", remote_status="hybrid", remote_quote="гибрид"),
    )
    # Newest first (a lower id here is newer): ad (1), digest (2), warehouse skipped (3), SMM (4).
    proc, provider = processor(
        session_factory, [answer(is_vacancy=False), digest, answer(vacancy())], batch_size=10
    )
    stats = await proc.process_pending()

    assert (stats.not_vacancy, stats.vacancy_posts, stats.skipped, stats.vacancies_new) == (
        1,
        2,
        1,
        4,
    )
    assert len(provider.calls) == 3
    statuses = {
        p.message_id: (p.status, p.skip_reason)
        for p in await all_rows(session_factory, ChannelPost)
    }
    assert statuses == {
        1: ("not_vacancy", None),
        2: ("vacancy", None),
        3: ("skipped", "no_remote_marker"),
        4: ("vacancy", None),
    }
    rows = {v.source_id: v for v in await all_rows(session_factory, Vacancy)}
    assert set(rows) == {"zdemcv/2/0", "zdemcv/2/1", "zdemcv/2/2", "zdemcv/4/0"}
    smm = rows["zdemcv/4/0"]
    assert smm.url == "https://t.me/zdemcv/4"
    assert (
        smm.description
        == "SMM-менеджер в «Спикли». Формат: полностью удалённо. Пиши [скрыто]." + FILLER
    )
    assert smm.extractor_version == EXTRACTOR_VERSION
    assert smm.published_at is not None
    assert smm.expires_at == smm.published_at + timedelta(days=30)
    assert rows["zdemcv/2/0"].description == "Соцсети онлайн-школы."  # digest item: summary
    async with session_factory() as session:
        assert await repo.count_vacancies(session, 0.8) == 2


async def test_reprocessing_does_not_duplicate(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(1, REMOTE_POST))
    proc, _ = processor(session_factory, [answer(vacancy()), answer(vacancy(title="SMM-лид"))])
    await proc.process_pending()
    async with session_factory.begin() as session:
        post = (await session.execute(select(ChannelPost))).scalar_one()
        post.status = "pending"
    stats = await proc.process_pending()
    assert stats.vacancies_new == 0
    rows = await all_rows(session_factory, Vacancy)
    assert [v.title for v in rows] == ["SMM-лид"]


async def test_hallucinated_remote_quote_is_not_shown(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(1, REMOTE_POST))
    proc, _ = processor(
        session_factory, [answer(vacancy(remote_quote="работа из любой точки мира"))]
    )
    await proc.process_pending()
    (row,) = await all_rows(session_factory, Vacancy)
    assert row.remote_status == "unclear"
    assert not is_showable(row.remote_status, row.remote_confidence, row.is_active, 0.8)


async def test_invalid_answers_count_attempts_until_failed(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(2, REMOTE_POST), new_post(1, REMOTE_POST))
    proc, provider = processor(session_factory, [], daily_limit=100)
    provider._default = "not json"  # every answer is invalid
    for _ in range(3):
        stats = await proc.process_pending()
        assert stats.failed == 2  # an invalid post does not block the next one
    posts = sorted(await all_rows(session_factory, ChannelPost), key=lambda p: p.message_id)
    assert [(p.status, p.attempts) for p in posts] == [("failed", 3), ("failed", 3)]
    assert await proc.process_pending() == ProcessStats()  # failed posts leave the queue


class DownProvider:
    name = "down"

    async def chat(self, messages: Any, **kwargs: Any) -> Any:
        raise ProviderError("groq status 429")


async def test_provider_outage_keeps_posts_pending_and_stops_batch(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(2, REMOTE_POST), new_post(1, REMOTE_POST))
    lanes = [lane(session_factory, DownProvider())]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    stats = await proc.process_pending()
    assert (stats.unavailable, stats.failed, stats.stopped_by_limit) == (1, 0, False)
    posts = await all_rows(session_factory, ChannelPost)
    assert [(p.status, p.attempts) for p in posts] == [("pending", 0), ("pending", 0)]


async def test_rejected_post_counts_attempts_and_does_not_block_queue(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    class RejectingProvider:
        name = "rejecting"

        async def chat(self, messages: Any, **kwargs: Any) -> Any:
            raise ProviderError("groq status 400", transient=False)

    await add(session_factory, new_post(2, REMOTE_POST), new_post(1, REMOTE_POST))
    lanes = [lane(session_factory, RejectingProvider())]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    for _ in range(3):
        assert (await proc.process_pending()).failed == 2
    posts = await all_rows(session_factory, ChannelPost)
    assert {(p.status, p.attempts) for p in posts} == {("failed", 3)}


async def test_posts_older_than_ttl_are_skipped_without_llm(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    old = NewPost("zdemcv", 1, NOW - timedelta(days=31), None, REMOTE_POST)
    await add(session_factory, old)
    proc, provider = processor(session_factory, [])
    stats = await proc.process_pending()
    assert stats.skipped == 1 and provider.calls == []
    (post,) = await all_rows(session_factory, ChannelPost)
    assert (post.status, post.skip_reason) == ("skipped", "stale")


async def test_batch_size_limits_llm_calls_per_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, *(new_post(i, REMOTE_POST) for i in range(1, 6)))
    proc, provider = processor(session_factory, [answer(vacancy())] * 5, batch_size=2)
    stats = await proc.process_pending()
    assert len(provider.calls) == 2 and stats.stopped_by_limit
    pending = [
        p.message_id for p in await all_rows(session_factory, ChannelPost) if p.status == "pending"
    ]
    assert sorted(pending) == [3, 4, 5]  # the two newest went first


async def test_reprocessing_hides_leftovers_and_never_revives(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(1, DIGEST_POST))
    two = answer(
        vacancy(title="Product Manager", remote_quote="Product Manager — удалённо"),
        vacancy(title="QA", remote_status="office", remote_quote="QA — офис в Казани"),
    )
    proc, _ = processor(
        session_factory,
        [two, answer(vacancy(title="Product Manager", remote_quote="Product Manager — удалённо"))],
    )
    await proc.process_pending()
    async with session_factory.begin() as session:
        await repo.deactivate_stale(session, NOW + timedelta(days=31), 30)  # retire both
        post = (await session.execute(select(ChannelPost))).scalar_one()
        post.status = "pending"
    await proc.process_pending()
    rows = {v.source_id: v.is_active for v in await all_rows(session_factory, Vacancy)}
    assert rows == {"zdemcv/1/0": False, "zdemcv/1/1": False}


async def test_leftover_items_of_a_shrunk_digest_are_hidden(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(1, DIGEST_POST))
    pm = vacancy(title="Product Manager", remote_quote="Product Manager — удалённо")
    qa = vacancy(title="QA", remote_status="office", remote_quote="QA — офис в Казани")
    proc, _ = processor(session_factory, [answer(pm, qa), answer(pm)])
    await proc.process_pending()
    async with session_factory.begin() as session:
        post = (await session.execute(select(ChannelPost))).scalar_one()
        post.status = "pending"
    await proc.process_pending()
    rows = {v.source_id: v.is_active for v in await all_rows(session_factory, Vacancy)}
    assert rows == {"zdemcv/1/0": True, "zdemcv/1/1": False}


async def test_old_post_texts_are_purged(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(
        session_factory,
        new_post(1, REMOTE_POST),
        new_post(2, "Кладовщик на склад, смены 2/2, питание." + FILLER),
    )
    proc, _ = processor(session_factory, [answer(vacancy())])
    await proc.process_pending()
    async with session_factory.begin() as session:
        assert await repo.purge_post_texts(session, NOW + timedelta(days=3), 7, 30) == 0
        # The skipped post loses its text after 7 days; the vacancy post keeps it.
        assert await repo.purge_post_texts(session, NOW + timedelta(days=8), 7, 30) == 1
        await repo.deactivate_stale(session, NOW + timedelta(days=31), 30)
        assert await repo.purge_post_texts(session, NOW + timedelta(days=31), 7, 30) == 1
    texts = {p.message_id: p.text for p in await all_rows(session_factory, ChannelPost)}
    assert texts == {1: "", 2: ""}
    (row,) = await all_rows(session_factory, Vacancy)
    assert (row.description, row.raw) == ("", {})


async def test_daily_limit_stops_llm_calls(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, *(new_post(i, REMOTE_POST) for i in range(1, 4)))
    proc, provider = processor(
        session_factory, [answer(vacancy())] * 3, daily_limit=2, batch_size=10
    )
    stats = await proc.process_pending()
    assert len(provider.calls) == 2
    assert stats.stopped_by_limit
    proc_again, provider_again = processor(
        session_factory, [answer(vacancy())], daily_limit=2, batch_size=10
    )
    assert (await proc_again.process_pending()).stopped_by_limit
    assert provider_again.calls == []


async def test_second_lane_takes_posts_beyond_first_lane_batch(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, *(new_post(i, REMOTE_POST) for i in range(1, 6)))
    small, big = FakeProvider([answer(vacancy())] * 5), FakeProvider([answer(vacancy())] * 5)
    lanes = [
        lane(session_factory, small, "small", batch_size=2),
        lane(session_factory, big, "big", batch_size=1),
    ]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    stats = await proc.process_pending()
    assert (len(small.calls), len(big.calls)) == (2, 1)
    assert stats.vacancy_posts == 3 and stats.stopped_by_limit


async def test_daily_limit_is_counted_per_model(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, *(new_post(i, REMOTE_POST) for i in range(1, 6)))
    first = FakeProvider([answer(vacancy())] * 5)
    proc = PostProcessor(
        session_factory,
        [lane(session_factory, first, "small", daily_limit=2)],
        ttl_days=30,
        clock=lambda: NOW,
    )
    await proc.process_pending()
    assert len(first.calls) == 2  # "small" is spent for the day
    small, big = FakeProvider([answer(vacancy())] * 5), FakeProvider([answer(vacancy())] * 5)
    lanes = [
        lane(session_factory, small, "small", daily_limit=2),
        lane(session_factory, big, "big", daily_limit=2),
    ]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    stats = await proc.process_pending()
    assert (len(small.calls), len(big.calls)) == (0, 2)  # "big" has its own quota
    assert stats.stopped_by_limit
    async with session_factory() as session:
        day = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
        assert await repo.count_llm_calls_since(session, "extract_vacancy", day) == 4
        assert await repo.count_llm_calls_since(session, "extract_vacancy", day, "big") == 2


async def test_lane_batch_is_cut_to_what_is_left_of_its_day(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, *(new_post(i, REMOTE_POST) for i in range(1, 6)))
    small, big = FakeProvider([answer(vacancy())] * 5), FakeProvider([answer(vacancy())] * 5)
    lanes = [
        lane(session_factory, small, "small", daily_limit=1, batch_size=3),
        lane(session_factory, big, "big", batch_size=2),
    ]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    await proc.process_pending()
    assert (len(small.calls), len(big.calls)) == (1, 2)


async def test_rate_limited_lane_hands_post_to_next_lane(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(2, REMOTE_POST), new_post(1, REMOTE_POST))
    big = FakeProvider([answer(vacancy())] * 2)
    lanes = [
        lane(session_factory, DownProvider(), "small"),
        lane(session_factory, big, "big"),
    ]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    stats = await proc.process_pending()
    # One 429 on "small", then it sits out the run and "big" takes both posts.
    assert (stats.unavailable, stats.failed, stats.vacancy_posts) == (1, 0, 2)
    assert len(big.calls) == 2
    posts = await all_rows(session_factory, ChannelPost)
    assert {p.status for p in posts} == {"vacancy"}


async def test_all_lanes_down_keeps_posts_pending(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(2, REMOTE_POST), new_post(1, REMOTE_POST))
    lanes = [
        lane(session_factory, DownProvider(), "small"),
        lane(session_factory, DownProvider(), "big"),
    ]
    proc = PostProcessor(session_factory, lanes, ttl_days=30, clock=lambda: NOW)
    stats = await proc.process_pending()
    assert (stats.unavailable, stats.stopped_by_limit) == (2, False)
    posts = await all_rows(session_factory, ChannelPost)
    assert [(p.status, p.attempts) for p in posts] == [("pending", 0), ("pending", 0)]


async def test_stale_vacancies_are_deactivated(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await add(session_factory, new_post(1, REMOTE_POST))
    proc, _ = processor(session_factory, [answer(vacancy())])
    await proc.process_pending()
    async with session_factory.begin() as session:
        assert await repo.deactivate_stale(session, NOW + timedelta(days=10), 30) == 0
        assert await repo.deactivate_stale(session, NOW + timedelta(days=31), 30) == 1
        assert await repo.count_vacancies(session, 0.8) == 0
        assert await repo.count_vacancies(session) == 1


async def test_showable_clause_matches_core_rule(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    combos = [
        (status, confidence, active)
        for status in ("remote", "hybrid", "office", "unclear")
        for confidence in (0.5, 0.8, 0.95)
        for active in (True, False)
    ]
    async with session_factory.begin() as session:
        for index, (status, confidence, active) in enumerate(combos):
            await repo.upsert_vacancy(
                session,
                {
                    "source": "test",
                    "source_id": str(index),
                    "url": "u",
                    "title": "t",
                    "description": "d",
                    "remote_status": status,
                    "remote_confidence": confidence,
                    "dedup_key": str(index),
                    "is_active": active,
                },
            )
    async with session_factory() as session:
        shown = set(
            (await session.execute(select(Vacancy.source_id).where(repo.showable_clause(0.8))))
            .scalars()
            .all()
        )
    expected = {str(i) for i, combo in enumerate(combos) if is_showable(*combo, threshold=0.8)}
    assert shown == expected


class FakeSource:
    def __init__(self, posts: list[RawPost]) -> None:
        self.posts = posts
        self.min_ids: dict[str, int] = {}

    async def iter_posts(
        self, channel: str, min_id: int, limit: int, since: datetime | None
    ) -> AsyncIterator[RawPost]:
        self.min_ids[channel] = min_id
        for item in self.posts:
            if item.channel == channel and item.message_id > min_id:
                yield item


async def test_collection_run_stores_posts_and_records_run(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    source = FakeSource([RawPost("zdemcv", 10, now, None, REMOTE_POST)])
    settings = Settings(telegram_channel_pause_seconds=0)
    assert await run_collection(session_factory, source, settings) == {
        "fetched": 1,
        "new": 1,
        "errors": 0,
    }
    second = await run_collection(session_factory, source, settings)
    assert second["new"] == 0 and source.min_ids["zdemcv"] == 10
    runs = await all_rows(session_factory, CollectorRun)
    assert len(runs) == 2 and all(r.ok and r.finished_at for r in runs)
    async with session_factory() as session:
        count = await session.execute(select(func.count()).select_from(ChannelPost))
        assert count.scalar_one() == 1


async def test_failed_collection_run_is_recorded(
    session_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_store(*args: Any, **kwargs: Any) -> int:
        raise RuntimeError("db is down")

    monkeypatch.setattr("app.workers.jobs.store_posts", broken_store)
    source = FakeSource([RawPost("zdemcv", 10, datetime.now(UTC), None, REMOTE_POST)])
    with pytest.raises(RuntimeError):
        await run_collection(session_factory, source, Settings(telegram_channel_pause_seconds=0))
    (run,) = await all_rows(session_factory, CollectorRun)
    assert run.finished_at is not None and not run.ok and run.error == "RuntimeError"

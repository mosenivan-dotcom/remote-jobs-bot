"""ProfileService against a real database, LLM replaced by FakeProvider."""

import json

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limits import RateLimiter
from app.core.service import (
    ConsentRequiredError,
    ParseLimitError,
    ProfileService,
    make_metrics_sink,
)
from app.db.models import Base, Event, LLMCall, Profile, Resume, User
from app.llm.client import LLMClient
from app.llm.providers.fake import FakeProvider
from app.llm.schemas import Profile as ProfileSchema
from app.resume.extract import ResumeError

TG_ID = 555
RESUME = (
    "Петров Иван Сергеевич\n"
    "Телефон: +7 999 123-45-67\n"
    "ivan@example.com\n" + "Главный бухгалтер, опыт 8 лет. 1С, НДС, УСН, отчётность в ФНС. " * 3
)
PARSED = json.dumps(
    {"roles": ["Главный бухгалтер"], "skills": ["1С", "НДС"], "experience_years": 8},
    ensure_ascii=False,
)
# Tables that hold no user data and therefore need no users.id reference.
TABLES_WITHOUT_USER_DATA: set[str] = {"channel_posts", "vacancies", "collector_runs"}


def make_service(
    session_factory: async_sessionmaker[AsyncSession], responses: list[str] | None = None
) -> tuple[ProfileService, FakeProvider]:
    provider = FakeProvider(responses or [PARSED])
    llm = LLMClient(provider, "m", metrics=make_metrics_sink(session_factory))
    service = ProfileService(session_factory, llm, policy_version="v1", resume_max_bytes=10_000)
    return service, provider


async def count(session: AsyncSession, model: type[Base]) -> int:
    return int((await session.execute(select(func.count()).select_from(model))).scalar_one())


async def test_resume_requires_consent(session_factory: async_sessionmaker[AsyncSession]) -> None:
    service, _ = make_service(session_factory)
    state = await service.start(TG_ID)
    assert not state.has_consent and not state.has_profile
    with pytest.raises(ConsentRequiredError):
        await service.resume_from_text(TG_ID, RESUME)


async def test_full_onboarding(session_factory: async_sessionmaker[AsyncSession]) -> None:
    service, provider = make_service(session_factory)
    await service.start(TG_ID, utm_source="channel")
    await service.give_consent(TG_ID)
    assert await service.has_consent(TG_ID)

    profile = await service.resume_from_text(TG_ID, RESUME)
    assert profile.roles == ["Главный бухгалтер"]

    sent = provider.calls[0][1]["content"]
    assert "+7 999" not in sent and "ivan@example.com" not in sent and "Петров" not in sent

    stored = await service.get_profile(TG_ID)
    assert stored is not None and not stored.confirmed and stored.version == 1

    await service.confirm(TG_ID, profile.model_copy(update={"salary_min": 100000}))
    stored = await service.get_profile(TG_ID)
    assert stored is not None and stored.confirmed and stored.version == 2
    await service.confirm(TG_ID, stored.profile)  # unchanged: version stays
    stored = await service.get_profile(TG_ID)
    assert stored is not None and stored.version == 2

    async with session_factory() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert user.policy_version == "v1" and user.utm_source == "channel"
        resume = (await session.execute(select(Resume))).scalar_one()
        assert "+7 999" not in resume.text and "Петров" not in resume.text
        names = (await session.execute(select(Event.name).order_by(Event.id))).scalars().all()
        assert names == [
            "onboarding_started",
            "consent_given",
            "resume_uploaded",
            "profile_confirmed",
        ]
        call = (await session.execute(select(LLMCall))).scalar_one()
        assert call.ok and call.task == "parse_resume" and call.user_id == user.id

    state = await service.start(TG_ID)
    assert state.has_consent and state.has_profile


async def test_new_policy_version_requires_new_consent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service, _ = make_service(session_factory)
    await service.give_consent(TG_ID)
    newer = ProfileService(session_factory, LLMClient(FakeProvider(), "m"), "v2", 10_000)
    assert not (await newer.start(TG_ID)).has_consent
    assert not await newer.has_consent(TG_ID)
    with pytest.raises(ConsentRequiredError):
        await newer.confirm(TG_ID, ProfileSchema(roles=["x"]))


async def test_unconfirmed_draft_is_not_a_profile(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service, _ = make_service(session_factory)
    await service.give_consent(TG_ID)
    await service.resume_from_text(TG_ID, RESUME)
    assert not (await service.start(TG_ID)).has_profile


class Counters:
    def __init__(self) -> None:
        self.values: dict[str, int] = {}

    async def incr(self, name: str) -> int:
        self.values[name] = self.values.get(name, 0) + 1
        return self.values[name]

    async def expire(self, name: str, time: int) -> bool:
        return True


async def test_parse_limit(session_factory: async_sessionmaker[AsyncSession]) -> None:
    provider = FakeProvider([PARSED, PARSED])
    service = ProfileService(
        session_factory,
        LLMClient(provider, "m"),
        "v1",
        10_000,
        parse_limiter=RateLimiter(Counters(), limit=1, window_seconds=3600),
    )
    await service.give_consent(TG_ID)
    await service.resume_from_text(TG_ID, RESUME)
    with pytest.raises(ParseLimitError):
        await service.resume_from_text(TG_ID, RESUME)
    assert len(provider.calls) == 1


async def test_form_profile(session_factory: async_sessionmaker[AsyncSession]) -> None:
    service, provider = make_service(session_factory)
    await service.give_consent(TG_ID)
    profile = await service.profile_from_form(TG_ID, "Курьер", 2, ["вождение"], 60000)
    assert profile.level == "junior" and profile.salary_currency == "RUB"
    assert provider.calls == []  # no LLM for the form
    stored = await service.get_profile(TG_ID)
    assert stored is not None and stored.profile.roles == ["Курьер"]


async def test_bad_file_is_rejected_before_storing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service, _ = make_service(session_factory)
    await service.give_consent(TG_ID)
    with pytest.raises(ResumeError):
        await service.resume_from_file(TG_ID, b"not a resume")
    async with session_factory() as session:
        assert await count(session, Resume) == 0


async def test_delete_me_clears_every_table(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    service, _ = make_service(session_factory)
    other, _ = make_service(session_factory, [PARSED])
    for tg_id, svc in ((TG_ID, service), (777, other)):
        await svc.start(tg_id)
        await svc.give_consent(tg_id)
        await svc.confirm(tg_id, await svc.resume_from_text(tg_id, RESUME))

    async with session_factory() as session:
        uid = (await session.execute(select(User.id).where(User.telegram_id == TG_ID))).scalar()

    assert await service.delete_user(TG_ID)
    assert not await service.delete_user(TG_ID)
    assert await service.get_profile(TG_ID) is None

    async with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            if table.name in TABLES_WITHOUT_USER_DATA:
                continue
            column = "id" if table.name == "users" else "user_id"
            query = f'SELECT count(*) FROM "{table.name}" WHERE {column} = :uid'  # noqa: S608
            leftovers = await session.execute(text(query), {"uid": uid})
            assert leftovers.scalar_one() == 0, f"{table.name} keeps data of a deleted user"
        assert await count(session, User) == 1  # the other user is untouched
        assert await count(session, Profile) == 1


def test_every_user_table_cascades_from_users() -> None:
    """A new table with user data must be covered by /delete_me."""
    for table in Base.metadata.sorted_tables:
        if table.name == "users" or table.name in TABLES_WITHOUT_USER_DATA:
            continue
        assert "user_id" in table.columns, f"{table.name}: no user_id (add to the allowlist?)"
        foreign_keys = list(table.columns["user_id"].foreign_keys)
        assert foreign_keys and foreign_keys[0].column.table.name == "users"
        assert foreign_keys[0].ondelete == "CASCADE", f"{table.name}: user_id must cascade"


def test_profile_schema_round_trips_through_jsonb_shape() -> None:
    profile = ProfileSchema(roles=["x"], experience_years=1.5)
    assert ProfileSchema.model_validate(profile.model_dump(mode="json")) == profile

"""Onboarding and profile use cases. The bot calls these; it holds no business logic itself.

Logs carry only internal user ids, never resume text, names or contacts.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limits import RateLimiter
from app.db.models import User
from app.db.repositories import events as events_repo
from app.db.repositories import matching as matching_repo
from app.db.repositories import profiles as profiles_repo
from app.db.repositories import users as users_repo
from app.llm.client import LLMCallRecord, LLMClient, MetricsSink
from app.llm.schemas import Level, Profile
from app.llm.tasks import parse_resume
from app.resume.contacts import PLACEHOLDER, strip_contacts
from app.resume.extract import (
    MIN_TEXT_CHARS,
    ResumeError,
    ResumeErrorCode,
    ResumeKind,
    check_text,
    extract_file_text,
    normalize_text,
)

logger = logging.getLogger(__name__)

# Parsing runs in worker threads that cannot be interrupted: cap time and concurrency so a
# crafted file cannot tie up the bot. A process pool with memory limits is the next step.
EXTRACT_TIMEOUT_SECONDS = 20
MAX_CONCURRENT_EXTRACTIONS = 2

# Funnel event names (see the analytics section of docs/TZ.md).
EVENT_ONBOARDING_STARTED = "onboarding_started"
EVENT_CONSENT_GIVEN = "consent_given"
EVENT_RESUME_UPLOADED = "resume_uploaded"
EVENT_PROFILE_CONFIRMED = "profile_confirmed"


class ConsentRequiredError(Exception):
    """The user has not accepted the current version of the privacy policy."""


class ParseLimitError(Exception):
    """Too many resume parses for this user in the current window."""


@dataclass(frozen=True)
class UserState:
    has_consent: bool
    has_profile: bool


@dataclass(frozen=True)
class StoredProfile:
    profile: Profile
    version: int
    confirmed: bool


@dataclass(frozen=True)
class StoredData:
    consent_at: datetime | None
    policy_version: str | None
    resumes: int
    has_profile: bool
    vacancies_shown: int = 0


def make_metrics_sink(session_factory: async_sessionmaker[AsyncSession]) -> MetricsSink:
    """Metrics sink for LLMClient that stores every call in llm_calls."""

    async def store(record: LLMCallRecord) -> None:
        async with session_factory.begin() as session:
            await events_repo.add_llm_call(
                session,
                user_id=record.user_id,
                task=record.task,
                provider=record.provider,
                model=record.model,
                prompt_version=record.prompt_version,
                prompt_tokens=record.prompt_tokens,
                completion_tokens=record.completion_tokens,
                cost_usd=record.cost_usd,
                latency_ms=record.latency_ms,
                ok=record.ok,
            )

    return store


def looks_like_resume(text: str) -> bool:
    """A typed message long enough to be a resume rather than an answer or a remark."""
    return len(normalize_text(text)) >= MIN_TEXT_CHARS


def clean_user_input(value: str) -> str:
    """Strip contacts from free text typed by the user (form answers, manual edits)."""
    return " ".join(strip_contacts(value, strip_names=False).replace(PLACEHOLDER, " ").split())


def level_for_years(years: float) -> Level:
    """Rough seniority used when the user fills the form instead of a resume."""
    if years < 1:
        return "intern"
    if years < 3:
        return "junior"
    if years < 6:
        return "middle"
    return "senior"


class ProfileService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        policy_version: str,
        resume_max_bytes: int,
        parse_limiter: RateLimiter | None = None,
    ) -> None:
        self._sessions = session_factory
        self._parse_limiter = parse_limiter
        self._llm = llm
        self._policy_version = policy_version
        self._resume_max_bytes = resume_max_bytes
        self._extract_slots = asyncio.Semaphore(MAX_CONCURRENT_EXTRACTIONS)

    @property
    def policy_version(self) -> str:
        return self._policy_version

    async def start(self, telegram_id: int, utm_source: str | None = None) -> UserState:
        async with self._sessions.begin() as session:
            user, created = await users_repo.get_or_create(session, telegram_id, utm_source)
            await events_repo.add_event(session, user.id, EVENT_ONBOARDING_STARTED)
            profile = None if created else await profiles_repo.get_profile(session, user.id)
            return UserState(
                has_consent=self._consent_valid(user),
                # An unconfirmed draft does not count: onboarding starts over.
                has_profile=profile is not None and profile.confirmed_at is not None,
            )

    def _consent_valid(self, user: User | None) -> bool:
        """Consent for an older policy version must be given again."""
        return (
            user is not None
            and user.consent_at is not None
            and user.policy_version == self._policy_version
        )

    async def give_consent(self, telegram_id: int) -> None:
        async with self._sessions.begin() as session:
            user, _ = await users_repo.get_or_create(session, telegram_id)
            await users_repo.set_consent(session, user, datetime.now(UTC), self._policy_version)
            await events_repo.add_event(
                session, user.id, EVENT_CONSENT_GIVEN, {"policy_version": self._policy_version}
            )
            logger.info("consent given user_id=%s", user.id)

    async def has_consent(self, telegram_id: int) -> bool:
        async with self._sessions() as session:
            return self._consent_valid(await users_repo.get_by_telegram_id(session, telegram_id))

    async def _consented_user_id(self, session: AsyncSession, telegram_id: int) -> int:
        user = await users_repo.get_by_telegram_id(session, telegram_id)
        if user is None or not self._consent_valid(user):
            raise ConsentRequiredError
        return user.id

    async def _check_parse_limit(self, telegram_id: int) -> None:
        if self._parse_limiter is not None and not await self._parse_limiter.allow(
            f"parse:{telegram_id}"
        ):
            raise ParseLimitError

    async def resume_from_file(self, telegram_id: int, data: bytes) -> Profile:
        """Extract, clean, store and parse a resume file. Raises ResumeError or LLMError."""
        await self._check_parse_limit(telegram_id)
        async with self._extract_slots:
            try:
                kind, text = await asyncio.wait_for(
                    asyncio.to_thread(extract_file_text, data, self._resume_max_bytes),
                    timeout=EXTRACT_TIMEOUT_SECONDS,
                )
            except TimeoutError as exc:
                logger.warning("resume extraction timed out (%d bytes)", len(data))
                raise ResumeError(ResumeErrorCode.TOO_COMPLEX) from exc
        return await self._process_resume(telegram_id, kind, text)

    async def resume_from_text(self, telegram_id: int, raw: str) -> Profile:
        text = check_text(raw)
        await self._check_parse_limit(telegram_id)
        return await self._process_resume(telegram_id, ResumeKind.TEXT, text)

    async def _process_resume(self, telegram_id: int, kind: ResumeKind, text: str) -> Profile:
        clean = strip_contacts(text)
        async with self._sessions.begin() as session:
            user_id = await self._consented_user_id(session, telegram_id)
            await profiles_repo.add_resume(session, user_id, kind.value, clean)
            await events_repo.add_event(session, user_id, EVENT_RESUME_UPLOADED, {"kind": kind})
        logger.info("resume stored user_id=%s kind=%s chars=%d", user_id, kind, len(clean))
        profile = await parse_resume(self._llm, clean, user_id=user_id)
        await self.save_draft(telegram_id, profile)
        return profile

    async def profile_from_form(
        self,
        telegram_id: int,
        role: str,
        experience_years: float,
        skills: list[str],
        salary_min: int | None,
    ) -> Profile:
        clean_role = clean_user_input(role)
        profile = Profile(
            roles=[clean_role] if clean_role else [],
            skills=[clean for skill in skills if (clean := clean_user_input(skill))],
            experience_years=experience_years,
            level=level_for_years(experience_years),
            salary_min=salary_min,
            salary_currency="RUB" if salary_min else None,
        )
        async with self._sessions.begin() as session:
            user_id = await self._consented_user_id(session, telegram_id)
            await events_repo.add_event(
                session, user_id, EVENT_RESUME_UPLOADED, {"kind": ResumeKind.FORM}
            )
        await self.save_draft(telegram_id, profile)
        return profile

    async def save_draft(self, telegram_id: int, profile: Profile) -> None:
        """Store a profile that the user has not confirmed yet."""
        await self._save(telegram_id, profile, confirmed=False)

    async def confirm(self, telegram_id: int, profile: Profile) -> None:
        await self._save(telegram_id, profile, confirmed=True)

    async def _save(self, telegram_id: int, profile: Profile, confirmed: bool) -> None:
        async with self._sessions.begin() as session:
            user_id = await self._consented_user_id(session, telegram_id)
            existing = await profiles_repo.get_profile(session, user_id)
            was_confirmed = existing is not None and existing.confirmed_at is not None
            data = profile.model_dump(mode="json")
            if existing is not None and existing.data == data and was_confirmed == confirmed:
                return  # nothing changed: keep the version (it keys the ranking cache)
            await profiles_repo.save_profile(
                session, user_id, data, datetime.now(UTC) if confirmed else None
            )
            if confirmed and not was_confirmed:
                await events_repo.add_event(session, user_id, EVENT_PROFILE_CONFIRMED)

    async def get_profile(self, telegram_id: int) -> StoredProfile | None:
        async with self._sessions() as session:
            user = await users_repo.get_by_telegram_id(session, telegram_id)
            if user is None:
                return None
            row = await profiles_repo.get_profile(session, user.id)
            if row is None:
                return None
            return StoredProfile(
                profile=Profile.model_validate(row.data),
                version=row.version,
                confirmed=row.confirmed_at is not None,
            )

    async def stored_data(self, telegram_id: int) -> StoredData | None:
        async with self._sessions() as session:
            user = await users_repo.get_by_telegram_id(session, telegram_id)
            if user is None:
                return None
            return StoredData(
                consent_at=user.consent_at,
                policy_version=user.policy_version,
                resumes=await profiles_repo.count_resumes(session, user.id),
                has_profile=await profiles_repo.get_profile(session, user.id) is not None,
                vacancies_shown=await matching_repo.count_shown(session, user.id),
            )

    async def delete_user(self, telegram_id: int) -> bool:
        """Delete the user and everything linked to them (cascade). Returns False if absent."""
        async with self._sessions.begin() as session:
            deleted = await users_repo.delete_by_telegram_id(session, telegram_id)
        logger.info("user deleted: %s", deleted)
        return deleted

"""Vacancy digest: pre-filter and full-text candidates from the database, LLM rank, top 5.

The bot never reaches vacancy sources here: everything comes from our own tables.
Logs carry only internal user ids and counts.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.limits import RateLimiter
from app.core.matching import matched_skills, search_terms, source_label, unique_by_dedup_key
from app.core.service import clean_user_input
from app.core.vacancies import is_showable
from app.db.models import Vacancy
from app.db.repositories import events as events_repo
from app.db.repositories import matching as matching_repo
from app.db.repositories import profiles as profiles_repo
from app.db.repositories import users as users_repo
from app.db.repositories.vacancies import count_llm_calls_since
from app.llm.client import LLMClient
from app.llm.schemas import Profile
from app.llm.tasks import RANK_FEEDBACK_TITLES, RANK_VERSION, RankVacancy, rank

logger = logging.getLogger(__name__)

DIGEST_SIZE = 5
RANK_TASK = "rank"
EVENT_DIGEST_SHOWN = "digest_shown"
EVENT_VACANCY_FEEDBACK = "vacancy_feedback"


class NoProfileError(Exception):
    """The user has no confirmed profile (or no valid consent) to search with."""


class SearchLimitError(Exception):
    """Too many searches for this user in the current window."""


class SearchBusyError(Exception):
    """A search for this user is already running (a double tap on "Ещё 5")."""


@dataclass(frozen=True)
class VacancyCard:
    vacancy_id: uuid.UUID
    title: str
    company: str | None
    url: str
    source: str
    published_at: datetime | None
    salary_from: int | None
    salary_to: int | None
    currency: str | None
    geo_restriction: str | None
    # From rank; None when the card comes from full-text order (LLM unavailable).
    score: int | None
    reason: str | None
    matched_skills: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Digest:
    cards: list[VacancyCard]
    # More candidates are left for "Ещё 5".
    has_more: bool


@dataclass(frozen=True)
class SearchSettings:
    threshold: float
    candidates: int = 50
    rank_per_search: int = 15
    rank_batch_size: int = 10
    rank_timeout_seconds: float = 10.0
    rank_daily_limit: int = 60
    min_score: int = 50


def _rank_input(vacancy: Vacancy) -> RankVacancy:
    return RankVacancy(
        title=vacancy.title,
        company=vacancy.company,
        description=vacancy.description,
        salary_from=vacancy.salary_from,
        salary_to=vacancy.salary_to,
        currency=vacancy.currency,
        experience_level=vacancy.experience_level,
        employment_type=vacancy.employment_type,
        geo_restriction=vacancy.geo_restriction,
        skills=list(vacancy.skills or []),
    )


def _card(vacancy: Vacancy, profile: Profile, score: tuple[int, str] | None) -> VacancyCard:
    return VacancyCard(
        vacancy_id=vacancy.id,
        title=vacancy.title,
        company=vacancy.company,
        url=vacancy.url,
        source=source_label(vacancy.source, vacancy.url),
        published_at=vacancy.published_at,
        salary_from=vacancy.salary_from,
        salary_to=vacancy.salary_to,
        currency=vacancy.currency,
        geo_restriction=vacancy.geo_restriction,
        score=score[0] if score else None,
        reason=score[1] if score else None,
        matched_skills=[] if score else matched_skills(profile, vacancy.title, vacancy.skills),
    )


class SearchService:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        settings: SearchSettings,
        policy_version: str,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._sessions = session_factory
        self._llm = llm
        self._settings = settings
        self._policy_version = policy_version
        self._limiter = limiter
        # Users with a search in progress: one at a time, or a double tap shows duplicates.
        self._running: set[int] = set()

    @property
    def rank_version(self) -> str:
        """Cache key part: a new prompt or another model re-ranks."""
        return f"{RANK_VERSION}:{self._llm.model}"

    async def _user_id(self, session: AsyncSession, telegram_id: int) -> int | None:
        user = await users_repo.get_by_telegram_id(session, telegram_id)
        if user is None or user.consent_at is None or user.policy_version != self._policy_version:
            return None
        return user.id

    async def search(self, telegram_id: int) -> Digest:
        """Next digest for the user: up to 5 vacancies not shown to them before.

        Raises NoProfileError, SearchLimitError, SearchBusyError.
        """
        if telegram_id in self._running:
            raise SearchBusyError
        # Marked before any await: updates are handled concurrently.
        self._running.add(telegram_id)
        try:
            if self._limiter is not None and not await self._limiter.allow(f"search:{telegram_id}"):
                raise SearchLimitError
            return await self._search(telegram_id)
        finally:
            self._running.discard(telegram_id)

    async def _search(self, telegram_id: int) -> Digest:
        started = time.monotonic()
        settings = self._settings
        async with self._sessions() as session:
            user_id = await self._user_id(session, telegram_id)
            row = await profiles_repo.get_profile(session, user_id) if user_id else None
            if user_id is None or row is None or row.confirmed_at is None:
                raise NoProfileError
            profile = Profile.model_validate(row.data)
            profile_version = row.version
            found = await matching_repo.candidates(
                session,
                user_id=user_id,
                terms=search_terms(profile),
                threshold=settings.threshold,
                salary_min=profile.salary_min,
                salary_currency=profile.salary_currency,
                profile_version=profile_version,
                rank_version=self.rank_version,
                min_score=settings.min_score,
                limit=settings.candidates,
            )
            # The single show rule, checked again on the loaded rows.
            found = [
                vacancy
                for vacancy in found
                if is_showable(
                    vacancy.remote_status,
                    vacancy.remote_confidence,
                    vacancy.is_active,
                    settings.threshold,
                )
            ]
            candidates = unique_by_dedup_key(found)
            cached = await matching_repo.cached_rankings(
                session,
                user_id=user_id,
                profile_version=profile_version,
                rank_version=self.rank_version,
                vacancy_ids=[vacancy.id for vacancy in candidates],
            )
            liked, disliked = await matching_repo.feedback_titles(
                session, user_id=user_id, limit=RANK_FEEDBACK_TITLES
            )
            calls_left = settings.rank_daily_limit - await count_llm_calls_since(
                session,
                RANK_TASK,
                datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0),
            )

        scores: dict[uuid.UUID, tuple[int, str]] = {
            vid: (ranking.score, ranking.reason) for vid, ranking in cached.items()
        }
        fresh, llm_ok = await self._rank_until_enough(
            user_id, profile, candidates, scores, liked, disliked, calls_left, started
        )
        scores.update(fresh)

        order = {vacancy.id: index for index, vacancy in enumerate(candidates)}
        good = sorted(
            (v for v in candidates if v.id in scores and scores[v.id][0] >= settings.min_score),
            key=lambda v: (-scores[v.id][0], order[v.id]),
        )
        unscored = [v for v in candidates if v.id not in scores]
        chosen = good[:DIGEST_SIZE]
        fallback: list[Vacancy] = []
        if len(chosen) < DIGEST_SIZE and not llm_ok:
            # The LLM could not score everything in time: fill up in full-text order.
            fallback = unscored[: DIGEST_SIZE - len(chosen)]
        cards = [_card(v, profile, scores[v.id]) for v in chosen]
        cards += [_card(v, profile, None) for v in fallback]
        has_more = (
            len(good) > len(chosen)
            or len(unscored) > len(fallback)
            # The candidate list was cut: rejected ones drop out, the next search goes deeper.
            or len(found) >= settings.candidates
        )

        async with self._sessions.begin() as session:
            await matching_repo.save_rankings(
                session,
                user_id=user_id,
                profile_version=profile_version,
                rank_version=self.rank_version,
                scores=fresh,
            )
            await matching_repo.purge_old_rankings(
                session,
                user_id=user_id,
                profile_version=profile_version,
                rank_version=self.rank_version,
            )
            # Marked before the cards are sent: a Telegram failure loses them rather than
            # showing them twice.
            await matching_repo.mark_shown(
                session,
                user_id=user_id,
                vacancy_ids=[card.vacancy_id for card in cards],
                now=datetime.now(UTC),
            )
            elapsed_ms = int((time.monotonic() - started) * 1000)
            await events_repo.add_event(
                session,
                user_id,
                EVENT_DIGEST_SHOWN,
                {
                    "shown": len(cards),
                    "unranked": len(fallback),
                    "candidates": len(candidates),
                    "ms": elapsed_ms,
                },
            )
        logger.info(
            "digest user_id=%s candidates=%d cached=%d ranked=%d shown=%d unranked=%d ms=%d",
            user_id,
            len(candidates),
            len(cached),
            len(fresh),
            len(cards),
            len(fallback),
            elapsed_ms,
        )
        return Digest(cards=cards, has_more=has_more)

    async def _rank_until_enough(
        self,
        user_id: int,
        profile: Profile,
        candidates: Sequence[Vacancy],
        scores: dict[uuid.UUID, tuple[int, str]],
        liked: Sequence[str],
        disliked: Sequence[str],
        calls_left: int,
        started: float,
    ) -> tuple[dict[uuid.UUID, tuple[int, str]], bool]:
        """Score unscored candidates in full-text order until 5 pass, time or quota runs out.

        Returns new scores and whether the LLM did everything that was needed.
        """
        settings = self._settings
        deadline = started + settings.rank_timeout_seconds
        fresh: dict[uuid.UUID, tuple[int, str]] = {}
        # Each vacancy goes to the LLM at most once per search, answered or not.
        attempted: set[uuid.UUID] = set()

        def enough() -> bool:
            passed = sum(
                1
                for v in candidates
                if (s := fresh.get(v.id) or scores.get(v.id)) and s[0] >= settings.min_score
            )
            return passed >= DIGEST_SIZE

        while not enough():
            pending = [v for v in candidates if v.id not in scores and v.id not in attempted]
            if not pending:
                # Vacancies the model skipped stay unscored: the fallback may show them.
                return fresh, all(v.id in scores or v.id in fresh for v in candidates)
            batch_count = min(
                -(-min(len(pending), settings.rank_per_search) // settings.rank_batch_size),
                calls_left,
            )
            remaining = deadline - time.monotonic()
            if batch_count <= 0 or remaining <= 0:
                if batch_count <= 0:
                    logger.warning("rank daily limit reached, user_id=%s", user_id)
                return fresh, False
            pool = pending[: min(settings.rank_per_search, batch_count * settings.rank_batch_size)]
            batches = [
                pool[i : i + settings.rank_batch_size]
                for i in range(0, len(pool), settings.rank_batch_size)
            ]
            calls_left -= len(batches)
            attempted.update(v.id for v in pool)
            round_scores, complete = await self._rank_round(
                user_id, profile, batches, liked, disliked, remaining
            )
            fresh.update(round_scores)
            if not complete:
                return fresh, False
        return fresh, True

    async def _rank_round(
        self,
        user_id: int,
        profile: Profile,
        batches: Sequence[Sequence[Vacancy]],
        liked: Sequence[str],
        disliked: Sequence[str],
        wait_seconds: float,
    ) -> tuple[dict[uuid.UUID, tuple[int, str]], bool]:
        """Run batches in parallel; whatever is not back by the timeout is dropped."""
        tasks = [
            asyncio.create_task(
                rank(
                    self._llm,
                    profile,
                    [_rank_input(v) for v in batch],
                    liked=liked,
                    disliked=disliked,
                    user_id=user_id,
                )
            )
            for batch in batches
        ]
        done, pending = await asyncio.wait(tasks, timeout=wait_seconds)
        for task in pending:
            task.cancel()
        if pending:
            # Let cancelled calls record themselves in llm_calls (the daily limit counts them).
            await asyncio.gather(*pending, return_exceptions=True)
            logger.warning(
                "rank timed out: %d of %d calls, user_id=%s", len(pending), len(tasks), user_id
            )
        scores: dict[uuid.UUID, tuple[int, str]] = {}
        complete = not pending
        for batch, task in zip(batches, tasks, strict=True):
            if task not in done:
                continue
            try:
                answers = task.result()
            except Exception as exc:  # any failure means "no LLM", never a broken digest
                logger.warning("rank failed (%s), user_id=%s", type(exc).__name__, user_id)
                complete = False
                continue
            for index, answer in answers.items():
                # The reason is model output shown to the user: no contacts or links in it.
                reason = clean_user_input(answer.reason)
                if reason:
                    scores[batch[index].id] = (answer.score, reason)
            if len(answers) < len(batch):
                complete = False
        return scores, complete

    async def feedback(self, telegram_id: int, vacancy_id: uuid.UUID, value: int) -> bool:
        """Store 👍 (1) / 👎 (-1). Returns False if there is no such user or vacancy."""
        if value not in (1, -1):
            raise ValueError("feedback must be 1 or -1")
        async with self._sessions.begin() as session:
            user_id = await self._user_id(session, telegram_id)
            if user_id is None:
                return False
            stored = await matching_repo.set_feedback(
                session, user_id=user_id, vacancy_id=vacancy_id, value=value, now=datetime.now(UTC)
            )
            if stored:
                await events_repo.add_event(
                    session, user_id, EVENT_VACANCY_FEEDBACK, {"value": value}
                )
            return stored

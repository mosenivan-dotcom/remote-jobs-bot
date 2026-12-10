"""Search candidates, the rank cache, shown vacancies and feedback."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from functools import reduce

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import UserVacancy, Vacancy, VacancyRanking
from app.db.repositories.vacancies import showable_clause

SEARCH_CONFIG = "russian"
DEFAULT_CURRENCY = "RUB"


def salary_clause(salary_min: int | None, currency: str | None) -> ColumnElement[bool]:
    """Salary not below the user's minimum, not stated, or in another currency.

    A vacancy without a currency is taken as roubles, like a profile without one.
    """
    if not salary_min:
        return true()
    top = func.coalesce(Vacancy.salary_to, Vacancy.salary_from)
    return or_(
        top.is_(None),
        func.coalesce(Vacancy.currency, DEFAULT_CURRENCY) != (currency or DEFAULT_CURRENCY),
        top >= salary_min,
    )


def _tsquery(terms: Sequence[str]) -> ColumnElement[object]:
    """Any of the terms: each term is a phrase whose words must all match (plainto)."""
    queries = [func.plainto_tsquery(SEARCH_CONFIG, term) for term in terms]
    return reduce(lambda left, right: left.op("||")(right), queries)


async def candidates(
    session: AsyncSession,
    *,
    user_id: int,
    terms: Sequence[str],
    threshold: float,
    salary_min: int | None,
    salary_currency: str | None,
    profile_version: int,
    rank_version: str,
    min_score: int,
    limit: int,
) -> list[Vacancy]:
    """Pre-filter and full-text selection, best text match first.

    Only showable vacancies (the single show rule), not yet shown or rated by the user,
    and not already scored below min_score for this profile version.
    """
    if not terms:
        return []
    query = _tsquery(terms)
    text_rank = func.ts_rank_cd(Vacancy.search_tsv, query)
    # Shown or rated, including copies of the same vacancy from other channels.
    shown = aliased(Vacancy)
    seen = (
        exists()
        .where(
            UserVacancy.user_id == user_id,
            UserVacancy.vacancy_id == shown.id,
            shown.dedup_key == Vacancy.dedup_key,
        )
        .correlate(Vacancy)
    )
    rejected = exists().where(
        VacancyRanking.user_id == user_id,
        VacancyRanking.vacancy_id == Vacancy.id,
        VacancyRanking.profile_version == profile_version,
        VacancyRanking.rank_version == rank_version,
        VacancyRanking.score < min_score,
    )
    result = await session.execute(
        select(Vacancy)
        .where(
            showable_clause(threshold),
            Vacancy.search_tsv.op("@@")(query),
            salary_clause(salary_min, salary_currency),
            ~seen,
            ~rejected,
        )
        .order_by(
            text_rank.desc(),
            func.coalesce(Vacancy.published_at, Vacancy.collected_at).desc(),
            Vacancy.id,
        )
        .limit(limit)
    )
    return list(result.scalars())


async def cached_rankings(
    session: AsyncSession,
    *,
    user_id: int,
    profile_version: int,
    rank_version: str,
    vacancy_ids: Sequence[uuid.UUID],
) -> dict[uuid.UUID, VacancyRanking]:
    if not vacancy_ids:
        return {}
    result = await session.execute(
        select(VacancyRanking).where(
            VacancyRanking.user_id == user_id,
            VacancyRanking.profile_version == profile_version,
            VacancyRanking.rank_version == rank_version,
            VacancyRanking.vacancy_id.in_(vacancy_ids),
        )
    )
    return {row.vacancy_id: row for row in result.scalars()}


async def save_rankings(
    session: AsyncSession,
    *,
    user_id: int,
    profile_version: int,
    rank_version: str,
    scores: dict[uuid.UUID, tuple[int, str]],
) -> None:
    if not scores:
        return
    rows = [
        {
            "user_id": user_id,
            "profile_version": profile_version,
            "vacancy_id": vacancy_id,
            "rank_version": rank_version,
            "score": score,
            "reason": reason,
        }
        for vacancy_id, (score, reason) in scores.items()
    ]
    await session.execute(insert(VacancyRanking).values(rows).on_conflict_do_nothing())


async def purge_old_rankings(
    session: AsyncSession, *, user_id: int, profile_version: int, rank_version: str
) -> None:
    """Rankings of older profile versions or prompts will never be read again."""
    await session.execute(
        delete(VacancyRanking).where(
            VacancyRanking.user_id == user_id,
            or_(
                VacancyRanking.profile_version != profile_version,
                VacancyRanking.rank_version != rank_version,
            ),
        )
    )


async def mark_shown(
    session: AsyncSession, *, user_id: int, vacancy_ids: Sequence[uuid.UUID], now: datetime
) -> None:
    if not vacancy_ids:
        return
    statement = insert(UserVacancy).values(
        [{"user_id": user_id, "vacancy_id": vid, "shown_at": now} for vid in vacancy_ids]
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["user_id", "vacancy_id"],
            set_={"shown_at": func.coalesce(UserVacancy.shown_at, statement.excluded.shown_at)},
        )
    )


async def set_feedback(
    session: AsyncSession, *, user_id: int, vacancy_id: uuid.UUID, value: int, now: datetime
) -> bool:
    """Store 👍 (1) or 👎 (-1) for a vacancy shown to the user; False if it was not shown."""
    result = await session.execute(
        update(UserVacancy)
        .where(UserVacancy.user_id == user_id, UserVacancy.vacancy_id == vacancy_id)
        .values(feedback=value, feedback_at=now)
        .returning(UserVacancy.vacancy_id)
    )
    return result.scalar_one_or_none() is not None


async def count_shown(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.count()).select_from(UserVacancy).where(UserVacancy.user_id == user_id)
    )
    return int(result.scalar_one())


async def feedback_titles(
    session: AsyncSession, *, user_id: int, limit: int
) -> tuple[list[str], list[str]]:
    """Titles of the latest liked and disliked vacancies (hints for rank)."""

    async def titles(value: int) -> list[str]:
        result = await session.execute(
            select(Vacancy.title)
            .join(UserVacancy, and_(UserVacancy.vacancy_id == Vacancy.id))
            .where(UserVacancy.user_id == user_id, UserVacancy.feedback == value)
            .order_by(UserVacancy.feedback_at.desc())
            .limit(limit)
        )
        return list(result.scalars())

    return await titles(1), await titles(-1)

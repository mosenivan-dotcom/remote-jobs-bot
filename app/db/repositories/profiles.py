"""Profile and resume persistence."""

from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Profile, Resume


async def add_resume(session: AsyncSession, user_id: int, source: str, text: str) -> Resume:
    resume = Resume(user_id=user_id, source=source, text=text)
    session.add(resume)
    await session.flush()
    return resume


async def count_resumes(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.count()).select_from(Resume).where(Resume.user_id == user_id)
    )
    return int(result.scalar_one())


async def get_profile(session: AsyncSession, user_id: int) -> Profile | None:
    result = await session.execute(select(Profile).where(Profile.user_id == user_id))
    return result.scalar_one_or_none()


async def save_profile(
    session: AsyncSession, user_id: int, data: dict[str, Any], confirmed_at: datetime | None
) -> Profile:
    """Create or replace the profile; the version grows on every save."""
    profile = await get_profile(session, user_id)
    if profile is None:
        profile = Profile(user_id=user_id, version=1, data=data, confirmed_at=confirmed_at)
        session.add(profile)
    else:
        profile.version += 1
        profile.data = data
        profile.confirmed_at = confirmed_at
    await session.flush()
    return profile

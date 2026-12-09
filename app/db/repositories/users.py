"""User persistence."""

from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import User


async def get_by_telegram_id(session: AsyncSession, telegram_id: int) -> User | None:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    return result.scalar_one_or_none()


async def get_or_create(
    session: AsyncSession, telegram_id: int, utm_source: str | None = None
) -> tuple[User, bool]:
    """Return the user and whether it was created now."""
    user = await get_by_telegram_id(session, telegram_id)
    if user is not None:
        return user, False
    user = User(telegram_id=telegram_id, utm_source=utm_source)
    session.add(user)
    await session.flush()
    return user, True


async def set_consent(session: AsyncSession, user: User, at: datetime, policy_version: str) -> None:
    user.consent_at = at
    user.policy_version = policy_version
    await session.flush()


async def delete_by_telegram_id(session: AsyncSession, telegram_id: int) -> bool:
    """Delete the user; all dependent rows go with it via ON DELETE CASCADE."""
    result = await session.execute(
        delete(User).where(User.telegram_id == telegram_id).returning(User.id)
    )
    return result.scalar_one_or_none() is not None

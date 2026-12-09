"""Usage limits. Every limit lives here; the bot asks core instead of counting itself.

Tier limits (digests per week, AI services) are added in stage 6.
"""

from typing import Protocol


class CounterStore(Protocol):
    """Subset of the Redis client used by the limiter."""

    async def incr(self, name: str) -> int: ...

    async def expire(self, name: str, time: int) -> bool: ...


class RateLimiter:
    """Fixed-window rate limit per key (e.g. per Telegram user)."""

    def __init__(self, store: CounterStore, limit: int, window_seconds: int) -> None:
        self._store = store
        self._limit = limit
        self._window = window_seconds

    async def allow(self, key: str) -> bool:
        """Count a hit and tell whether it is within the limit."""
        name = f"rate:{key}"
        count = await self._store.incr(name)
        if count == 1:
            await self._store.expire(name, self._window)
        return count <= self._limit

"""Analytics events and LLM call metrics."""

from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Event, LLMCall


async def add_event(
    session: AsyncSession, user_id: int | None, name: str, props: dict[str, Any] | None = None
) -> None:
    """Record a funnel event. props must not contain personal data."""
    session.add(Event(user_id=user_id, name=name, props=props or {}))
    await session.flush()


async def add_llm_call(
    session: AsyncSession,
    *,
    user_id: int | None,
    task: str,
    provider: str,
    model: str,
    prompt_version: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_usd: Decimal,
    latency_ms: int,
    ok: bool,
) -> None:
    session.add(
        LLMCall(
            user_id=user_id,
            task=task,
            provider=provider,
            model=model,
            prompt_version=prompt_version,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
            ok=ok,
        )
    )
    await session.flush()

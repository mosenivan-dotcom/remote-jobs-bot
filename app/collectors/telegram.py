"""Telegram channel collector on Telethon (official MTProto API, a separate user account).

Reads only public channels from app/collectors/channels.py, oldest first from the last stored
message id (or from `since` on the first run), at most N posts per channel per run: a long
gap is caught up over several runs instead of being skipped. Never logs post texts.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from telethon import TelegramClient, errors

logger = logging.getLogger(__name__)

SOURCE = "telegram"


@dataclass(frozen=True)
class RawPost:
    channel: str
    message_id: int
    posted_at: datetime
    edited_at: datetime | None
    text: str


class PostSource(Protocol):
    """What the collector needs from Telegram; Telethon in production, a fake in tests."""

    def iter_posts(
        self, channel: str, min_id: int, limit: int, since: datetime | None
    ) -> AsyncIterator[RawPost]:
        """Posts with id > min_id, oldest first; on a first run (since set) from that date."""
        ...


class FloodWaitTooLongError(Exception):
    """Telegram asked to wait longer than we are willing to; stop this run."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"flood wait {seconds}s")
        self.seconds = seconds


@dataclass
class CollectResult:
    posts: list[RawPost] = field(default_factory=list)
    channels_ok: int = 0
    errors: int = 0
    stopped_by_flood_wait: bool = False


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def collect(
    source: PostSource,
    channels: Sequence[str],
    last_ids: Mapping[str, int],
    since: datetime,
    max_posts_per_channel: int,
    pause_seconds: float = 0.0,
) -> CollectResult:
    """Fetch new text posts of every channel. A broken channel does not stop the others."""
    result = CollectResult()
    for index, channel in enumerate(channels):
        if index and pause_seconds:
            await asyncio.sleep(pause_seconds)
        min_id = last_ids.get(channel, 0)
        first_run = min_id == 0
        fetched = 0
        try:
            async for post in source.iter_posts(
                channel, min_id, max_posts_per_channel, since if first_run else None
            ):
                # The first run of a channel goes back only to `since`.
                if first_run and post.posted_at < since:
                    continue
                if post.text.strip():
                    result.posts.append(post)
                    fetched += 1
        except FloodWaitTooLongError as exc:
            logger.warning("telegram flood wait %ss on %s, stopping the run", exc.seconds, channel)
            result.errors += 1
            result.stopped_by_flood_wait = True
            break
        except Exception as exc:  # one bad channel must not break the run
            logger.warning("telegram channel %s failed: %s", channel, type(exc).__name__)
            result.errors += 1
            continue
        result.channels_ok += 1
        logger.info("telegram channel %s: %d new posts", channel, fetched)
    return result


class TelethonSource:
    """PostSource backed by a logged-in Telethon client."""

    def __init__(self, client: Any) -> None:
        self._client = client

    async def iter_posts(
        self, channel: str, min_id: int, limit: int, since: datetime | None
    ) -> AsyncIterator[RawPost]:
        try:
            async for message in self._client.iter_messages(
                channel, limit=limit, min_id=min_id, offset_date=since, reverse=True
            ):
                text = getattr(message, "message", None) or ""
                if not text or message.date is None:
                    continue
                yield RawPost(
                    channel=channel,
                    message_id=int(message.id),
                    posted_at=_aware(message.date) or datetime.now(UTC),
                    edited_at=_aware(getattr(message, "edit_date", None)),
                    text=text,
                )
        except errors.FloodWaitError as exc:
            raise FloodWaitTooLongError(int(exc.seconds)) from exc


def create_client(session_path: str, api_id: int, api_hash: str, flood_wait_max: int) -> Any:
    """Telethon client; FloodWait up to flood_wait_max seconds is slept through by Telethon."""
    Path(session_path).parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(session_path, api_id, api_hash)
    client.flood_sleep_threshold = flood_wait_max
    return client

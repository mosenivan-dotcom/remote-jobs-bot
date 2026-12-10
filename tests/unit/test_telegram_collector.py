"""Telegram collector logic with fake sources (no Telegram connection)."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from telethon import errors

from app.collectors.channels import CHANNELS
from app.collectors.telegram import (
    FloodWaitTooLongError,
    RawPost,
    TelethonSource,
    collect,
)

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


def post(channel: str, message_id: int, days_ago: float, text: str = "Вакансия") -> RawPost:
    return RawPost(channel, message_id, NOW - timedelta(days=days_ago), None, text)


class FakeSource:
    def __init__(self, posts: dict[str, list[RawPost]], fail: dict[str, Exception]) -> None:
        self.posts = posts
        self.fail = fail
        self.calls: list[tuple[str, int, int]] = []

    async def iter_posts(self, channel: str, min_id: int, limit: int) -> AsyncIterator[RawPost]:
        self.calls.append((channel, min_id, limit))
        for item in self.posts.get(channel, [])[:limit]:
            if item.message_id <= min_id:
                return
            yield item
        if channel in self.fail:
            raise self.fail[channel]


def test_channel_list_is_clean() -> None:
    assert len(CHANNELS) == len(set(CHANNELS))
    assert all(name == name.strip().lstrip("@") for name in CHANNELS)


async def test_first_run_goes_back_to_since_and_skips_empty_posts() -> None:
    source = FakeSource(
        {"a": [post("a", 5, 1), post("a", 4, 2, text="  "), post("a", 3, 20), post("a", 2, 30)]},
        {},
    )
    result = await collect(
        source, ["a"], {}, since=NOW - timedelta(days=14), max_posts_per_channel=10
    )
    assert [p.message_id for p in result.posts] == [5]
    assert result.channels_ok == 1


async def test_next_run_reads_only_new_posts() -> None:
    source = FakeSource({"a": [post("a", 7, 0), post("a", 6, 40), post("a", 5, 41)]}, {})
    result = await collect(
        source, ["a"], {"a": 5}, since=NOW - timedelta(days=14), max_posts_per_channel=10
    )
    # Old posts above the cursor are kept: `since` applies only to the first run.
    assert [p.message_id for p in result.posts] == [7, 6]
    assert source.calls == [("a", 5, 10)]


async def test_broken_channel_does_not_stop_others() -> None:
    source = FakeSource({"b": [post("b", 1, 0)]}, {"a": ValueError("no such channel")})
    result = await collect(
        source, ["a", "b"], {}, since=NOW - timedelta(days=1), max_posts_per_channel=5
    )
    assert result.errors == 1
    assert [p.channel for p in result.posts] == ["b"]


async def test_long_flood_wait_stops_the_run() -> None:
    source = FakeSource({"b": [post("b", 1, 0)]}, {"a": FloodWaitTooLongError(3600)})
    result = await collect(
        source, ["a", "b"], {}, since=NOW - timedelta(days=1), max_posts_per_channel=5
    )
    assert result.stopped_by_flood_wait
    assert result.posts == []


@dataclass
class FakeMessage:
    id: int
    message: str | None
    date: datetime | None
    edit_date: datetime | None = None


class FakeClient:
    def __init__(self, messages: list[FakeMessage], flood: bool = False) -> None:
        self.messages = messages
        self.flood = flood
        self.kwargs: dict[str, Any] = {}

    async def iter_messages(self, channel: str, **kwargs: Any) -> AsyncIterator[FakeMessage]:
        self.kwargs = {"channel": channel, **kwargs}
        for message in self.messages:
            yield message
        if self.flood:
            raise errors.FloodWaitError(request=None, capture=600)


async def test_telethon_source_maps_messages() -> None:
    naive = datetime(2026, 12, 9, 10)
    client = FakeClient(
        [
            FakeMessage(3, "Текст", naive, naive),
            FakeMessage(2, None, naive),
            FakeMessage(1, "x", None),
        ]
    )
    posts = [p async for p in TelethonSource(client).iter_posts("zdemcv", 1, 50)]
    assert client.kwargs == {"channel": "zdemcv", "limit": 50, "min_id": 1}
    assert len(posts) == 1
    assert posts[0].message_id == 3
    assert posts[0].posted_at.tzinfo is not None
    assert posts[0].edited_at is not None and posts[0].edited_at.tzinfo is not None


async def test_telethon_flood_wait_is_translated() -> None:
    client = FakeClient([], flood=True)
    with pytest.raises(FloodWaitTooLongError) as caught:
        _ = [p async for p in TelethonSource(client).iter_posts("a", 0, 5)]
    assert caught.value.seconds == 600

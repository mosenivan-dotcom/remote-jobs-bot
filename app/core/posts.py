"""From channel posts to vacancies: storing cleaned posts and the extract_vacancy step.

Logs carry only post ids and counters, never post texts.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.vacancies import clean_post_text, dedup_key, post_url, prefilter, verify_remote
from app.db.models import ChannelPost
from app.db.repositories import vacancies as repo
from app.llm.client import LLMClient, LLMError, LLMUnavailableError
from app.llm.schemas import ExtractedVacancy, PostExtraction
from app.llm.tasks import EXTRACT_VACANCY_VERSION, extract_vacancy

logger = logging.getLogger(__name__)

SOURCE = "telegram"
TASK = "extract_vacancy"
EXTRACTOR_VERSION = f"{TASK}.{EXTRACT_VACANCY_VERSION}"
MAX_ATTEMPTS = 3
# Posts read per run for each allowed LLM call: most of them are skipped by the rules.
PREFETCH_FACTOR = 10


@dataclass(frozen=True)
class NewPost:
    channel: str
    message_id: int
    posted_at: datetime
    edited_at: datetime | None
    text: str


async def store_posts(session: AsyncSession, posts: Sequence[NewPost], max_chars: int) -> int:
    """Clean posts (contacts and links removed) and store the new ones."""
    rows = [
        {
            "channel": post.channel,
            "message_id": post.message_id,
            "posted_at": post.posted_at,
            "edited_at": post.edited_at,
            "text": clean_post_text(post.text, max_chars),
        }
        for post in posts
    ]
    return await repo.add_posts(session, rows)


@dataclass
class ProcessStats:
    skipped: int = 0
    not_vacancy: int = 0
    vacancy_posts: int = 0
    vacancies_new: int = 0
    failed: int = 0
    stopped_by_limit: bool = False


def _vacancy_row(
    post: ChannelPost, index: int, item: ExtractedVacancy, single: bool, ttl_days: int
) -> dict[str, Any]:
    verdict = verify_remote(
        item.remote_status, item.remote_confidence, item.remote_quote, post.text
    )
    salary_from, salary_to = item.salary_from, item.salary_to
    if salary_from is not None and salary_to is not None and salary_from > salary_to:
        salary_from, salary_to = salary_to, salary_from
    return {
        "source": SOURCE,
        "source_id": f"{post.channel}/{post.message_id}/{index}",
        "url": post_url(post.channel, post.message_id),
        "title": item.title,
        "company": item.company,
        # A single-vacancy post is the description itself; a digest gets the item summary.
        "description": post.text if single else item.summary,
        "salary_from": salary_from,
        "salary_to": salary_to,
        "currency": item.currency,
        "salary_gross": item.salary_gross,
        "employment_type": item.employment_type,
        "experience_level": item.experience_level,
        "skills": item.skills,
        "remote_status": verdict.status,
        "remote_confidence": verdict.confidence,
        "remote_quote": item.remote_quote,
        "geo_restriction": item.geo_restriction,
        "extractor_version": EXTRACTOR_VERSION,
        "post_id": post.id,
        "published_at": post.posted_at,
        "expires_at": post.posted_at + timedelta(days=ttl_days),
        "dedup_key": dedup_key(item.title, item.company, salary_from, salary_to),
        "is_active": True,
        "raw": {
            "channel": post.channel,
            "message_id": post.message_id,
            "index": index,
            "extraction": item.model_dump(mode="json"),
        },
    }


class PostProcessor:
    """Runs pending posts through the pre-filter and extract_vacancy within a daily LLM cap."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        llm: LLMClient,
        daily_limit: int,
        ttl_days: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = session_factory
        self._llm = llm
        self._daily_limit = daily_limit
        self._ttl_days = ttl_days
        self._clock = clock

    async def _calls_left(self) -> int:
        now = self._clock()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        async with self._sessions() as session:
            used = await repo.count_llm_calls_since(session, TASK, day_start)
        return max(self._daily_limit - used, 0)

    async def process_pending(self, batch_size: int) -> ProcessStats:
        """Handle the newest pending posts: up to batch_size LLM calls per run.

        Newest first, so fresh vacancies are not stuck behind a backlog; posts older than
        the vacancy TTL are skipped without an LLM call. Rule-skipped posts do not count
        towards batch_size.
        """
        stats = ProcessStats()
        now = self._clock()
        async with self._sessions() as session:
            posts = await repo.pending_posts(session, batch_size * PREFETCH_FACTOR)
        calls_left = min(await self._calls_left(), batch_size)
        stale_before = now - timedelta(days=self._ttl_days)

        for post in posts:
            reason = "stale" if post.posted_at < stale_before else prefilter(post.text)
            if reason is not None:
                async with self._sessions.begin() as session:
                    await repo.set_post_status(
                        session, post.id, "skipped", now=self._clock(), skip_reason=reason
                    )
                stats.skipped += 1
                continue
            if calls_left <= 0:
                stats.stopped_by_limit = True
                break
            calls_left -= 1
            try:
                extraction = await extract_vacancy(self._llm, post.text, post.channel)
            except LLMUnavailableError:
                # Rate limit or outage: the post is fine, try it again on a later tick.
                stats.failed += 1
                logger.warning("extract_vacancy unavailable, post %s stays pending", post.id)
                break
            except LLMError:
                # The provider rejected this post or the model gave no valid answer twice.
                status = "failed" if post.attempts + 1 >= MAX_ATTEMPTS else "pending"
                async with self._sessions.begin() as session:
                    await repo.set_post_status(
                        session, post.id, status, now=self._clock(), count_attempt=True
                    )
                stats.failed += 1
                logger.warning("extract_vacancy gave no valid answer for post %s", post.id)
                continue
            stats.vacancies_new += await self._save(post, extraction, stats)
        return stats

    async def _save(
        self, post: ChannelPost, extraction: PostExtraction, stats: ProcessStats
    ) -> int:
        items = extraction.vacancies if extraction.is_vacancy_post else []
        new = 0
        async with self._sessions.begin() as session:
            for index, item in enumerate(items):
                row = _vacancy_row(
                    post, index, item, single=len(items) == 1, ttl_days=self._ttl_days
                )
                new += await repo.upsert_vacancy(session, row)
            # A reprocessed post may now hold fewer vacancies: hide the leftovers.
            await repo.deactivate_post_leftovers(session, post.id, keep=len(items))
            await repo.set_post_status(
                session,
                post.id,
                "vacancy" if items else "not_vacancy",
                now=self._clock(),
                extractor_version=EXTRACTOR_VERSION,
            )
        if items:
            stats.vacancy_posts += 1
        else:
            stats.not_vacancy += 1
        return new

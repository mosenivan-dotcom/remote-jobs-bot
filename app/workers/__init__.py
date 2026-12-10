"""Background jobs (arq): `make run-workers` runs the schedule, `python -m app.workers` one job."""

from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from app.config import get_settings
from app.workers.jobs import (
    collect_telegram,
    deactivate_vacancies,
    process_posts,
    shutdown,
    startup,
)

_settings = get_settings()
_collect_minutes = set(range(0, 60, _settings.collect_interval_minutes))


async def _on_startup(ctx: dict[str, Any]) -> None:
    ctx["settings"] = get_settings()
    await startup(ctx)


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(str(_settings.redis_url))
    # arq waits 1 s by default; on Windows "localhost" tries IPv6 first and misses it.
    redis_settings.conn_timeout = 10
    on_startup = _on_startup
    on_shutdown = shutdown
    functions: ClassVar[list[Any]] = [collect_telegram, process_posts, deactivate_vacancies]
    cron_jobs: ClassVar[list[Any]] = [
        cron(collect_telegram, minute=_collect_minutes, run_at_startup=True, timeout=1800),
        # Every minute: a small batch keeps within the provider's tokens-per-minute limit.
        cron(process_posts, minute=None, second=30, timeout=600),
        # Hourly, so a vacancy past its TTL is hidden within the hour.
        cron(deactivate_vacancies, minute=15),
    ]
    max_jobs = 1

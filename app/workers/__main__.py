"""Run one job by hand: `python -m app.workers collect|process|deactivate|stats`."""

import asyncio
import logging
import sys
from typing import Any

from app.config import get_settings
from app.db.repositories import vacancies as repo
from app.workers.jobs import (
    collect_telegram,
    deactivate_vacancies,
    process_posts,
    shutdown,
    startup,
)

JOBS = {"collect": collect_telegram, "process": process_posts, "deactivate": deactivate_vacancies}


async def main(name: str) -> int:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(message)s")
    ctx: dict[str, Any] = {"settings": settings}
    await startup(ctx)
    try:
        if name == "stats":
            async with ctx["sessions"]() as session:
                total = await repo.count_vacancies(session)
                shown = await repo.count_vacancies(session, settings.remote_confidence_threshold)
            print(f"vacancies: {total}, showable (remote >= threshold): {shown}")
        else:
            print(await JOBS[name](ctx))
    finally:
        await shutdown(ctx)
    return 0


if __name__ == "__main__":
    job = sys.argv[1] if len(sys.argv) > 1 else ""
    if job not in {*JOBS, "stats"}:
        sys.exit("usage: python -m app.workers collect|process|deactivate|stats")
    sys.exit(asyncio.run(main(job)))

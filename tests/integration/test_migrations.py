"""Alembic migrations on a scratch database: upgrade, downgrade one step, upgrade again.

The other integration tests build the schema with create_all, so this is what checks the
migration files themselves (stage 3: the search vector function and generated column).
"""

import asyncio
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from app.config import get_settings

ROOT = Path(__file__).resolve().parents[2]


async def _admin(url: str, sql: str) -> object:
    parsed = make_url(url)
    connection = await asyncpg.connect(
        user=parsed.username,
        password=parsed.password,
        host=parsed.host,
        port=parsed.port or 5432,
        database=parsed.database if sql.startswith("SELECT") else "postgres",
        timeout=3,
    )
    try:
        return (
            await connection.fetch(sql)
            if sql.startswith("SELECT")
            else await connection.execute(sql)
        )
    finally:
        await connection.close()


def test_migrations_upgrade_and_downgrade(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = make_url(database_url).set(database="remote_jobs_migrations_test")
    rendered = url.render_as_string(hide_password=False)
    asyncio.run(_admin(rendered, 'DROP DATABASE IF EXISTS "remote_jobs_migrations_test"'))
    asyncio.run(_admin(rendered, 'CREATE DATABASE "remote_jobs_migrations_test"'))
    monkeypatch.setenv("DATABASE_URL", rendered)
    get_settings.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    try:
        command.upgrade(config, "head")
        rows = asyncio.run(
            _admin(
                rendered,
                "SELECT vacancy_search_vector('Python-разработчик', ARRAY['Django'], 'Код')::text",
            )
        )
        assert "'django':" in str(rows)
        command.downgrade(config, "0002")
        command.upgrade(config, "head")
    finally:
        get_settings.cache_clear()
        asyncio.run(_admin(rendered, 'DROP DATABASE IF EXISTS "remote_jobs_migrations_test"'))

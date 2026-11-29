"""Startup refuses to run until the reading owner backfill (167) is stamped.

167 nulls the markers the old lookups found rows by, and the app now finds
rows only by their owner columns, so serving without it would treat every
synced reading as a manual one. Each test points `app.database.engine` at its
own database: a temp SQLite file, or a scratch schema on the PG sidecar.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import database
from app.migrations import runner

pytestmark = pytest.mark.unit

_SCHEMA = "require_reading_owners"


async def _sqlite(tmp_path: Path) -> AsyncEngine:
    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'owners.db'}")


async def _pg() -> AsyncEngine:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL is not a PostgreSQL URL: needs the PG sidecar")
    admin = create_async_engine(url)
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE"))
            await conn.execute(text(f"CREATE SCHEMA {_SCHEMA}"))
    finally:
        await admin.dispose()
    return create_async_engine(url, connect_args={"server_settings": {"search_path": _SCHEMA}})


async def _drop_pg_schema() -> None:
    admin = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {_SCHEMA} CASCADE"))
    finally:
        await admin.dispose()


@pytest.fixture(params=["sqlite", "pg"])
async def own_engine(request, tmp_path: Path, monkeypatch) -> AsyncIterator[AsyncEngine]:
    """The app engine swapped for an empty database of the param's dialect."""
    engine = await (_sqlite(tmp_path) if request.param == "sqlite" else _pg())
    monkeypatch.setattr(database, "engine", engine)
    try:
        yield engine
    finally:
        await engine.dispose()
        if request.param == "pg":
            await _drop_pg_schema()


async def _history(engine: AsyncEngine, *stems: str) -> None:
    """A schema_migrations table holding `stems`."""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE schema_migrations (id INTEGER PRIMARY KEY, "
                "migration_name VARCHAR(255) NOT NULL)"
            )
        )
        for i, stem in enumerate(stems, start=1):
            await conn.execute(
                text("INSERT INTO schema_migrations (id, migration_name) VALUES (:i, :s)"),
                {"i": i, "s": stem},
            )


def test_the_stem_names_the_backfill_migration() -> None:
    stem = runner.READING_OWNERS_STEM
    assert stem == "167_backfill_reading_owners"
    assert (Path(runner.__file__).parent / f"{stem}.py").is_file()


async def test_startup_stops_without_the_backfill(own_engine: AsyncEngine) -> None:
    await _history(own_engine, "166_reading_owner_columns")
    with pytest.raises(RuntimeError, match="167_backfill_reading_owners"):
        await database.require_reading_owners()


async def test_startup_goes_on_once_the_backfill_is_stamped(own_engine: AsyncEngine) -> None:
    await _history(own_engine, "166_reading_owner_columns", "167_backfill_reading_owners")
    await database.require_reading_owners()


async def test_startup_stops_when_the_history_cant_be_read(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check"):
        await database.require_reading_owners()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" before 167, as a non-FATAL failure earlier would.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    await _history(own_engine, runner.TIMESTAMP_REPAIR_STEM)
    with pytest.raises(RuntimeError, match="167_backfill_reading_owners"):
        await database.init_db()

"""Startup refuses to run until the trailer brake widen (169) is stamped.

The API takes middle and single axles, no brakes and SL/SR/ML/MR now, so a
database still on the narrow CHECKs turns every trailer brake write into a
500. 169 is FATAL, but a non-FATAL failure before it (168) stops the run and
startup goes on. Each test points `app.database.engine` at its own database:
a temp SQLite file, or a scratch schema on the PG sidecar.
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

_SCHEMA = "require_trailer_brake_axles"


async def _sqlite(tmp_path: Path) -> AsyncEngine:
    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'brakes.db'}")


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


def test_the_stem_names_the_widen_migration() -> None:
    stem = runner.TRAILER_BRAKE_AXLES_STEM
    assert stem == "169_trailer_brake_axles"
    assert (Path(runner.__file__).parent / f"{stem}.py").is_file()


async def test_startup_stops_without_the_widen(own_engine: AsyncEngine) -> None:
    # 168 failed, so the run stopped before 169.
    await _history(own_engine, "167_backfill_reading_owners")
    with pytest.raises(RuntimeError, match="169_trailer_brake_axles"):
        await database.require_trailer_brake_axles()


async def test_startup_goes_on_once_the_widen_is_stamped(own_engine: AsyncEngine) -> None:
    await _history(own_engine, "168_repair_kwh_price_basis", "169_trailer_brake_axles")
    await database.require_trailer_brake_axles()


async def test_startup_stops_when_the_history_cant_be_read(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check"):
        await database.require_trailer_brake_axles()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" at 168, before 169, as its non-FATAL failure would.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    await _history(own_engine, runner.TIMESTAMP_REPAIR_STEM, runner.READING_OWNERS_STEM)
    with pytest.raises(RuntimeError, match="169_trailer_brake_axles"):
        await database.init_db()

"""Startup refuses to run until the reading owner backfill (167) is stamped.

167 nulls the markers the old lookups found rows by, and the app now finds
rows only by their owner columns, so serving without it would treat every
synced reading as a manual one. Each test points `app.database.engine` at its
own database: a temp SQLite file, or a scratch schema on the PG sidecar.
"""

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app import database
from app.migrations import runner
from tests.unit._startup_guard_db import own_engine_fixture, stamp_history

pytestmark = pytest.mark.unit

_SCHEMA = "require_reading_owners"


own_engine = own_engine_fixture(schema=_SCHEMA, sqlite_file="owners.db")


def test_the_stem_names_the_backfill_migration() -> None:
    stem = runner.READING_OWNERS_STEM
    assert stem == "167_backfill_reading_owners"
    assert (Path(runner.__file__).parent / f"{stem}.py").is_file()


async def test_startup_stops_without_the_backfill(own_engine: AsyncEngine) -> None:
    await stamp_history(own_engine, "166_reading_owner_columns")
    with pytest.raises(RuntimeError, match="167_backfill_reading_owners"):
        await database.require_reading_owners()


async def test_startup_goes_on_once_the_backfill_is_stamped(own_engine: AsyncEngine) -> None:
    await stamp_history(own_engine, "166_reading_owner_columns", "167_backfill_reading_owners")
    await database.require_reading_owners()


async def test_startup_stops_when_the_history_cant_be_read(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check"):
        await database.require_reading_owners()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" before 167, as a non-FATAL failure earlier would.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    await stamp_history(own_engine, runner.TIMESTAMP_REPAIR_STEM)
    with pytest.raises(RuntimeError, match="167_backfill_reading_owners"):
        await database.init_db()

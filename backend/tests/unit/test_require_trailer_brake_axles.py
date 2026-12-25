"""Startup refuses to run until the trailer brake widen (169) is stamped.

The API takes middle and single axles, no brakes and SL/SR/ML/MR now, so a
database still on the narrow CHECKs turns every trailer brake write into a
500. 169 is FATAL, but a non-FATAL failure before it (168) stops the run and
startup goes on. Each test points `app.database.engine` at its own database:
a temp SQLite file, or a scratch schema on the PG sidecar.
"""

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app import database
from app.migrations import runner
from tests.unit._startup_guard_db import own_engine_fixture, stamp_history

pytestmark = pytest.mark.unit

_SCHEMA = "require_trailer_brake_axles"


own_engine = own_engine_fixture(schema=_SCHEMA, sqlite_file="brakes.db")


def test_the_stem_names_the_widen_migration() -> None:
    stem = runner.TRAILER_BRAKE_AXLES_STEM
    assert stem == "169_trailer_brake_axles"
    assert (Path(runner.__file__).parent / f"{stem}.py").is_file()


async def test_startup_stops_without_the_widen(own_engine: AsyncEngine) -> None:
    # 168 failed, so the run stopped before 169.
    await stamp_history(own_engine, "167_backfill_reading_owners")
    with pytest.raises(RuntimeError, match="169_trailer_brake_axles"):
        await database.require_trailer_brake_axles()


async def test_startup_goes_on_once_the_widen_is_stamped(own_engine: AsyncEngine) -> None:
    await stamp_history(own_engine, "168_repair_kwh_price_basis", "169_trailer_brake_axles")
    await database.require_trailer_brake_axles()


async def test_startup_stops_when_the_history_cant_be_read(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check"):
        await database.require_trailer_brake_axles()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" at 168, before 169, as its non-FATAL failure would.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    await stamp_history(own_engine, runner.TIMESTAMP_REPAIR_STEM, runner.READING_OWNERS_STEM)
    with pytest.raises(RuntimeError, match="169_trailer_brake_axles"):
        await database.init_db()

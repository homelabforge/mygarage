"""Startup refuses to run without fuel_records.tank_ethanol_pct (178).

Every fuel read selects it, so a database without it answers every fill-up
request with a 500. 178 is FATAL, but a non-FATAL failure before it stops the
run and startup goes on, so the guard checks the column itself. Each test
points `app.database.engine` at its own database: a temp SQLite file, or a
scratch schema on the PG sidecar.
"""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app import database
from app.migrations import runner
from tests.unit._startup_guard_db import own_engine_fixture, stamp_history

pytestmark = pytest.mark.unit

_SCHEMA = "require_tank_ethanol_column"
_STEM = "178_add_tank_ethanol"


own_engine = own_engine_fixture(schema=_SCHEMA, sqlite_file="tank_ethanol.db")


async def _fuel_table(engine: AsyncEngine, *, with_column: bool) -> None:
    """fuel_records with or without the tank blend column."""
    blend = ", tank_ethanol_pct INTEGER" if with_column else ""
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, "
                f"vin VARCHAR(17) NOT NULL, date DATE NOT NULL{blend})"
            )
        )


async def test_a_database_without_the_column_refuses_to_start(own_engine: AsyncEngine) -> None:
    # What a non-FATAL failure before 178 leaves: the table, not the column.
    await _fuel_table(own_engine, with_column=False)
    with pytest.raises(RuntimeError, match=_STEM) as raised:
        await database.require_tank_ethanol_column()
    assert "fuel_records.tank_ethanol_pct" in str(raised.value)
    assert "a migration before it failed" in str(raised.value)


async def test_the_column_present_starts(own_engine: AsyncEngine) -> None:
    await _fuel_table(own_engine, with_column=True)
    await database.require_tank_ethanol_column()


async def test_an_unreadable_table_refuses_to_start(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check fuel_records") as raised:
        await database.require_tank_ethanol_column()
    assert "tank blend" in str(raised.value)


def test_the_spec_names_the_column_and_the_migration_that_adds_it() -> None:
    assert database._TANK_ETHANOL_COLUMNS == (("fuel_records", "tank_ethanol_pct", _STEM),)
    # A renumber at merge has to move the name in the message too.
    assert (Path(runner.__file__).parent / f"{_STEM}.py").is_file()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" before 178; every stamp the earlier guards want is there.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    await stamp_history(
        own_engine,
        runner.TIMESTAMP_REPAIR_STEM,
        runner.READING_OWNERS_STEM,
        runner.TRAILER_BRAKE_AXLES_STEM,
    )
    # create_all leaves an existing table alone, so the column stays missing,
    # and builds every other table whole, so the earlier column checks pass.
    await _fuel_table(own_engine, with_column=False)
    with pytest.raises(RuntimeError, match=_STEM) as raised:
        await database.init_db()
    assert "fuel_records.tank_ethanol_pct" in str(raised.value)

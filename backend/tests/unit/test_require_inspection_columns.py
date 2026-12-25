"""Startup refuses to run without the inspection engine's columns (176, 177).

Every reminder read embeds its rule and reads the re-test flag, so a database
without them answers every reminder request with a 500. 176 and 177 are FATAL,
but a non-FATAL failure before them (174 or 175) stops the run and startup
goes on, so the guard checks the columns themselves. Each test points
`app.database.engine` at its own database: a temp SQLite file, or a scratch
schema on the PG sidecar.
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

_SCHEMA = "require_inspection_columns"
_STEM = "176_add_rule_inspection_state"
_RETEST_STEM = "177_add_reminder_retest"
_RULE_COLUMNS = {
    "due_offset_days": "INTEGER",
    "due_offset_anchor_date": "DATE",
    "inspection_pause_reason": "VARCHAR(32)",
}


async def _sqlite(tmp_path: Path) -> AsyncEngine:
    return create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'inspection.db'}")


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


async def _rules_table(engine: AsyncEngine, *, without: str | None = None) -> None:
    """vehicle_maintenance_rules with the inspection columns, less `without`, and
    vehicle_reminders with the re-test flag unless `without` names it."""
    columns = ", ".join(f"{name} {ddl}" for name, ddl in _RULE_COLUMNS.items() if name != without)
    retest = "" if without == "retest" else ", retest BOOLEAN NOT NULL DEFAULT FALSE"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE vehicle_maintenance_rules (id INTEGER PRIMARY KEY, "
                f"title VARCHAR(200) NOT NULL, {columns})"
            )
        )
        await conn.execute(
            text(
                "CREATE TABLE vehicle_reminders (id INTEGER PRIMARY KEY, "
                f"title VARCHAR(200) NOT NULL{retest})"
            )
        )


@pytest.mark.parametrize("missing", list(_RULE_COLUMNS))
async def test_a_database_without_an_inspection_column_refuses_to_start(
    own_engine: AsyncEngine, missing: str
) -> None:
    # What a non-FATAL failure before 176 leaves: the table, not the column.
    await _rules_table(own_engine, without=missing)
    with pytest.raises(RuntimeError, match=_STEM) as raised:
        await database.require_inspection_columns()
    assert missing in str(raised.value)
    assert "a migration before it failed" in str(raised.value)


async def test_a_database_without_the_retest_flag_refuses_to_start(
    own_engine: AsyncEngine,
) -> None:
    await _rules_table(own_engine, without="retest")
    with pytest.raises(RuntimeError, match=_RETEST_STEM) as raised:
        await database.require_inspection_columns()
    assert "vehicle_reminders.retest" in str(raised.value)
    assert "a migration before it failed" in str(raised.value)


async def test_a_database_missing_both_names_the_rules_migration_first(
    own_engine: AsyncEngine,
) -> None:
    # 176 runs before 177, so that's the failure to fix first.
    async with own_engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE vehicle_maintenance_rules (id INTEGER PRIMARY KEY, "
                "title VARCHAR(200) NOT NULL)"
            )
        )
        await conn.execute(
            text("CREATE TABLE vehicle_reminders (id INTEGER PRIMARY KEY, title VARCHAR(200))")
        )
    with pytest.raises(RuntimeError, match=_STEM) as raised:
        await database.require_inspection_columns()
    assert _RETEST_STEM not in str(raised.value)


def test_the_rule_columns_are_listed_before_the_retest_flag() -> None:
    assert database._INSPECTION_COLUMNS == (
        ("vehicle_maintenance_rules", "due_offset_days", _STEM),
        ("vehicle_maintenance_rules", "due_offset_anchor_date", _STEM),
        ("vehicle_maintenance_rules", "inspection_pause_reason", _STEM),
        ("vehicle_reminders", "retest", _RETEST_STEM),
    )


async def test_the_columns_present_start(own_engine: AsyncEngine) -> None:
    await _rules_table(own_engine)
    await database.require_inspection_columns()


async def test_an_unreadable_table_refuses_to_start(own_engine: AsyncEngine) -> None:
    with pytest.raises(RuntimeError, match="Couldn't check"):
        await database.require_inspection_columns()


async def test_init_db_runs_the_check(own_engine: AsyncEngine, monkeypatch) -> None:
    # The migrations "fail" before 176; every stamp the earlier guards want is there.
    def _stops_early(_url: str, _dir: Path) -> None:
        return None

    monkeypatch.setattr(runner, "run_migrations", _stops_early)
    async with own_engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE schema_migrations (id INTEGER PRIMARY KEY, "
                "migration_name VARCHAR(255) NOT NULL)"
            )
        )
        for i, stem in enumerate(
            (
                runner.TIMESTAMP_REPAIR_STEM,
                runner.READING_OWNERS_STEM,
                runner.TRAILER_BRAKE_AXLES_STEM,
            ),
            start=1,
        ):
            await conn.execute(
                text("INSERT INTO schema_migrations (id, migration_name) VALUES (:i, :s)"),
                {"i": i, "s": stem},
            )
    # create_all leaves an existing table alone, so the column stays missing.
    await _rules_table(own_engine, without="due_offset_days")
    with pytest.raises(RuntimeError, match=_STEM):
        await database.init_db()

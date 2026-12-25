"""A database of its own for each startup guard test (the `require_*` checks in app.database).

A guard reads `app.database.engine`, so each test swaps it for an empty one: a
temp SQLite file, or a scratch schema on the PG sidecar. The PG param skips
when there's no sidecar.
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import database


async def _pg(schema: str) -> AsyncEngine:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL is not a PostgreSQL URL: needs the PG sidecar")
    admin = create_async_engine(url)
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
    finally:
        await admin.dispose()
    return create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})


async def _drop_pg_schema(schema: str) -> None:
    admin = create_async_engine(os.environ["TEST_DATABASE_URL"])
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
    finally:
        await admin.dispose()


def own_engine_fixture(*, schema: str, sqlite_file: str) -> object:
    """Build an `own_engine` fixture for one test module; assign it to `own_engine`.

    `schema` names the scratch PG schema and `sqlite_file` the temp file. Typed
    as object because pytest's fixture type isn't public, and pytest only needs
    to find it on the module.
    """

    @pytest.fixture(params=["sqlite", "pg"])
    async def own_engine(request, tmp_path: Path, monkeypatch) -> AsyncIterator[AsyncEngine]:
        """The app engine swapped for an empty database of the param's dialect."""
        if request.param == "sqlite":
            engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / sqlite_file}")
        else:
            engine = await _pg(schema)
        monkeypatch.setattr(database, "engine", engine)
        try:
            yield engine
        finally:
            await engine.dispose()
            if request.param == "pg":
                await _drop_pg_schema(schema)

    return own_engine


async def stamp_history(engine: AsyncEngine, *stems: str) -> None:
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

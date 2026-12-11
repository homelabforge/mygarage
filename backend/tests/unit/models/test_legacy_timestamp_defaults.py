"""Timestamps that older databases have no default for.

c5f76c43 (2026-03-15) swapped these columns from a Python default to
`server_default=func.now()`. A table created before then has the column
NOT NULL with no DEFAULT, and `create_all` never changes an existing table, so
an insert that leaves the timestamp out fails there. That broke Add User, the
first admin and a new SSO user on every install older than March. Keeping a
Python default next to the server default fills the value in either way.
"""

import re

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateTable

import app.main  # noqa: F401 (registers every model on Base.metadata)
from app.database import Base
from app.models.user import User

# Every column c5f76c43 moved to a server default. csrf_tokens got its Python
# default back later; the rest hadn't.
PRE_MARCH_TIMESTAMPS = [
    "users.created_at",
    "users.updated_at",
    "audit_logs.timestamp",
    "oidc_states.created_at",
    "oidc_pending_links.created_at",
    "csrf_tokens.created_at",
]


@pytest.mark.parametrize("qualified", PRE_MARCH_TIMESTAMPS)
def test_a_pre_march_timestamp_has_a_python_default(qualified: str) -> None:
    table, column = qualified.split(".")
    col = Base.metadata.tables[table].c[column]
    assert col.default is not None, f"{qualified} needs default=utc_now next to its server default"


async def test_a_new_user_saves_into_a_users_table_from_before_march() -> None:
    ddl = str(CreateTable(Base.metadata.tables["users"]).compile(dialect=_sqlite_dialect()))
    legacy = re.sub(
        r"(created_at|updated_at) DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL",
        r"\1 DATETIME NOT NULL",
        ddl,
    )
    assert legacy != ddl, "the legacy table should have no timestamp defaults"

    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(legacy)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(
                User(
                    username="newbie",
                    email="newbie@example.com",
                    hashed_password="x",
                    is_active=True,
                    is_admin=False,
                )
            )
            await session.commit()
            user = await _reload(session)
        assert user.created_at is not None
        assert user.updated_at is not None
    finally:
        await engine.dispose()


def _sqlite_dialect():
    from sqlalchemy.dialects import sqlite

    return sqlite.dialect()


async def _reload(session: AsyncSession) -> User:
    from sqlalchemy import select

    return (await session.execute(select(User).where(User.username == "newbie"))).scalar_one()

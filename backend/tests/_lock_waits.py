"""Race-test helpers: a second engine that won't wait out a lock, and telling that from a real error."""

import sqlite3

from fastapi import HTTPException
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database import configure_sqlite_engine
from app.utils.pg_session import create_utc_async_engine


def impatient_engine(test_engine: AsyncEngine) -> AsyncEngine:
    """An engine on the test database whose connections give up on a held lock after 200 ms.

    SQLite gets a 200 ms busy timeout, PostgreSQL a 200 ms `lock_timeout`. The
    caller disposes it.
    """
    if test_engine.dialect.name == "sqlite":
        engine = create_utc_async_engine(test_engine.url, connect_args={"timeout": 0.2})
        configure_sqlite_engine(engine)
        return engine
    return create_utc_async_engine(
        test_engine.url, connect_args={"server_settings": {"lock_timeout": "200ms"}}
    )


def gave_up_waiting(exc: BaseException) -> bool:
    """Whether this is a lock wait running out, and nothing worse.

    PostgreSQL's lock_timeout is SQLSTATE 55P03 and SQLite's busy timeout is
    SQLITE_BUSY. The sign-in settings lock wraps either one in its 503.
    """
    cause: BaseException | None = exc
    if isinstance(exc, HTTPException):
        cause = exc.__cause__ if exc.status_code == 503 else None
    if not isinstance(cause, DBAPIError):
        return False
    sqlstate = getattr(cause.orig, "sqlstate", None)
    if sqlstate is not None:
        return sqlstate == "55P03"
    return getattr(cause.orig, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_BUSY

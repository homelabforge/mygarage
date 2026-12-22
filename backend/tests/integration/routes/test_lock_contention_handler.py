"""A lock wait or a deadlock no route answered for itself is a 503 to retry, not a 500.

The writers that expect contention catch it and say what was busy (the vehicle
lock, the sign-in settings lock). This is the backstop for a path that doesn't:
the database gave up waiting on a lock, or PostgreSQL broke a deadlock by
cancelling this request's statement, so sending it again is safe. Every other
database error keeps the treatment it had.

Driven through the app's own route with its service forced to raise, and
through a real held lock on both dialects, so the driver's own exception shape
is what the handler sees.
"""

import logging
import sqlite3
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models.vehicle import Vehicle
from app.services.spot_rental_service import SpotRentalService
from app.utils.error_handlers import register_error_handlers
from tests._lock_waits import impatient_engine
from tests._logged import CaplogOnly, problems

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

BUSY = "The server is busy with another change. Try again."
DATABASE_ERROR = "A database error occurred. Please try again later."
STATEMENT = "UPDATE vehicles SET nickname=%(nickname)s WHERE vehicles.vin = %(vin)s"


class _AsyncpgShapedError(Exception):
    """What SQLAlchemy's asyncpg adapter raises: `sqlstate` and `pgcode` both set."""

    def __init__(self, sqlstate: str, message: str | None = None) -> None:
        super().__init__(message or f"database error ({sqlstate})")
        self.sqlstate = self.pgcode = sqlstate


#: PostgreSQL's own words for a deadlock: the DETAIL is what says who held what.
DEADLOCK_MESSAGE = (
    "deadlock detected\nDETAIL:  Process 101 waits for ShareLock on transaction 7; "
    "blocked by process 102.\nProcess 102 waits for RowExclusiveLock on relation 16; "
    "blocked by process 101."
)


class _Psycopg2ShapedError(Exception):
    """What psycopg2 raises: the code on `pgcode` only."""

    def __init__(self, pgcode: str) -> None:
        super().__init__(f"database error ({pgcode})")
        self.pgcode = pgcode


def _sqlite_error(code: int, message: str) -> sqlite3.OperationalError:
    """What the sqlite3 module raises: the result code on `sqlite_errorcode`."""
    exc = sqlite3.OperationalError(message)
    exc.sqlite_errorcode = code
    return exc


CONTENTION = [
    pytest.param(
        DBAPIError(STATEMENT, {}, _AsyncpgShapedError("40P01", DEADLOCK_MESSAGE)),
        id="asyncpg-deadlock",
    ),
    pytest.param(
        DBAPIError(STATEMENT, {}, _AsyncpgShapedError("55P03")), id="asyncpg-lock-timeout"
    ),
    pytest.param(
        OperationalError(STATEMENT, {}, _Psycopg2ShapedError("40P01")), id="psycopg2-deadlock"
    ),
    pytest.param(
        OperationalError(STATEMENT, {}, _sqlite_error(sqlite3.SQLITE_BUSY, "database is locked")),
        id="sqlite-busy",
    ),
]

UNRELATED = [
    pytest.param(
        DBAPIError(STATEMENT, {}, _AsyncpgShapedError("40001")), id="serialization-failure"
    ),
    pytest.param(
        OperationalError(STATEMENT, {}, _sqlite_error(sqlite3.SQLITE_IOERR, "disk I/O error")),
        id="sqlite-io-error",
    ),
]


@pytest_asyncio.fixture
async def own_vin(db_session: AsyncSession, test_user: dict[str, object]) -> AsyncGenerator[str]:
    vin = "LCK" + uuid.uuid4().hex[:14].upper()
    db_session.add(Vehicle(vin=vin, user_id=test_user["id"], nickname="Busy", vehicle_type="RV"))
    await db_session.commit()
    yield vin
    await db_session.rollback()
    stored = await db_session.get(Vehicle, vin)
    if stored is not None:
        await db_session.delete(stored)
        await db_session.commit()


def _raising(exc: Exception) -> Any:
    async def list_rentals(self: SpotRentalService, vin: str, current_user: Any) -> Any:
        raise exc

    return list_rentals


@pytest.mark.parametrize("exc", CONTENTION)
async def test_lock_contention_is_a_503_to_retry(
    client, auth_headers, own_vin, monkeypatch, exc, caplog, caplog_only
):
    monkeypatch.setattr(SpotRentalService, "list_rentals", _raising(exc))
    path = f"/api/vehicles/{own_vin}/spot-rentals"

    with caplog_only("app.utils.error_handlers"):
        response = await client.get(path, headers=auth_headers)

    assert response.status_code == 503, response.text
    assert response.json() == {"detail": BUSY}
    # Expected under load, so a warning without the traceback, naming the request.
    (logged,) = problems(caplog, "app.utils.error_handlers")
    assert (logged.levelno, logged.exc_info) == (logging.WARNING, None)
    message = logged.getMessage()
    assert f"request_id={response.headers['X-Request-ID']}" in message
    assert path in message
    # The driver's message too, on one line: a deadlock's DETAIL is the useful part.
    assert str(exc.orig).replace("\n", "\\n") in message
    assert "\n" not in message


@pytest.mark.parametrize("exc", UNRELATED)
async def test_an_unrelated_database_error_keeps_its_500(
    client, auth_headers, own_vin, monkeypatch, exc, caplog, caplog_only
):
    monkeypatch.setattr(SpotRentalService, "list_rentals", _raising(exc))

    with caplog_only("app.utils.error_handlers"):
        response = await client.get(f"/api/vehicles/{own_vin}/spot-rentals", headers=auth_headers)

    assert response.status_code == 500, response.text
    assert response.json()["message"] == DATABASE_ERROR
    (logged,) = problems(caplog, "app.utils.error_handlers")
    assert logged.getMessage().startswith("Database error")
    assert logged.exc_info is not None
    assert logged.exc_info[1] is exc


def _app(*, debug: bool) -> FastAPI:
    """An app registered the way main.py registers its own, with two routes."""
    app = FastAPI(debug=debug)
    register_error_handlers(app, debug=debug)

    @app.get("/contended")
    async def contended() -> None:
        raise DBAPIError(STATEMENT, {}, _AsyncpgShapedError("40P01"))

    @app.get("/other")
    async def other() -> None:
        raise DBAPIError(STATEMENT, {}, _AsyncpgShapedError("40001"))

    return app


async def test_debug_mode_answers_contention_with_the_503_too():
    """Debug shows tracebacks for real failures, but a lock wait isn't one: a
    retry is the answer in either mode."""
    app = _app(debug=True)
    # A debug 500 is re-raised by default; keep it as a response so the status is what fails.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/contended")
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": BUSY}

    # Anything else still propagates, as it did with no handler at all.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        with pytest.raises(DBAPIError):
            await client.get("/other")


@pytest_asyncio.fixture
async def impatient(test_engine: AsyncEngine) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions that give up on a held lock after 200 ms instead of waiting it out."""
    engine = impatient_engine(test_engine)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False, autoflush=False)
    await engine.dispose()


@pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
async def test_a_real_lock_wait_is_a_503_and_the_retry_lands(
    own_vin: str,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    impatient: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
    debug: bool,
) -> None:
    """The driver's own error, not a stand-in: another session holds the vehicle's row."""
    app = FastAPI(debug=debug)
    register_error_handlers(app, debug=debug)

    @app.post("/rename")
    async def rename() -> None:
        async with impatient() as db:
            await db.execute(update(Vehicle).where(Vehicle.vin == own_vin).values(nickname="Mine"))
            await db.commit()

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        async with test_sessionmaker() as holder:
            await holder.execute(
                update(Vehicle).where(Vehicle.vin == own_vin).values(nickname="Theirs")
            )
            with caplog_only("app.utils.error_handlers"):
                busy = await client.post("/rename")
            await holder.rollback()

        assert busy.status_code == 503, busy.text
        assert busy.json() == {"detail": BUSY}
        (logged,) = problems(caplog, "app.utils.error_handlers")
        assert logged.levelno == logging.WARNING

        retried = await client.post("/rename")
        assert retried.status_code == 200, retried.text

    async with test_sessionmaker() as fresh:
        stored = await fresh.get(Vehicle, own_vin)
        assert stored is not None
        assert stored.nickname == "Mine"

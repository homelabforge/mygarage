"""Serialise each vehicle's writers: tire changes, imports, transfers and more.

Imports take the same lock for a different reason: on SQLite it opens the one
transaction every per-row savepoint nests in, so a failed import rolls back
whole instead of leaving the rows its released savepoints already committed.

A transfer, a fill-up with a driver and the fuel, insurance and vehicle JSON
imports take it through `lock_vehicle_after_users`, which key-shares the
users the write names first. An account delete holds the user and then
wants their vehicles, so the users have to come before the vehicle.

The rule "one open mount period per corner per vehicle" cannot be a database
constraint: `tire_mount_periods` carries no `vin`. It is enforced by a
check-then-write in the service, and a check-then-write is only correct if
the two halves cannot interleave with another request's. This module is the
mechanism that stops them interleaving.

Why the VEHICLE row and not the tire row: two different tires being mounted
at FL would lock two different tire rows and never contend. The rule is per
vehicle, so the lock is on the shared parent.

Why not `with_for_update()` alone: SQLite has no `SELECT ... FOR UPDATE` and
SQLAlchemy compiles it away silently. Worse, the pysqlite driver runs every
statement before the first write in autocommit, so the occupant check and the
write were not serialised on SQLite at all. "SQLite's single writer serialises
anyway" is true of the WRITES and false of the check that precedes them.
Measured on 2026-09-12: two unlocked racers each saw zero rows and both wrote;
with `BEGIN IMMEDIATE` the second waited exactly the first's hold and then
read the first's row.

The contract, `LOCK_CONTRACT` below, is what the SQLite guard enforces and
what `test_tire_concurrency.py` spies on.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable, Sequence

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.services.sqlite_lock import on_sqlite, sqlite_begin_immediate
from app.services.user_lock import reread_actor, share_user_rows
from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)

LOCK_CONTRACT = (
    "lock_vehicle_for_write must precede every write of a tire change, an import "
    "or a transfer: call it once, after the route's authorization check, and before "
    "any write or any read the write is judged on"
)

LOCK_BUSY_DETAIL = "Another change to this vehicle is in progress. Try again."

#: lock_not_available (a row lock wait that outlived `lock_timeout`) and
#: deadlock_detected.
_PG_CONTENTION_SQLSTATES = frozenset({"55P03", "40P01"})
#: Primary result codes; the extended BUSY_* and LOCKED_* codes share them.
_SQLITE_CONTENTION_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_SQLITE_CONTENTION_MESSAGES = (
    "database is locked",
    "database is busy",
    "database table is locked",
    "database schema is locked",
)


def is_lock_contention(exc: DBAPIError) -> bool:
    """Whether a driver error means another writer holds the lock, and nothing worse.

    Judged on the driver's own code, never on the SQLAlchemy wrapper class,
    because the class differs by driver for the same condition: asyncpg's
    lock timeout and deadlock arrive as a plain `DBAPIError`, psycopg's as an
    `OperationalError`. PostgreSQL drivers expose the SQLSTATE as `sqlstate`
    (asyncpg through SQLAlchemy, psycopg) or `pgcode` (asyncpg through
    SQLAlchemy, psycopg2); a present code decides alone. The sqlite3 module
    attaches `sqlite_errorcode`, masked to its primary code so the extended
    busy and locked codes count. Only an error carrying neither falls back to
    SQLite's message text.
    """
    orig = exc.orig
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if isinstance(sqlstate, str):
        return sqlstate in _PG_CONTENTION_SQLSTATES
    sqlite_code = getattr(orig, "sqlite_errorcode", None)
    if isinstance(sqlite_code, int):
        return (sqlite_code & 0xFF) in _SQLITE_CONTENTION_CODES
    message = str(orig).lower()
    return any(fragment in message for fragment in _SQLITE_CONTENTION_MESSAGES)


async def _require_sqlite_transaction(db: AsyncSession) -> None:
    """RuntimeError unless the session's SQLite connection is inside a transaction."""
    raw = await (await db.connection()).get_raw_connection()
    driver = raw.driver_connection
    if driver is None or not driver.in_transaction:
        raise RuntimeError("lock_vehicles_for_write: write_lock_held, but no transaction is open")


async def lock_vehicle_for_write(db: AsyncSession, vin: str) -> None:
    """Take the vehicle's write lock for the rest of this transaction.

    SQLite: `BEGIN IMMEDIATE`, the database write lock, taken before any tire
    or period read so every read after it sees the last committed writer.
    Waits up to `busy_timeout`. If the driver connection is already inside a
    transaction the call is misplaced, and that is a programming error, not a
    runtime condition: it raises `RuntimeError` naming the contract rather
    than letting the driver's "cannot start a transaction within a
    transaction" surface as a 503.

    Anything else: `SELECT ... FOR NO KEY UPDATE` on the vehicle row, which
    waits for a concurrent holder's commit. Not `FOR UPDATE`: that also
    conflicts with the key-share lock every insert referencing the vehicle
    takes, so telemetry ingest and other records for the vehicle would wait
    out a whole import. `FOR NO KEY UPDATE` still conflicts with itself and
    with a delete of the vehicle.

    A lock that cannot be taken in time is a 503 with a sentence the user can
    act on. Before this helper the same condition was a generic 500. Only
    contention gets that sentence (`is_lock_contention`): a disk I/O error or
    a dropped connection propagates as itself, because telling the user to try
    again would send them into the same failure.
    """
    try:
        if on_sqlite(db):
            await sqlite_begin_immediate(db, LOCK_CONTRACT)
        else:
            await db.execute(
                text("SELECT vin FROM vehicles WHERE vin = :vin FOR NO KEY UPDATE"),
                {"vin": vin},
            )
    except DBAPIError as exc:
        if not is_lock_contention(exc):
            raise
        logger.warning("Vehicle write lock unavailable for %s: %s", sanitize_for_log(vin), exc)
        raise HTTPException(status_code=503, detail=LOCK_BUSY_DETAIL) from exc


async def lock_vehicle_after_users(
    db: AsyncSession,
    vehicle: Vehicle,
    actor: User | None,
    user_ids: Iterable[int | None],
    *,
    other_vins: Iterable[str] = (),
) -> Vehicle:
    """Key-share the users a vehicle write references, lock the vehicle, then re-read them.

    Users before the vehicle: an account delete holds the user's row and then
    wants their vehicles, so a writer that held the vehicle and then wanted a
    key share on its owner, actor or `user_ids` would deadlock with it. The
    actor's re-read comes after the vehicle lock. On SQLite that lock is the
    only wait, so a re-read before it could miss a demotion that commits while
    it waits; on PostgreSQL the share already holds the actor's row.

    `other_vins` are more vehicles the write touches, locked with this one in
    vin order. Their owners aren't shared: the write names none of them.

    `actor` has to be loaded in `db`'s own session, as a route's
    `get_current_user` is: the re-read refreshes that object in place, and the
    caller re-runs its own permission check on it. The other vehicles and the
    actor's share of every locked vehicle are refreshed too, for a caller
    whose session still holds them.

    Returns:
        The vehicle, re-read after the lock.

    Raises:
        HTTPException: 401 or 403 from `reread_actor`; 404 if the vehicle is
            gone; 503 `LOCK_BUSY_DETAIL` if it changed owner while this
            waited, since the share took the old owner's row, not the new one's.
    """
    vin = vehicle.vin
    owner_id = vehicle.user_id
    actor_id = actor.id if actor is not None else None
    others = list(other_vins)
    await share_user_rows(db, [owner_id, actor_id, *user_ids])
    if others:
        await lock_vehicles_for_write(db, [vin, *others])
    else:
        await lock_vehicle_for_write(db, vin)
    await reread_actor(db, actor)
    fresh = (
        await db.execute(
            select(Vehicle).where(Vehicle.vin == vin).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if fresh is None:
        raise HTTPException(status_code=404, detail="Vehicle not found")
    if fresh.user_id != owner_id:
        logger.warning(
            "Vehicle %s changed owner from user %s to user %s while it waited for its lock",
            sanitize_for_log(vin),
            owner_id,
            fresh.user_id,
        )
        raise HTTPException(status_code=503, detail=LOCK_BUSY_DETAIL)
    # A plain select hands back a row the session still holds, unchanged, so
    # the caller's next gate would judge it as it was before the wait.
    if others:
        await db.execute(
            select(Vehicle).where(Vehicle.vin.in_(others)).execution_options(populate_existing=True)
        )
    if actor_id is not None:
        await db.execute(
            select(VehicleShare)
            .where(VehicleShare.vehicle_vin.in_([vin, *others]), VehicleShare.user_id == actor_id)
            .execution_options(populate_existing=True)
        )
    return fresh


async def lock_vehicles_for_write(
    db: AsyncSession, vins: Sequence[str], *, write_lock_held: bool = False
) -> None:
    """`lock_vehicle_for_write` for several vehicles at once, in vin order.

    The account delete takes it so an attachment upload on one of the user's
    vehicles can't land between the purge and the cascade. No vins, no lock.
    SQLite's `BEGIN IMMEDIATE` is database-wide, so it's taken once. A caller
    that already took it passes `write_lock_held`, and then SQLite only checks
    the connection is in a transaction instead of nesting a second one.

    Raises:
        RuntimeError: SQLite only, `write_lock_held` with no transaction open.
    """
    if not vins:
        return

    try:
        if on_sqlite(db):
            if write_lock_held:
                await _require_sqlite_transaction(db)
            else:
                await sqlite_begin_immediate(db, LOCK_CONTRACT)
        else:
            # key_share renders FOR NO KEY UPDATE, the single lock's mode.
            await db.execute(
                select(Vehicle.vin)
                .where(Vehicle.vin.in_(vins))
                .order_by(Vehicle.vin)
                .with_for_update(key_share=True)
            )
    except DBAPIError as exc:
        if not is_lock_contention(exc):
            raise
        logger.warning("Vehicle write locks unavailable for %d vehicles: %s", len(vins), exc)
        raise HTTPException(status_code=503, detail=LOCK_BUSY_DETAIL) from exc

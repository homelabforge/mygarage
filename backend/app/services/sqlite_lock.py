"""SQLite's write lock, taken as the opening statement of a transaction.

A leaf module on purpose: the vehicle lock, the sign-in settings lock, the
user write fence and the revocation generation all import it, so it can't
import any of them back.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def on_sqlite(db: AsyncSession) -> bool:
    """Whether the session's database is SQLite, where the write lock is the only wait."""
    return db.get_bind().dialect.name == "sqlite"


async def sqlite_begin_immediate(db: AsyncSession, contract: str) -> None:
    """`BEGIN IMMEDIATE` on the session's connection, or a RuntimeError if the call is misplaced.

    Shared by the vehicle lock, the sign-in settings lock and the user write
    fence. A driver connection already inside a transaction means the caller
    broke its lock's contract, so that raises `contract` instead of letting the
    driver's "cannot start a transaction within a transaction" surface as a
    503. Contention is left to the caller, which knows what sentence to show.

    Raises:
        RuntimeError: The connection is already in a transaction, or has no
            driver connection at all.
    """
    raw = await (await db.connection()).get_raw_connection()
    driver = raw.driver_connection
    if driver is None:
        raise RuntimeError("SQLite lock: the pooled connection has no driver connection")
    if driver.in_transaction:
        raise RuntimeError(contract)
    await db.execute(text("BEGIN IMMEDIATE"))

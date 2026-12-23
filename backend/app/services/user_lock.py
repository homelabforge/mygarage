"""Lock a user's row before that user's auth rows, so two writers can't deadlock.

A transaction that writes a user's sessions, challenges, CSRF tokens, 2FA rows
or pending SSO link, or deletes the user, locks that user's row first. The
sweeps that write every user's auth rows lock every user row first, in id
order. Housekeeping deletes hold no user row: they skip locked rows instead, so
they never wait on a writer. The row locks are PostgreSQL's; on SQLite the
generic helpers are plain reads, and `take_sqlite_write_lock` is the one that waits.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Final

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import SessionTransaction

from app.models.user import User
from app.services.sqlite_lock import on_sqlite, sqlite_begin_immediate

WRITE_FENCE_CONTRACT: Final = (
    "take_sqlite_write_lock must open its transaction: call it once, before any "
    "write, and never ahead of a later lock_auth_settings or vehicle lock"
)

SWEEP_SAVEPOINT_CONTRACT: Final = (
    "lock_every_user_row must not run inside a savepoint: rolling one back drops "
    "the row locks it took while the transaction's scan-once memo still counts them"
)

#: `users.id` is a PostgreSQL `integer`, so no user has an id outside this range.
_MAX_USER_ID: Final = 2**31 - 1

#: Ids per share statement, well under asyncpg's 32767 bind arguments.
_SHARE_CHUNK: Final = 1000

#: Where `lock_every_user_row` keeps the root transaction it scanned in.
_SCANNED_IN: Final = "lock_every_user_row.scanned_in"


async def lock_user_row(db: AsyncSession, user_id: int, *, key_update: bool = False) -> User | None:
    """Lock the user's row for the rest of this transaction and return it fresh.

    PostgreSQL takes `FOR NO KEY UPDATE`, the lock a `last_login` or password
    UPDATE takes anyway. It waits for a sign-in, a sweep, the guard's
    `FOR UPDATE` or a delete, but not for the key share an FK insert takes, so
    ordinary writes that reference the user don't queue behind it. On SQLite
    both statements are plain reads.

    `key_update` takes `FOR UPDATE` instead, for a save that changes the email.
    The commit's UPDATE of a unique column needs that strength, and a key share
    blocks it, so the save waits here, before it touches any auth row.

    The lock is an id-only statement so its clause stays inside the 1024 bytes
    `pg_stat_activity` keeps. The re-read uses `populate_existing`, which
    overwrites unflushed changes on a loaded copy of this user, so call it
    before writing to the user.

    Returns:
        The user, re-read after the lock, or None if there's no such user.
    """
    locked = await db.execute(
        select(User.id).where(User.id == user_id).with_for_update(key_share=not key_update)
    )
    if locked.scalar_one_or_none() is None:
        return None
    fresh = await db.execute(
        select(User).where(User.id == user_id).execution_options(populate_existing=True)
    )
    return fresh.scalar_one_or_none()


async def lock_every_user_row(db: AsyncSession) -> None:
    """Lock every user row, in id order, for a sweep that writes everyone's auth rows.

    PostgreSQL takes `FOR NO KEY UPDATE` on each row in the sort's order, so two
    sweeps can't cross, and every in-flight sign-in or self-service change, which
    holds its own user's row, finishes first. On SQLite it runs nothing: the
    sweep's deletes take the database write lock, which already orders it
    against every writer.

    It scans once per transaction. A save that runs two or three sweeps bumps
    the revocation generation after the first, so a second scan would take a
    user committed since then after the generation row, which cycles with that
    user's SSO sign-in. A commit or rollback starts a new transaction, which
    scans again. A savepoint opened and closed after the scan changes nothing,
    since the root still holds the locks.

    It won't run inside a savepoint, on either dialect, since a scan can't know
    how its savepoint will end. A rollback drops the scan's locks while the
    root's memo still counts them, so the next sweep would skip holding no user
    rows. Keying the memo on the savepoint just moves the bug to a release,
    whose next sweep would rescan after the bump.

    Raises:
        RuntimeError: The session is inside a savepoint.
    """
    if db.in_nested_transaction():
        raise RuntimeError(SWEEP_SAVEPOINT_CONTRACT)
    if on_sqlite(db):
        return
    scanned: SessionTransaction | None = db.info.get(_SCANNED_IN)
    if scanned is not None and scanned is db.sync_session.get_transaction():
        return
    await db.execute(select(User.id).order_by(User.id).with_for_update(key_share=True))
    db.info[_SCANNED_IN] = db.sync_session.get_transaction()


async def share_user_rows(db: AsyncSession, user_ids: Iterable[int | None]) -> None:
    """Key-share the given users' rows, in id order, before locking a vehicle or policy.

    It's the lock the writer's own FK checks take at commit, taken up front. It
    conflicts with `FOR UPDATE`, DELETE and an UPDATE of a unique column (`email`,
    `username`), so it waits on the guard, on `delete_user` and on an email
    change, never on a sign-in or a sweep. None and ids no user can have
    are dropped, since the imports pass ids straight from the file and asyncpg
    refuses an out-of-range bind. On SQLite it runs nothing.
    """
    ids = sorted({uid for uid in user_ids if uid is not None and 1 <= uid <= _MAX_USER_ID})
    if not ids or on_sqlite(db):
        return
    for start in range(0, len(ids), _SHARE_CHUNK):
        chunk = ids[start : start + _SHARE_CHUNK]
        await db.execute(
            select(User.id)
            .where(User.id.in_(chunk))
            .order_by(User.id)
            .with_for_update(read=True, key_share=True)
        )


async def reread_actor(
    db: AsyncSession, actor: User | None, *, expected_created_at: datetime | None = None
) -> User | None:
    """Re-read the acting user after a share lock that includes them.

    A plain read: the caller's key share already holds the row against a delete
    and the guard's `FOR UPDATE`, so a change either landed before the share and
    shows here, or waits for this transaction. On SQLite call it after the write
    lock instead. The caller still re-runs its own permission check on the row.

    It's matched on `created_at` as well as the id, since SQLite's tables have no
    AUTOINCREMENT and a new account can take a deleted one's id. A caller that
    has already locked the actor's own row passes `expected_created_at`, noted
    before that lock, since the lock's re-read refreshed this same object.

    Returns:
        None for None (auth off), else the same object, refreshed.

    Raises:
        HTTPException: 401 if the user is gone or their id now belongs to someone
            else, 403 if they've been disabled, the answers `get_current_user` gives.
    """
    if actor is None:
        return None
    # The re-read overwrites this same object, so note who it was first.
    created_at = actor.created_at if expected_created_at is None else expected_created_at
    result = await db.execute(
        select(User).where(User.id == actor.id).execution_options(populate_existing=True)
    )
    fresh = result.scalar_one_or_none()
    if fresh is None or fresh.created_at != created_at:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
        )
    if not fresh.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )
    return fresh


async def take_sqlite_write_lock(db: AsyncSession) -> None:
    """Take SQLite's write lock now, so a re-read after it holds until the commit.

    SQLite's only wait is the database write lock at the first write, so a
    re-read before it can see a row that changes before the write that relies on
    it. This is `BEGIN IMMEDIATE`, with the vehicle lock's guard against an open
    transaction. On PostgreSQL it does nothing: the row locks already hold the
    re-read. A database still busy after `busy_timeout` goes to the 503 handler
    like any other writer's.

    Raises:
        RuntimeError: SQLite only, the driver is already inside a transaction.
    """
    if on_sqlite(db):
        await sqlite_begin_immediate(db, WRITE_FENCE_CONTRACT)

"""The user row lock helpers, and the harness the lock-order pair tests stand on.

The helpers' row locks only exist on PostgreSQL, so those tests skip on SQLite.
There the contract is the other way round: the generic helpers must leave the
driver outside a transaction, and `take_sqlite_write_lock` must open one and
hold the write lock. The last three tests prove the instrument itself.
"""

import asyncio
import sqlite3
import uuid
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.database import sqlite_database_path
from app.models.user import User
from app.services.user_lock import (
    SWEEP_SAVEPOINT_CONTRACT,
    lock_every_user_row,
    lock_user_row,
    reread_actor,
    share_user_rows,
    take_sqlite_write_lock,
)
from tests._lock_order import (
    NKU,
    Crossing,
    LockUsers,
    after_statement,
    blocked_statement,
    landed,
    until_lock_waiters,
    waits_on_users,
)
from tests._lock_waits import gave_up_waiting

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]


async def test_lock_user_row_returns_the_committed_row(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # Both dialects: the cached object comes back with what another session committed.
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as a, test_sessionmaker() as b:
        cached = await a.get(User, target.id)
        other = await b.get(User, target.id)
        assert other is not None
        other.full_name = "Changed"
        await b.commit()
        fresh = await lock_user_row(a, target.id)
        assert fresh is not None
        assert fresh is cached and fresh.full_name == "Changed"
        assert await lock_user_row(a, 10**9) is None


async def test_lock_user_row_blocks_writers_but_not_key_share(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await lock_user_row(holder, target.id)
        async with impatient() as s:
            await s.execute(
                select(User.id)
                .where(User.id == target.id)
                .with_for_update(read=True, key_share=True)
            )
        # FOR UPDATE and FOR NO KEY UPDATE are a delete's lock and a sign-in's.
        # FOR SHARE is the one a FOR SHARE holder would let through.
        for read, key_share in ((False, False), (False, True), (True, False)):
            async with impatient() as s:
                with pytest.raises(DBAPIError) as caught:
                    await s.execute(
                        select(User.id)
                        .where(User.id == target.id)
                        .with_for_update(read=read, key_share=key_share)
                    )
                assert gave_up_waiting(caught.value)


async def test_share_user_rows_blocks_a_delete_but_not_a_sign_in(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    a, b = await lock_users.make(session=False), await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await share_user_rows(holder, [None, b.id, a.id, b.id])
        for user_id in (a.id, b.id):
            async with impatient() as s:
                await s.execute(
                    select(User.id).where(User.id == user_id).with_for_update(key_share=True)
                )
            async with impatient() as s:
                with pytest.raises(DBAPIError) as caught:
                    await s.execute(select(User.id).where(User.id == user_id).with_for_update())
                assert gave_up_waiting(caught.value)


async def test_share_user_rows_takes_any_file_of_ids(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    # The imports hand it ids straight from the file (R2-M1).
    a = await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await share_user_rows(holder, [2**31, -5, *range(10**6, 10**6 + 40_000), a.id])
        async with impatient() as s:
            with pytest.raises(DBAPIError) as caught:
                await s.execute(select(User.id).where(User.id == a.id).with_for_update())
            assert gave_up_waiting(caught.value)
        await holder.rollback()


async def test_lock_every_user_row_blocks_a_sign_in_but_not_key_share(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    a, b = await lock_users.make(session=False), await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await lock_every_user_row(holder)
        for user_id in (a.id, b.id):
            async with impatient() as s:
                await s.execute(
                    select(User.id)
                    .where(User.id == user_id)
                    .with_for_update(read=True, key_share=True)
                )
            # A sign-in's NO KEY UPDATE, then FOR SHARE, which a FOR SHARE holder lets through.
            for read in (False, True):
                async with impatient() as s:
                    with pytest.raises(DBAPIError) as caught:
                        await s.execute(
                            select(User.id)
                            .where(User.id == user_id)
                            .with_for_update(read=read, key_share=not read)
                        )
                    assert gave_up_waiting(caught.value)


async def test_lock_every_user_row_scans_once_per_transaction(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    # A mode switch runs two sweeps in one transaction; a second scan would take
    # a user committed after the first sweep's generation bump (R1-H1).
    early = await lock_users.make(session=False)
    async with test_sessionmaker() as sweep:
        await lock_every_user_row(sweep)
        late = await lock_users.make(session=False)  # committed after the scan
        await lock_every_user_row(sweep)  # same transaction: no second scan
        async with impatient() as s:
            await s.execute(
                select(User.id).where(User.id == late.id).with_for_update(key_share=True)
            )
        async with impatient() as s:
            with pytest.raises(DBAPIError) as caught:
                await s.execute(
                    select(User.id).where(User.id == early.id).with_for_update(key_share=True)
                )
            assert gave_up_waiting(caught.value)
        await sweep.rollback()
        await lock_every_user_row(sweep)  # a new transaction scans again
        async with impatient() as s:
            with pytest.raises(DBAPIError) as caught:
                await s.execute(
                    select(User.id).where(User.id == late.id).with_for_update(key_share=True)
                )
            assert gave_up_waiting(caught.value)
        await sweep.rollback()


async def test_lock_every_user_row_refuses_a_savepoint(test_sessionmaker: Sessions) -> None:
    # Both dialects. A scan can't know how its savepoint ends: a rollback drops its
    # locks while the root's memo still counts them, so the next sweep skips holding none.
    async with test_sessionmaker() as sweep:
        async with sweep.begin_nested():
            with pytest.raises(RuntimeError) as caught:
                await lock_every_user_row(sweep)
        assert str(caught.value) == SWEEP_SAVEPOINT_CONTRACT
        await sweep.rollback()


@pytest.mark.parametrize("end", ["rollback", "release"])
async def test_lock_every_user_row_keeps_the_root_scan_past_a_savepoint(
    pg_only: None,
    test_sessionmaker: Sessions,
    impatient: Sessions,
    lock_users: LockUsers,
    end: str,
) -> None:
    # A savepoint that ends inside the sweep's transaction leaves the root's scan
    # standing, so the next sweep there still skips and never takes a later user.
    early = await lock_users.make(session=False)
    async with test_sessionmaker() as sweep:
        await lock_every_user_row(sweep)
        late = await lock_users.make(session=False)  # committed after the scan
        savepoint = await sweep.begin_nested()
        await (savepoint.rollback() if end == "rollback" else savepoint.commit())
        await lock_every_user_row(sweep)  # still the root's scan: no second one
        async with impatient() as s:
            await s.execute(
                select(User.id).where(User.id == late.id).with_for_update(key_share=True)
            )
        async with impatient() as s:
            with pytest.raises(DBAPIError) as caught:
                await s.execute(
                    select(User.id).where(User.id == early.id).with_for_update(key_share=True)
                )
            assert gave_up_waiting(caught.value)  # the root still holds it
        await sweep.rollback()


async def test_reread_actor_sees_what_changed(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # Both dialects: a stale actor is re-read, and gone or disabled is refused.
    gone = await lock_users.make(session=False)
    off = await lock_users.make(session=False)
    demoted = await lock_users.make(admin=True, session=False)
    async with test_sessionmaker() as a, test_sessionmaker() as b:
        stale = {u.id: await a.get(User, u.id) for u in (gone, off, demoted)}
        await b.execute(delete(User).where(User.id == gone.id))
        await b.execute(update(User).where(User.id == off.id).values(is_active=False))
        await b.execute(update(User).where(User.id == demoted.id).values(is_admin=False))
        await b.commit()
        assert await reread_actor(a, None) is None
        with pytest.raises(HTTPException) as missing:
            await reread_actor(a, stale[gone.id])
        assert (missing.value.status_code, missing.value.detail) == (
            401,
            "Could not validate credentials",
        )
        with pytest.raises(HTTPException) as disabled:
            await reread_actor(a, stale[off.id])
        assert (disabled.value.status_code, disabled.value.detail) == (
            403,
            "User account is inactive",
        )
        fresh = await reread_actor(a, stale[demoted.id])
        assert fresh is not None
        assert fresh is stale[demoted.id] and fresh.is_admin is False


async def test_reread_actor_refuses_a_reused_id(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # SQLite's create_all has no AUTOINCREMENT, so a new account can take a
    # deleted max id. Forced here with an explicit id, which PG allows too. A
    # rename keeps the account, so only created_at decides.
    replaced = await lock_users.make(admin=True, session=False)
    renamed = await lock_users.make(session=False)
    async with test_sessionmaker() as a, test_sessionmaker() as b:
        stale = await a.get(User, replaced.id)
        kept = await a.get(User, renamed.id)
        assert stale is not None and kept is not None
        tag = uuid.uuid4().hex[:12]
        await b.execute(delete(User).where(User.id == replaced.id))
        b.add(
            User(
                id=replaced.id,
                username=f"lockorder_{tag}",
                email=f"lockorder_{tag}@example.com",
                is_active=True,
                is_admin=True,
                created_at=stale.created_at + timedelta(seconds=1),
            )
        )
        await b.execute(
            update(User).where(User.id == renamed.id).values(username=f"lockorder_{tag}_r")
        )
        await b.commit()
        with pytest.raises(HTTPException) as reused:
            await reread_actor(a, stale)
        assert (reused.value.status_code, reused.value.detail) == (
            401,
            "Could not validate credentials",
        )
        fresh = await reread_actor(a, kept)
        assert fresh is kept
        assert kept.username == f"lockorder_{tag}_r"


@pytest.mark.parametrize(
    "helper", ["lock_user_row", "lock_every_user_row", "share_user_rows", "reread_actor"]
)
async def test_helpers_open_no_sqlite_transaction(
    test_engine: AsyncEngine, test_sessionmaker: Sessions, lock_users: LockUsers, helper: str
) -> None:
    if test_engine.dialect.name != "sqlite":
        pytest.skip("SQLite contract")
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as s:
        actor = await s.get(User, target.id)
        calls = {
            "lock_user_row": lambda: lock_user_row(s, target.id),
            "lock_every_user_row": lambda: lock_every_user_row(s),
            "share_user_rows": lambda: share_user_rows(s, [target.id]),
            "reread_actor": lambda: reread_actor(s, actor),
        }
        await calls[helper]()
        raw = await (await s.connection()).get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        # The driver's flag is the contract sqlite_begin_immediate checks (R1-F4).
        assert driver.in_transaction is False


async def test_take_sqlite_write_lock_holds_the_write_lock(
    sqlite_only: None, test_engine: AsyncEngine, test_sessionmaker: Sessions
) -> None:
    # The opposite contract: it opens the transaction and holds the write lock (R1-H3).
    async with test_sessionmaker() as s:
        await take_sqlite_write_lock(s)
        raw = await (await s.connection()).get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        assert driver.in_transaction is True
        path = sqlite_database_path(test_engine.url)
        assert path is not None
        other = sqlite3.connect(path, timeout=0.1)
        try:
            with pytest.raises(sqlite3.OperationalError):
                other.execute("BEGIN IMMEDIATE")
        finally:
            other.close()
        with pytest.raises(RuntimeError, match="take_sqlite_write_lock must open"):
            await take_sqlite_write_lock(s)
        await s.rollback()


async def test_take_sqlite_write_lock_takes_nothing_on_postgresql(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    # Row locks hold the re-read there, so the fence is a no-op, even twice in one transaction.
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as s:
        await take_sqlite_write_lock(s)
        await take_sqlite_write_lock(s)
        async with impatient() as other:
            await other.execute(update(User).where(User.id == target.id).values(full_name="Other"))
            await other.commit()
        fresh = await lock_user_row(s, target.id)
        assert fresh is not None and fresh.full_name == "Other"
        await s.rollback()


async def test_blocked_statement_refuses_two_waiters(
    pg_only: None, test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # Proves the instrument names a stray waiter instead of picking one (R1-F3).
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await lock_user_row(holder, target.id)

        async def wait() -> None:
            async with test_sessionmaker() as s:
                await lock_user_row(s, target.id)
                await s.rollback()

        waiters = [asyncio.create_task(wait()) for _ in range(2)]
        await until_lock_waiters(test_sessionmaker, 2)
        with pytest.raises(AssertionError) as caught:
            await blocked_statement(asyncio.Event(), test_sessionmaker, timeout=2)
        assert str(caught.value).count("FOR NO KEY UPDATE") == 2
        await holder.rollback()
    await asyncio.gather(*waiters)


async def test_blocked_statement_sees_a_waiter_that_came_later(
    pg_only: None, test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # Each poll is a new transaction. In one long one, pg_stat_activity keeps the first
    # poll's rows and query text, so a later waiter is missed or shows its old SQL.
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as holder:
        await lock_user_row(holder, target.id)
        watch = asyncio.create_task(blocked_statement(asyncio.Event(), test_sessionmaker))
        await asyncio.sleep(0.2)
        assert not watch.done()

        async def wait() -> None:
            async with test_sessionmaker() as s:
                await lock_user_row(s, target.id)
                await s.rollback()

        waiter = asyncio.create_task(wait())
        assert waits_on_users(await watch, NKU)
        await holder.rollback()
    await waiter


@pytest.mark.parametrize("same_row", [True, False])
async def test_crossing_reports_the_statement_a_party_waits_on(
    pg_only: None,
    test_sessionmaker: Sessions,
    crossing: Crossing,
    lock_users: LockUsers,
    same_row: bool,
) -> None:
    # Proves the instrument: the after_statement park, the pg_stat_activity poll, and the control.
    a, b = await lock_users.make(session=False), await lock_users.make(session=False)

    async def first() -> None:
        async with test_sessionmaker() as s:
            after_statement(s, "update", "users", crossing.park)
            await s.execute(update(User).where(User.id == a.id).values(full_name="held"))
            await s.commit()

    async def second() -> None:
        async with test_sessionmaker() as s:
            await s.execute(
                select(User.id).where(User.id == (a.id if same_row else b.id)).with_for_update()
            )
            await s.commit()

    held, other = await crossing.run(first(), second)
    landed(held)
    landed(other)
    assert ("FOR UPDATE" in (crossing.waited_on or "")) is same_row

"""The lock-order harness itself, so the pair tests don't stand on untested parts.

`Crossing.run` must refuse a first party that never parks: on SQLite a pair
test would otherwise pass with no lock held at all. The rest covers the hooks,
the per-request sessions, and what `LockUsers` seeds and tears down.
"""

import asyncio
import re
import types
import uuid
from typing import Any, cast

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import ColumnElement, delete, func, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import tests._lock_order as lock_order
from app.database import Base, get_db
from app.main import app
from app.models.audit_log import AuditLog
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.two_factor import UserRecoveryCode, UserTwoFactor, two_factor_secret_name
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.models.vehicle_transfer import VehicleTransfer
from app.services import auth as auth_service
from app.services.auth_sessions import session_is_valid
from app.services.two_factor import RECOVERY_CODE_COUNT
from app.services.user_lock import lock_user_row
from app.utils.datetime_utils import utc_now
from app.utils.settings_crypto import decrypt
from tests._lock_order import (
    PARTY_HEADER,
    Crossing,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    wrap_after,
)
from tests._lock_waits import gave_up_waiting

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]


async def _count(s: AsyncSession, model: type[Base], *where: ColumnElement[bool]) -> int | None:
    return await s.scalar(select(func.count()).select_from(model).where(*where))


@pytest.mark.parametrize("ending", ["returns", "raises", "is cancelled", "hangs"])
async def test_crossing_refuses_a_first_party_that_never_parks(
    crossing: Crossing, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    # Without the refusal the second party runs anyway, and on SQLite that passes.
    monkeypatch.setattr(lock_order, "PARK_DEADLINE", 0.2)
    seen: list[str] = []

    async def first() -> int:
        if ending == "raises":
            raise ValueError("boom")
        if ending == "is cancelled":
            raise asyncio.CancelledError
        if ending == "hangs":
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                seen.append("first cancelled")
                raise
        return 7

    async def second() -> int:
        seen.append("second ran")
        return 8

    expected = {
        "returns": "The first party finished without parking: 7",
        "raises": "The first party raised before it parked: ValueError('boom')",
        "is cancelled": "The first party was cancelled before it parked",
        "hangs": "The first party didn't park in 0.2 s",
    }[ending]
    with pytest.raises(AssertionError, match=re.escape(expected)):
        await crossing.run(first(), second, timeout=2.0)
    assert seen == (["first cancelled"] if ending == "hangs" else [])


async def test_park_holds_the_first_party_until_the_second_lands(
    sqlite_only: None, crossing: Crossing
) -> None:
    order: list[str] = []

    async def first() -> str:
        order.append("first parks")
        await crossing.park()
        order.append("first resumes")
        return "first"

    async def second() -> str:
        order.append("second lands")
        return "second"

    a, b = await crossing.run(first(), second)
    assert (landed(a), landed(b), crossing.waited_on) == ("first", "second", None)
    assert order == ["first parks", "second lands", "first resumes"]


async def test_park_gives_up_when_the_second_never_lands(
    sqlite_only: None, crossing: Crossing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lock_order, "PARK_DEADLINE", 0.2)
    with pytest.raises(AssertionError, match=re.escape("didn't reach its mark in 0.2 s")):
        await crossing.park()


async def test_lock_waiters_skip_a_backend_snapshotted_between_statements(
    pg_only: None, test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # pg_stat_activity keeps a transaction's first look at query and state but
    # reads the wait live. A poll that looked just before the wait began saw this mix.
    target = await lock_users.make(session=False)
    async with test_sessionmaker() as holder, test_sessionmaker() as waiter:
        await lock_user_row(holder, target.id)
        pid = await waiter.scalar(text("SELECT pg_backend_pid()"))
        blocked: asyncio.Task[object] | None = None
        try:
            async with test_sessionmaker() as observer:
                await observer.execute(text("SELECT count(*) FROM pg_stat_activity"))
                blocked = asyncio.create_task(lock_user_row(waiter, target.id))
                await lock_order.until_lock_waiters(test_sessionmaker, 1)
                looked = text(
                    "SELECT state, wait_event_type FROM pg_stat_activity WHERE pid = :pid"
                )
                row = (await observer.execute(looked, {"pid": pid})).one()
                assert (row.state, row.wait_event_type) == ("idle in transaction", "Lock")
                assert (await observer.execute(text(lock_order._LOCK_WAITERS))).all() == []
                await observer.rollback()
        finally:
            # The held row goes first, or a failed assert leaves the waiter stuck on it.
            await holder.rollback()
            if blocked is not None:
                await blocked
            await waiter.rollback()


async def test_blocked_statement_takes_a_waiter_once_two_polls_agree(
    test_sessionmaker: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even an active row can pair the statement before with a newer wait, so one
    # poll's answer only counts once a fresh poll shows the same backend on the
    # same statement. One backend throughout, so a pid match alone isn't enough.
    polls = iter([[(7, "SELECT 1")], [(7, "SELECT 2")], [(7, "SELECT 3")], [(7, "SELECT 3")]])

    async def scripted(_observer: Sessions) -> list[tuple[int, str]]:
        return next(polls)

    monkeypatch.setattr(lock_order, "_lock_waiters", scripted)
    assert await lock_order.blocked_statement(asyncio.Event(), test_sessionmaker) == "SELECT 3"


async def test_wrap_after_runs_the_hook_once_after_the_original(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def original(x: int) -> int:
        calls.append(f"original {x}")
        return x * 2

    async def hook() -> None:
        calls.append("hook")

    owner = types.SimpleNamespace(fn=original)
    wrap_after(monkeypatch, owner, "fn", hook)
    assert await owner.fn(1) == 2
    assert await owner.fn(2) == 4
    assert calls == ["original 1", "hook", "original 2"]


async def test_after_statement_fires_once_on_the_named_table(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    a = await lock_users.make(session=False)
    calls: list[str] = []

    async def hook() -> None:
        calls.append("hook")

    async with test_sessionmaker() as s:
        after_statement(s, "select", "auth_sessions", hook)
        after_statement(s, "delete", "users", hook)
        await s.execute(select(User.id).where(User.id == a.id))
        assert calls == []
        after_statement(s, "select", "users", hook)
        rows = (await s.execute(select(User.id).where(User.id == a.id))).scalars().all()
        assert rows == [a.id] and calls == ["hook"]
        again = (await s.execute(select(User.id).where(User.id == a.id))).scalars().all()
        assert again == [a.id] and calls == ["hook"]
    async with test_sessionmaker() as s:
        # A get is a select too.
        after_statement(s, "select", "users", hook)
        got = await s.get(User, a.id)
        assert got is not None and got.id == a.id and calls == ["hook", "hook"]


async def test_after_statement_hands_back_a_delete_rowcount(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    a = await lock_users.make(session=False)
    await lock_users.session(a.id)
    await lock_users.session(a.id)
    calls: list[str] = []

    async def hook() -> None:
        calls.append("hook")

    async with test_sessionmaker() as s:
        after_statement(s, "update", "auth_sessions", hook)
        after_statement(s, "delete", "auth_sessions", hook)
        result = await s.execute(delete(AuthSession).where(AuthSession.user_id == a.id))
        assert cast(CursorResult[Any], result).rowcount == 2 and calls == ["hook"]
        await s.commit()


async def test_after_statement_hook_runs_while_the_lock_is_held(
    pg_only: None, test_sessionmaker: Sessions, impatient: Sessions, lock_users: LockUsers
) -> None:
    # The pair tests park here, so the statement's row lock must already be taken.
    a = await lock_users.make(session=False)
    gave_up: list[bool] = []

    async def hook() -> None:
        async with impatient() as other:
            try:
                await other.execute(select(User.id).where(User.id == a.id).with_for_update())
            except DBAPIError as exc:
                gave_up.append(gave_up_waiting(exc))
            else:
                gave_up.append(False)

    async with test_sessionmaker() as s:
        after_statement(s, "update", "users", hook)
        await s.execute(update(User).where(User.id == a.id).values(full_name="Held"))
        await s.rollback()
    assert gave_up == [True]


async def test_party_sessions_gives_each_request_its_own_session(
    client: AsyncClient,
    test_sessionmaker: Sessions,
    lock_users: LockUsers,
    db_session: AsyncSession,
) -> None:
    user = await lock_users.make()
    previous = app.dependency_overrides[get_db]
    got: list[AsyncSession] = []
    async with party_sessions(test_sessionmaker, {"me": got.append, "you": got.append}):
        assert app.dependency_overrides[get_db] is not previous
        # No party and an unknown party get no setup, so only three land in got.
        responses: list[Response] = []
        for party in (None, "me", "nobody", "me", "you"):
            headers = user.headers if party is None else {**user.headers, PARTY_HEADER: party}
            responses.append(await client.get("/api/auth/me", headers=headers))
    assert app.dependency_overrides[get_db] is previous
    assert [r.status_code for r in responses] == [200] * 5
    assert {r.json()["username"] for r in responses} == {user.username}
    assert len(got) == 3
    assert all(a is not b for i, a in enumerate(got) for b in got[i + 1 :])
    assert all(s is not db_session for s in got)


async def test_party_sessions_leaves_no_override_behind(test_sessionmaker: Sessions) -> None:
    assert get_db not in app.dependency_overrides
    async with party_sessions(test_sessionmaker):
        assert get_db in app.dependency_overrides
    assert get_db not in app.dependency_overrides


async def test_two_requests_cross_on_postgresql(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The shape the pair tests take: the first request parks mid-flight while the second runs.
    one, two = await lock_users.make(), await lock_users.make()
    wrap_after(monkeypatch, auth_service, "authenticate_session", crossing.park)
    async with party_sessions(test_sessionmaker):
        r1, r2 = await crossing.run(
            client.get("/api/auth/me", headers=one.headers),
            lambda: client.get("/api/auth/me", headers=two.headers),
        )
    assert landed(r1).json()["username"] == one.username
    assert landed(r2).json()["username"] == two.username
    assert crossing.holding.is_set() and crossing.waited_on is None


async def test_lock_users_seed_what_the_pair_tests_need(
    test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    admin = await lock_users.make(admin=True)
    secret = await lock_users.factor(admin.id, confirmed=True, recovery_codes=True)
    pending = await lock_users.make(session=False)
    pending_secret = await lock_users.factor(pending.id, confirmed=False)
    live = await lock_users.challenge(admin.id, "totp")
    stale = await lock_users.challenge(admin.id, "totp", expired=True)
    idle = await lock_users.session(admin.id, expired=True, auth_method="oidc")
    fresh = await lock_users.session(admin.id)
    await lock_users.csrf(admin.id, fresh)
    await lock_users.csrf(admin.id, fresh, expired=True)
    now = utc_now()
    async with test_sessionmaker() as s:
        user = await s.get(User, admin.id)
        assert user is not None and user.is_admin and user.is_active
        assert admin.headers and admin.session_id is not None
        signed_in = await s.get(AuthSession, admin.session_id)
        assert signed_in is not None and signed_in.user_id == admin.id
        assert pending.headers == {} and pending.session_id is None

        factor = await s.get(UserTwoFactor, admin.id)
        assert factor is not None and factor.confirmed_at is not None
        opened = decrypt(two_factor_secret_name(admin.id), factor.secret_ciphertext)
        assert opened.plaintext == secret
        codes = await _count(s, UserRecoveryCode, UserRecoveryCode.user_id == admin.id)
        assert codes == RECOVERY_CODE_COUNT
        started = await s.get(UserTwoFactor, pending.id)
        assert started is not None and started.confirmed_at is None
        assert started.pending_expires_at is not None and started.pending_expires_at > now
        opened = decrypt(two_factor_secret_name(pending.id), started.secret_ciphertext)
        assert opened.plaintext == pending_secret

        found = await s.execute(
            select(AuthChallenge.expires_at).where(AuthChallenge.user_id == admin.id)
        )
        assert sorted(at > now for at in found.scalars()) == [False, True] and live != stale
        idle_row = await s.get(AuthSession, idle)
        fresh_row = await s.get(AuthSession, fresh)
        assert idle_row is not None and fresh_row is not None
        assert idle_row.auth_method == "oidc" and not session_is_valid(idle_row)
        assert session_is_valid(fresh_row) and fresh_row.two_factor_verified is False
        tokens = await s.execute(select(CSRFToken.expires_at).where(CSRFToken.session_id == fresh))
        assert sorted(at > now for at in tokens.scalars()) == [False, True]


async def test_cleanup_takes_the_rows_that_dont_cascade(
    db_session: AsyncSession, test_sessionmaker: Sessions, lock_users: LockUsers
) -> None:
    # Each row names the lock user in one column only, on someone else's vehicle,
    # so no cascade from deleting the user can take it.
    outside = LockUsers(db_session)
    try:
        owner = await outside.make(session=False)
        friend = await outside.make(session=False)
        gone = await lock_users.make(session=False)
        vin = f"LCK{uuid.uuid4().hex[:14].upper()}"
        action = f"lockorder_{vin}"
        db_session.add(Vehicle(vin=vin, user_id=owner.id, nickname="Lock", vehicle_type="Car"))
        await db_session.commit()
        db_session.add_all(
            [
                VehicleShare(
                    vehicle_vin=vin, user_id=friend.id, permission="read", shared_by=gone.id
                ),
                VehicleTransfer(
                    vehicle_vin=vin,
                    from_user_id=gone.id,
                    to_user_id=owner.id,
                    transferred_by=owner.id,
                    transferred_at=utc_now(),
                ),
                VehicleTransfer(
                    vehicle_vin=vin,
                    from_user_id=owner.id,
                    to_user_id=gone.id,
                    transferred_by=owner.id,
                    transferred_at=utc_now(),
                ),
                VehicleTransfer(
                    vehicle_vin=vin,
                    from_user_id=None,
                    to_user_id=friend.id,
                    transferred_by=gone.id,
                    transferred_at=utc_now(),
                ),
                AuditLog(user_id=gone.id, action=action, success=1),
                AuditLog(action=action, resource_type="user", resource_id=str(gone.id), success=1),
            ]
        )
        await db_session.commit()

        await lock_users.cleanup()

        async with test_sessionmaker() as s:
            assert await s.get(User, gone.id) is None
            assert await _count(s, VehicleShare, VehicleShare.vehicle_vin == vin) == 0
            assert await _count(s, VehicleTransfer, VehicleTransfer.vehicle_vin == vin) == 0
            assert await _count(s, AuditLog, AuditLog.action == action) == 0
            # Someone else's rows stay.
            assert await s.get(Vehicle, vin) is not None
            kept = await _count(s, User, User.id.in_([owner.id, friend.id]))
            assert kept == 2
    finally:
        await outside.cleanup()

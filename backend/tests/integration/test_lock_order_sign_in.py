"""Lock order for the password sign-in and its second steps: the user's row first.

The 2FA, enrollment and recovery-code steps lock the challenge's user row
before they write anything, then read the challenge again, so they wait for an
admin change or delete instead of crossing it. The password sign-in locks the
row after Argon2 and checks the hash it verified is still the account's. Row
locks only exist on PostgreSQL, so those pairs skip on SQLite. There the fence
before the row lock is the only wait, and the `test_sqlite_*` pairs pin it.
"""

import time
import uuid
from collections.abc import Coroutine
from typing import Any

import pytest
from httpx import AsyncClient, Response
from pyotp.totp import TOTP
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.auth_session import AuthSession
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.routes import auth as auth_routes
from app.services.two_factor import MAX_FAILED_ATTEMPTS
from app.utils.auth_cookies import LOGIN_CHALLENGE_COOKIE_NAME
from tests._lock_order import (
    NKU,
    Account,
    Crossing,
    LockUsers,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]

PASSWORD = "testpassword123"
NEW_PASSWORD = "N3w-passw0rd!"
SIGN_IN_AGAIN = {"detail": "Sign in again"}


def _challenge_cookie(token: str) -> dict[str, str]:
    return {"Cookie": f"{LOGIN_CHALLENGE_COOKIE_NAME}={token}"}


def _challenge_cookie_cleared(response: Response) -> bool:
    return any(
        header.startswith(f"{LOGIN_CHALLENGE_COOKIE_NAME}=") and "Max-Age=0" in header
        for header in response.headers.get_list("set-cookie")
    )


def _wrong_code(secret: str) -> str:
    """Six digits that no step near now accepts, with room for a step to tick over."""
    totp = TOTP(secret)
    now = time.time()
    near = {totp.at(now, counter_offset=offset) for offset in range(-2, 3)}
    return next(code for code in (f"{n:06d}" for n in range(1_000_000)) if code not in near)


def _two_factor_sign_in(
    client: AsyncClient, token: str, code: str
) -> Coroutine[Any, Any, Response]:
    return client.post("/api/auth/login/2fa", json={"code": code}, headers=_challenge_cookie(token))


def _password_sign_in(client: AsyncClient, target: Account) -> Coroutine[Any, Any, Response]:
    return client.post("/api/auth/login", json={"username": target.username, "password": PASSWORD})


def _password_reset(
    client: AsyncClient, admin: Account, target: Account
) -> Coroutine[Any, Any, Response]:
    return client.put(
        f"/api/auth/users/{target.id}/password",
        json={"new_password": NEW_PASSWORD},
        headers=admin.headers,
    )


async def _sessions_of(test_sessionmaker: Sessions, user_id: int) -> int:
    async with test_sessionmaker() as s:
        count = select(func.count()).select_from(AuthSession).where(AuthSession.user_id == user_id)
        return await s.scalar(count) or 0


async def _no_step_used(test_sessionmaker: Sessions, user_id: int) -> None:
    """The sign-in never got as far as checking its code."""
    async with test_sessionmaker() as s:
        factor = await s.get(UserTwoFactor, user_id)
        assert factor is not None and factor.last_used_step is None


async def test_disable_vs_two_factor_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.mark)

    async with party_sessions(test_sessionmaker):
        disable, login = await crossing.run(
            client.put(
                f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers
            ),
            lambda: client.post(
                "/api/auth/login/2fa",
                json={"code": TOTP(secret).now()},
                headers={"Cookie": f"{LOGIN_CHALLENGE_COOKIE_NAME}={token}"},
            ),
        )

    # On main the sign-in reaches its consume (waited_on is None), then one side gets a 503.
    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    response = landed(login)
    assert (response.status_code, response.json()) == (401, {"detail": "Sign in again"})
    assert await _sessions_of(test_sessionmaker, target.id) == 0
    await _no_step_used(test_sessionmaker, target.id)


async def test_delete_vs_required_enrollment(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main it waits on INSERT INTO user_recovery_codes, then deadlocks.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=False)
    token = await lock_users.challenge(target.id, "enroll")
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.mark)

    async with party_sessions(test_sessionmaker):
        deleted, confirm = await crossing.run(
            client.delete(f"/api/auth/users/{target.id}", headers=admin.headers),
            lambda: client.post(
                "/api/auth/login/enroll/confirm",
                json={"code": TOTP(secret).now()},
                headers=_challenge_cookie(token),
            ),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(deleted).status_code == 204
    response = landed(confirm)
    assert (response.status_code, response.json()) == (401, SIGN_IN_AGAIN)
    async with test_sessionmaker() as s:
        assert await s.get(User, target.id) is None


async def test_disable_vs_password_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main it reaches the purge, which holds the expired rows the guard's
    # revoke wants, then waits on the guard's row: a deadlock.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    await lock_users.session(target.id, expired=True)
    await lock_users.challenge(target.id, "totp", expired=True)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "purge_expired_auth_state", crossing.mark)

    async with party_sessions(test_sessionmaker):
        disable, login = await crossing.run(
            client.put(
                f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers
            ),
            lambda: _password_sign_in(client, target),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    response = landed(login)
    assert (response.status_code, response.json()) == (403, {"detail": "User account is inactive"})
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_delete_vs_two_factor_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the sign-in reaches its consume, then one side gets a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.mark)

    async with party_sessions(test_sessionmaker):
        deleted, login = await crossing.run(
            client.delete(f"/api/auth/users/{target.id}", headers=admin.headers),
            lambda: _two_factor_sign_in(client, token, TOTP(secret).now()),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(deleted).status_code == 204
    response = landed(login)
    assert (response.status_code, response.json()) == (401, SIGN_IN_AGAIN)
    async with test_sessionmaker() as s:
        assert await s.get(User, target.id) is None


async def test_password_reset_vs_two_factor_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main it waits on the consume's DELETE FROM auth_challenges. No
    # deadlock, but the sign-in burns the code's step first.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.mark)

    async with party_sessions(test_sessionmaker):
        reset, login = await crossing.run(
            _password_reset(client, admin, target),
            lambda: _two_factor_sign_in(client, token, TOTP(secret).now()),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(reset).status_code == 204
    response = landed(login)
    assert (response.status_code, response.json()) == (401, SIGN_IN_AGAIN)
    await _no_step_used(test_sessionmaker, target.id)


async def test_password_reset_vs_password_sign_in(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the sign-in never waits on the row, and gets a 200 and a live
    # session on the password the admin just replaced.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)

    async with party_sessions(test_sessionmaker):
        reset, login = await crossing.run(
            _password_reset(client, admin, target), lambda: _password_sign_in(client, target)
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(reset).status_code == 204
    response = landed(login)
    assert (response.status_code, response.json()) == (
        401,
        {"detail": "Incorrect username or password"},
    )
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_logout_vs_required_enrollment(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the logout waits on DELETE FROM auth_challenges, behind the
    # consumed challenge. With a second challenge to take first, it deadlocks.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=False)
    token = await lock_users.challenge(target.id, "enroll")
    wrap_after(monkeypatch, auth_routes, "consume_auth_challenge", crossing.park)

    async with party_sessions(test_sessionmaker):
        confirm, logout = await crossing.run(
            client.post(
                "/api/auth/login/enroll/confirm",
                json={"code": TOTP(secret).now()},
                headers=_challenge_cookie(token),
            ),
            lambda: client.post("/api/auth/logout", headers=target.headers),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(confirm)
    assert response.status_code == 200 and len(response.json()["recovery_codes"]) == 10
    assert landed(logout).status_code == 200
    async with test_sessionmaker() as s:
        factor = await s.get(UserTwoFactor, target.id)
        assert factor is not None and factor.confirmed_at is not None
        codes = select(func.count()).select_from(UserRecoveryCode)
        assert await s.scalar(codes.where(UserRecoveryCode.user_id == target.id)) == 10
        found = await s.scalars(select(AuthSession.id).where(AuthSession.user_id == target.id))
        sessions = found.all()
        assert target.session_id not in sessions and len(sessions) == 1  # the enrollment's own


async def test_two_factor_sign_in_judged_on_the_locked_row(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # On main the sign-in read the account before the holder committed, then
    # issued a session to an account that was off by then.
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")

    async def hold() -> None:
        # Turns the account off but leaves the challenge, which no route does,
        # so only the inactive check can refuse.
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await holder.execute(update(User).where(User.id == target.id).values(is_active=False))
            await crossing.park()
            await holder.commit()

    async with party_sessions(test_sessionmaker):
        held, login = await crossing.run(
            hold(), lambda: _two_factor_sign_in(client, token, TOTP(secret).now())
        )

    landed(held)
    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(login)
    assert (response.status_code, response.json()) == (403, {"detail": "User account is inactive"})
    assert await _sessions_of(test_sessionmaker, target.id) == 0
    await _no_step_used(test_sessionmaker, target.id)


async def test_step_up_right_password_vs_sign_in_miss(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #347: a sign-in's fifth miss arms the factor's lock. It takes the row
    # first now, so it can't land while a step-up holds the row through its
    # password check. On main it arms the lock mid-check, and the step-up's
    # second look at the lock answers 429.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")
    async with test_sessionmaker() as s:
        await s.execute(
            update(UserTwoFactor)
            .where(UserTwoFactor.user_id == target.id)
            .values(failed_attempts=MAX_FAILED_ATTEMPTS - 1)
        )
        await s.commit()
    moved = f"moved_{uuid.uuid4().hex[:12]}@example.com"
    # The step-up's first read of the factor, with the row and S0 held.
    wrap_after(monkeypatch, auth_routes, "fresh_two_factor_record", crossing.park)

    async with party_sessions(test_sessionmaker):
        change, login = await crossing.run(
            client.put(
                "/api/auth/me",
                json={
                    "email": moved,
                    "current_password": PASSWORD,
                    "two_factor_code": TOTP(secret).now(),
                },
                headers=target.headers,
            ),
            lambda: _two_factor_sign_in(client, token, _wrong_code(secret)),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(change)
    assert response.status_code == 200, response.text
    assert response.json()["email"] == moved
    # The email change took the challenge with it, so the miss never counted.
    response = landed(login)
    assert (response.status_code, response.json()) == (401, SIGN_IN_AGAIN)
    async with test_sessionmaker() as s:
        factor = await s.get(UserTwoFactor, target.id)
        assert factor is not None
        assert (factor.failed_attempts, factor.locked_until) == (0, None)


async def test_password_sign_in_hashes_before_the_fence_and_the_lock(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Argon2 runs first, so a stranger typing a username can't hold the row through it.
    target = await lock_users.make(session=False)
    calls: list[str] = []
    authenticate = auth_routes.authenticate_user
    fence = auth_routes.take_sqlite_write_lock
    lock = auth_routes.lock_user_row

    async def record_authenticate(db: AsyncSession, username: str, password: str) -> User | None:
        user = await authenticate(db, username, password)
        calls.append("argon2")
        return user

    async def record_fence(db: AsyncSession) -> None:
        calls.append("fence")
        await fence(db)

    async def record_lock(db: AsyncSession, user_id: int) -> User | None:
        calls.append("lock")
        return await lock(db, user_id)

    monkeypatch.setattr(auth_routes, "authenticate_user", record_authenticate)
    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", record_fence)
    monkeypatch.setattr(auth_routes, "lock_user_row", record_lock)

    async with party_sessions(test_sessionmaker):
        response = await _password_sign_in(client, target)

    assert response.status_code == 200, response.text
    assert calls == ["argon2", "fence", "lock"]


@pytest.mark.parametrize("mark", ["after_argon2", "at_fence"])
async def test_sqlite_password_reset_vs_password_sign_in(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    mark: str,
) -> None:
    # On main the sign-in waits at its purge's DELETE for the reset to commit,
    # then issues a session on the old password.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    if mark == "after_argon2":
        # The reset parks after its first write, holding the write lock. The
        # admin party never calls authenticate_user.
        wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)
        wrap_after(monkeypatch, auth_routes, "authenticate_user", crossing.mark)
    else:
        fence = auth_routes.take_sqlite_write_lock

        async def mark_then_fence(db: AsyncSession) -> None:
            await crossing.mark()
            await fence(db)

        async def park_then_watch() -> None:
            # Installed now: the reset went through its own fence before it got here.
            monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", mark_then_fence)
            await crossing.park()

        wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", park_then_watch)

    async with party_sessions(test_sessionmaker):
        reset, login = await crossing.run(
            _password_reset(client, admin, target), lambda: _password_sign_in(client, target)
        )

    assert crossing.waited_on is None
    assert landed(reset).status_code == 204
    response = landed(login)
    assert (response.status_code, response.json()) == (
        401,
        {"detail": "Incorrect username or password"},
    )
    assert await _sessions_of(test_sessionmaker, target.id) == 0


async def test_sqlite_disable_vs_password_sign_in(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A disable doesn't touch the hash, so the locked row's is_active is all that
    # refuses a sign-in it lands behind. On main nothing calls the fence, so the
    # sign-in runs into the parked disable's write lock: a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    # The disable parks holding the write lock it took in lock_auth_settings.
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    fence = auth_routes.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        # The disable never calls the fence, so only the sign-in can set the mark.
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", mark_then_fence)

    async with party_sessions(test_sessionmaker):
        disable, login = await crossing.run(
            client.put(
                f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers
            ),
            lambda: _password_sign_in(client, target),
        )

    assert crossing.waited_on is None
    assert landed(disable).status_code == 200
    response = landed(login)
    assert (response.status_code, response.json()) == (403, {"detail": "User account is inactive"})
    assert await _sessions_of(test_sessionmaker, target.id) == 0


@pytest.mark.parametrize("guard", ["disable", "delete"])
async def test_sqlite_guard_vs_two_factor_sign_in(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    guard: str,
) -> None:
    # Marked at the fence, so the guard commits while the sign-in waits there,
    # and every read its refusal rests on comes after. On main nothing calls
    # the fence, so the sign-in runs into the parked guard's write lock: a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    secret = await lock_users.factor(target.id, confirmed=True)
    token = await lock_users.challenge(target.id, "totp")
    # The guard parks holding the write lock it took in lock_auth_settings.
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    fence = auth_routes.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        # The guard never calls the fence, so only the sign-in can set the mark.
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", mark_then_fence)
    first = (
        client.put(f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers)
        if guard == "disable"
        else client.delete(f"/api/auth/users/{target.id}", headers=admin.headers)
    )

    async with party_sessions(test_sessionmaker):
        guarded, login = await crossing.run(
            first, lambda: _two_factor_sign_in(client, token, TOTP(secret).now())
        )

    assert crossing.waited_on is None
    assert landed(guarded).status_code == (200 if guard == "disable" else 204)
    response = landed(login)
    assert response.status_code == 401, response.text
    assert response.json() == SIGN_IN_AGAIN
    # Refused after the lock, and that refusal drops the cookie too.
    assert _challenge_cookie_cleared(response)
    assert await _sessions_of(test_sessionmaker, target.id) == 0
    if guard == "disable":
        await _no_step_used(test_sessionmaker, target.id)
    else:
        async with test_sessionmaker() as s:
            assert await s.get(User, target.id) is None

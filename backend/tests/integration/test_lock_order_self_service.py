"""Lock order for the self-service security changes and logout: the user's row first.

The seven self-service routes and the CSRF refresh lock the signed-in user's
row, then their own session by its token hash, before they write any auth row,
so they wait for an admin change or delete instead of crossing it. Logout takes
the row too. The session touch is one UPDATE matched on the token hash, so a
session revoked since its read is a 401, not a 500 or a touch on whoever took
its id. Row locks only exist on PostgreSQL, so those pairs skip on SQLite.
There the fence is the only wait, and the `test_sqlite_*` pairs pin it.

An email change takes `FOR UPDATE` at that first lock, since the commit's
UPDATE of a unique column needs that strength and a vehicle writer's key
share would otherwise stall it there, holding the auth rows it wrote.
"""

import secrets
import uuid
from collections.abc import Callable, Coroutine
from datetime import datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from pyotp.totp import TOTP
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import ORMExecuteState
from sqlalchemy.sql import ClauseElement

from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.two_factor import UserTwoFactor
from app.models.user import User
from app.routes import auth as auth_routes
from app.services import auth as auth_service
from app.services.hashed_tokens import hash_token
from app.services.user_lock import share_user_rows
from app.utils.datetime_utils import utc_now
from tests._lock_order import (
    NKU,
    PARTY_HEADER,
    Account,
    Crossing,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]
type Send = Callable[[AsyncClient, dict[str, str], str | None], Coroutine[Any, Any, Response]]

PASSWORD = "testpassword123"
NEW_PASSWORD = "N3w-passw0rd!"
SIGNED_OUT = {"detail": "Could not validate credentials"}
#: The full row lock an email change takes. Not a substring of NKU.
FOR_UPDATE = "FOR UPDATE"


def _code(secret: str | None) -> str:
    assert secret is not None, "this request needs the factor's secret"
    return TOTP(secret).now()


def _fresh_email() -> str:
    return f"fresh_{uuid.uuid4().hex[:12]}@example.com"


# Each self-service request, sent with the target's cookie. The secret is the
# factor's, for the ones that send a code.
_SEND: dict[str, Send] = {
    "setup": lambda client, headers, _: client.post(
        "/api/auth/2fa/setup", json={"current_password": PASSWORD}, headers=headers
    ),
    "setup_confirm": lambda client, headers, secret: client.post(
        "/api/auth/2fa/setup/confirm", json={"code": _code(secret)}, headers=headers
    ),
    "disable": lambda client, headers, secret: client.post(
        "/api/auth/2fa/disable",
        json={"current_password": PASSWORD, "code": _code(secret)},
        headers=headers,
    ),
    "recovery_codes": lambda client, headers, secret: client.post(
        "/api/auth/2fa/recovery-codes",
        json={"current_password": PASSWORD, "code": _code(secret)},
        headers=headers,
    ),
    "revoke_others": lambda client, headers, _: client.post(
        "/api/auth/sessions/revoke-others", headers=headers
    ),
    "email": lambda client, headers, _: client.put(
        "/api/auth/me", json={"email": _fresh_email()}, headers=headers
    ),
    "password": lambda client, headers, _: client.put(
        "/api/auth/me/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=headers,
    ),
    "csrf_refresh": lambda client, headers, _: client.get("/api/auth/csrf-token", headers=headers),
}

# The factor each request needs: pending (False) or confirmed (True). Absent is none.
_FACTOR: dict[str, bool] = {"setup_confirm": False, "disable": True, "recovery_codes": True}


async def _factor_for(users: LockUsers, user_id: int, case: str) -> str | None:
    """Seed the factor this case's request needs, and return its secret."""
    if case not in _FACTOR:
        return None
    return await users.factor(user_id, confirmed=_FACTOR[case])


def _disable(client: AsyncClient, admin: Account, target: Account) -> Coroutine[Any, Any, Response]:
    """The guard: an admin turning the target's account off."""
    return client.put(
        f"/api/auth/users/{target.id}", json={"is_active": False}, headers=admin.headers
    )


def _signed_out(response: Response) -> None:
    assert (response.status_code, response.json()) == (401, SIGNED_OUT), response.text


@pytest.mark.parametrize("case", ["password", "email"])
async def test_disable_vs_credential_change(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main the change reaches its revoke, then one side gets a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    await lock_users.session(target.id)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.mark)

    async with party_sessions(test_sessionmaker):
        disable, change = await crossing.run(
            _disable(client, admin, target), lambda: _SEND[case](client, target.headers, None)
        )

    assert waits_on_users(crossing.waited_on, FOR_UPDATE if case == "email" else NKU)
    assert landed(disable).status_code == 200
    _signed_out(landed(change))


def _email_change(
    client: AsyncClient, who: str, target: Account, admin: Account, email: str
) -> Coroutine[Any, Any, Response]:
    """The target changing its own email, or an admin changing it, as party "email"."""
    if who == "self":
        headers = target.headers | {PARTY_HEADER: "email"}
        return client.put("/api/auth/me", json={"email": email}, headers=headers)
    headers = admin.headers | {PARTY_HEADER: "email"}
    return client.put(f"/api/auth/users/{target.id}", json={"email": email}, headers=headers)


def _recorded(statements: list[str]) -> Callable[[AsyncSession], None]:
    """Note every statement the party's session executes, compiled for its own dialect.

    `do_orm_execute` sees `session.execute(...)`, which is how every lock and
    every auth-row write here is sent, never a flush.
    """

    def setup(session: AsyncSession) -> None:
        def listener(state: ORMExecuteState) -> None:
            statement = state.statement
            assert isinstance(statement, ClauseElement)
            statements.append(str(statement.compile(dialect=state.session.get_bind().dialect)))

        event.listen(session.sync_session, "do_orm_execute", listener)

    return setup


def _auth_row_writes(statements: list[str]) -> list[str]:
    return [s for s in statements if "auth_sessions" in s and not s.startswith("SELECT")]


@pytest.mark.parametrize("who", ["self", "admin"])
async def test_key_share_vs_email_change(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    who: str,
) -> None:
    # A vehicle writer's key share on U. On b4c17838 the change took FOR NO KEY
    # UPDATE, revoked U's other sessions, then waited at the commit's UPDATE of
    # the email, still holding them.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    await lock_users.session(target.id)
    statements: list[str] = []
    at_wait: list[str] = []

    async def hold() -> None:
        async with test_sessionmaker() as holder:
            await share_user_rows(holder, [target.id])
            await crossing.park()
            at_wait.extend(statements)
            await holder.commit()

    async with party_sessions(test_sessionmaker, {"email": _recorded(statements)}):
        held, change = await crossing.run(
            hold(), lambda: _email_change(client, who, target, admin, _fresh_email())
        )

    landed(held)
    assert waits_on_users(crossing.waited_on, FOR_UPDATE)
    assert _auth_row_writes(at_wait) == []
    response = landed(change)
    assert response.status_code == 200, response.text
    # The recorder does see the revoke, once the change gets past its wait.
    assert _auth_row_writes(statements) != []


@pytest.mark.parametrize("who", ["self", "admin"])
async def test_email_moved_before_the_lock_takes_it_again(
    pg_only: None,
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
) -> None:
    # The save resends U's address, so the first read says no change and the
    # lock is FOR NO KEY UPDATE. Another admin moves the address before it, so
    # on the locked row it is a change, and the row is locked again FOR UPDATE
    # before any auth row. On b4c17838 nothing took FOR UPDATE at all.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    await lock_users.session(target.id)
    async with test_sessionmaker() as s:
        stored = await s.scalar(select(User.email).where(User.id == target.id))
    assert stored is not None
    fence = auth_routes.take_sqlite_write_lock

    async def moved_first(db: AsyncSession) -> None:
        async with test_sessionmaker() as other:
            moved = update(User).where(User.id == target.id).values(email=_fresh_email())
            await other.execute(moved)
            await other.commit()
        await fence(db)

    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", moved_first)
    statements: list[str] = []

    async with party_sessions(test_sessionmaker, {"email": _recorded(statements)}):
        response = await _email_change(client, who, target, admin, stored)

    assert response.status_code == 200, response.text
    assert response.json()["email"] == stored
    row_locks = [i for i, s in enumerate(statements) if "FROM users" in s and " FOR " in s]
    full = [i for i in row_locks if statements[i].endswith(FOR_UPDATE)]
    auth = [i for i, s in enumerate(statements) if "auth_sessions" in s and " FOR " in s]
    writes = [i for i, s in enumerate(statements) if s in _auth_row_writes(statements)]
    assert full != [] and writes != []
    assert full[0] < min(auth + writes)


async def test_disable_vs_two_factor_disable(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No other session, so the guard's revoke takes S0 whatever the scan order.
    # On main the change reaches its revoke, then one side gets a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)
    await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.mark)

    async with party_sessions(test_sessionmaker):
        disable, change = await crossing.run(
            _disable(client, admin, target),
            lambda: _SEND["disable"](client, target.headers, secret),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    _signed_out(landed(change))
    async with test_sessionmaker() as s:
        assert await s.get(UserTwoFactor, target.id) is not None


@pytest.mark.parametrize("case", ["setup", "setup_confirm", "recovery_codes"])
async def test_delete_vs_factor_change(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main setup waits on INSERT INTO user_two_factor and fails its FK; the
    # other two wait on INSERT INTO user_recovery_codes and deadlock.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await _factor_for(lock_users, target.id, case)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        deleted, change = await crossing.run(
            client.delete(f"/api/auth/users/{target.id}", headers=admin.headers),
            lambda: _SEND[case](client, target.headers, secret),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(deleted).status_code == 204
    _signed_out(landed(change))


async def test_two_factor_reset_vs_recovery_codes(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # On main the codes wait on DELETE FROM user_recovery_codes, then deadlock.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True, recovery_codes=True)
    setup = {"admin": lambda s: after_statement(s, "delete", "user_recovery_codes", crossing.park)}

    async with party_sessions(test_sessionmaker, setup):
        reset, codes = await crossing.run(
            client.post(
                f"/api/auth/users/{target.id}/2fa/reset",
                headers={**admin.headers, PARTY_HEADER: "admin"},
            ),
            lambda: _SEND["recovery_codes"](client, target.headers, secret),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(reset).status_code == 204
    _signed_out(landed(codes))


async def test_disable_vs_csrf_refresh(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the refresh waits on INSERT INTO csrf_tokens, then deadlocks.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    assert target.session_id is not None
    await lock_users.csrf(target.id, target.session_id, expired=True)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        disable, refresh = await crossing.run(
            _disable(client, admin, target),
            lambda: _SEND["csrf_refresh"](client, target.headers, None),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    response = landed(refresh)
    assert (response.status_code, response.json()) == (200, {"csrf_token": None})


async def test_disable_vs_logout(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the logout never waits. Logout first is the order that deadlocks
    # there, but then the guard waits in _locked_target, whose full-row select
    # the harness can't rely on reading.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    await lock_users.challenge(target.id, "totp")
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        disable, logout = await crossing.run(
            _disable(client, admin, target),
            lambda: client.post("/api/auth/logout", headers=target.headers),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(disable).status_code == 200
    assert landed(logout).status_code == 200


@pytest.mark.parametrize("case", ["setup_confirm", "disable", "csrf_refresh"])
async def test_logout_vs_self_service(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main the logout waits on DELETE FROM auth_challenges in the first two.
    # In the third it deletes S0 and waits in the cascade on the refresh's CSRF
    # row, and the refresh's insert then deadlocks with it.
    target = await lock_users.make()
    assert target.session_id is not None
    secret = await _factor_for(lock_users, target.id, case)
    headers = target.headers
    setup: dict[str, Callable[[AsyncSession], None]] = {}
    if case == "csrf_refresh":
        await lock_users.csrf(target.id, target.session_id, expired=True)
        headers = {**target.headers, PARTY_HEADER: "refresh"}
        setup["refresh"] = lambda s: after_statement(s, "delete", "csrf_tokens", crossing.park)
    else:
        await lock_users.challenge(target.id, "totp")
        wrap_after(monkeypatch, auth_routes, "revoke_auth_sessions_for_user", crossing.park)

    async with party_sessions(test_sessionmaker, setup):
        first, logout = await crossing.run(
            _SEND[case](client, headers, secret),
            lambda: client.post("/api/auth/logout", headers=target.headers),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(first)
    # The 2FA disable answers 204; the other two answer 200.
    assert response.status_code == (204 if case == "disable" else 200), response.text
    assert landed(logout).status_code == 200
    async with test_sessionmaker() as s:
        assert await s.get(AuthSession, target.session_id) is None
        csrf = select(func.count()).select_from(CSRFToken).where(CSRFToken.user_id == target.id)
        assert await s.scalar(csrf) == 0
        factor = await s.get(UserTwoFactor, target.id)
    if case == "setup_confirm":
        assert factor is not None and factor.confirmed_at is not None
    elif case == "disable":
        assert factor is None
    else:
        assert isinstance(response.json()["csrf_token"], str)


async def _age_session(sessions: Sessions, session_id: int) -> datetime:
    """Make the session six minutes old: due a touch, well inside the idle limit."""
    six_minutes_ago = utc_now() - timedelta(minutes=6)
    async with sessions() as s:
        await s.execute(
            update(AuthSession)
            .where(AuthSession.id == session_id)
            .values(last_seen_at=six_minutes_ago)
        )
        await s.commit()
    return six_minutes_ago


async def _reuse_id(
    sessions: Sessions, session_id: int, owner_id: int | None, **values: Any
) -> None:
    """Delete the session, then give its id to a new session of `owner_id`'s, if one is given.

    SQLite's `create_all` table has no AUTOINCREMENT, so the next sign-in can
    take a deleted session's id. The explicit id makes that happen on
    PostgreSQL too, whose sequence never would.
    """
    async with sessions() as s:
        await s.execute(delete(AuthSession).where(AuthSession.id == session_id))
        if owner_id is not None:
            s.add(
                AuthSession(
                    id=session_id,
                    user_id=owner_id,
                    token_hash=hash_token(secrets.token_urlsafe(32)),
                    **values,
                )
            )
        await s.commit()


@pytest.mark.parametrize("case", ["gone", "id_reused"])
async def test_session_revoked_before_its_touch(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main the touch's flush matches no row and raises StaleDataError, a
    # 500. With the id reused it touches the new row and answers 200 as the
    # revoked session.
    target = await lock_users.make()
    s0_id = target.session_id
    assert s0_id is not None
    six_minutes_ago = await _age_session(test_sessionmaker, s0_id)
    owner = target.id if case == "id_reused" else None

    async def revoke() -> None:
        # Between the session read and the touch.
        await _reuse_id(test_sessionmaker, s0_id, owner, last_seen_at=six_minutes_ago)

    wrap_after(monkeypatch, auth_service, "authenticate_session", revoke)

    async with party_sessions(test_sessionmaker):
        response = await client.get("/api/auth/me", headers=target.headers)

    _signed_out(response)
    async with test_sessionmaker() as s:
        reused = await s.get(AuthSession, s0_id)
    if case == "id_reused":
        assert reused is not None and reused.last_seen_at == six_minutes_ago
    else:
        assert reused is None


@pytest.mark.parametrize("case", ["revoke_others", "logout"])
async def test_session_id_reused_before_self_service(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main revoke-others goes on as the revoked session: it deletes S1 and
    # keeps the new one, whose id it takes for its own. Logout looks the session
    # up by id, so it deletes the other account's new session and challenge.
    target = await lock_users.make()
    s0_id = target.session_id
    assert s0_id is not None
    s1_id: int | None = None
    if case == "revoke_others":
        s1_id = await lock_users.session(target.id)
        owner_id = target.id
        path = "/api/auth/sessions/revoke-others"
    else:
        other = await lock_users.make(session=False)
        await lock_users.challenge(other.id, "totp")
        owner_id = other.id
        path = "/api/auth/logout"

    async def reuse() -> None:
        await _reuse_id(test_sessionmaker, s0_id, owner_id)

    wrap_after(monkeypatch, auth_service, "authenticate_session", reuse)

    async with party_sessions(test_sessionmaker):
        response = await client.post(path, headers=target.headers)

    async with test_sessionmaker() as s:
        if case == "revoke_others":
            _signed_out(response)
            assert s1_id is not None and await s.get(AuthSession, s1_id) is not None
        else:
            # A miss is a session already gone: logout's answer doesn't change.
            assert (response.status_code, response.json()) == (
                200,
                {"message": "Successfully logged out"},
            )
            reused = await s.get(AuthSession, s0_id)
            assert reused is not None and reused.user_id == owner_id
            challenges = select(func.count()).select_from(AuthChallenge)
            assert await s.scalar(challenges.where(AuthChallenge.user_id == owner_id)) == 1


async def test_refused_csrf_refresh_ends_its_transaction(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On the client's one shared session, as the app's own tests run. Left
    # open, the refused refresh's fence would refuse the next request's on
    # SQLite. On main the refresh inserts a CSRF row for a gone session.
    target = await lock_users.make()
    other = await lock_users.make()
    s0_id = target.session_id
    assert s0_id is not None

    revoked: list[int] = []

    async def revoke() -> None:
        # After the sign-in check, so the refresh reaches its own lock.
        revoked.append(s0_id)
        await _reuse_id(test_sessionmaker, s0_id, None)

    wrap_after(monkeypatch, auth_service, "authenticate_session", revoke)

    refused = await client.get("/api/auth/csrf-token", headers=target.headers)
    assert (refused.status_code, refused.json()) == (200, {"csrf_token": None})
    issued = await client.get("/api/auth/csrf-token", headers=other.headers)
    assert issued.status_code == 200, issued.text
    assert isinstance(issued.json()["csrf_token"], str)
    # wrap_after fires once, so the other account's request ran with no hook.
    assert revoked == [s0_id]


async def test_sqlite_disable_vs_two_factor_disable(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the change reads the account and S0 before the guard commits,
    # writes after it, and its commit-time update of S0 finds the row gone:
    # StaleDataError, a 500.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True)

    async def park_then_watch() -> None:
        # Installed now, so the guard's own sign-in check can't set the mark.
        wrap_after(monkeypatch, auth_service, "authenticate_session", crossing.mark)
        await crossing.park()

    # The guard parks holding the write lock it took in lock_auth_settings.
    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        disable, change = await crossing.run(
            _disable(client, admin, target),
            lambda: _SEND["disable"](client, target.headers, secret),
        )

    assert crossing.waited_on is None
    assert landed(disable).status_code == 200
    _signed_out(landed(change))
    async with test_sessionmaker() as s:
        assert await s.get(UserTwoFactor, target.id) is not None


@pytest.mark.parametrize("case", list(_SEND))
async def test_sqlite_disable_vs_self_service(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Marked at the fence, so the guard commits while the change waits there,
    # and every read the refusal rests on comes after it. On main nothing
    # calls the fence, so the change runs into the parked guard's write lock: a 503.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    secret = await _factor_for(lock_users, target.id, case)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    fence = auth_routes.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        # The guard never calls the fence, so only the change can set the mark.
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", mark_then_fence)

    async with party_sessions(test_sessionmaker):
        disable, change = await crossing.run(
            _disable(client, admin, target),
            lambda: _SEND[case](client, target.headers, secret),
        )

    assert crossing.waited_on is None
    assert landed(disable).status_code == 200
    response = landed(change)
    if case == "csrf_refresh":
        assert (response.status_code, response.json()) == (200, {"csrf_token": None})
    else:
        _signed_out(response)

"""Lock order for the admin account changes: the target's user row first.

A sign-in or self-service change holds its user's row before it writes that
user's auth rows, so an admin change that writes them takes the row first too.
The delete revokes the sessions itself, before the user goes, so it takes them
in housekeeping's order instead of whatever order the cascade picks. After its
wait an admin change re-reads the acting admin too, key-sharing their row in id
order around the target's, so one demoted or disabled meanwhile can't finish it.
Row locks only exist on PostgreSQL, so those pairs skip on SQLite. There the fence before
the row lock is the only wait, and the `test_sqlite_*` pair pins it.
"""

import uuid
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import ORMExecuteState
from sqlalchemy.sql import ClauseElement

from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.routes import auth as auth_routes
from app.services.auth import verify_password
from app.services.auth_sessions import purge_expired_auth_state
from tests._lock_order import (
    KS,
    NKU,
    PARTY_HEADER,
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
type Change = Callable[[AsyncClient, int, dict[str, str]], Coroutine[Any, Any, Response]]
type Committed = Callable[[AsyncSession, int], Coroutine[Any, Any, None]]

NEW_PASSWORD = "N3w-passw0rd!"


async def _password_reset(s: AsyncSession, user_id: int) -> None:
    user = await s.get(User, user_id)
    assert user is not None and verify_password(NEW_PASSWORD, user.hashed_password)


async def _two_factor_cleared(s: AsyncSession, user_id: int) -> None:
    assert await s.get(UserTwoFactor, user_id) is None
    codes = select(func.count()).select_from(UserRecoveryCode)
    assert await s.scalar(codes.where(UserRecoveryCode.user_id == user_id)) == 0


async def _promoted(s: AsyncSession, user_id: int) -> None:
    user = await s.get(User, user_id)
    assert user is not None and user.is_admin is True


@dataclass(frozen=True)
class AdminChange:
    """One admin change: the request, its status once it lands, and what it leaves committed."""

    send: Change
    status: int
    committed: Committed
    body: Mapping[str, object] | None = None


_CHANGES: dict[str, AdminChange] = {
    "reset_password": AdminChange(
        send=lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}/password",
            json={"new_password": NEW_PASSWORD},
            headers=headers,
        ),
        status=204,
        committed=_password_reset,
    ),
    "reset_two_factor": AdminChange(
        send=lambda client, user_id, headers: client.post(
            f"/api/auth/users/{user_id}/2fa/reset", headers=headers
        ),
        status=204,
        committed=_two_factor_cleared,
    ),
    "promote": AdminChange(
        send=lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}", json={"is_admin": True}, headers=headers
        ),
        status=200,
        committed=_promoted,
        body={"is_admin": True},
    ),
}


@pytest.mark.parametrize("case", list(_CHANGES))
async def test_admin_change_waits_on_a_held_user_row(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    case: str,
) -> None:
    # On main the resets and the promote wait on UPDATE users at the commit,
    # and the 2FA reset never waits at all.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    if case == "reset_two_factor":
        await lock_users.factor(target.id, confirmed=True, recovery_codes=True)
    change = _CHANGES[case]
    async with test_sessionmaker() as s:
        # The committed check starts false, so passing it later means the change landed.
        with pytest.raises(AssertionError):
            await change.committed(s, target.id)

    async def hold() -> None:
        # Stands in for a sign-in that took the target's row first.
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await crossing.park()
            await holder.rollback()

    async with party_sessions(test_sessionmaker):
        held, sent = await crossing.run(
            hold(), lambda: change.send(client, target.id, admin.headers)
        )

    landed(held)
    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(sent)
    assert response.status_code == change.status, response.text
    if change.body is not None:
        assert {key: response.json()[key] for key in change.body} == change.body
    async with test_sessionmaker() as s:
        await change.committed(s, target.id)


async def test_purge_vs_delete_user(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # On main the delete waits on DELETE FROM users, in its cascade onto the
    # session the purge holds.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    session_id = await lock_users.session(target.id, expired=True)
    await lock_users.challenge(target.id, "totp", expired=True)
    challenges = (
        select(func.count()).select_from(AuthChallenge).where(AuthChallenge.user_id == target.id)
    )
    async with test_sessionmaker() as s:
        assert await s.get(AuthSession, session_id) is not None
        assert await s.scalar(challenges) == 1

    async def purge() -> None:
        async with test_sessionmaker() as p:
            after_statement(p, "delete", "auth_sessions", crossing.park)
            await purge_expired_auth_state(p)
            await p.commit()

    async with party_sessions(test_sessionmaker):
        purged, deleted = await crossing.run(
            purge(),
            lambda: client.delete(f"/api/auth/users/{target.id}", headers=admin.headers),
        )

    assert crossing.waited_on is not None and crossing.waited_on.startswith(
        "DELETE FROM auth_sessions"
    )
    landed(purged)
    assert landed(deleted).status_code == 204
    async with test_sessionmaker() as s:
        assert await s.get(User, target.id) is None
        assert await s.get(AuthSession, session_id) is None
        assert await s.scalar(challenges) == 0


async def test_admin_email_change_judged_on_the_locked_row(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
) -> None:
    # Judged on the first read, the old address made this look like a change,
    # so the target got signed out though the row already had the new one.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make()
    moved = f"moved_{uuid.uuid4().hex[:12]}@example.com"

    async def hold() -> None:
        # Stands in for the target's own email change, which takes the row first.
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await holder.execute(update(User).where(User.id == target.id).values(email=moved))
            await crossing.park()
            await holder.commit()

    async with party_sessions(test_sessionmaker):
        held, change = await crossing.run(
            hold(),
            lambda: client.put(
                f"/api/auth/users/{target.id}", json={"email": moved}, headers=admin.headers
            ),
        )

    landed(held)
    # An email change takes the full lock: the commit's UPDATE of a unique column needs it.
    assert waits_on_users(crossing.waited_on, "FOR UPDATE")
    response = landed(change)
    assert response.status_code == 200, response.text
    assert response.json()["email"] == moved
    async with test_sessionmaker() as s:
        kept = select(func.count()).select_from(AuthSession).where(AuthSession.user_id == target.id)
        assert await s.scalar(kept) == 1


async def test_password_reset_hashes_before_the_fence_and_the_lock(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Argon2 runs first, so neither the row nor SQLite's write lock waits it out.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    calls: list[str] = []
    hash_password = auth_routes.hash_password
    fence = auth_routes.take_sqlite_write_lock
    lock = auth_routes.lock_user_row

    def record_hash(password: str) -> str:
        calls.append("hash")
        return hash_password(password)

    async def record_fence(db: AsyncSession) -> None:
        calls.append("fence")
        await fence(db)

    async def record_lock(db: AsyncSession, user_id: int) -> User | None:
        calls.append("lock")
        return await lock(db, user_id)

    monkeypatch.setattr(auth_routes, "hash_password", record_hash)
    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", record_fence)
    monkeypatch.setattr(auth_routes, "lock_user_row", record_lock)

    async with party_sessions(test_sessionmaker):
        response = await _CHANGES["reset_password"].send(client, target.id, admin.headers)

    assert response.status_code == 204, response.text
    assert calls == ["hash", "fence", "lock"]


@pytest.mark.parametrize("case", list(_CHANGES))
async def test_sqlite_delete_vs_admin_change(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # On main the change reads the target before the delete commits, then
    # waits at its first write and gives up, or writes to a row that's gone.
    admin = await lock_users.make(admin=True)
    target = await lock_users.make(session=False)
    if case == "reset_two_factor":
        await lock_users.factor(target.id, confirmed=True, recovery_codes=True)
    send = _CHANGES[case].send
    # The guard parks holding the write lock it took in lock_auth_settings.
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)
    fence = auth_routes.take_sqlite_write_lock

    async def mark_then_fence(db: AsyncSession) -> None:
        # The guard never calls the fence, so only the change can set the mark.
        await crossing.mark()
        await fence(db)

    monkeypatch.setattr(auth_routes, "take_sqlite_write_lock", mark_then_fence)

    async with party_sessions(test_sessionmaker):
        deleted, change = await crossing.run(
            client.delete(f"/api/auth/users/{target.id}", headers=admin.headers),
            lambda: send(client, target.id, admin.headers),
        )

    assert crossing.waited_on is None
    assert landed(deleted).status_code == 204
    response = landed(change)
    # The fence waited out the delete, so the locked re-read finds nobody.
    # Status first: a 204 has no body to read.
    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "User not found"}
    async with test_sessionmaker() as s:
        assert await s.get(User, target.id) is None


# ---- the acting admin, re-read after the wait ---------------------------------

NOT_AN_ADMIN = {"detail": "User does not have admin privileges"}
INACTIVE = {"detail": "User account is inactive"}

#: What B does to A, and what A's stale save then answers.
_ACTOR_CHANGES: dict[str, tuple[dict[str, bool], dict[str, str]]] = {
    "demote": ({"is_admin": False}, NOT_AN_ADMIN),
    "disable": ({"is_active": False}, INACTIVE),
}

#: The Edit User dialog's untouched save sends both flags back true.
_STALE_SAVE = {"full_name": "Stale save", "is_admin": True, "is_active": True}


async def _flags(sessions: Sessions, user_id: int) -> tuple[bool, bool, str | None]:
    async with sessions() as s:
        user = await s.get(User, user_id)
        assert user is not None
        return user.is_admin, user.is_active, user.full_name


@pytest.mark.parametrize("change", list(_ACTOR_CHANGES))
async def test_actor_change_vs_admin_self_save(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    # On b4c17838 A's save waited on its own row, re-read it, and wrote the
    # dialog's true flags back over B's change.
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    body, refusal = _ACTOR_CHANGES[change]
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        changed, saved = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json=body, headers=b.headers),
            lambda: client.put(f"/api/auth/users/{a.id}", json=_STALE_SAVE, headers=a.headers),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(changed).status_code == 200
    response = landed(saved)
    assert (response.status_code, response.json()) == (403, refusal)
    demoted = change == "demote"
    assert await _flags(test_sessionmaker, a.id) == (not demoted, demoted, None)


async def test_demotion_vs_admin_disabling_another(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A's own guard waits on B's sign-in settings lock. On b4c17838 it then
    # disabled C, though A was no longer an admin.
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    c = await lock_users.make(session=False)
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        demoted, disabled = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json={"is_admin": False}, headers=b.headers),
            lambda: client.put(
                f"/api/auth/users/{c.id}", json={"is_active": False}, headers=a.headers
            ),
        )

    waited = crossing.waited_on
    assert waited is not None and "pg_advisory_xact_lock" in waited
    assert landed(demoted).status_code == 200
    response = landed(disabled)
    assert (response.status_code, response.json()) == (403, NOT_AN_ADMIN)
    assert await _flags(test_sessionmaker, c.id) == (False, True, None)


@pytest.mark.parametrize("order", ["actor_first", "target_first"])
@pytest.mark.parametrize("change", list(_ACTOR_CHANGES))
async def test_actor_change_vs_admin_editing_another(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    order: str,
) -> None:
    # B's guard holds A's row FOR UPDATE. A's rename of U takes no guard lock, so
    # on f7f94c82 it read A before B committed and landed. A's key share waits,
    # on whichever side of U's lock its id puts it.
    if order == "actor_first":
        a = await lock_users.make(admin=True)
        u = await lock_users.make(session=False)
    else:
        u = await lock_users.make(session=False)
        a = await lock_users.make(admin=True)
    assert (a.id < u.id) == (order == "actor_first")
    b = await lock_users.make(admin=True)
    body, refusal = _ACTOR_CHANGES[change]
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        changed, renamed = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json=body, headers=b.headers),
            lambda: client.put(
                f"/api/auth/users/{u.id}", json={"full_name": "Stale save"}, headers=a.headers
            ),
        )

    assert waits_on_users(crossing.waited_on, KS)
    assert landed(changed).status_code == 200
    response = landed(renamed)
    assert (response.status_code, response.json()) == (403, refusal)
    assert await _flags(test_sessionmaker, u.id) == (False, True, None)


@pytest.mark.parametrize(
    ("change", "target"),
    [
        ("demote", "self"),
        ("disable", "self"),
        ("demote", "another"),
        ("demote", "guard"),
    ],
)
async def test_sqlite_actor_change_vs_admin_save(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    target: str,
) -> None:
    # Marked where A's save waits on B's write lock: the fence, or the guard's
    # own lock. On b4c17838 A's save never looked at A again, so it landed.
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    c = await lock_users.make(session=False)
    body, refusal = _ACTOR_CHANGES[change]
    if target == "self":
        save_id, save = a.id, _STALE_SAVE
    elif target == "another":
        save_id, save = c.id, {"full_name": "Stale save"}
    else:
        save_id, save = c.id, {"is_active": False}
    name = "lock_auth_settings" if target == "guard" else "take_sqlite_write_lock"
    take_lock = getattr(auth_routes, name)

    async def mark_then_lock(db: AsyncSession) -> None:
        await crossing.mark()
        await take_lock(db)

    async def park_then_watch() -> None:
        # Installed now, so B's own lock_auth_settings can't set the mark.
        monkeypatch.setattr(auth_routes, name, mark_then_lock)
        await crossing.park()

    # B parks holding the write lock its lock_auth_settings took.
    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        changed, saved = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json=body, headers=b.headers),
            lambda: client.put(f"/api/auth/users/{save_id}", json=save, headers=a.headers),
        )

    assert crossing.waited_on is None
    assert landed(changed).status_code == 200
    response = landed(saved)
    assert (response.status_code, response.json()) == (403, refusal)
    demoted = change == "demote"
    assert await _flags(test_sessionmaker, a.id) == (not demoted, demoted, None)
    assert await _flags(test_sessionmaker, c.id) == (False, True, None)


# ---- an acting admin whose id went to a new account ---------------------------

SIGNED_OUT = {"detail": "Could not validate credentials"}


async def _replace_with_a_new_admin(sessions: Sessions, user_id: int) -> str:
    """Delete the account and give its id to a new active admin; returns the new username."""
    async with sessions() as s:
        created_at = await s.scalar(select(User.created_at).where(User.id == user_id))
        assert created_at is not None
        await s.execute(delete(User).where(User.id == user_id))
        tag = uuid.uuid4().hex[:12]
        s.add(
            User(
                id=user_id,
                username=f"lockorder_{tag}",
                email=f"lockorder_{tag}@example.com",
                is_active=True,
                is_admin=True,
                created_at=created_at + timedelta(seconds=1),
            )
        )
        await s.commit()
    return f"lockorder_{tag}"


@dataclass(frozen=True)
class SelfChange:
    """An admin change aimed at the caller's own id, and the lock it takes first."""

    send: Change
    first_lock: str


_SELF_CHANGES: dict[str, SelfChange] = {
    "update": SelfChange(
        send=lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}", json=_STALE_SAVE, headers=headers
        ),
        first_lock="take_sqlite_write_lock",
    ),
    "update_guard": SelfChange(
        send=lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}", json={"is_admin": False}, headers=headers
        ),
        first_lock="lock_auth_settings",
    ),
    # Both resets refuse your own account, but only after the lock.
    "reset_password": SelfChange(
        send=_CHANGES["reset_password"].send, first_lock="take_sqlite_write_lock"
    ),
    "reset_two_factor": SelfChange(
        send=_CHANGES["reset_two_factor"].send, first_lock="take_sqlite_write_lock"
    ),
}


@pytest.mark.parametrize("case", list(_SELF_CHANGES))
async def test_self_change_after_the_actor_id_was_reused(
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Both dialects, no crossing: A goes and a new admin takes its id just before
    # A's first lock. On 09874ef9 that lock re-read A's own object first, so the
    # actor check compared the new account with itself and A's save landed on it.
    # The resets had no actor check, so they answered their own-account 400.
    a = await lock_users.make(admin=True)
    # Another active admin, so the guard has nothing else to refuse.
    await lock_users.make(admin=True)
    change = _SELF_CHANGES[case]
    take_lock: Callable[[AsyncSession], Awaitable[None]] = getattr(auth_routes, change.first_lock)
    replaced: list[str] = []

    async def replace_a_first(db: AsyncSession) -> None:
        replaced.append(await _replace_with_a_new_admin(test_sessionmaker, a.id))
        await take_lock(db)

    monkeypatch.setattr(auth_routes, change.first_lock, replace_a_first)

    response = await change.send(client, a.id, a.headers)

    assert len(replaced) == 1
    assert (response.status_code, response.json()) == (401, SIGNED_OUT)
    async with test_sessionmaker() as s:
        user = await s.get(User, a.id)
        assert user is not None
        assert (user.username, user.is_admin, user.is_active, user.full_name) == (
            replaced[0],
            True,
            True,
            None,
        )


# ---- delete and the resets re-read the acting admin too ------------------------


async def _deleted(s: AsyncSession, user_id: int) -> None:
    assert await s.get(User, user_id) is None


#: An admin change to another account, and what it leaves committed once it lands.
_ON_ANOTHER: dict[str, tuple[Change, Committed]] = {
    "delete": (
        lambda client, user_id, headers: client.delete(
            f"/api/auth/users/{user_id}", headers=headers
        ),
        _deleted,
    ),
    "reset_password": (_CHANGES["reset_password"].send, _password_reset),
    "reset_two_factor": (_CHANGES["reset_two_factor"].send, _two_factor_cleared),
}


async def _left_alone(sessions: Sessions, case: str, user_id: int) -> None:
    """Fail unless the change to `user_id` is still unmade."""
    async with sessions() as s:
        with pytest.raises(AssertionError):
            await _ON_ANOTHER[case][1](s, user_id)


@pytest.mark.parametrize("order", ["actor_first", "target_first"])
@pytest.mark.parametrize("case", list(_ON_ANOTHER))
async def test_demotion_vs_admin_change_to_another(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    order: str,
) -> None:
    # B's guard holds the sign-in settings lock and A's row. A's delete waits on
    # the first, each reset on its key share of A, on whichever side of C's lock
    # its id puts it. On 09874ef9 none of them looked at A again, so they landed.
    if order == "actor_first":
        a = await lock_users.make(admin=True)
        c = await lock_users.make(session=False)
    else:
        c = await lock_users.make(session=False)
        a = await lock_users.make(admin=True)
    assert (a.id < c.id) == (order == "actor_first")
    b = await lock_users.make(admin=True)
    if case == "reset_two_factor":
        await lock_users.factor(c.id, confirmed=True, recovery_codes=True)
    await _left_alone(test_sessionmaker, case, c.id)
    send = _ON_ANOTHER[case][0]
    wrap_after(monkeypatch, auth_routes, "_locked_target", crossing.park)

    async with party_sessions(test_sessionmaker):
        demoted, sent = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json={"is_admin": False}, headers=b.headers),
            lambda: send(client, c.id, a.headers),
        )

    waited = crossing.waited_on
    if case == "delete":
        assert waited is not None and "pg_advisory_xact_lock" in waited
    else:
        assert waits_on_users(waited, KS)
    assert landed(demoted).status_code == 200
    response = landed(sent)
    assert (response.status_code, response.json()) == (403, NOT_AN_ADMIN)
    await _left_alone(test_sessionmaker, case, c.id)


@pytest.mark.parametrize("case", list(_ON_ANOTHER))
async def test_sqlite_demotion_vs_admin_change_to_another(
    sqlite_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    # Marked where A's change waits on B's write lock: the delete's guard lock,
    # or a reset's fence. On 09874ef9 it never looked at A again, so it landed.
    a = await lock_users.make(admin=True)
    b = await lock_users.make(admin=True)
    c = await lock_users.make(session=False)
    if case == "reset_two_factor":
        await lock_users.factor(c.id, confirmed=True, recovery_codes=True)
    await _left_alone(test_sessionmaker, case, c.id)
    send = _ON_ANOTHER[case][0]
    name = "lock_auth_settings" if case == "delete" else "take_sqlite_write_lock"
    take_lock = getattr(auth_routes, name)

    async def mark_then_lock(db: AsyncSession) -> None:
        await crossing.mark()
        await take_lock(db)

    async def park_then_watch() -> None:
        # Installed now, so B's own lock_auth_settings can't set the mark.
        monkeypatch.setattr(auth_routes, name, mark_then_lock)
        await crossing.park()

    wrap_after(monkeypatch, auth_routes, "_locked_target", park_then_watch)

    async with party_sessions(test_sessionmaker):
        demoted, sent = await crossing.run(
            client.put(f"/api/auth/users/{a.id}", json={"is_admin": False}, headers=b.headers),
            lambda: send(client, c.id, a.headers),
        )

    assert crossing.waited_on is None
    assert landed(demoted).status_code == 200
    response = landed(sent)
    assert (response.status_code, response.json()) == (403, NOT_AN_ADMIN)
    await _left_alone(test_sessionmaker, case, c.id)


type UserLock = tuple[str, tuple[int, ...]]


def _user_locks(locks: list[UserLock]) -> Callable[[AsyncSession], None]:
    """Record each user-row lock the session takes, in order: its mode and its ids."""

    def setup(session: AsyncSession) -> None:
        def listener(state: ORMExecuteState) -> None:
            statement = state.statement
            assert isinstance(statement, ClauseElement)
            compiled = statement.compile(dialect=state.session.get_bind().dialect)
            sql = str(compiled)
            if "FROM users" not in sql or " FOR " not in sql:
                return
            mode = KS if KS in sql else NKU if NKU in sql else "FOR UPDATE"
            params = compiled.params
            assert params is not None
            ids: list[int] = []
            for value in params.values():
                ids.extend(value if isinstance(value, list) else [value])
            locks.append((mode, tuple(ids)))

        event.listen(session.sync_session, "do_orm_execute", listener)

    return setup


@pytest.mark.parametrize("order", ["actor_first", "target_first"])
@pytest.mark.parametrize("case", ["reset_password", "reset_two_factor"])
async def test_reset_locks_the_actor_and_the_target_in_id_order(
    pg_only: None,
    client: AsyncClient,
    lock_users: LockUsers,
    test_sessionmaker: Sessions,
    case: str,
    order: str,
) -> None:
    # The key share on A and C's row lock go lowest id first, like every other
    # pair of user rows, so two writers holding one each can't wait on each other.
    # The crossing tests above wait on A either way, so only this sees the order.
    if order == "actor_first":
        a = await lock_users.make(admin=True)
        c = await lock_users.make(session=False)
    else:
        c = await lock_users.make(session=False)
        a = await lock_users.make(admin=True)
    assert (a.id < c.id) == (order == "actor_first")
    locks: list[UserLock] = []

    async with party_sessions(test_sessionmaker, {"reset": _user_locks(locks)}):
        response = await _CHANGES[case].send(client, c.id, {**a.headers, PARTY_HEADER: "reset"})

    assert response.status_code == 204, response.text
    share, row = (KS, (a.id,)), (NKU, (c.id,))
    assert locks == ([share, row] if order == "actor_first" else [row, share])

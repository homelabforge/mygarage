"""Lock order for the admin account changes: the target's user row first.

A sign-in or self-service change holds its user's row before it writes that
user's auth rows, so an admin change that writes them takes the row first too.
The delete revokes the sessions itself, before the user goes, so it takes them
in housekeeping's order instead of whatever order the cascade picks. Row locks
only exist on PostgreSQL, so those pairs skip on SQLite. There the fence before
the row lock is the only wait, and the `test_sqlite_*` pair pins it.
"""

import uuid
from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.auth_session import AuthSession
from app.models.user import User
from app.routes import auth as auth_routes
from app.services.auth_sessions import purge_expired_auth_state
from tests._lock_order import (
    NKU,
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

NEW_PASSWORD = "N3w-passw0rd!"

# Each admin change, and the status it answers once the held row is let go.
_CHANGES: dict[str, tuple[Change, int]] = {
    "reset_password": (
        lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}/password",
            json={"new_password": NEW_PASSWORD},
            headers=headers,
        ),
        204,
    ),
    "reset_two_factor": (
        lambda client, user_id, headers: client.post(
            f"/api/auth/users/{user_id}/2fa/reset", headers=headers
        ),
        204,
    ),
    "promote": (
        lambda client, user_id, headers: client.put(
            f"/api/auth/users/{user_id}", json={"is_admin": True}, headers=headers
        ),
        200,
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
    send, expected_status = _CHANGES[case]

    async def hold() -> None:
        # Stands in for a sign-in that took the target's row first.
        async with test_sessionmaker() as holder:
            await holder.execute(
                text("SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"), {"id": target.id}
            )
            await crossing.park()
            await holder.rollback()

    async with party_sessions(test_sessionmaker):
        held, change = await crossing.run(hold(), lambda: send(client, target.id, admin.headers))

    landed(held)
    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(change).status_code == expected_status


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
    await lock_users.session(target.id, expired=True)
    await lock_users.challenge(target.id, "totp", expired=True)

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
    assert waits_on_users(crossing.waited_on, NKU)
    response = landed(change)
    assert response.status_code == 200, response.text
    assert response.json()["email"] == moved
    async with test_sessionmaker() as s:
        kept = select(func.count()).select_from(AuthSession).where(AuthSession.user_id == target.id)
        assert await s.scalar(kept) == 1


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
    send, _ = _CHANGES[case]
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

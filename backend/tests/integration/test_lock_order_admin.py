"""Lock order for the admin account changes: the target's user row first.

A sign-in or self-service change holds its user's row before it writes that
user's auth rows, so an admin change that writes them takes the row first too.
The delete revokes the sessions itself, before the user goes, so it takes them
in housekeeping's order instead of whatever order the cascade picks. Row locks
only exist on PostgreSQL, so these skip on SQLite.
"""

from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.auth_sessions import purge_expired_auth_state
from tests._lock_order import (
    NKU,
    Crossing,
    LockUsers,
    after_statement,
    landed,
    party_sessions,
    waits_on_users,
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

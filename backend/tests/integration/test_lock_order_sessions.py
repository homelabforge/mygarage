"""Lock order for the auth housekeeping: the purge and the two OIDC cleanups.

They hold no user row, so they must never wait on a row a writer holds. Each
one picks its rows with SKIP LOCKED and leaves a held row for next time. Row
locks only exist on PostgreSQL, so these skip on SQLite.
"""

import json
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Delete, Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.oidc_state import OIDCState
from app.services.auth_sessions import purge_expired_auth_state
from app.services.hashed_tokens import TOKEN_BYTES, hash_token
from app.services.oidc.linking import _cleanup_expired_pending_links
from app.services.oidc.state import _cleanup_expired_states
from app.utils.datetime_utils import utc_now
from tests._lock_order import LockUsers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

type Sessions = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Housekeeping:
    """One housekeeping case: the rows a writer holds, the call, and what's left after it."""

    held: list[Select[Any]]
    run: Callable[[AsyncSession], Awaitable[None]]
    counts: list[Select[Any]]
    leftovers: Delete | None = None


async def _purge(users: LockUsers, sessions: Sessions) -> Housekeeping:
    target = await users.make(session=False)
    session_ids = [await users.session(target.id, expired=True) for _ in range(2)]
    for session_id in session_ids:
        await users.csrf(target.id, session_id)
    tokens = [await users.challenge(target.id, "totp", expired=True) for _ in range(2)]

    async def run(s: AsyncSession) -> None:
        await purge_expired_auth_state(s)
        # The purge leaves the commit to its caller.
        await s.commit()

    return Housekeeping(
        held=[
            select(AuthSession.id).where(AuthSession.id == session_ids[0]),
            select(AuthChallenge.id).where(AuthChallenge.token_hash == hash_token(tokens[0])),
        ],
        run=run,
        counts=[
            select(func.count()).select_from(AuthSession).where(AuthSession.user_id == target.id),
            select(func.count())
            .select_from(AuthChallenge)
            .where(AuthChallenge.user_id == target.id),
            # The purged session's CSRF row goes with it; the held one's stays.
            select(func.count()).select_from(CSRFToken).where(CSRFToken.user_id == target.id),
        ],
    )


async def _link_cleanup(users: LockUsers, sessions: Sessions) -> Housekeeping:
    target = await users.make(session=False)
    tokens = [hash_token(secrets.token_urlsafe(TOKEN_BYTES)) for _ in range(2)]
    async with sessions() as s:
        s.add_all(
            OIDCPendingLink(
                token=token,
                username=target.username,
                oidc_claims=json.dumps({"sub": f"sub-{uuid.uuid4().hex[:10]}"}),
                provider_name="Test SSO",
                expires_at=utc_now() - timedelta(minutes=1),
            )
            for token in tokens
        )
        await s.commit()
    return Housekeeping(
        held=[select(OIDCPendingLink.token).where(OIDCPendingLink.token == tokens[0])],
        run=_cleanup_expired_pending_links,
        counts=[
            select(func.count())
            .select_from(OIDCPendingLink)
            .where(OIDCPendingLink.username == target.username)
        ],
        leftovers=delete(OIDCPendingLink).where(OIDCPendingLink.token.in_(tokens)),
    )


async def _state_cleanup(users: LockUsers, sessions: Sessions) -> Housekeeping:
    states = [secrets.token_urlsafe(32) for _ in range(2)]
    async with sessions() as s:
        s.add_all(
            OIDCState(
                state=state,
                nonce=secrets.token_urlsafe(16),
                redirect_uri="https://mygarage.example/api/auth/oidc/callback",
                expires_at=utc_now() - timedelta(minutes=1),
            )
            for state in states
        )
        await s.commit()
    return Housekeeping(
        held=[select(OIDCState.state).where(OIDCState.state == states[0])],
        run=_cleanup_expired_states,
        counts=[select(func.count()).select_from(OIDCState).where(OIDCState.state.in_(states))],
        leftovers=delete(OIDCState).where(OIDCState.state.in_(states)),
    )


_CASES: dict[str, Callable[[LockUsers, Sessions], Awaitable[Housekeeping]]] = {
    "purge": _purge,
    "link_cleanup": _link_cleanup,
    "state_cleanup": _state_cleanup,
}


@pytest.mark.parametrize("case", list(_CASES))
async def test_housekeeping_skips_locked_rows(
    pg_only: None,
    test_sessionmaker: Sessions,
    impatient: Sessions,
    lock_users: LockUsers,
    case: str,
) -> None:
    # On main the delete waits on the held row, and the impatient session gives up after 200 ms.
    seeded = await _CASES[case](lock_users, test_sessionmaker)
    try:
        async with test_sessionmaker() as holder:
            for statement in seeded.held:
                # A hold that locks nothing tests nothing, so make sure it caught its row.
                locked = (await holder.execute(statement.with_for_update())).scalars().all()
                assert len(locked) == 1
            async with impatient() as s:
                await seeded.run(s)
            async with test_sessionmaker() as s:
                for count in seeded.counts:
                    assert await s.scalar(count) == 1  # only the held one left
            await holder.rollback()
    finally:
        if seeded.leftovers is not None:
            async with test_sessionmaker() as s:
                await s.execute(seeded.leftovers)
                await s.commit()

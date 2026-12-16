"""A 401 the client caused is not a server error.

Every signed-out page load asks /auth/me, and each one logged "No credentials
provided" at ERROR. Missing, unknown or stale session credentials are routine
and stay at DEBUG.
"""

import logging
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.auth_session import AuthSession
from app.services.hashed_tokens import hash_token
from app.utils.datetime_utils import utc_now
from tests.auth_helpers import session_headers

pytestmark = [pytest.mark.integration, pytest.mark.auth, pytest.mark.asyncio]


def _levels(caplog: pytest.LogCaptureFixture, text: str) -> list[int]:
    return [r.levelno for r in caplog.records if text in r.getMessage()]


async def test_signed_out_me_logs_at_debug(
    client: AsyncClient, set_auth_mode, caplog: pytest.LogCaptureFixture
) -> None:
    await set_auth_mode("local")
    caplog.set_level(logging.DEBUG, logger="app.services.auth")

    response = await client.get("/api/auth/me")

    assert response.status_code == 401
    assert _levels(caplog, "No credentials provided") == [logging.DEBUG]


async def test_an_unknown_session_cookie_logs_at_debug(
    client: AsyncClient, set_auth_mode, caplog: pytest.LogCaptureFixture
) -> None:
    await set_auth_mode("local")
    caplog.set_level(logging.DEBUG, logger="app.services.auth")

    response = await client.get(
        "/api/auth/me",
        headers={"Cookie": f"{settings.session_cookie_name}=not-a-real-session"},
    )

    assert response.status_code == 401
    assert _levels(caplog, "Session token is missing, expired, or unknown") == [logging.DEBUG]


async def test_an_idle_expired_session_logs_at_debug(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user: dict[str, object],
    set_auth_mode,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await set_auth_mode("local")
    caplog.set_level(logging.DEBUG, logger="app.services.auth")
    headers = await session_headers(db_session, test_user)
    token = headers["Cookie"].split("=", 1)[1]
    session = (
        await db_session.execute(
            select(AuthSession).where(AuthSession.token_hash == hash_token(token))
        )
    ).scalar_one()
    session.last_seen_at = utc_now() - timedelta(days=31)
    await db_session.commit()

    response = await client.get("/api/auth/me", headers=headers)

    assert response.status_code == 401
    assert _levels(caplog, "Session token is missing, expired, or unknown") == [logging.DEBUG]


async def test_the_session_token_is_never_logged(
    client: AsyncClient, set_auth_mode, caplog: pytest.LogCaptureFixture
) -> None:
    """The opaque cookie value must not appear in a log line it could inject into."""
    await set_auth_mode("local")
    caplog.set_level(logging.DEBUG, logger="app.services.auth")
    token = "unknown-session-token-with-a-newline%0Aforged"

    response = await client.get(
        "/api/auth/me",
        headers={"Cookie": f"{settings.session_cookie_name}={token}"},
    )

    assert response.status_code == 401
    assert all(token not in r.getMessage() for r in caplog.records)

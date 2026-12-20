"""The browser authentication API after moving to server-side sessions."""

from __future__ import annotations

import time
from datetime import timedelta

import pytest
from joserfc import jwt
from joserfc.jwk import OctKey
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.auth_session import AuthSession
from app.models.user import User
from app.services.auth_sessions import issue_authenticated_session
from app.utils.datetime_utils import utc_now

PASSWORD = "testpassword123"


@pytest.fixture(autouse=True)
async def _clean_auth_sessions(db_session: AsyncSession):
    user = (
        await db_session.execute(select(User).where(User.username == "testuser"))
    ).scalar_one_or_none()
    user_id = user.id if user is not None else None
    if user_id is not None:
        await db_session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
        await db_session.commit()
    yield
    await db_session.rollback()
    if user_id is not None:
        await db_session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
        await db_session.commit()


async def _sign_in(client) -> dict:
    response = await client.post(
        "/api/auth/login", json={"username": "testuser", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_login_sets_an_http_only_session_and_never_returns_a_token(
    client, test_user: dict[str, object]
) -> None:
    response = await client.post(
        "/api/auth/login", json={"username": "testuser", "password": PASSWORD}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "authenticated"
    assert body["user"]["username"] == "testuser"
    assert body["csrf_token"]
    assert "access_token" not in body
    assert "expires_in" not in body

    cookie_header = response.headers["set-cookie"].lower()
    assert settings.session_cookie_name in cookie_header
    assert "httponly" in cookie_header
    assert "samesite=lax" in cookie_header
    assert f"max-age={settings.session_absolute_timeout_days * 86400}" in cookie_header

    # The cookie/CSRF response is enough; the old bearer credential is gone.
    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "testuser"


async def test_a_jwt_bearer_token_no_longer_authenticates(client) -> None:
    """A structurally valid JWT signed the old way is not a session cookie."""
    now = int(time.time())
    legacy = jwt.encode(
        {"alg": "HS256"},
        {"sub": "testuser", "exp": now + 7200, "iat": now},
        OctKey.import_key("legacy-jwt-signing-secret"),
    )
    assert len(legacy.split(".")) == 3

    response = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {legacy}"})
    assert response.status_code == 401


async def test_session_survives_three_hours_of_use(
    client, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    """The old two-hour JWT limit must no longer end an active session."""
    await _sign_in(client)
    session = (await db_session.execute(select(AuthSession))).scalars().one()
    session.last_seen_at = utc_now() - timedelta(hours=3)
    await db_session.commit()

    response = await client.get("/api/auth/me")
    assert response.status_code == 200


async def test_an_idle_session_expires_after_thirty_days(
    client, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    await _sign_in(client)
    session = (await db_session.execute(select(AuthSession))).scalars().one()
    session.last_seen_at = utc_now() - timedelta(days=31)
    await db_session.commit()

    response = await client.get("/api/auth/me")
    assert response.status_code == 401


async def test_the_absolute_limit_ends_an_active_session(
    client, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    await _sign_in(client)
    session = (await db_session.execute(select(AuthSession))).scalars().one()
    session.created_at = utc_now() - timedelta(days=91)
    session.last_seen_at = utc_now()
    await db_session.commit()

    response = await client.get("/api/auth/me")
    assert response.status_code == 401


async def test_logout_revokes_the_session_and_clears_the_cookie(
    client, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    await _sign_in(client)
    session = (await db_session.execute(select(AuthSession))).scalars().one()

    response = await client.post("/api/auth/logout")
    assert response.status_code == 200

    assert await db_session.get(AuthSession, session.id) is None
    assert (await client.get("/api/auth/me")).status_code == 401
    assert "max-age=0" in response.headers["set-cookie"].lower() or response.cookies.get(
        settings.session_cookie_name
    ) in (None, "")


async def test_a_csrf_token_only_authorizes_the_session_that_issued_it(
    client,
    db_session: AsyncSession,
    test_user: dict[str, object],
    csrf_enforced,
) -> None:
    user_id = test_user["id"]
    assert isinstance(user_id, int)
    user = await db_session.get(User, user_id)
    assert user is not None
    first = await issue_authenticated_session(db_session, user)
    second = await issue_authenticated_session(db_session, user)
    await db_session.commit()
    client.cookies.clear()

    wrong = await client.put(
        "/api/auth/me",
        json={},
        headers={
            "Cookie": f"{settings.session_cookie_name}={first.token}",
            "X-CSRF-Token": second.csrf_token,
        },
    )
    assert wrong.status_code == 403, wrong.text

    right = await client.put(
        "/api/auth/me",
        json={},
        headers={
            "Cookie": f"{settings.session_cookie_name}={first.token}",
            "X-CSRF-Token": first.csrf_token,
        },
    )
    assert right.status_code == 200, right.text


async def test_preference_saves_are_not_throttled(
    client, test_user: dict[str, object]
) -> None:
    """Theme, accent, language and toggle writes share this endpoint."""
    await _sign_in(client)
    for _ in range(35):
        response = await client.put("/api/auth/me", json={})
        assert response.status_code == 200, response.text


@pytest.mark.usefixtures("csrf_enforced")
async def test_logging_out_of_an_already_revoked_session_is_401_not_csrf(
    client, test_user: dict[str, object]
) -> None:
    login = await client.post(
        "/api/auth/login", json={"username": "testuser", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    token = login.cookies[settings.session_cookie_name]
    csrf = login.json()["csrf_token"]

    first = await client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert first.status_code == 200, first.text
    again = await client.post(
        "/api/auth/logout",
        headers={
            "Cookie": f"{settings.session_cookie_name}={token}",
            "X-CSRF-Token": csrf,
        },
    )
    assert again.status_code == 401, again.text
    assert again.json()["detail"] == "Could not validate credentials"

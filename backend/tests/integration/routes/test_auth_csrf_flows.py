"""Signed-in auth failures and sign-in mode changes through the real CSRF middleware.

The suite normally runs with MYGARAGE_TEST_MODE=true, which skips the CSRF
middleware. These tests run it with the fixture that turns the middleware on,
so a wrong code (400, not 401) and an SSO-to-local switch (which must not leave
OIDC on) are exercised on the path a browser uses.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from pyotp.totp import TOTP
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models.auth_session import AuthSession
from app.models.settings import Setting
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.services.auth_sessions import issue_authenticated_session

PASSWORD = "testpassword123"


async def _set_setting(db_session: AsyncSession, key: str, value: str) -> None:
    row = await db_session.get(Setting, key)
    if row is None:
        db_session.add(Setting(key=key, value=value))
    else:
        row.value = value
    await db_session.commit()


async def _begin_factor(client: AsyncClient) -> tuple[str, str]:
    """Sign in the test admin, start an enrollment, and return (CSRF token, secret)."""
    login = await client.post(
        "/api/auth/login", json={"username": "testuser", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    csrf = login.json()["csrf_token"]

    setup = await client.post(
        "/api/auth/2fa/setup",
        json={"current_password": PASSWORD},
        headers={"X-CSRF-Token": csrf},
    )
    assert setup.status_code == 200, setup.text
    return csrf, setup.json()["secret"]


async def _enable_factor(client: AsyncClient) -> tuple[str, str]:
    """Sign in the test admin, enroll a factor, and return (CSRF token, secret)."""
    csrf, secret = await _begin_factor(client)
    confirm = await client.post(
        "/api/auth/2fa/setup/confirm",
        json={"code": TOTP(secret).now()},
        headers={"X-CSRF-Token": csrf},
    )
    assert confirm.status_code == 200, confirm.text
    return csrf, secret


def _wrong_totp(secret: str) -> str:
    """A six-digit code outside the accepted current/adjacent windows."""
    totp = TOTP(secret)
    now = datetime.now(UTC)
    accepted = {totp.at(now + timedelta(seconds=offset)) for offset in (-30, 0, 30)}
    for candidate in range(1_000_000):
        code = f"{candidate:06d}"
        if code not in accepted:
            return code
    raise AssertionError("no wrong TOTP code available")


@pytest.fixture(autouse=True)
async def _clear_factors(db_session: AsyncSession):
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.commit()


@pytest.mark.usefixtures("csrf_enforced")
async def test_a_wrong_code_on_a_signed_in_route_is_400_and_keeps_the_session(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    csrf, secret = await _enable_factor(client)

    response = await client.post(
        "/api/auth/2fa/disable",
        json={"current_password": PASSWORD, "code": _wrong_totp(secret)},
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid authentication code"
    assert (await client.get("/api/auth/me")).status_code == 200


@pytest.mark.usefixtures("csrf_enforced")
async def test_a_wrong_step_up_code_on_email_change_is_400_and_keeps_the_session(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    csrf, secret = await _enable_factor(client)

    response = await client.put(
        "/api/auth/me",
        json={
            "email": f"csrf-{uuid.uuid4().hex[:10]}@example.com",
            "current_password": PASSWORD,
            "two_factor_code": _wrong_totp(secret),
        },
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid authentication code"
    assert (await client.get("/api/auth/me")).status_code == 200


@pytest.mark.usefixtures("csrf_enforced")
async def test_a_wrong_code_at_setup_confirm_is_400_and_keeps_the_session(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    csrf, secret = await _begin_factor(client)

    response = await client.post(
        "/api/auth/2fa/setup/confirm",
        json={"code": _wrong_totp(secret)},
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid authentication code"
    assert (await client.get("/api/auth/me")).status_code == 200
    record = await db_session.get(UserTwoFactor, test_user["id"])
    assert record is not None
    await db_session.refresh(record)
    assert record.confirmed_at is None


@pytest.mark.usefixtures("csrf_enforced")
async def test_a_wrong_code_at_recovery_code_regeneration_is_400_and_keeps_the_session(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    csrf, secret = await _enable_factor(client)
    # The route commits a wrong code's failed attempt, so the old codes have to still be there.
    stored_hashes = select(UserRecoveryCode.code_hash).where(
        UserRecoveryCode.user_id == test_user["id"]
    )
    before = set((await db_session.execute(stored_hashes)).scalars())
    assert before

    response = await client.post(
        "/api/auth/2fa/recovery-codes",
        json={"current_password": PASSWORD, "code": _wrong_totp(secret)},
        headers={"X-CSRF-Token": csrf},
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid authentication code"
    assert (await client.get("/api/auth/me")).status_code == 200
    assert set((await db_session.execute(stored_hashes)).scalars()) == before


@pytest.mark.usefixtures("csrf_enforced")
async def test_switching_from_sso_to_local_disables_oidc_in_the_same_save(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    test_user: dict[str, object],
    keep_rows,
) -> None:
    await keep_rows("oidc_enabled", "oidc_issuer_url", "oidc_client_id")
    await _set_setting(db_session, "auth_mode", "oidc")
    await _set_setting(db_session, "oidc_enabled", "true")
    await _set_setting(db_session, "oidc_issuer_url", "https://idp.example.com")
    await _set_setting(db_session, "oidc_client_id", "mygarage")

    user = await db_session.get(User, test_user["id"])
    assert user is not None
    issued = await issue_authenticated_session(db_session, user)
    await db_session.commit()

    response = await client.post(
        "/api/settings/batch",
        json={"settings": {"auth_mode": "local"}},
        headers={
            "Cookie": f"{settings.session_cookie_name}={issued.token}",
            "X-CSRF-Token": issued.csrf_token,
        },
    )

    assert response.status_code == 200, response.text
    async with test_sessionmaker() as fresh:
        stored = {
            row.key: row.value
            for row in (
                await fresh.execute(
                    select(Setting).where(Setting.key.in_(("auth_mode", "oidc_enabled")))
                )
            ).scalars()
        }
    assert stored == {"auth_mode": "local", "oidc_enabled": "false"}
    async with test_sessionmaker() as fresh:
        remaining = (
            (await fresh.execute(select(AuthSession).where(AuthSession.user_id == user.id)))
            .scalars()
            .all()
        )
    assert remaining == []

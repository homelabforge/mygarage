"""Server-side auth session lifecycle tests."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.oidc_state import OIDCState
from app.models.user import User
from app.services.auth_sessions import (
    SSO_SESSION_MAX_AGE,
    create_auth_challenge,
    create_auth_session,
    purge_expired_auth_state,
    resolve_auth_session,
    revoke_all_auth_sessions,
    revoke_auth_sessions_for_user,
    revoke_sso_auth_state,
    session_absolute_expiry,
    session_is_valid,
)
from app.services.auth_settings import revoke_sso_sessions_if_needed
from app.services.hashed_tokens import hash_token
from app.utils.datetime_utils import utc_now


async def _user(db_session: AsyncSession, test_user: dict[str, object]) -> User:
    user = await db_session.get(User, test_user["id"])
    assert user is not None
    return user


@pytest.fixture(autouse=True)
async def _clean_auth_state(db_session: AsyncSession):
    await db_session.execute(delete(AuthChallenge))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(OIDCState))
    await db_session.execute(delete(OIDCPendingLink))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(AuthChallenge))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(OIDCState))
    await db_session.execute(delete(OIDCPendingLink))
    await db_session.commit()


async def test_create_auth_session_stores_only_a_digest(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)

    issued = await create_auth_session(db_session, user, auth_method="local")
    await db_session.commit()

    rows = (await db_session.execute(select(AuthSession))).scalars().all()
    assert len(rows) == 1
    assert rows[0].token_hash == hash_token(issued.token)
    assert rows[0].token_hash != issued.token
    assert rows[0].user_id == user.id
    assert rows[0].auth_method == "local"
    assert rows[0].two_factor_verified is False


async def test_resolve_rejects_unknown_and_expired_sessions(
    db_session: AsyncSession, test_user: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(db_session, test_user)
    issued = await create_auth_session(db_session, user)
    await db_session.commit()

    assert await resolve_auth_session(db_session, "not-a-session") is None

    now = utc_now()
    issued.session.last_seen_at = now - timedelta(days=31)
    await db_session.commit()
    assert await resolve_auth_session(db_session, issued.token, now=now) is None


async def test_absolute_timeout_ends_an_otherwise_active_session(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    issued = await create_auth_session(db_session, user)
    now = utc_now()
    issued.session.created_at = now - timedelta(days=91)
    issued.session.last_seen_at = now - timedelta(minutes=1)
    await db_session.commit()

    assert await resolve_auth_session(db_session, issued.token, now=now) is None


async def test_touch_extends_active_session_and_keeps_session_valid(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    issued = await create_auth_session(db_session, user)
    now = utc_now()
    issued.session.created_at = now - timedelta(days=29)
    issued.session.last_seen_at = now - timedelta(days=29)
    await db_session.commit()

    found = await resolve_auth_session(db_session, issued.token, now=now)
    assert found is not None
    assert found.last_seen_at >= now - timedelta(seconds=1)


async def test_revoke_other_sessions_keeps_only_the_current_one(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    current = await create_auth_session(db_session, user)
    await create_auth_session(db_session, user)
    await db_session.commit()

    removed = await revoke_auth_sessions_for_user(
        db_session, user.id, except_session_id=current.session.id
    )
    await db_session.commit()

    assert removed == 1
    remaining = (await db_session.execute(select(AuthSession))).scalars().all()
    assert [row.id for row in remaining] == [current.session.id]


async def test_revoke_all_sessions_for_a_user_leaves_other_users_alone(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    first = await create_auth_session(db_session, user)
    second = await create_auth_session(db_session, user)
    other_user = User(
        username="other-auth-session-user",
        email="other-auth-session-user@example.com",
        hashed_password=user.hashed_password,
        is_active=True,
        is_admin=False,
    )
    db_session.add(other_user)
    await db_session.commit()
    await db_session.refresh(other_user)
    other = await create_auth_session(db_session, other_user)
    await db_session.commit()

    removed = await revoke_auth_sessions_for_user(db_session, user.id)
    await db_session.commit()

    assert removed == 2
    remaining = (await db_session.execute(select(AuthSession))).scalars().all()
    assert [row.id for row in remaining] == [other.session.id]
    assert {first.session.id, second.session.id}.isdisjoint({row.id for row in remaining})

    # The test user fixture is shared between tests. Remove the test-only user.
    await db_session.execute(delete(AuthSession).where(AuthSession.user_id == other_user.id))
    await db_session.delete(other_user)
    await db_session.commit()


async def test_session_settings_are_long_lived_by_default() -> None:
    """The user chose 30 days idle and 90 days maximum."""
    assert settings.session_idle_timeout_minutes == 30 * 24 * 60
    assert settings.session_absolute_timeout_days == 90


async def test_revoking_all_auth_state_clears_every_in_flight_login(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    issued = await create_auth_session(db_session, user)
    await create_auth_challenge(db_session, user, "totp")
    now = utc_now()
    db_session.add(
        CSRFToken(
            token=hash_token("csrf-raw"),
            user_id=user.id,
            session_id=issued.session.id,
            expires_at=now + timedelta(minutes=10),
        )
    )
    db_session.add(
        OIDCState(
            state="in-flight-state",
            nonce="in-flight-nonce",
            redirect_uri="https://example.com/callback",
            expires_at=now + timedelta(minutes=10),
        )
    )
    db_session.add(
        OIDCPendingLink(
            token="pending-link-token",
            username=user.username,
            oidc_claims="{}",
            provider_name="test",
            expires_at=now + timedelta(minutes=10),
        )
    )
    await db_session.commit()

    removed = await revoke_all_auth_sessions(db_session)
    await db_session.commit()

    assert removed == 1
    for model in (AuthSession, AuthChallenge, CSRFToken, OIDCState, OIDCPendingLink):
        assert (await db_session.execute(select(model))).scalars().all() == []


async def test_an_sso_session_has_a_seven_day_cap(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    now = utc_now()
    sso = await create_auth_session(db_session, user, auth_method="oidc")
    local = await create_auth_session(db_session, user, auth_method="local")
    sso.session.created_at = now - timedelta(days=7, seconds=1)
    sso.session.last_seen_at = now - timedelta(days=1)
    local.session.created_at = sso.session.created_at
    local.session.last_seen_at = now
    await db_session.commit()

    assert session_is_valid(sso.session, now) is False
    assert session_is_valid(local.session, now) is True
    assert session_absolute_expiry(sso.session) == sso.session.created_at + timedelta(days=7)
    assert session_absolute_expiry(local.session) == local.session.created_at + timedelta(
        days=settings.session_absolute_timeout_days
    )


async def test_the_purge_removes_an_sso_session_past_its_seven_day_cap(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    now = utc_now()
    sso = await create_auth_session(db_session, user, auth_method="oidc")
    local = await create_auth_session(db_session, user, auth_method="local")
    for issued in (sso, local):
        issued.session.created_at = now - timedelta(days=7, seconds=1)
        issued.session.last_seen_at = now
    # A second short of the cap, so a purge that drops every SSO session shows.
    young = await create_auth_session(db_session, user, auth_method="oidc")
    young.session.created_at = now - timedelta(days=7) + timedelta(seconds=1)
    young.session.last_seen_at = now
    await db_session.commit()
    removed = await purge_expired_auth_state(db_session, now=now)
    await db_session.commit()
    assert removed == 1
    remaining = (await db_session.execute(select(AuthSession.id))).scalars().all()
    assert sorted(remaining) == sorted([local.session.id, young.session.id])


@pytest.mark.parametrize("limit", ["idle", "absolute", "sso"])
async def test_the_purge_removes_a_session_exactly_at_its_limit(
    db_session: AsyncSession, test_user: dict[str, object], limit: str
) -> None:
    """A session at its limit already fails validation, so the purge takes it too."""
    user = await _user(db_session, test_user)
    now = utc_now()
    issued = await create_auth_session(
        db_session, user, auth_method="oidc" if limit == "sso" else "local"
    )
    if limit == "idle":
        issued.session.last_seen_at = now - timedelta(minutes=settings.session_idle_timeout_minutes)
        issued.session.created_at = issued.session.last_seen_at
    elif limit == "absolute":
        issued.session.created_at = now - timedelta(days=settings.session_absolute_timeout_days)
        issued.session.last_seen_at = now
    else:
        issued.session.created_at = now - SSO_SESSION_MAX_AGE
        issued.session.last_seen_at = now
    await db_session.commit()
    assert session_is_valid(issued.session, now) is False

    removed = await purge_expired_auth_state(db_session, now=now)
    await db_session.commit()

    assert removed == 1
    assert (await db_session.execute(select(AuthSession.id))).scalars().all() == []


async def test_a_sso_config_change_revokes_only_sso_sessions_and_flows(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    local = await create_auth_session(db_session, user, auth_method="local")
    sso = await create_auth_session(db_session, user, auth_method="oidc")
    now = utc_now()
    db_session.add(
        OIDCState(
            state="in-flight-sso-state",
            nonce="in-flight-nonce",
            redirect_uri="https://example.com/callback",
            expires_at=now + timedelta(minutes=10),
        )
    )
    db_session.add(
        OIDCPendingLink(
            token="pending-sso-link",
            username=user.username,
            oidc_claims="{}",
            provider_name="test",
            expires_at=now + timedelta(minutes=10),
        )
    )
    await db_session.commit()

    before = {
        "oidc_enabled": "true",
        "oidc_issuer_url": "https://old.example",
        "oidc_client_id": "c",
    }
    unchanged = await revoke_sso_sessions_if_needed(db_session, before, dict(before))
    assert unchanged == 0
    assert await db_session.get(AuthSession, sso.session.id) is not None

    changed = await revoke_sso_sessions_if_needed(
        db_session,
        before,
        {"oidc_enabled": "true", "oidc_issuer_url": "https://new.example", "oidc_client_id": "c"},
    )
    await db_session.commit()

    assert changed == 1
    remaining = {row.id for row in (await db_session.execute(select(AuthSession))).scalars().all()}
    assert local.session.id in remaining
    assert sso.session.id not in remaining
    for model in (OIDCState, OIDCPendingLink):
        assert (await db_session.execute(select(model))).scalars().all() == []
    assert await revoke_sso_auth_state(db_session) == 0

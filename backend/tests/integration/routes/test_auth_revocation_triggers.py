"""Route-level security changes revoke the sessions they should invalidate."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.audit_log import AuditLog
from app.models.auth_session import AuthSession
from app.models.settings import Setting
from app.models.user import User
from app.services.auth_sessions import create_auth_session
from tests._users import TEST_PASSWORD_HASH
from tests.auth_helpers import session_headers

# Every row the OIDC admin PUT writes, so a test that sends one puts them all back.
OIDC_PUT_KEYS = (
    "auth_mode",
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_provider_name",
    "oidc_client_secret",
    "oidc_scopes",
    "oidc_auto_create_users",
    "oidc_admin_group",
    "oidc_username_claim",
    "oidc_email_claim",
    "oidc_full_name_claim",
    "oidc_redirect_uri",
)


async def _set_setting(db_session: AsyncSession, key: str, value: str) -> None:
    row = await db_session.get(Setting, key)
    if row is None:
        db_session.add(Setting(key=key, value=value))
    else:
        row.value = value
    await db_session.commit()


@pytest.fixture
async def target(db_session: AsyncSession):
    tag = uuid.uuid4().hex[:10]
    user = User(
        username=f"revoke_{tag}",
        email=f"revoke_{tag}@example.com",
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    yield user
    await db_session.rollback()
    await db_session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()


@pytest.fixture
async def domain_twin(db_session: AsyncSession, target: User):
    """Move target to an uppercase domain and park a second user on its old address.

    The target goes first: emails are unique, so the twin can't take the
    lowercase spelling while the target still holds it.
    """
    lowercase = target.email
    target.email = lowercase.replace("@example.com", "@EXAMPLE.com")
    await db_session.commit()
    twin = User(
        username=f"twin_{uuid.uuid4().hex[:10]}",
        email=lowercase,
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
    )
    db_session.add(twin)
    await db_session.commit()
    twin_id = twin.id
    yield target.email
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.id == twin_id))
    await db_session.commit()


async def _session_ids(sessionmaker: async_sessionmaker[AsyncSession], user_id: int) -> set[int]:
    async with sessionmaker() as fresh:
        return set(
            (await fresh.execute(select(AuthSession.id).where(AuthSession.user_id == user_id)))
            .scalars()
            .all()
        )


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"is_admin": True}, True),
        ({"is_active": False}, False),
    ],
    ids=["role", "activation"],
)
async def test_an_admin_role_or_activation_change_revokes_the_users_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    fields: dict[str, bool],
    expected: bool,
) -> None:
    await create_auth_session(db_session, target)
    await db_session.commit()

    response = await client.put(f"/api/auth/users/{target.id}", json=fields, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target.id) == set()
    await db_session.refresh(target)
    assert getattr(target, next(iter(fields))) is expected


async def test_an_admin_email_change_revokes_the_users_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
) -> None:
    await create_auth_session(db_session, target)
    await db_session.commit()

    response = await client.put(
        f"/api/auth/users/{target.id}",
        json={"email": f"moved-{uuid.uuid4().hex[:10]}@example.com"},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target.id) == set()


async def test_an_admin_password_reset_revokes_the_users_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
) -> None:
    await create_auth_session(db_session, target)
    await db_session.commit()

    response = await client.put(
        f"/api/auth/users/{target.id}/password",
        json={"new_password": "NewSecureP@ss1"},
        headers=auth_headers,
    )

    assert response.status_code == 204, response.text
    assert await _session_ids(test_sessionmaker, target.id) == set()


async def test_an_admin_cannot_change_their_own_email_from_the_admin_route(
    client: AsyncClient,
    test_user: dict[str, object],
    auth_headers: dict[str, str],
) -> None:
    response = await client.put(
        f"/api/auth/users/{test_user['id']}",
        json={"email": f"self-{uuid.uuid4().hex[:10]}@example.com"},
        headers=auth_headers,
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Change your own email in Account security settings"
    assert (await client.get("/api/auth/me", headers=auth_headers)).status_code == 200


async def test_saving_a_user_whose_email_has_an_uppercase_domain_keeps_their_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
) -> None:
    target_id = target.id
    username = target.username
    target.email = target.email.replace("@example.com", "@EXAMPLE.com")
    stored_email = target.email
    # Otherwise the replace missed and this proves nothing.
    assert stored_email != stored_email.lower()
    session = await create_auth_session(db_session, target)
    await db_session.commit()
    # audit_logs isn't cleaned between tests and user ids get reused, so only count new rows.
    last_audit = (await db_session.execute(select(func.max(AuditLog.id)))).scalar() or 0

    response = await client.put(
        f"/api/auth/users/{target_id}",
        json={"email": stored_email, "is_active": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target_id) == {session.session.id}
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, target_id)
        assert saved is not None and saved.email == stored_email
        audited = (
            (
                await fresh.execute(
                    select(AuditLog).where(
                        AuditLog.id > last_audit,
                        AuditLog.action == "user_updated",
                        AuditLog.resource_id == str(target_id),
                    )
                )
            )
            .scalars()
            .all()
        )
    # The no-op email still shows up as a field the admin sent.
    assert [row.details for row in audited] == [
        {"username": username, "fields": ["email", "is_active"], "sessions_revoked": 0}
    ]


async def test_a_user_next_to_a_domain_case_twin_still_saves(
    client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    domain_twin: str,
) -> None:
    target_id = target.id

    response = await client.put(
        f"/api/auth/users/{target_id}",
        json={"email": domain_twin, "is_active": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, target_id)
        assert saved is not None and saved.email == domain_twin


async def test_an_admin_can_save_their_own_profile_with_an_uppercase_domain(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    test_user: dict[str, object],
) -> None:
    # test_user puts the lowercase address back for the next test.
    admin = await db_session.get(User, test_user["id"])
    assert admin is not None
    admin.email = "testuser@EXAMPLE.com"
    await db_session.commit()

    response = await client.put(
        f"/api/auth/users/{test_user['id']}",
        json={"email": "testuser@EXAMPLE.com", "is_active": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, test_user["id"])
        assert saved is not None and saved.email == "testuser@EXAMPLE.com"


async def test_a_local_part_case_change_is_still_an_email_change(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
) -> None:
    target_id = target.id
    new_email = target.email[0].upper() + target.email[1:]
    await create_auth_session(db_session, target)
    await db_session.commit()

    response = await client.put(
        f"/api/auth/users/{target_id}",
        json={"email": new_email, "is_active": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target_id) == set()
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, target_id)
        assert saved is not None and saved.email == new_email


async def test_a_stored_address_that_does_not_validate_can_still_be_changed(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
) -> None:
    # An IdP can hand over something like admin@localhost, which EmailStr
    # refuses. The compare has to fall back to the raw value, not blow up.
    target_id = target.id
    new_email = target.email
    target.email = target.email.replace("@example.com", "@localhost")
    await create_auth_session(db_session, target)
    await db_session.commit()

    response = await client.put(
        f"/api/auth/users/{target_id}",
        json={"email": new_email, "is_active": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target_id) == set()
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, target_id)
        assert saved is not None and saved.email == new_email


async def test_an_admin_cannot_reset_their_own_password_from_the_admin_route(
    client: AsyncClient,
    test_user: dict[str, object],
    auth_headers: dict[str, str],
) -> None:
    response = await client.put(
        f"/api/auth/users/{test_user['id']}/password",
        json={"new_password": "NewSecureP@ss1"},
        headers=auth_headers,
    )

    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Use Account security settings to change your own password"
    assert (await client.get("/api/auth/me", headers=auth_headers)).status_code == 200


async def test_changing_the_oidc_client_revokes_only_sso_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    keep_rows,
) -> None:
    await keep_rows("oidc_client_id")
    sso = await create_auth_session(db_session, target, auth_method="oidc")
    local = await create_auth_session(db_session, target, auth_method="local")
    await db_session.commit()

    response = await client.post(
        "/api/settings/batch",
        json={"settings": {"oidc_client_id": f"client-{uuid.uuid4().hex[:10]}"}},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    remaining = await _session_ids(test_sessionmaker, target.id)
    assert remaining == {local.session.id}
    assert sso.session.id not in remaining


async def test_the_oidc_config_put_revokes_sso_sessions_on_a_client_change(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    keep_rows,
) -> None:
    await keep_rows(*OIDC_PUT_KEYS)
    await _set_setting(db_session, "auth_mode", "local")
    sso = await create_auth_session(db_session, target, auth_method="oidc")
    local = await create_auth_session(db_session, target, auth_method="local")
    await db_session.commit()

    response = await client.put(
        "/api/auth/oidc/config/admin",
        headers=auth_headers,
        json={
            "enabled": True,
            "issuer_url": "https://idp.example.com",
            "client_id": f"client-{uuid.uuid4().hex[:10]}",
        },
    )

    assert response.status_code == 200, response.text
    remaining = await _session_ids(test_sessionmaker, target.id)
    assert remaining == {local.session.id}
    assert sso.session.id not in remaining


@pytest.mark.parametrize("writer", ["settings_batch", "oidc_put"])
async def test_an_sso_provider_change_keeps_the_acting_admin_signed_in(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    test_user: dict[str, object],
    target: User,
    keep_rows,
    writer: str,
) -> None:
    """An SSO-only admin who saves a typo in the client ID can still fix it.

    Everyone else's SSO sessions end, the same admin's other browsers included.
    """
    await keep_rows(*OIDC_PUT_KEYS)
    await _set_setting(db_session, "auth_mode", "local")
    acting = await session_headers(db_session, test_user, auth_method="oidc")
    admin = await db_session.get(User, test_user["id"])
    assert admin is not None
    other_browser = await create_auth_session(db_session, admin, auth_method="oidc")
    await create_auth_session(db_session, target, auth_method="oidc")
    await db_session.commit()
    client_id = f"client-{uuid.uuid4().hex[:10]}"

    if writer == "settings_batch":
        response = await client.post(
            "/api/settings/batch",
            json={"settings": {"oidc_client_id": client_id}},
            headers=acting,
        )
    else:
        response = await client.put(
            "/api/auth/oidc/config/admin",
            headers=acting,
            json={
                "enabled": True,
                "issuer_url": "https://idp.example.com",
                "client_id": client_id,
            },
        )

    assert response.status_code == 200, response.text
    me = await client.get("/api/auth/me", headers=acting)
    assert me.status_code == 200, me.text
    assert me.json()["username"] == "testuser"
    assert other_browser.session.id not in await _session_ids(test_sessionmaker, admin.id)
    assert await _session_ids(test_sessionmaker, target.id) == set()


@pytest.mark.parametrize(
    ("writer", "status"),
    [("create", 201), ("put", 200), ("delete", 204)],
    ids=["create", "put", "delete"],
)
async def test_a_sign_in_mode_change_revokes_every_session_and_turns_sso_off(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    keep_rows,
    writer: str,
    status: int,
) -> None:
    """Leaving a sign-in mode signs everyone out and turns SSO off in the same save.

    The target's session is local on purpose: the SSO side effects only end SSO
    sessions, so only the full revoke can take it.
    """
    target_id = target.id
    await keep_rows(*OIDC_PUT_KEYS)
    await _set_setting(db_session, "oidc_enabled", "true")
    await _set_setting(db_session, "oidc_issuer_url", "https://idp.example.com")
    await _set_setting(db_session, "oidc_client_id", f"client-{uuid.uuid4().hex[:10]}")
    if writer == "create":
        # No row reads as local, so creating it as none is a mode change.
        await db_session.execute(delete(Setting).where(Setting.key == "auth_mode"))
    else:
        await _set_setting(db_session, "auth_mode", "oidc")
    await create_auth_session(db_session, target, auth_method="local")
    # Committed first: the route takes the auth-settings lock.
    await db_session.commit()

    if writer == "create":
        response = await client.post(
            "/api/settings", headers=auth_headers, json={"key": "auth_mode", "value": "none"}
        )
    elif writer == "put":
        response = await client.put(
            "/api/settings/auth_mode", headers=auth_headers, json={"value": "local"}
        )
    else:
        response = await client.delete("/api/settings/auth_mode", headers=auth_headers)

    assert response.status_code == status, response.text
    assert await _session_ids(test_sessionmaker, target_id) == set()
    async with test_sessionmaker() as fresh:
        sso_switch = await fresh.get(Setting, "oidc_enabled")
        assert sso_switch is not None
        assert sso_switch.value == "false"


async def test_turning_sso_off_revokes_only_sso_sessions(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    auth_headers: dict[str, str],
    target: User,
    keep_rows,
) -> None:
    target_id = target.id
    await keep_rows(*OIDC_PUT_KEYS)
    await _set_setting(db_session, "auth_mode", "local")
    await _set_setting(db_session, "oidc_enabled", "true")
    await _set_setting(db_session, "oidc_issuer_url", "https://idp.example.com")
    await _set_setting(db_session, "oidc_client_id", f"client-{uuid.uuid4().hex[:10]}")
    await create_auth_session(db_session, target, auth_method="oidc")
    local = await create_auth_session(db_session, target, auth_method="local")
    await db_session.commit()
    local_id = local.session.id

    response = await client.put(
        "/api/settings/oidc_enabled", headers=auth_headers, json={"value": "false"}
    )

    assert response.status_code == 200, response.text
    assert await _session_ids(test_sessionmaker, target_id) == {local_id}

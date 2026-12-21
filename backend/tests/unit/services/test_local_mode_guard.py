"""Local sign-in needs an admin who can sign in with a password.

Leaving SSO signs everyone out and turns SSO off in the same save, so an
instance whose admins all sign in through SSO would have nobody left who could
sign in. `ensure_local_mode_usable` refuses that switch, and for the same reason
refuses turning SSO off while sign-in is already local. Its own database here,
since the shared test database always has a password admin and never has zero
users.

`admins_need_a_password` is the same rule read for Family Management: in local
mode without usable SSO, only an admin with a password can sign in.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models.settings import Setting
from app.models.user import User
from app.services.auth_settings import (
    LOCAL_MODE_NO_ADMIN_DETAIL,
    SSO_OFF_NO_ADMIN_DETAIL,
    AuthSettingsConflictError,
    admins_need_a_password,
    ensure_local_mode_usable,
)

pytestmark = pytest.mark.asyncio

USABLE = {
    "oidc_enabled": "true",
    "oidc_issuer_url": "https://auth.example.com",
    "oidc_client_id": "garage",
}


@pytest_asyncio.fixture
async def db() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite://")
    tables = [Base.metadata.tables[m.__tablename__] for m in (Setting, User)]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def _seed(
    db: AsyncSession,
    mode: str | None,
    *,
    password: bool = False,
    admin: bool = True,
    active: bool = True,
) -> None:
    if mode is not None:
        db.add(Setting(key="auth_mode", value=mode))
    db.add(
        User(
            username="ada",
            email="ada@example.com",
            hashed_password="$argon2id$stub" if password else None,
            is_admin=admin,
            is_active=active,
        )
    )
    await db.commit()


async def _seed_sso(db: AsyncSession, **values: str) -> None:
    """One settings row per key, any key, so `auth_mode` too."""
    for key, value in values.items():
        db.add(Setting(key=key, value=value))
    await db.commit()


async def _refused(
    db: AsyncSession, pending: dict[str, str | None], *, old_mode: str | None = None
) -> bool:
    try:
        await ensure_local_mode_usable(db, pending, old_mode=old_mode)
    except AuthSettingsConflictError as exc:
        assert exc.detail == LOCAL_MODE_NO_ADMIN_DETAIL
        return True
    return False


async def _refusal(
    db: AsyncSession,
    pending: dict[str, str | None],
    *,
    old_mode: str | None = None,
    old_sso: Mapping[str, str | None] | None = None,
) -> str | None:
    """The refusal's detail, or None when the write goes through."""
    try:
        await ensure_local_mode_usable(db, pending, old_mode=old_mode, old_sso=old_sso)
    except AuthSettingsConflictError as exc:
        return exc.detail
    return None


@pytest.mark.parametrize("from_mode", ["oidc", "none", "OIDC "])
async def test_a_switch_to_local_with_only_an_sso_admin_is_refused(
    db: AsyncSession, from_mode: str
) -> None:
    await _seed(db, from_mode)
    assert await _refused(db, {"auth_mode": "local"})


async def test_deleting_the_mode_row_reads_as_local_and_is_refused(db: AsyncSession) -> None:
    await _seed(db, "oidc")
    assert await _refused(db, {"auth_mode": None})


@pytest.mark.parametrize(
    "user",
    [
        {"password": True, "admin": False},
        {"password": True, "active": False},
    ],
    ids=["password-non-admin", "inactive-password-admin"],
)
async def test_only_an_active_admin_with_a_password_counts(
    db: AsyncSession, user: dict[str, bool]
) -> None:
    await _seed(db, "oidc", **user)
    assert await _refused(db, {"auth_mode": "local"})


async def test_an_active_admin_with_a_password_lets_the_switch_through(db: AsyncSession) -> None:
    await _seed(db, "oidc", password=True)
    assert not await _refused(db, {"auth_mode": "local"})


async def test_no_users_at_all_passes_since_local_offers_registration(db: AsyncSession) -> None:
    db.add(Setting(key="auth_mode", value="oidc"))
    await db.commit()
    assert not await _refused(db, {"auth_mode": "local"})


@pytest.mark.parametrize(
    ("stored", "pending"),
    [
        ("local", {"auth_mode": "local"}),
        (None, {"auth_mode": "local"}),
        ("oidc", {"auth_mode": "none"}),
        ("oidc", {"oidc_client_id": "other"}),
    ],
    ids=["already-local", "no-row-is-local", "to-none", "mode-untouched"],
)
async def test_anything_but_a_switch_into_local_is_left_alone(
    db: AsyncSession, stored: str | None, pending: dict[str, str | None]
) -> None:
    await _seed(db, stored)
    assert not await _refused(db, pending)


async def test_a_restore_passes_the_mode_it_started_from(db: AsyncSession) -> None:
    """The restore has already flushed local, so the stored row alone says no change."""
    await _seed(db, "local")
    assert not await _refused(db, {})
    assert await _refused(db, {}, old_mode="oidc")


@pytest.mark.parametrize(
    "pending",
    [{"oidc_enabled": "false"}, {"oidc_issuer_url": "/"}, {"oidc_client_id": None}],
    ids=["off", "blank-issuer", "deleted-client"],
)
async def test_turning_sso_off_in_local_mode_with_only_an_sso_admin_is_refused(
    db: AsyncSession, pending: dict[str, str | None]
) -> None:
    await _seed(db, "local")
    await _seed_sso(db, **USABLE)
    assert await _refusal(db, pending) == SSO_OFF_NO_ADMIN_DETAIL


async def test_turning_sso_off_in_local_mode_with_a_password_admin_passes(
    db: AsyncSession,
) -> None:
    await _seed(db, "local", password=True)
    await _seed_sso(db, **USABLE)
    assert await _refusal(db, {"oidc_enabled": "false"}) is None


async def test_changing_the_provider_in_local_mode_passes(db: AsyncSession) -> None:
    """SSO still works after the save, so the SSO admin can still get in."""
    await _seed(db, "local")
    await _seed_sso(db, **USABLE)
    assert await _refusal(db, {"oidc_issuer_url": "https://other.example.com"}) is None


@pytest.mark.parametrize(
    "stored_sso",
    [
        {
            "oidc_enabled": "false",
            "oidc_issuer_url": "https://auth.example.com",
            "oidc_client_id": "garage",
        },
        # On, but no client ID.
        {"oidc_enabled": "true", "oidc_issuer_url": "https://auth.example.com"},
    ],
    ids=["off", "on-but-incomplete"],
)
async def test_sso_that_was_already_unusable_can_still_be_edited(
    db: AsyncSession, stored_sso: dict[str, str]
) -> None:
    """Nobody signs in through SSO that doesn't work, so there's nothing to lose."""
    await _seed(db, "local")
    await _seed_sso(db, **stored_sso)
    assert await _refusal(db, {"oidc_client_id": ""}) is None
    assert await _refusal(db, {"oidc_enabled": "false"}) is None


@pytest.mark.parametrize("mode", ["none", "oidc"])
async def test_turning_sso_off_outside_local_mode_passes(db: AsyncSession, mode: str) -> None:
    """None needs no sign-in, and SSO mode is `ensure_sso_mode_usable`'s call."""
    await _seed(db, mode)
    await _seed_sso(db, **USABLE)
    assert await _refusal(db, {"oidc_enabled": "false"}) is None


async def test_turning_sso_off_with_no_users_passes(db: AsyncSession) -> None:
    await _seed_sso(db, auth_mode="local", **USABLE)
    assert await _refusal(db, {"oidc_enabled": "false"}) is None


async def test_switching_to_local_and_turning_sso_off_together_reads_as_the_switch(
    db: AsyncSession,
) -> None:
    """Both rules bite, and the user is switching modes, so that's the message they get."""
    await _seed(db, "oidc")
    await _seed_sso(db, **USABLE)
    pending: dict[str, str | None] = {"auth_mode": "local", "oidc_enabled": "false"}
    assert await _refusal(db, pending) == LOCAL_MODE_NO_ADMIN_DETAIL


async def test_a_restore_passes_the_sso_config_it_started_from(db: AsyncSession) -> None:
    """The restore has already flushed SSO off, so the stored rows alone say no change."""
    await _seed(db, "local")
    await _seed_sso(db, oidc_enabled="false")
    assert await _refusal(db, {}) is None
    assert await _refusal(db, {}, old_sso=USABLE) == SSO_OFF_NO_ADMIN_DETAIL


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ({}, True),
        ({"auth_mode": "local", **USABLE, "oidc_enabled": "false"}, True),
        ({"auth_mode": " LOCAL ", **USABLE, "oidc_enabled": "false"}, True),
        ({"auth_mode": "local", **USABLE, "oidc_client_id": " "}, True),
        ({"auth_mode": "local", **USABLE}, False),
        (USABLE, False),
        ({"auth_mode": "none"}, False),
        ({"auth_mode": "oidc", **USABLE}, False),
    ],
    ids=[
        "no-rows",
        "local-sso-off",
        "local-read-like-the-mode-reader",
        "local-sso-on-blank-client",
        "local-hybrid",
        "no-mode-row-hybrid",
        "none",
        "oidc",
    ],
)
async def test_admins_need_a_password_only_in_local_mode_without_usable_sso(
    db: AsyncSession, stored: dict[str, str], expected: bool
) -> None:
    """Family Management's last-admin guard reads the same rule off the stored rows."""
    await _seed_sso(db, **stored)
    assert await admins_need_a_password(db) is expected

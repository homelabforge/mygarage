"""Switching sign-in to local needs an admin who can sign in with a password.

Leaving SSO signs everyone out and turns SSO off in the same save, so an
instance whose admins all sign in through SSO would have nobody left who could
sign in. `ensure_local_mode_usable` refuses that switch. Its own database here,
since the shared test database always has a password admin and never has zero
users.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base
from app.models.settings import Setting
from app.models.user import User
from app.services.auth_settings import (
    LOCAL_MODE_NO_ADMIN_DETAIL,
    AuthSettingsConflictError,
    ensure_local_mode_usable,
)

pytestmark = pytest.mark.asyncio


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


async def _refused(db: AsyncSession, pending: dict[str, str | None], **kwargs: str) -> bool:
    try:
        await ensure_local_mode_usable(db, pending, **kwargs)
    except AuthSettingsConflictError as exc:
        assert exc.detail == LOCAL_MODE_NO_ADMIN_DETAIL
        return True
    return False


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

"""The break-glass reset deletes session-bound CSRF rows on SQLite too.

Tools open SQLite without the app's foreign-key pragma, so the AuthSession
cascade does not run. The reset has to remove those rows explicitly.

It locks the user's row before any auth row, like every other writer of them,
so on PostgreSQL it waits out a self-service change instead of deadlocking.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio
from httpx import AsyncClient
from pyotp.totp import TOTP
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.audit_log import AuditLog
from app.models.csrf_token import CSRFToken
from app.models.two_factor import UserTwoFactor
from app.models.user import User
from app.services import two_factor as two_factor_service
from app.services.auth_sessions import create_auth_session
from app.services.hashed_tokens import hash_token
from app.utils.datetime_utils import utc_now
from app.utils.db_url import to_sync_url
from tests._lock_order import (
    NKU,
    Crossing,
    LockUsers,
    landed,
    party_sessions,
    waits_on_users,
    wrap_after,
)
from tests._users import TEST_PASSWORD_HASH
from tests.conftest import TEST_DATABASE_URL
from tools._tool_db import create_tool_engine
from tools.reset_two_factor import reset_two_factor

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PASSWORD = "testpassword123"


@pytest_asyncio.fixture
async def account(db_session: AsyncSession) -> AsyncIterator[User]:
    tag = uuid.uuid4().hex[:10]
    user = User(
        username=f"cli_reset_{tag}",
        email=f"cli_reset_{tag}@example.com",
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    yield user
    await db_session.rollback()
    await db_session.execute(
        delete(AuditLog).where(
            AuditLog.action == "two_factor_reset", AuditLog.resource_id == str(user_id)
        )
    )
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()


async def test_it_deletes_csrf_rows_without_sqlite_foreign_keys(
    db_session: AsyncSession, account: User
) -> None:
    issued = await create_auth_session(db_session, account)
    db_session.add(
        CSRFToken(
            token=hash_token("csrf-raw"),
            user_id=account.id,
            session_id=issued.session.id,
            expires_at=utc_now() + timedelta(minutes=10),
        )
    )
    await db_session.commit()

    engine = create_tool_engine(to_sync_url(TEST_DATABASE_URL))
    try:
        with engine.begin() as conn:
            assert reset_two_factor(conn, account.username) is False
    finally:
        engine.dispose()

    await db_session.rollback()
    csrf_rows = (
        (await db_session.execute(select(CSRFToken).where(CSRFToken.user_id == account.id)))
        .scalars()
        .all()
    )
    assert csrf_rows == []


async def test_reset_vs_recovery_code_replace(
    pg_only: None,
    client: AsyncClient,
    crossing: Crossing,
    lock_users: LockUsers,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On main the CLI waits on DELETE FROM user_two_factor, then deadlocks.
    target = await lock_users.make()
    secret = await lock_users.factor(target.id, confirmed=True, recovery_codes=True)
    # The route gets to the verifier through regenerate_recovery_codes, so patch the service.
    wrap_after(monkeypatch, two_factor_service, "verify_second_factor", crossing.park)

    def run_cli() -> bool:
        engine = create_tool_engine(to_sync_url(TEST_DATABASE_URL))
        try:
            with engine.begin() as conn:
                return reset_two_factor(conn, target.username)
        finally:
            engine.dispose()

    async with party_sessions(test_sessionmaker):
        codes, cleared = await crossing.run(
            client.post(
                "/api/auth/2fa/recovery-codes",
                json={"current_password": PASSWORD, "code": TOTP(secret).now()},
                headers=target.headers,
            ),
            lambda: asyncio.to_thread(run_cli),
        )

    assert waits_on_users(crossing.waited_on, NKU)
    assert landed(codes).status_code == 200
    assert landed(cleared) is True
    async with test_sessionmaker() as s:
        assert await s.get(UserTwoFactor, target.id) is None

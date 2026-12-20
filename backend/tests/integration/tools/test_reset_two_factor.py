"""The break-glass reset deletes session-bound CSRF rows on SQLite too.

Tools open SQLite without the app's foreign-key pragma, so the AuthSession
cascade does not run. The reset has to remove those rows explicitly.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_log import AuditLog
from app.models.csrf_token import CSRFToken
from app.models.user import User
from app.services.auth_sessions import create_auth_session
from app.services.hashed_tokens import hash_token
from app.utils.datetime_utils import utc_now
from app.utils.db_url import to_sync_url
from tests._users import TEST_PASSWORD_HASH
from tests.conftest import TEST_DATABASE_URL
from tools._tool_db import create_tool_engine
from tools.reset_two_factor import reset_two_factor

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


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

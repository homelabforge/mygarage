"""Authentication fixtures for tests that use the real session cookie."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.user import User
from app.services.auth_sessions import create_auth_session


async def session_headers(
    db: AsyncSession,
    user: User | dict[str, Any],
    *,
    auth_method: str = "local",
    two_factor_verified: bool = True,
) -> dict[str, str]:
    """Create a real server-side session for ``user`` and return a Cookie header.

    Tests use the same cookie a browser would, so the auth dependency exercises
    the production session lookup instead of a test-only bypass. The row is
    committed here because each request may run its own transaction.
    """
    user_id = user["id"] if isinstance(user, dict) else user.id
    stored = await db.get(User, user_id)
    assert stored is not None
    issued = await create_auth_session(
        db,
        stored,
        auth_method=auth_method,
        two_factor_verified=two_factor_verified,
    )
    await db.commit()
    return {"Cookie": f"{settings.session_cookie_name}={issued.token}"}

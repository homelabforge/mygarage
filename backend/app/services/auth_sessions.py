"""Server-side authentication sessions and login challenges.

These are the revocable alternative to the old stateless JWTs. The browser
holds random tokens in HttpOnly cookies; the database keeps only their
digests. Validity is computed from the stored timestamps and the configured
limits, and every request may extend the idle window.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.oidc_state import OIDCState
from app.models.user import User
from app.services.auth_revocation import bump_revocation_generation
from app.services.hashed_tokens import TOKEN_BYTES, hash_token, issue_csrf_token
from app.services.user_lock import lock_every_user_row
from app.utils.datetime_utils import utc_now

#: Persist an activity touch no more often than this. The idle boundary is
#: therefore accurate to within this interval, not to the second.
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)

#: A password sign-in has this long to finish its second step.
AUTH_CHALLENGE_TTL = timedelta(minutes=10)

#: An SSO session can never live longer than this, whatever the absolute
#: browser-session setting says. The identity provider owns the sign-in, but
#: MyGarage still puts a hard ceiling on how long that assertion lasts here.
SSO_SESSION_MAX_AGE = timedelta(days=7)


@dataclass(frozen=True)
class IssuedAuthSession:
    """A stored session and the one-time plaintext token for its cookie."""

    session: AuthSession
    token: str


@dataclass(frozen=True)
class IssuedAuthChallenge:
    """A stored login challenge and the one-time plaintext token for its cookie."""

    challenge: AuthChallenge
    token: str


@dataclass(frozen=True)
class IssuedLogin:
    """A completed sign-in's session token and session-bound CSRF token."""

    session: AuthSession
    token: str
    csrf_token: str


@dataclass(frozen=True)
class ResolvedAuthSession:
    """A live session, its user, and whether its activity is due a touch."""

    session: AuthSession
    user: User
    touched: bool


def _new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def session_is_valid(session: AuthSession, now: datetime | None = None) -> bool:
    """Whether the session is inside the current idle and absolute limits."""
    current = now or utc_now()
    idle_limit = timedelta(minutes=settings.session_idle_timeout_minutes)
    return current - session.last_seen_at < idle_limit and current < session_absolute_expiry(
        session
    )


def session_absolute_expiry(session: AuthSession) -> datetime:
    """When this session's hard maximum ends, under the current settings."""
    expiry = session.created_at + timedelta(days=settings.session_absolute_timeout_days)
    if session.auth_method == "oidc":
        expiry = min(expiry, session.created_at + SSO_SESSION_MAX_AGE)
    return expiry


async def create_auth_session(
    db: AsyncSession,
    user: User,
    *,
    auth_method: str = "local",
    two_factor_verified: bool = False,
    now: datetime | None = None,
) -> IssuedAuthSession:
    """Persist a new session for ``user`` and return its plaintext token.

    The caller commits. Keeping the write with the caller's other writes means
    a failed sign-in never leaves a half-created session behind.
    """
    current = now or utc_now()
    token = _new_token()
    session = AuthSession(
        user_id=user.id,
        token_hash=hash_token(token),
        created_at=current,
        last_seen_at=current,
        auth_method=auth_method,
        two_factor_verified=two_factor_verified,
    )
    db.add(session)
    await db.flush()
    return IssuedAuthSession(session=session, token=token)


async def resolve_auth_session(
    db: AsyncSession,
    token: str,
    *,
    now: datetime | None = None,
) -> AuthSession | None:
    """Return the live session for a cookie token, or None.

    A valid lookup records activity when the touch interval has elapsed. It
    does not commit: the auth dependency commits after the lookup if the
    caller needs that. A missing, expired, or unknown token is a plain miss.
    """
    current = now or utc_now()
    result = await db.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    )
    session = result.scalar_one_or_none()
    if session is None or not session_is_valid(session, current):
        return None
    if current - session.last_seen_at >= SESSION_TOUCH_INTERVAL:
        session.last_seen_at = current
    return session


async def authenticate_session(
    db: AsyncSession,
    token: str,
    *,
    now: datetime | None = None,
) -> ResolvedAuthSession | None:
    """Resolve a session token and its user in one lookup.

    The caller handles the user's active flag, but this is the one place that
    decides whether the session itself is live and whether it's due a touch.
    It doesn't write the touch: the caller does, matched on the token hash, so
    a session revoked since this read can't be written back.
    """
    current = now or utc_now()
    result = await db.execute(
        select(AuthSession, User)
        .join(User, User.id == AuthSession.user_id)
        .where(AuthSession.token_hash == hash_token(token))
    )
    row = result.one_or_none()
    if row is None:
        return None
    session, user = row
    if not session_is_valid(session, current):
        return None
    touched = current - session.last_seen_at >= SESSION_TOUCH_INTERVAL
    return ResolvedAuthSession(session=session, user=user, touched=touched)


async def revoke_auth_session(db: AsyncSession, token_hash: str) -> None:
    """Delete one session, found by its token hash. Its CSRF rows go with it through the foreign key.

    The hash, not the id: on SQLite a deleted session's id can go to the next
    sign-in, maybe someone else's. A miss is a session that's already gone, so
    it deletes nothing.
    """
    user_id = (
        await db.execute(select(AuthSession.user_id).where(AuthSession.token_hash == token_hash))
    ).scalar_one_or_none()
    if user_id is None:
        return
    await db.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))
    await db.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash))


async def revoke_auth_sessions_for_user(
    db: AsyncSession, user_id: int, *, except_session_id: int | None = None
) -> int:
    """Delete a user's sessions, optionally keeping the current one.

    Returns how many rows were removed. The caller commits.
    """
    statement = delete(AuthSession).where(AuthSession.user_id == user_id)
    if except_session_id is not None:
        statement = statement.where(AuthSession.id != except_session_id)
    result = await db.execute(statement)
    await db.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def revoke_sso_auth_state(db: AsyncSession, *, except_session_id: int | None = None) -> int:
    """Delete every SSO session and in-flight OIDC flow. The caller commits.

    Used when SSO is turned off or its issuer or client ID changes: those
    sessions were issued by an identity provider MyGarage no longer trusts.
    Local sessions are left alone, since the password flow did not change.

    `except_session_id` keeps the admin who made the change signed in. Without
    it, an SSO-only admin who saves a typo in the client ID is signed out and
    can't sign back in to fix it.
    """
    # Every user row first, so it waits for sign-ins in flight instead of crossing them.
    await lock_every_user_row(db)
    # Before the deletes, so a sign-in checking it waits for this commit.
    await bump_revocation_generation(db)
    await db.execute(delete(OIDCState))
    await db.execute(delete(OIDCPendingLink))
    statement = delete(AuthSession).where(AuthSession.auth_method == "oidc")
    if except_session_id is not None:
        statement = statement.where(AuthSession.id != except_session_id)
    result = await db.execute(statement)
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def revoke_all_auth_sessions(db: AsyncSession) -> int:
    """Delete every browser login, challenge, CSRF, and OIDC flow for the instance.

    Used when the auth mode changes, where a login started under the old mode
    must not finish under the new one. It locks every user row first, so a
    sign-in in flight, which holds its own user's row, commits before this
    deletes anything, and its session goes with the rest. Sessions go before
    any leftover CSRF rows, the order housekeeping's cascade takes them in.
    """
    # Every user row first, so it waits for sign-ins in flight instead of crossing them.
    await lock_every_user_row(db)
    # Before the deletes, so a sign-in checking it waits for this commit.
    await bump_revocation_generation(db)
    await db.execute(delete(OIDCState))
    await db.execute(delete(OIDCPendingLink))
    result = await db.execute(delete(AuthSession))
    await db.execute(delete(AuthChallenge))
    await db.execute(delete(CSRFToken))
    return int(cast(CursorResult[Any], result).rowcount or 0)


async def purge_expired_auth_state(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Delete sessions and challenges that can no longer authenticate anything.

    A session exactly at a limit goes too: `session_is_valid` already refuses it.
    """
    current = now or utc_now()
    idle_cutoff = current - timedelta(minutes=settings.session_idle_timeout_minutes)
    absolute_cutoff = current - timedelta(days=settings.session_absolute_timeout_days)
    sso_cutoff = current - SSO_SESSION_MAX_AGE
    # Housekeeping never waits on a writer; a row someone holds goes next time.
    expired_sessions = (
        select(AuthSession.id)
        .where(
            or_(
                AuthSession.last_seen_at <= idle_cutoff,
                AuthSession.created_at <= absolute_cutoff,
                and_(
                    AuthSession.auth_method == "oidc",
                    AuthSession.created_at <= sso_cutoff,
                ),
            )
        )
        .with_for_update(skip_locked=True)
    )
    sessions = await db.execute(delete(AuthSession).where(AuthSession.id.in_(expired_sessions)))
    expired_challenges = (
        select(AuthChallenge.id)
        .where(AuthChallenge.expires_at <= current)
        .with_for_update(skip_locked=True)
    )
    await db.execute(delete(AuthChallenge).where(AuthChallenge.id.in_(expired_challenges)))
    return int(cast(CursorResult[Any], sessions).rowcount or 0)


async def create_auth_challenge(
    db: AsyncSession,
    user: User,
    purpose: str,
    *,
    now: datetime | None = None,
) -> IssuedAuthChallenge:
    """Start a short-lived password sign-in waiting on ``purpose``."""
    current = now or utc_now()
    token = _new_token()
    challenge = AuthChallenge(
        user_id=user.id,
        token_hash=hash_token(token),
        purpose=purpose,
        created_at=current,
        expires_at=current + AUTH_CHALLENGE_TTL,
    )
    db.add(challenge)
    await db.flush()
    return IssuedAuthChallenge(challenge=challenge, token=token)


async def issue_authenticated_session(
    db: AsyncSession,
    user: User,
    *,
    auth_method: str = "local",
    two_factor_verified: bool = False,
    now: datetime | None = None,
) -> IssuedLogin:
    """Create a session and its first CSRF token in the caller's transaction."""
    current = now or utc_now()
    issued = await create_auth_session(
        db,
        user,
        auth_method=auth_method,
        two_factor_verified=two_factor_verified,
        now=current,
    )
    csrf_token = await issue_csrf_token(
        db,
        user.id,
        issued.session.id,
        session_absolute_expiry(issued.session),
    )
    return IssuedLogin(session=issued.session, token=issued.token, csrf_token=csrf_token)


async def resolve_auth_challenge(
    db: AsyncSession,
    token: str,
    purpose: str,
    *,
    now: datetime | None = None,
) -> AuthChallenge | None:
    """Return the live challenge matching the cookie and purpose."""
    current = now or utc_now()
    result = await db.execute(
        select(AuthChallenge).where(
            AuthChallenge.token_hash == hash_token(token),
            AuthChallenge.purpose == purpose,
        )
    )
    challenge = result.scalar_one_or_none()
    if challenge is None or challenge.expires_at <= current:
        return None
    return challenge


async def consume_auth_challenge(db: AsyncSession, challenge_id: int) -> bool:
    """Delete a challenge atomically. False means another request used it first."""
    result = await db.execute(
        delete(AuthChallenge).where(AuthChallenge.id == challenge_id).returning(AuthChallenge.id)
    )
    return result.scalar_one_or_none() is not None


async def record_challenge_failure(db: AsyncSession, challenge_id: int) -> int:
    """Count a failed second-factor attempt against this challenge."""
    result = await db.execute(
        update(AuthChallenge)
        .where(AuthChallenge.id == challenge_id)
        .values(failed_attempts=AuthChallenge.failed_attempts + 1)
        .returning(AuthChallenge.failed_attempts)
    )
    return int(result.scalar_one_or_none() or 0)

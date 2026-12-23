"""OIDC account linking with password verification.

Functions for creating pending link tokens and validating them with password
verification to securely link OIDC accounts to existing local accounts
when the email or username claim matches an account that has a password.
Apart from a relink an admin armed on the account (see users.py), this is the
only way an email or username match ever links.
"""

import json
import logging
import secrets
from typing import Any, Final

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.oidc import SSO_ACCOUNT_DISABLED, SSOError
from app.exceptions import OIDCLinkTwoFactorRequiredError, OIDCLoginRefusedError
from app.models.audit_log import AuditLog
from app.models.oidc_pending_link import OIDCPendingLink
from app.models.settings import Setting
from app.models.user import User
from app.services.auth import verify_password
from app.services.auth_revocation import (
    SignInOvertakenError,
    revocation_generation_unchanged,
)
from app.services.auth_sessions import revoke_auth_sessions_for_user
from app.services.hashed_tokens import TOKEN_BYTES, hash_token
from app.services.oidc.config import effective_oidc_value, get_oidc_config
from app.services.two_factor import (
    InvalidTwoFactorCode,
    TwoFactorError,
    get_two_factor_record,
    is_two_factor_enabled,
    verify_second_factor,
)
from app.services.user_lock import lock_user_row, take_sqlite_write_lock
from app.utils.datetime_utils import utc_now
from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)

#: What a link that can't finish tells the person, whatever stopped it.
LINK_EXPIRED: Final = "Link expired, please log in again"


async def _cleanup_expired_pending_links(db: AsyncSession) -> None:
    """Remove expired pending link tokens from database (older than expiration time).

    Args:
        db: Database session
    """
    cutoff = utc_now()
    # Housekeeping never waits on a writer; a link someone holds goes next time.
    expired = (
        select(OIDCPendingLink.token)
        .where(OIDCPendingLink.expires_at <= cutoff)
        .with_for_update(skip_locked=True)
    )
    await db.execute(delete(OIDCPendingLink).where(OIDCPendingLink.token.in_(expired)))
    await db.commit()


async def create_pending_link_token(
    db: AsyncSession,
    username: str,
    claims: dict[str, Any],
    userinfo: dict[str, Any] | None,
    config: dict[str, str],
    *,
    generation: int | None = None,
) -> str:
    """Create a pending link token for a password-confirmed OIDC account link.

    This function creates a temporary token that allows a user to link their OIDC
    account to an existing local account by verifying their password. It's used
    when the email or username claim matched an account that has a password.

    Args:
        db: Database session
        username: The matched account's username (for an email match, not the claim's)
        claims: ID token claims from OIDC provider
        userinfo: Optional userinfo endpoint claims
        config: OIDC configuration
        generation: The revocation generation the sign-in read before it
            started, checked before the commit. None skips the check.

    Returns:
        64-character URL-safe token string

    Raises:
        SignInOvertakenError: A sign-in sweep ran since ``generation`` was read.
            No pending link is committed.
    """
    # Clean up expired tokens first
    await _cleanup_expired_pending_links(db)

    # Generate cryptographically random token
    token = secrets.token_urlsafe(TOKEN_BYTES)

    # Get expiration from settings (default 5 minutes)
    expire_minutes = int(config.get("link_token_expire_minutes", "5"))
    expires_at = OIDCPendingLink.get_expiry_time(expire_minutes)

    # Get provider name
    provider_name = config.get("provider_name", "OIDC Provider")

    # Serialize claims as JSON (convert to dict for JSON storage)
    oidc_claims_json = json.dumps(claims)
    userinfo_claims_json = json.dumps(userinfo) if userinfo else None

    # Create pending link record. Only the digest is kept; the token goes to the browser.
    pending_link = OIDCPendingLink(
        token=hash_token(token),
        username=username,
        oidc_claims=oidc_claims_json,
        userinfo_claims=userinfo_claims_json,
        provider_name=provider_name,
        attempt_count=0,
        created_at=utc_now(),
        expires_at=expires_at,
    )

    db.add(pending_link)
    # Flushed before the check. On PG nobody sees this row until the commit, so the
    # check's share lock is what orders it against a sweep. On SQLite this insert
    # already takes the write lock, and the check's would take it anyway.
    await db.flush()
    if generation is not None and not await revocation_generation_unchanged(db, generation):
        await db.rollback()
        logger.warning("Pending SSO link refused, a sign-in sweep ran mid-login")
        raise SignInOvertakenError
    await db.commit()

    logger.info(
        "Created pending link token for username: %s (expires in %s minutes)",
        sanitize_for_log(username),
        expire_minutes,
    )
    return token


async def pending_link_subject(db: AsyncSession, token: str) -> str | None:
    """The OIDC subject a pending link would link, read the way the link looks it up.

    Args:
        db: Database session
        token: Pending link token from the URL

    Returns:
        The ``sub`` from the stored claims, or None when there's no such link
        or its claims carry no subject.
    """
    result = await db.execute(
        select(OIDCPendingLink.oidc_claims).where(OIDCPendingLink.token == hash_token(token))
    )
    stored = result.scalar_one_or_none()
    if stored is None:
        return None
    sub = json.loads(stored).get("sub")
    return sub if isinstance(sub, str) else None


async def _refuse_spent_link(
    db: AsyncSession, pending_link: OIDCPendingLink, max_attempts: int
) -> tuple[None, str] | None:
    """Delete a pending link that has expired or used up its attempts, and say why.

    Args:
        db: Database session
        pending_link: The link as last read
        max_attempts: The per-link attempt limit

    Returns:
        The refusal, with the delete already committed, or None while the link is good.
    """
    if pending_link.is_expired():
        logger.warning("Pending link token expired: %s", sanitize_for_log(pending_link.username))
        await db.delete(pending_link)
        await db.commit()
        return (None, LINK_EXPIRED)

    if pending_link.attempt_count >= max_attempts:
        logger.warning(
            "Max password attempts exceeded for username: %s",
            sanitize_for_log(pending_link.username),
        )
        await db.delete(pending_link)
        await db.commit()
        return (None, "Too many failed attempts. Please log in again.")

    return None


async def validate_and_consume_pending_link(
    db: AsyncSession,
    token: str,
    password: str,
    *,
    two_factor_code: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User | None, str | None]:
    """Validate pending link token and link OIDC account to existing user.

    This function validates the pending link token, verifies the user's password,
    and links the OIDC account to the existing local account.

    Everything is re-checked here, since the account can change in the minutes
    the token lives. Security checks, in order:
    - Token exists and not expired
    - Attempt count < max attempts
    - User is active (before the password, and nothing is linked or counted)
    - User has password (not OIDC-only)
    - User not already linked to different oidc_subject
    - Password verification passes
    - When the account has a confirmed local factor, a current TOTP or recovery
      code is supplied and passes; the code requirement is reported as
      ``OIDCLinkTwoFactorRequiredError`` before anything is linked

    Once it has found the account, the link locks the account's row (after
    SQLite's write lock), then reads the pending link again under a lock, and
    holds both until it commits, or rolls back to ask for the code. The expiry
    and attempt checks run again on that row, so the checks after them, every
    attempt count and the delete act on rows nobody else can change meanwhile:
    a disable or another attempt either landed first and shows, or waits. A
    link that expired or was revoked while it waited reads as expired.

    Every refusal deletes the pending link except two, which keep it for another
    try: a wrong password or code with attempts left, and a ``TwoFactorError``
    from the verifier (locked, unavailable or the factor gone). Asking for the
    code keeps it too. A link is audited as ``oidc_account_linked`` in the same
    commit as the link and the token's delete, so one can't land without the
    other. A verified factor also signs out the account's existing sessions
    in that same commit.

    Args:
        db: Database session
        token: Pending link token from URL
        password: Password provided by user
        two_factor_code: Current TOTP or recovery code when the account has a factor
        ip_address: Where the link request came from, for the audit row
        user_agent: The link request's user agent, for the audit row

    Returns:
        Tuple of (User, error_message). If User is None, error_message contains
        specific error for display.

    Raises:
        OIDCLoginRefusedError: The matched account is disabled. The pending
            link is already deleted and committed when it's raised.
        OIDCLinkTwoFactorRequiredError: The account has a confirmed factor and no
            code was supplied. The pending link is still live.
        TwoFactorError: The verifier refused the code for a reason other than a
            wrong code (locked, unavailable or the factor gone). Whatever it
            counted is committed first, and the pending link is still live.
    """
    # Clean up expired tokens first
    await _cleanup_expired_pending_links(db)

    # Find pending link by the token's digest, which is what the table keys on
    result = await db.execute(
        select(OIDCPendingLink).where(OIDCPendingLink.token == hash_token(token))
    )
    pending_link = result.scalar_one_or_none()

    if not pending_link:
        # No part of the token is logged: an expired one was real (B2-5).
        logger.warning("Pending link token not found or expired")
        return (None, LINK_EXPIRED)

    # Get max attempts from settings (need to fetch from DB)
    result = await db.execute(
        select(Setting).where(Setting.key == "oidc_link_max_password_attempts")
    )
    setting = result.scalar_one_or_none()
    max_attempts = int(setting.value) if setting and setting.value else 3

    if (refusal := await _refuse_spent_link(db, pending_link, max_attempts)) is not None:
        return refusal

    # Find user by username
    result = await db.execute(select(User).where(User.username == pending_link.username))
    user = result.scalar_one_or_none()
    if user is not None:
        # The account's row before any of its auth rows, so this waits for a
        # disable, a reset or another attempt instead of crossing it.
        await take_sqlite_write_lock(db)
        user = await lock_user_row(db, user.id)

    if not user:
        logger.error("User not found for pending link: %s", sanitize_for_log(pending_link.username))
        await db.delete(pending_link)
        await db.commit()
        return (None, LINK_EXPIRED)
    user_id = user.id

    # Then the link itself, under a lock: whatever landed while this waited
    # shows here, and nobody else can count or delete it until the commit.
    relocked = await db.execute(
        select(OIDCPendingLink)
        .where(OIDCPendingLink.token == pending_link.token)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    locked_link = relocked.scalar_one_or_none()
    if locked_link is None:
        await db.rollback()
        logger.warning("Pending SSO link for user %s was revoked while it waited", user_id)
        return (None, LINK_EXPIRED)
    pending_link = locked_link
    if (refusal := await _refuse_spent_link(db, pending_link, max_attempts)) is not None:
        return refusal

    # A disabled account is refused before its password is checked, so the answer
    # never depends on the password, and nothing gets linked or counted.
    if not user.is_active:
        username = user.username
        logger.warning("Pending link refused, account disabled: %s", sanitize_for_log(username))
        await db.delete(pending_link)
        await db.commit()
        raise OIDCLoginRefusedError(
            SSO_ACCOUNT_DISABLED, code=SSOError.ACCOUNT_DISABLED, username=username
        )

    # Security check: user must have a password (not OIDC-only)
    if user.hashed_password is None:
        logger.error(
            "Username match for OIDC-only user (no password): %s",
            sanitize_for_log(pending_link.username),
        )
        await db.delete(pending_link)
        await db.commit()
        return (None, LINK_EXPIRED)

    # Deserialize claims
    claims = json.loads(pending_link.oidc_claims)
    userinfo = json.loads(pending_link.userinfo_claims) if pending_link.userinfo_claims else None
    sub = claims.get("sub")

    if not sub:
        logger.error("Pending link missing 'sub' claim")
        await db.delete(pending_link)
        await db.commit()
        return (None, LINK_EXPIRED)

    # Security check: user not already linked to different OIDC account
    if user.oidc_subject and user.oidc_subject != sub:
        logger.error(
            "Username conflict: %s already linked to different OIDC account",
            sanitize_for_log(pending_link.username),
        )
        await db.delete(pending_link)
        await db.commit()
        return (
            None,
            "Account already linked to different provider. Please contact support.",
        )

    # Verify password
    if not verify_password(password, user.hashed_password):
        # Increment attempt count
        pending_link.attempt_count += 1
        await db.commit()

        remaining = max_attempts - pending_link.attempt_count
        logger.warning(
            "Invalid password attempt for username: %s (%s/%s)",
            sanitize_for_log(pending_link.username),
            pending_link.attempt_count,
            max_attempts,
        )

        if remaining <= 0:
            await db.delete(pending_link)
            await db.commit()
            return (None, "Too many failed attempts. Please log in again.")

        return (None, f"Invalid password. {remaining} attempt(s) remaining.")

    # Password correct - link accounts
    logger.info(
        "Password verified, linking OIDC account to user: %s",
        sanitize_for_log(pending_link.username),
    )

    two_factor_method: str | None = None
    revoked_sessions = 0
    if is_two_factor_enabled(await get_two_factor_record(db, user.id)):
        if not two_factor_code or not two_factor_code.strip():
            # Nothing's written yet, so let the rows go now, not when the session ends.
            username = user.username
            await db.rollback()
            raise OIDCLinkTwoFactorRequiredError(username)
        try:
            two_factor_method = await verify_second_factor(db, user, two_factor_code)
        except InvalidTwoFactorCode:
            pending_link.attempt_count += 1
            await db.commit()
            remaining = max_attempts - pending_link.attempt_count
            logger.warning(
                "Invalid two-factor code attempt for username: %s (%s/%s)",
                sanitize_for_log(pending_link.username),
                pending_link.attempt_count,
                max_attempts,
            )
            if remaining <= 0:
                await db.delete(pending_link)
                await db.commit()
                return (None, "Too many failed attempts. Please log in again.")
            return (None, f"Invalid authentication code. {remaining} attempt(s) remaining.")
        except TwoFactorError:
            # The verifier may have flushed a failure counter or a lockout.
            await db.commit()
            raise
        # Linking changes the account's identity, so nothing signed in before it
        # keeps a session once the factor proved the owner.
        revoked_sessions = await revoke_auth_sessions_for_user(db, user.id)

    # Merge claims
    all_claims = {**claims}
    if userinfo:
        all_claims.update(userinfo)

    # The pending link stores claims, not config, so read the claim name now.
    name_claim = effective_oidc_value(await get_oidc_config(db), "full_name_claim")
    full_name = all_claims.get(name_claim, "")

    # Update user with OIDC information
    user.oidc_subject = sub
    user.oidc_provider = pending_link.provider_name
    user.auth_method = "oidc"  # Primary auth method is now OIDC
    if full_name:
        user.full_name = full_name
    user.last_login = utc_now()
    # They proved the account with its password, so an open relink isn't needed.
    user.oidc_relink_until = None

    link_details: dict[str, object] = {
        "provider": user.oidc_provider,
        "oidc_subject": user.oidc_subject,
    }
    if two_factor_method is not None:
        link_details.update(
            {
                "two_factor_method": two_factor_method,
                "sessions_revoked": revoked_sessions,
            }
        )
    db.add(
        AuditLog(
            user_id=user.id,
            username=user.username,
            action="oidc_account_linked",
            resource_type="user",
            resource_id=str(user.id),
            details=link_details,
            ip_address=ip_address,
            user_agent=user_agent,
            timestamp=utc_now(),
        )
    )

    # Delete pending link token (one-time use)
    await db.delete(pending_link)
    await db.commit()
    await db.refresh(user)

    logger.info(
        "Successfully linked OIDC account to existing user: %s", sanitize_for_log(user.username)
    )
    return (user, None)

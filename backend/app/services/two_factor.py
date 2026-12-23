"""Local TOTP two-factor authentication.

Secrets live encrypted under the existing settings keyring. Recovery codes are
one-time, high-entropy values stored as digests. The service never commits:
callers commit a successful sign-in together with other writes, and commit a
failed-attempt update before turning the failure into an HTTP error so the
lockout counter survives the request's rollback.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import pyotp
from fastapi import HTTPException, status
from pyotp.totp import TOTP
from sqlalchemy import case, delete, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.auth_session import AuthSession
from app.models.settings import Setting
from app.models.two_factor import (
    UserRecoveryCode,
    UserTwoFactor,
    two_factor_secret_name,
)
from app.models.user import User
from app.services.auth import acts_as_admin
from app.services.hashed_tokens import hash_token
from app.services.user_lock import lock_every_user_row
from app.utils.datetime_utils import utc_now
from app.utils.settings_crypto import (
    DecryptStatus,
    SettingsKeyUnavailable,
    decrypt,
    encrypt,
)

TWO_FACTOR_ISSUER = "MyGarage"
TWO_FACTOR_DIGITS = 6
TWO_FACTOR_PERIOD_SECONDS = 30
TWO_FACTOR_CONFIRMATION_TTL = timedelta(minutes=10)
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION = timedelta(minutes=15)
RECOVERY_CODE_COUNT = 10

TWO_FACTOR_POLICY_SETTING = "two_factor_policy"
TWO_FACTOR_POLICIES = ("off", "admins", "all")

FactorMethod = Literal["totp", "recovery"]


class TwoFactorError(Exception):
    """Base class for local 2FA refusals."""


class TwoFactorUnavailable(TwoFactorError):  # noqa: N818 - matches the service's vocabulary
    """The secret key is missing or the stored secret cannot be read."""


class TwoFactorAlreadyEnabled(TwoFactorError):  # noqa: N818 - matches the service's vocabulary
    """Enrollment cannot start because a confirmed factor already exists."""


class TwoFactorNotEnabled(TwoFactorError):  # noqa: N818 - matches the service's vocabulary
    """A factor operation needs a confirmed factor."""


class InvalidTwoFactorCode(TwoFactorError):  # noqa: N818 - matches the service's vocabulary
    """The submitted TOTP or recovery code did not match."""


class TwoFactorLocked(TwoFactorError):  # noqa: N818 - matches the service's vocabulary
    """Too many bad codes; the factor is temporarily refusing verification."""

    def __init__(self, locked_until: datetime) -> None:
        """Carry the lock's end, so the answer can say how long is left."""
        super().__init__()
        self.locked_until = locked_until

    def minutes_left(self, now: datetime) -> int:
        """Whole minutes until the lock lifts, rounded up, and never under one."""
        return max(1, math.ceil((self.locked_until - now) / timedelta(minutes=1)))


def lockout_error(exc: TwoFactorLocked) -> HTTPException:
    """The lock's 429, saying how long is left, with a Retry-After to match.

    Every route that meets the lock answers with this, so the sign-in code step,
    a step-up, enrollment and a link all say the same thing.
    """
    minutes = exc.minutes_left(utc_now())
    unit = "minute" if minutes == 1 else "minutes"
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"Too many authentication attempts. Try again in {minutes} {unit}.",
        headers={"Retry-After": str(minutes * 60)},
    )


@dataclass(frozen=True)
class EnrollmentStart:
    """A secret for the authenticator app and the QR/URI payload."""

    secret: str
    otpauth_uri: str


def _new_secret() -> str:
    return pyotp.random_base32()


def _new_recovery_code() -> str:
    """16 base32 characters (80 bits), shown in four groups."""
    raw = base64.b32encode(secrets.token_bytes(10)).decode("ascii").rstrip("=")
    return "-".join(raw[index : index + 4] for index in range(0, len(raw), 4))


def normalize_recovery_code(code: str) -> str:
    """Accept case, spaces, and dashes; return the uppercase 16-character core."""
    return "".join(character for character in code.strip().upper() if character.isalnum())


def _encrypt_secret(user_id: int, secret: str) -> str:
    try:
        return encrypt(two_factor_secret_name(user_id), secret)
    except SettingsKeyUnavailable as error:
        raise TwoFactorUnavailable(str(error)) from error


def _readable_secret(user_id: int, ciphertext: str) -> str | None:
    result = decrypt(two_factor_secret_name(user_id), ciphertext)
    if result.status is not DecryptStatus.DECRYPTED or result.plaintext is None:
        return None
    return result.plaintext


def two_factor_secret_readable(user_id: int, ciphertext: str) -> bool:
    """Whether code checks can use this stored TOTP secret.

    Only ciphertext that decrypts counts. A plaintext or empty value never does,
    even one that would read as a secret.
    """
    return _readable_secret(user_id, ciphertext) is not None


def _decrypt_secret(user_id: int, ciphertext: str) -> str:
    secret = _readable_secret(user_id, ciphertext)
    if secret is None:
        raise TwoFactorUnavailable("The stored two-factor secret cannot be read")
    return secret


def is_two_factor_enabled(record: UserTwoFactor | None) -> bool:
    """Whether the account has a confirmed TOTP factor."""
    return record is not None and record.confirmed_at is not None


def lock_in_force(record: UserTwoFactor | None, now: datetime) -> TwoFactorLocked | None:
    """The lock a factor row is under right now, confirmed or pending, or None."""
    if record is None or record.locked_until is None or record.locked_until <= now:
        return None
    return TwoFactorLocked(record.locked_until)


def factor_lock(record: UserTwoFactor | None, now: datetime) -> TwoFactorLocked | None:
    """The lock a confirmed factor is under right now, or None."""
    return lock_in_force(record, now) if is_two_factor_enabled(record) else None


async def get_two_factor_record(db: AsyncSession, user_id: int) -> UserTwoFactor | None:
    """The account's factor row, confirmed or pending."""
    result = await db.execute(select(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
    return result.scalar_one_or_none()


async def fresh_two_factor_record(db: AsyncSession, user_id: int) -> UserTwoFactor | None:
    """The factor row as the database has it right now, or None once it's gone.

    One SELECT that overwrites the cached copy, so there's no gap between a
    read and a refresh for a reset to fall into. That also throws away unflushed
    edits on a copy the caller already holds, so read before you edit.
    """
    result = await db.execute(
        select(UserTwoFactor)
        .where(UserTwoFactor.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


def _current_step(now: datetime) -> int:
    return int(now.replace(tzinfo=UTC).timestamp()) // TWO_FACTOR_PERIOD_SECONDS


def _code_matches(secret: str, code: str, now: datetime) -> int | None:
    """Return the newest accepted time step for ``code``, or None."""
    if len(code) != TWO_FACTOR_DIGITS or not (code.isascii() and code.isdigit()):
        return None
    totp = TOTP(
        secret,
        digits=TWO_FACTOR_DIGITS,
        interval=TWO_FACTOR_PERIOD_SECONDS,
        digest=hashlib.sha1,
    )
    current = _current_step(now)
    # Newest first, so a code valid in two adjacent windows advances to the
    # later step rather than leaving a replay window open.
    for step in (current + 1, current, current - 1):
        expected = totp.at(datetime.fromtimestamp(step * TWO_FACTOR_PERIOD_SECONDS, UTC))
        if hmac.compare_digest(expected, code):
            return step
    return None


async def _accept_totp(
    db: AsyncSession,
    record: UserTwoFactor,
    code: str,
    now: datetime,
) -> int:
    """Verify a TOTP code and atomically advance the used-step marker."""
    if (lock := lock_in_force(record, now)) is not None:
        raise lock

    try:
        secret = _decrypt_secret(record.user_id, record.secret_ciphertext)
    except TwoFactorUnavailable:
        raise

    step = _code_matches(secret, code.strip(), now)
    if step is None or (record.last_used_step is not None and step <= record.last_used_step):
        await _register_failure(db, record, now)
        raise InvalidTwoFactorCode

    # A code can be presented by two requests at once. Only the request that
    # moves the stored step forward gets to create a session.
    advanced = await db.execute(
        update(UserTwoFactor)
        .where(
            UserTwoFactor.user_id == record.user_id,
            or_(
                UserTwoFactor.last_used_step.is_(None),
                UserTwoFactor.last_used_step < step,
            ),
        )
        .values(last_used_step=step, failed_attempts=0, locked_until=None)
    )
    if (cast(CursorResult[Any], advanced).rowcount or 0) != 1:
        await _register_failure(db, record, now)
        raise InvalidTwoFactorCode

    return step


async def _consume_recovery_code(
    db: AsyncSession,
    record: UserTwoFactor,
    code: str,
    now: datetime,
) -> None:
    """Consume one matching recovery code, or count a failed factor attempt."""
    normalized = normalize_recovery_code(code)
    digest = hash_token(normalized)
    rows = (
        await db.execute(
            select(UserRecoveryCode).where(
                UserRecoveryCode.user_id == record.user_id,
                UserRecoveryCode.used_at.is_(None),
            )
        )
    ).scalars()
    match = next((row for row in rows if hmac.compare_digest(row.code_hash, digest)), None)
    if match is None:
        await _register_failure(db, record, now)
        raise InvalidTwoFactorCode

    consumed = await db.execute(
        update(UserRecoveryCode)
        .where(
            UserRecoveryCode.id == match.id,
            UserRecoveryCode.used_at.is_(None),
        )
        .values(used_at=now)
    )
    if (cast(CursorResult[Any], consumed).rowcount or 0) != 1:
        await _register_failure(db, record, now)
        raise InvalidTwoFactorCode
    await db.execute(
        update(UserTwoFactor)
        .where(UserTwoFactor.user_id == record.user_id)
        .values(failed_attempts=0, locked_until=None)
        .execution_options(synchronize_session=False)
    )


async def _register_failure(db: AsyncSession, record: UserTwoFactor, now: datetime) -> None:
    """Atomically count a wrong code and arm the lockout at the threshold."""
    next_attempts = UserTwoFactor.failed_attempts + 1
    reached = next_attempts >= MAX_FAILED_ATTEMPTS
    await db.execute(
        update(UserTwoFactor)
        .where(UserTwoFactor.user_id == record.user_id)
        .values(
            failed_attempts=case((reached, 0), else_=next_attempts),
            locked_until=case(
                (reached, now + LOCKOUT_DURATION),
                else_=UserTwoFactor.locked_until,
            ),
        )
        .execution_options(synchronize_session=False)
    )


async def register_step_up_failure(
    db: AsyncSession,
    record: UserTwoFactor,
    *,
    now: datetime | None = None,
) -> None:
    """Count a wrong step-up password as a factor failure. Caller commits."""
    await _register_failure(db, record, now or utc_now())


async def begin_enrollment(
    db: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> EnrollmentStart:
    """Create a pending secret for the user's authenticator app."""
    current = now or utc_now()
    record = await fresh_two_factor_record(db, user.id)
    if is_two_factor_enabled(record):
        raise TwoFactorAlreadyEnabled

    secret = _new_secret()
    ciphertext = _encrypt_secret(user.id, secret)
    if record is None:
        record = UserTwoFactor(user_id=user.id, secret_ciphertext=ciphertext)
        db.add(record)
    else:
        record.secret_ciphertext = ciphertext
        record.pending_expires_at = current + TWO_FACTOR_CONFIRMATION_TTL
        record.last_used_step = None
        record.failed_attempts = 0
        record.locked_until = None
    record.created_at = current
    record.confirmed_at = None
    record.pending_expires_at = current + TWO_FACTOR_CONFIRMATION_TTL
    await db.flush()

    uri = TOTP(secret).provisioning_uri(
        name=user.username,
        issuer_name=TWO_FACTOR_ISSUER,
    )
    return EnrollmentStart(secret=secret, otpauth_uri=uri)


async def confirm_enrollment(
    db: AsyncSession,
    user: User,
    code: str,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Confirm a pending secret with a TOTP code and return one-time recovery codes."""
    current = now or utc_now()
    record = await fresh_two_factor_record(db, user.id)
    if record is None or record.confirmed_at is not None:
        raise TwoFactorNotEnabled
    if (lock := lock_in_force(record, current)) is not None:
        raise lock
    if record.pending_expires_at is None or record.pending_expires_at <= current:
        raise InvalidTwoFactorCode

    await _accept_totp(db, record, code, current)
    record.confirmed_at = current
    record.pending_expires_at = None
    return await _replace_recovery_codes(db, user.id, current)


async def _replace_recovery_codes(db: AsyncSession, user_id: int, now: datetime) -> list[str]:
    await db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
    plaintext = [_new_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    for code in plaintext:
        db.add(
            UserRecoveryCode(
                user_id=user_id,
                code_hash=hash_token(normalize_recovery_code(code)),
                created_at=now,
            )
        )
    await db.flush()
    return plaintext


async def verify_second_factor(
    db: AsyncSession,
    user: User,
    code: str,
    *,
    now: datetime | None = None,
) -> FactorMethod:
    """Verify a TOTP or recovery code for a confirmed factor."""
    current = now or utc_now()
    record = await fresh_two_factor_record(db, user.id)
    if not is_two_factor_enabled(record) or record is None:
        raise TwoFactorNotEnabled
    if (lock := factor_lock(record, current)) is not None:
        raise lock

    submitted = code.strip()
    if len(submitted) == TWO_FACTOR_DIGITS and submitted.isascii() and submitted.isdigit():
        await _accept_totp(db, record, submitted, current)
        return "totp"
    await _consume_recovery_code(db, record, submitted, current)
    return "recovery"


async def disable_two_factor(
    db: AsyncSession,
    user: User,
    code: str,
    *,
    now: datetime | None = None,
) -> None:
    """Remove the factor after verifying a current TOTP or recovery code."""
    await verify_second_factor(db, user, code, now=now)
    await delete_two_factor(db, user.id)


async def regenerate_recovery_codes(
    db: AsyncSession,
    user: User,
    code: str,
    *,
    now: datetime | None = None,
) -> tuple[list[str], FactorMethod]:
    """Replace the recovery codes after verifying a current factor."""
    current = now or utc_now()
    method = await verify_second_factor(db, user, code, now=current)
    return await _replace_recovery_codes(db, user.id, current), method


async def delete_two_factor(db: AsyncSession, user_id: int) -> None:
    """Delete the factor and every recovery code. Caller commits."""
    await db.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
    await db.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))


async def remaining_recovery_codes(db: AsyncSession, user_id: int) -> int:
    """How many unused recovery codes the user still has."""
    from sqlalchemy import func

    result = await db.execute(
        select(func.count(UserRecoveryCode.id)).where(
            UserRecoveryCode.user_id == user_id,
            UserRecoveryCode.used_at.is_(None),
        )
    )
    return int(result.scalar_one())


async def get_two_factor_policy(db: AsyncSession) -> str:
    """The configured local 2FA policy, always one of off/admins/all."""
    result = await db.execute(select(Setting).where(Setting.key == TWO_FACTOR_POLICY_SETTING))
    setting = result.scalar_one_or_none()
    value = (setting.value or "").strip().lower() if setting is not None else ""
    return value if value in TWO_FACTOR_POLICIES else "off"


def policy_requires_two_factor(user: User, policy: str) -> bool:
    """Whether a password sign-in for this account must satisfy 2FA policy."""
    if user.hashed_password is None or policy == "off":
        return False
    if policy == "all":
        return True
    return policy == "admins" and acts_as_admin(user)


async def enforce_two_factor_policy(db: AsyncSession, policy: str) -> int:
    """Revoke local sessions that a newly enforced policy does not allow.

    OIDC sessions are left to the identity provider. Local sessions that have
    already completed a second factor remain valid. Returns the number revoked.
    """
    if policy not in ("admins", "all"):
        return 0
    # Every user row first, so it waits for sign-ins in flight instead of crossing them.
    await lock_every_user_row(db)
    scoped_users = select(User.id).where(User.hashed_password.is_not(None))
    if policy == "admins":
        scoped_users = scoped_users.where(User.__table__.c["is_admin"].is_(True))
    result = await db.execute(
        delete(AuthSession).where(
            AuthSession.auth_method == "local",
            AuthSession.two_factor_verified.is_(False),
            AuthSession.user_id.in_(scoped_users),
        )
    )
    return int(cast(CursorResult[Any], result).rowcount or 0)

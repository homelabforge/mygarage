"""The sign-in settings: one lock for every writer, and the SSO-mode rule (S1c-01, D3).

`auth_mode=oidc` with SSO off, or with no issuer URL or client ID, leaves an
instance nobody can sign in to. The UI orders its writes so it never gets
there, but the settings routes, the OIDC PUT and a settings restore can each
write the four keys, so the server refuses any write that would land there.

The rule is a check-then-write across rows two requests can both touch, so
every writer of the four keys takes `lock_auth_settings` first, then reads,
then checks. Without the lock, "turn SSO off" and "switch to SSO" could each
pass the check against the other's old value and both commit.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import Setting
from app.models.user import User
from app.services.auth_sessions import revoke_sso_auth_state
from app.services.settings_service import SettingsService, parse_bool
from app.services.vehicle_lock import is_lock_contention, sqlite_begin_immediate
from app.utils.datetime_utils import utc_now

logger = logging.getLogger(__name__)

#: The settings that decide whether SSO sign-in can work.
AUTH_KEYS: frozenset[str] = frozenset(
    {"auth_mode", "oidc_enabled", "oidc_issuer_url", "oidc_client_id"}
)

AUTH_LOCK_CONTRACT = (
    "lock_auth_settings must precede every write of a sign-in setting: call it once, "
    "after the route's authorization check, and before any settings read"
)

AUTH_LOCK_BUSY_DETAIL = "Another change to the sign-in settings is in progress. Try again."

#: One fixed key for the PG advisory lock, "mgauthst" as bytes. Not a row lock:
#: a missing auth_mode row would have nothing to lock (R9).
AUTH_SETTINGS_LOCK_KEY = int.from_bytes(b"mgauthst", "big")

SWITCH_TO_SSO_DETAIL = (
    "Turn on SSO and fill in its issuer URL and client ID before switching sign-in to SSO."
)
LOCAL_MODE_NO_ADMIN_DETAIL = (
    "No active admin account has a password, so nobody could sign in after switching "
    "to local sign-in. In Family Management, add an account with a password, activate "
    "it and make it an admin, then switch."
)
SSO_IN_USE_DETAIL = (
    "Sign-in is set to SSO. Switch sign-in to local or none before turning SSO off "
    "or clearing its issuer URL or client ID."
)


class AuthSettingsConflictError(Exception):
    """A write that would leave nobody able to sign in.

    That's SSO mode without usable SSO, or a switch to local mode with no
    active admin who has a password. `detail` is the sentence the user sees.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


async def lock_auth_settings(db: AsyncSession) -> None:
    """Take the sign-in settings lock for the rest of this transaction.

    SQLite: `BEGIN IMMEDIATE`, with the same misplaced-call guard as
    `lock_vehicle_for_write`, so a call inside an open transaction is a
    RuntimeError naming the contract, not a 503. PostgreSQL:
    `pg_advisory_xact_lock` on one fixed key, released at commit or rollback.

    Raises:
        HTTPException: 503 when another writer holds the lock past the wait.
        RuntimeError: SQLite only, the driver is already inside a transaction.
    """
    dialect = db.get_bind().dialect.name
    try:
        if dialect == "sqlite":
            await sqlite_begin_immediate(db, AUTH_LOCK_CONTRACT)
        else:
            await db.execute(
                text("SELECT pg_advisory_xact_lock(CAST(:key AS BIGINT))"),
                {"key": AUTH_SETTINGS_LOCK_KEY},
            )
    except DBAPIError as exc:
        if not is_lock_contention(exc):
            raise
        logger.warning("Sign-in settings lock unavailable: %s", exc)
        raise HTTPException(status_code=503, detail=AUTH_LOCK_BUSY_DETAIL) from exc


def _sso_usable(values: Mapping[str, str | None]) -> bool:
    """Whether SSO is on and has a non-blank issuer URL and client ID.

    The issuer is read as login reads it, trailing slash dropped, so "/" is blank.
    """
    return (
        parse_bool(values.get("oidc_enabled"), default=False)
        and bool((values.get("oidc_issuer_url") or "").strip().rstrip("/"))
        and bool((values.get("oidc_client_id") or "").strip())
    )


def _sso_identity(values: Mapping[str, str | None]) -> tuple[bool, str, str]:
    """The parts of the SSO configuration existing sessions depend on."""
    return (
        parse_bool(values.get("oidc_enabled"), default=False),
        (values.get("oidc_issuer_url") or "").strip().rstrip("/"),
        (values.get("oidc_client_id") or "").strip(),
    )


def sso_sessions_must_end(
    before: Mapping[str, str | None], after: Mapping[str, str | None]
) -> bool:
    """Whether ending the current SSO configuration invalidates its sessions."""
    before_enabled, before_issuer, before_client = _sso_identity(before)
    after_enabled, after_issuer, after_client = _sso_identity(after)
    return (
        (before_enabled and not after_enabled)
        or before_issuer != after_issuer
        or before_client != after_client
    )


async def revoke_sso_sessions_if_needed(
    db: AsyncSession,
    before: Mapping[str, str | None],
    after: Mapping[str, str | None],
    *,
    except_session_id: int | None = None,
) -> int:
    """Sign out SSO sessions when SSO is turned off or changes provider. Caller commits.

    `except_session_id` is the acting admin's session, which stays signed in.
    """
    if not sso_sessions_must_end(before, after):
        return 0
    return await revoke_sso_auth_state(db, except_session_id=except_session_id)


async def disable_sso_for_non_sso_mode(db: AsyncSession, new_auth_mode: str) -> bool:
    """Turn OIDC off in the same transaction when auth_mode leaves SSO.

    Saving ``auth_mode`` revokes every browser session, so the client cannot
    send the follow-up SSO-config write that turns OIDC off. Doing it here
    keeps the stored mode and the SSO switch consistent atomically.
    """
    if _is_oidc(new_auth_mode):
        return False
    setting = await SettingsService.get(db, "oidc_enabled")
    if setting is None or not parse_bool(setting.value, default=False):
        return False
    setting.value = "false"
    setting.updated_at = utc_now()
    await db.flush()
    return True


def _is_oidc(mode: str | None) -> bool:
    """Whether an `auth_mode` value means SSO, read the way the auth reader reads it."""
    return (mode or "").strip().lower() == "oidc"


async def ensure_sso_mode_usable(db: AsyncSession, pending: Mapping[str, str | None]) -> None:
    """Refuse a write that would leave `auth_mode=oidc` without usable SSO.

    Reads the stored four keys and overlays `pending`, the values the caller
    is about to write (None means the row goes away). A missing row counts as
    off or blank. Keys outside `AUTH_KEYS` are ignored. Selects columns, not
    rows, so a `Setting` the session loaded before the lock can't hand back a
    stale value.

    Raises:
        AuthSettingsConflictError: The result is SSO mode without usable SSO.
    """
    rows = await db.execute(
        select(Setting.key, Setting.stored_value).where(Setting.key.in_(AUTH_KEYS))
    )
    values: dict[str, str | None] = {key: value for key, value in rows.all()}
    values.update({key: value for key, value in pending.items() if key in AUTH_KEYS})
    if not _is_oidc(values.get("auth_mode")) or _sso_usable(values):
        return
    if "auth_mode" in pending and _is_oidc(pending["auth_mode"]):
        raise AuthSettingsConflictError(SWITCH_TO_SSO_DETAIL)
    raise AuthSettingsConflictError(SSO_IN_USE_DETAIL)


async def ensure_local_mode_usable(
    db: AsyncSession,
    pending: Mapping[str, str | None],
    *,
    old_mode: str | None = None,
) -> None:
    """Refuse a switch into local sign-in that no admin could sign in to.

    The new mode is the stored `auth_mode` overlaid with `pending`; a missing
    row reads as local, as `get_auth_mode` reads it. `old_mode` is the mode
    before this write. Left out it's the stored one, which is right for a
    caller that hasn't written yet; a restore that already flushed its rows
    passes the mode it started from.

    An instance with no users at all passes: local mode then offers first-admin
    registration.

    Raises:
        AuthSettingsConflictError: The switch would leave nobody able to sign in.
    """
    stored = await db.scalar(select(Setting.stored_value).where(Setting.key == "auth_mode"))
    new_mode = pending["auth_mode"] if "auth_mode" in pending else stored
    before = stored if old_mode is None else old_mode
    if _mode_or_local(new_mode) != "local" or _mode_or_local(before) == "local":
        return
    if not await db.scalar(select(func.count(User.id))):
        return
    password_admin = await db.scalar(
        select(User.id)
        .where(
            User.is_admin.is_(True),
            User.is_active.is_(True),
            User.hashed_password.is_not(None),
        )
        .limit(1)
    )
    if password_admin is None:
        raise AuthSettingsConflictError(LOCAL_MODE_NO_ADMIN_DETAIL)


def _mode_or_local(mode: str | None) -> str:
    """An `auth_mode` value as the auth reader reads it, a missing one as local."""
    return (mode or "local").strip().lower()

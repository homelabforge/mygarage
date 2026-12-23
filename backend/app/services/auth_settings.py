"""The sign-in settings: one lock for every writer, and the SSO-mode rule (S1c-01, D3).

`auth_mode=oidc` with SSO off, or with no issuer URL or client ID, leaves an
instance nobody can sign in to. The UI orders its writes so it never gets
there, but the settings routes, the OIDC PUT and a settings restore can each
write the four keys, so the server refuses any write that would land there.

The rule is a check-then-write across rows two requests can both touch, so
every writer of the four keys takes `lock_auth_settings` first, then reads,
then checks. Without the lock, "turn SSO off" and "switch to SSO" could each
pass the check against the other's old value and both commit.

Family Management's last-admin guard takes the same lock, since its rule reads
these keys and a save's rule reads the admins. Each waits for the other and
reads what it committed.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import Setting
from app.models.user import User
from app.services.auth_sessions import revoke_sso_auth_state
from app.services.settings_service import SettingsService, parse_bool
from app.services.sqlite_lock import sqlite_begin_immediate
from app.services.vehicle_lock import is_lock_contention
from app.utils.datetime_utils import utc_now

logger = logging.getLogger(__name__)

#: The settings that decide whether SSO sign-in can work.
AUTH_KEYS: frozenset[str] = frozenset(
    {"auth_mode", "oidc_enabled", "oidc_issuer_url", "oidc_client_id"}
)

AUTH_LOCK_CONTRACT = (
    "lock_auth_settings must precede every write of a sign-in setting and every "
    "last-admin guard: call it once, after the route's authorization check, and "
    "before any write or settings read"
)

AUTH_LOCK_BUSY_DETAIL = "Another change to sign-in settings or accounts is in progress. Try again."

#: One fixed key for the PG advisory lock, "mgauthst" as bytes. Not a row lock:
#: a missing auth_mode row would have nothing to lock (R9).
AUTH_SETTINGS_LOCK_KEY = int.from_bytes(b"mgauthst", "big")

#: The 2FA policy lock's key, "mg2fapol" as bytes. Not the policy row either: an
#: admin can delete it, and a create has nothing to share until it commits (R2-H1).
TWO_FACTOR_POLICY_LOCK_KEY = int.from_bytes(b"mg2fapol", "big")

# The alias tells these apart from lock_auth_settings' statement in pg_stat_activity.
_POLICY_LOCK = text("SELECT pg_advisory_xact_lock(CAST(:key AS BIGINT)) AS two_factor_policy_lock")
_POLICY_LOCK_SHARED = text(
    "SELECT pg_advisory_xact_lock_shared(CAST(:key AS BIGINT)) AS two_factor_policy_lock"
)

SWITCH_TO_SSO_DETAIL = (
    "Turn on SSO and fill in its issuer URL and client ID before switching sign-in to SSO."
)
LOCAL_MODE_NO_ADMIN_DETAIL = (
    "No active admin account has a password, so nobody could sign in after switching "
    "to local sign-in. In Family Management, add an account with a password, activate "
    "it and make it an admin, then switch."
)
SSO_OFF_NO_ADMIN_DETAIL = (
    "No active admin account has a password, so turning SSO off would leave no admin "
    "able to sign in. In Family Management, add an account with a password, activate "
    "it and make it an admin, then turn SSO off."
)
SSO_IN_USE_DETAIL = (
    "Sign-in is set to SSO. Switch sign-in to local or none before turning SSO off "
    "or clearing its issuer URL or client ID."
)


class AuthSettingsConflictError(Exception):
    """A write that would leave nobody able to sign in.

    That's SSO mode without usable SSO, or, with no active admin who has a
    password, a switch to local mode or SSO taken away in it. `detail` is the
    sentence the user sees.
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


async def lock_two_factor_policy(db: AsyncSession, *, shared: bool = False) -> None:
    """Take the 2FA policy lock for the rest of this transaction.

    A save or restore that can raise the policy takes it exclusive, right after
    `lock_auth_settings`, and holds it to its commit. The password sign-in takes
    it shared before its user row, so a sign-in for an account the policy sweep
    never locked, one created after its user scan, still waits for the new
    policy. PostgreSQL: `pg_advisory_xact_lock`, or `pg_advisory_xact_lock_shared`
    when `shared`, on one fixed key, released at commit or rollback. SQLite:
    nothing; `lock_auth_settings`' `BEGIN IMMEDIATE` and the sign-in's fence
    already order the two there.
    """
    if db.get_bind().dialect.name == "sqlite":
        return
    await db.execute(
        _POLICY_LOCK_SHARED if shared else _POLICY_LOCK, {"key": TWO_FACTOR_POLICY_LOCK_KEY}
    )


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


async def _stored_sign_in_values(db: AsyncSession) -> dict[str, str | None]:
    """The stored four sign-in keys; a key with no row is left out.

    Selects columns, not rows, so a `Setting` the session loaded before the
    lock can't hand back a stale value.
    """
    rows = await db.execute(
        select(Setting.key, Setting.stored_value).where(Setting.key.in_(AUTH_KEYS))
    )
    return {key: value for key, value in rows.all()}


def _with_pending(
    stored: Mapping[str, str | None], pending: Mapping[str, str | None]
) -> dict[str, str | None]:
    """The sign-in keys once `pending` is written (None means the row goes away)."""
    return {**stored, **{key: value for key, value in pending.items() if key in AUTH_KEYS}}


async def ensure_sso_mode_usable(db: AsyncSession, pending: Mapping[str, str | None]) -> None:
    """Refuse a write that would leave `auth_mode=oidc` without usable SSO.

    Reads the stored four keys and overlays `pending`, the values the caller
    is about to write (None means the row goes away). A missing row counts as
    off or blank. Keys outside `AUTH_KEYS` are ignored.

    Raises:
        AuthSettingsConflictError: The result is SSO mode without usable SSO.
    """
    values = _with_pending(await _stored_sign_in_values(db), pending)
    if not _is_oidc(values.get("auth_mode")) or _sso_usable(values):
        return
    if "auth_mode" in pending and _is_oidc(pending["auth_mode"]):
        raise AuthSettingsConflictError(SWITCH_TO_SSO_DETAIL)
    raise AuthSettingsConflictError(SSO_IN_USE_DETAIL)


def password_admin_filter() -> ColumnElement[bool]:
    """An active admin with a password, the only admin who can sign in without SSO."""
    return and_(
        User.is_admin.is_(True),
        User.is_active.is_(True),
        User.hashed_password.is_not(None),
    )


async def ensure_local_mode_usable(
    db: AsyncSession,
    pending: Mapping[str, str | None],
    *,
    old_mode: str | None = None,
    old_sso: Mapping[str, str | None] | None = None,
) -> None:
    """Refuse a write that leaves local sign-in with no admin able to sign in.

    Two writes get there: a switch into local, and taking usable SSO away
    (turning it off, or blanking or deleting its issuer URL or client ID) while
    sign-in is already local, since an admin who only has SSO is then locked out.

    The new state is the stored four keys overlaid with `pending`; a missing
    `auth_mode` row reads as local, as `get_auth_mode` reads it. `old_mode` and
    `old_sso` are the mode and SSO keys before this write. Left out they're the
    stored ones, which is right for a caller that hasn't written yet; a restore
    that already flushed its rows passes what it started from.

    An instance with no users at all passes: local mode then offers first-admin
    registration.

    Raises:
        AuthSettingsConflictError: No active admin has a password. The detail is
            `LOCAL_MODE_NO_ADMIN_DETAIL` for a switch into local, even one that
            also turns SSO off, else `SSO_OFF_NO_ADMIN_DETAIL`.
    """
    stored = await _stored_sign_in_values(db)
    after = _with_pending(stored, pending)
    if _mode_or_local(after.get("auth_mode")) != "local":
        return
    before_mode = stored.get("auth_mode") if old_mode is None else old_mode
    before_sso = stored if old_sso is None else old_sso
    entering = _mode_or_local(before_mode) != "local"
    losing_sso = _sso_usable(before_sso) and not _sso_usable(after)
    if not entering and not losing_sso:
        return
    if not await db.scalar(select(func.count(User.id))):
        return
    # No row locks: the last-admin guard takes the caller's lock too, so it
    # can't take this admin away before the commit. Locking the rows here
    # deadlocked with a two-factor sign-in on PostgreSQL.
    if await db.scalar(select(User.id).where(password_admin_filter()).limit(1)) is None:
        raise AuthSettingsConflictError(
            LOCAL_MODE_NO_ADMIN_DETAIL if entering else SSO_OFF_NO_ADMIN_DETAIL
        )


def _mode_or_local(mode: str | None) -> str:
    """An `auth_mode` value as the auth reader reads it, a missing one as local."""
    return (mode or "local").strip().lower()


async def admins_need_a_password(db: AsyncSession) -> bool:
    """Whether only an admin with a password can sign in right now.

    That's local mode, a missing `auth_mode` row included, with SSO off or
    missing its issuer URL or client ID. Family Management's last-admin guard
    reads it so it never removes the last admin who can get in.
    """
    stored = await _stored_sign_in_values(db)
    return _mode_or_local(stored.get("auth_mode")) == "local" and not _sso_usable(stored)

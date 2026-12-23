"""Authentication service for server-side browser sessions."""

import secrets
from typing import Any, cast

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import ColumnElement, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.auth_session import AuthSession
from app.models.user import User
from app.models.vehicle import Vehicle
from app.models.vehicle_share import VehicleShare
from app.services.auth_sessions import authenticate_session
from app.utils.datetime_utils import utc_now
from app.utils.logging_utils import sanitize_for_log

# Initialize Argon2 password hasher with recommended parameters
# time_cost=2, memory_cost=102400 (100MB), parallelism=8
ph = PasswordHasher(time_cost=2, memory_cost=102400, parallelism=8)

# A login with no password to check (unknown user, SSO-only account) verifies
# against this instead, so it costs the same as a wrong password. Same ph, same params.
_DUMMY_HASH = ph.hash(secrets.token_urlsafe(16))

#: The 403 an admin-only route gives a caller who isn't an admin.
NOT_AN_ADMIN_DETAIL = "User does not have admin privileges"


def _verify_dummy(password: str) -> None:
    """One full-cost Argon2 verify that can't match, so every miss costs the same."""
    try:
        ph.verify(_DUMMY_HASH, password)
    except VerifyMismatchError:
        pass


def _check_password(plain_password: str, hashed_password: str | None) -> bool | None:
    """True or False against a readable Argon2 hash, None when there isn't one.

    None covers an SSO-only account, a pre-Argon2 bcrypt hash (bcrypt hasn't been
    a dependency since at least v2.14.0, so those never worked) and a damaged
    row. It pays the dummy verify before returning, so timing doesn't single those out.
    """
    if not hashed_password or not hashed_password.startswith("$argon2"):
        _verify_dummy(plain_password)
        return None
    try:
        return ph.verify(hashed_password, plain_password)
    except VerifyMismatchError:
        return False
    except VerificationError, ValueError:
        # A damaged value fails to decode (VerificationError) or parse
        # (InvalidHashError, UnicodeEncodeError: both ValueErrors) with no Argon2 work.
        _verify_dummy(plain_password)
        return None


def verify_password(plain_password: str, hashed_password: str | None) -> bool:
    """Whether a password matches a stored Argon2 hash.

    No hash, or one Argon2 can't read, is a plain miss after the same work as
    any other miss.
    """
    return _check_password(plain_password, hashed_password) is True


def hash_password(password: str) -> str:
    """Hash a password using Argon2id.

    Uses Argon2id with recommended parameters:
    - time_cost=2
    - memory_cost=102400 (100MB)
    - parallelism=8

    Note: Argon2 has no password length limitation (unlike bcrypt's 72 bytes).
    """
    return ph.hash(password)


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    """Get the current user from the HttpOnly server-session cookie.

    A session is live only while its stored activity and creation timestamps
    are inside the configured limits. Activity is written at most once per
    touch interval, in its own commit before the route's writes. A session
    revoked between the read and that write is a 401.
    """
    import logging

    logger = logging.getLogger(__name__)

    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
    )

    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        # Every signed-out page load lands here through /auth/me. Routine.
        logger.debug("No credentials provided - %s %s", request.method, request.url.path)
        raise credentials_exception

    resolved = await authenticate_session(db, token)
    if resolved is None:
        logger.debug("Session token is missing, expired, or unknown")
        raise credentials_exception
    user = resolved.user

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    if resolved.touched:
        # One UPDATE on the token hash: a session revoked since the read
        # matches nothing, and on SQLite its id may be someone's next sign-in.
        touch = await db.execute(
            update(AuthSession)
            .where(AuthSession.token_hash == resolved.session.token_hash)
            .values(last_seen_at=utc_now())
        )
        if cast(CursorResult[Any], touch).rowcount == 0:
            # Before the rollback, which expires the loaded session.
            logger.debug("Session %s was revoked before its touch", resolved.session.id)
            await db.rollback()
            raise credentials_exception
        await db.commit()

    request.state.auth_session = resolved.session
    return user


async def get_optional_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Get the current user if credentials are provided, None otherwise.

    This is useful for endpoints that need to be accessible without authentication
    but should still validate credentials if they are provided.
    """
    if not request.cookies.get(settings.session_cookie_name):
        return None

    try:
        return await get_current_user(request, db)
    except HTTPException:
        # Invalid token - return None instead of raising
        return None


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    """Get the current active user."""
    if not current_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )
    return current_user


def restricted_user(user: User | None) -> User | None:
    """The user to scope access by, or None when nothing is restricted.

    Auth off (no user) and an admin both get the whole garage, so both come back
    None. Use it as `if (me := restricted_user(current_user)) is None:` and read
    `me` after that, so pyright knows it's a real user.
    """
    if user is None or user.is_admin:
        return None
    return user


def acts_as_admin(user: User | None) -> bool:
    """Whether this caller gets admin reach: auth off, or an actual admin.

    For checks that never read the user again. When you need `.id` afterwards,
    use `restricted_user` so the narrowing comes along.
    """
    return restricted_user(user) is None


async def get_current_admin_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Get the current admin user.

    Returns None when auth_mode='none' (authentication disabled).
    Returns User when authenticated as admin.
    Raises 401 when auth is enabled but user is not authenticated.
    Raises 403 when authenticated but not admin.
    """
    auth_mode = await get_auth_mode(db)

    # If auth is disabled, return None (allow all access)
    if auth_mode == "none":
        return None

    # Auth is enabled - get current user
    current_user = await get_current_user(request, db)

    # Check admin privileges
    if not acts_as_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=NOT_AN_ADMIN_DETAIL,
        )
    return current_user


def sign_in_required(action: str) -> HTTPException:
    """The 400 for a write that has to record who did it, when auth is off.

    Same shape as `widget_keys_require_auth`: the sentinel sits in
    `detail.detail` so the UI can match on it.
    """
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "detail": "requires_sign_in",
            "message": f"{action} requires auth_mode=local or oidc.",
        },
    )


async def authenticate_user(db: AsyncSession, username: str, password: str) -> User | None:
    """Authenticate a user by username and password.

    Every miss costs one full Argon2 verify, so response time doesn't say which
    accounts exist.
    """
    import logging

    logger = logging.getLogger(__name__)

    result = await db.execute(select(User).where(User.username == username))
    user = result.scalar_one_or_none()

    if not user:
        _verify_dummy(password)
        return None

    # SECURITY: Reject password login for OIDC-only users (no password set)
    if user.hashed_password is None:
        logger.warning(
            "Password login attempted for OIDC-only user: %s", sanitize_for_log(username)
        )
        _verify_dummy(password)
        return None

    checked = _check_password(password, user.hashed_password)
    if checked is None:
        logger.warning(
            "Password hash for %s can't be read as Argon2 (pre-Argon2 or damaged); "
            "an admin has to reset this password",
            sanitize_for_log(username),
        )
    if not checked:
        return None
    return user


# Optional: Allow disabling authentication for development
async def get_current_user_optional(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Get the current user, but return None if no authentication is provided.

    This is useful for endpoints that work differently when authenticated vs not.
    """
    if not request.cookies.get(settings.session_cookie_name):
        return None

    try:
        return await get_current_user(request, db)
    except HTTPException:
        return None


async def get_auth_mode(db: AsyncSession) -> str:
    """Get the current authentication mode from settings."""
    from app.models.settings import Setting

    result = await db.execute(select(Setting).where(Setting.key == "auth_mode"))
    auth_mode_setting = result.scalar_one_or_none()

    if auth_mode_setting and auth_mode_setting.value:
        return auth_mode_setting.value.lower()

    # Default to 'local' if not set
    return "local"


async def optional_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Optional authentication based on auth_mode setting.

    Returns User if authenticated, None if auth_mode='none' or no credentials provided.
    This is useful for endpoints that work differently when authenticated vs not.
    """
    auth_mode = await get_auth_mode(db)

    if auth_mode == "none":
        return None

    # Auth optional - try to get current user, but don't raise if missing
    if not request.cookies.get(settings.session_cookie_name):
        return None

    try:
        return await get_current_user(request, db)
    except HTTPException:
        return None


async def require_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User | None:
    """Require authentication - checks auth_mode setting.

    Returns User if authenticated.
    Returns None if auth_mode='none' (authentication disabled).
    Raises 401 if auth is enabled but user is not authenticated.
    """
    auth_mode = await get_auth_mode(db)

    # If auth is disabled, return None (no user)
    if auth_mode == "none":
        return None

    # Auth is enabled - enforce authentication
    return await get_current_user(request, db)


def visible_vehicles_filter(current_user: User | None) -> ColumnElement[bool] | None:
    """The WHERE that scopes a vehicle query to the vehicles this caller may see.

    `None` means no restriction, and it covers two cases that must stay together:
    `auth_mode='none'`, where there is no identity to scope by, and an admin, who
    sees the whole garage. A caller that treats `None` as "deny" locks the default
    configuration shut; one that forgets the admin half hides the garage from the
    only account that is supposed to see all of it.

    Everyone else sees owned plus shared.

    ★ IT RETURNS A CONDITION RATHER THAN APPLYING ONE, because the four callers do
    not share a query. Each adds its own eager loads and its own archived-vehicle
    rule, and `VehicleService.list_vehicles` applies this same condition twice, to
    a results query and to the COUNT beside it, where a scoped list with an
    unscoped total would leak how many vehicles exist.

    This rule grew byte-identical copies twice before, in search and in the
    notification inbox, and BOTH copies omitted the admin branch: an admin could
    open a vehicle's page but could not find it in search or receive its reminder
    alerts. That is the failure this function exists to make unrepeatable, so
    prefer calling it over restating the condition, even where restating it looks
    shorter.
    """
    if (me := restricted_user(current_user)) is None:
        return None
    shared_vins = (
        select(VehicleShare.vehicle_vin).where(VehicleShare.user_id == me.id).scalar_subquery()
    )
    return or_(Vehicle.user_id == me.id, Vehicle.vin.in_(shared_vins))


def writable_vehicles_filter(current_user: User | None) -> ColumnElement[bool] | None:
    """The WHERE that scopes a vehicle query to the vehicles this caller may write to.

    The write half of `visible_vehicles_filter`, and `None` means the same as
    there: no restriction, for `auth_mode='none'` and for an admin, who can write
    to every vehicle (`get_vehicle_or_403` lets them). Everyone else gets owned
    plus write-shared; a read share drops out.

    Quick Entry's list was the third hand-rolled copy of this rule to lose the
    admin branch: an admin could log against any vehicle from that vehicle's
    page, but Quick Entry hid unowned ones (anything created under
    `auth_mode='none'`) and other users' (#308).
    """
    if (me := restricted_user(current_user)) is None:
        return None
    write_shared_vins = (
        select(VehicleShare.vehicle_vin)
        .where(VehicleShare.user_id == me.id, VehicleShare.permission == "write")
        .scalar_subquery()
    )
    return or_(Vehicle.user_id == me.id, Vehicle.vin.in_(write_shared_vins))


async def accessible_vehicles(db: AsyncSession, current_user: User | None) -> list[Vehicle]:
    """Every non-archived vehicle this caller may see, in one query.

    The access rule is `visible_vehicles_filter`; see it for why the admin and
    auth-disabled cases share a branch.

    Archived vehicles are excluded: both callers surface live alerts and live
    search hits, and an archived vehicle is neither.
    """
    # tripwire: read-only
    query = select(Vehicle).where(Vehicle.archived_at.is_(None))
    scope = visible_vehicles_filter(current_user)
    if scope is not None:
        query = query.where(scope)
    return list((await db.execute(query)).scalars().all())


async def get_vehicle_or_403(
    vin: str,
    current_user: User | None,
    db: AsyncSession,
    require_write: bool = False,
) -> Vehicle:
    """Get vehicle if user has access (owner, admin, or shared), else raise 403.

    Args:
        vin: Vehicle VIN
        current_user: Current authenticated user (None if auth_mode='none')
        db: Database session
        require_write: If True, requires write permission for shared vehicles

    Returns:
        Vehicle object if user has access

    Raises:
        HTTPException 404: Vehicle not found
        HTTPException 403: User does not have access to this vehicle
    """
    result = await db.execute(select(Vehicle).where(Vehicle.vin == vin))
    vehicle = result.scalar_one_or_none()

    if not vehicle:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    # Auth off or an admin: every vehicle.
    if (me := restricted_user(current_user)) is None:
        return vehicle

    # Check if vehicle belongs to user (owner has full access)
    if hasattr(vehicle, "user_id") and vehicle.user_id == me.id:
        return vehicle

    # Check if user has share access
    share_result = await db.execute(
        select(VehicleShare).where(
            VehicleShare.vehicle_vin == vin,
            VehicleShare.user_id == me.id,
        )
    )
    share = share_result.scalar_one_or_none()

    if share:
        # User has share access
        if require_write and share.permission != "write":
            raise HTTPException(
                status_code=403,
                detail="Write permission required for this action",
            )
        return vehicle

    raise HTTPException(status_code=403, detail="Not authorized to access this vehicle")


async def get_vehicle_for_owner_or_403(
    vin: str,
    current_user: User | None,
    db: AsyncSession,
) -> Vehicle:
    """Fetch a vehicle and require OWNER access (owner or admin), ignoring shares.

    This is the OWNER-level counterpart to :func:`get_vehicle_or_403`. Use it for
    vehicle core operations (identity metadata, archive/unarchive/visibility,
    delete, transfer) where even a write-share must NOT pass -- see the
    authorization rubric in the v2.28.0 hardening plan (D-2, D-3, D-8).

    Args:
        vin: Vehicle VIN
        current_user: Current authenticated user (None if auth_mode='none')
        db: Database session

    Returns:
        Vehicle object if the user owns it (or is admin, or auth is disabled)

    Raises:
        HTTPException 404: Vehicle not found
        HTTPException 403: User is not the owner
    """
    result = await db.execute(select(Vehicle).where(Vehicle.vin == vin))
    vehicle = result.scalar_one_or_none()

    if not vehicle:
        raise HTTPException(status_code=404, detail="Vehicle not found")

    check_vehicle_ownership(vehicle, current_user)
    return vehicle


def check_vehicle_ownership(vehicle: Vehicle, current_user: User | None) -> None:
    """Check if user owns vehicle or is admin, else raise 403.

    Args:
        vehicle: Vehicle object
        current_user: Current authenticated user (None if auth_mode='none')

    Raises:
        HTTPException 403: User does not have access to this vehicle
    """
    # Auth off or an admin: every vehicle.
    if (me := restricted_user(current_user)) is None:
        return

    # Check if vehicle belongs to user
    if not hasattr(vehicle, "user_id") or vehicle.user_id != me.id:
        raise HTTPException(status_code=403, detail="Not authorized to access this vehicle")

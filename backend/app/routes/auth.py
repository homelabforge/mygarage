"""Authentication routes."""

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.constants.oidc import SSO_RELINK_WINDOW_MINUTES
from app.database import get_db, refresh_if_expired
from app.exceptions import SignedOutError
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.settings import Setting
from app.models.user import User
from app.schemas.user import (
    AdminPasswordReset,
    AdminUserCreate,
    AdminUserUpdate,
    HasUsersResponse,
    LoginAuthenticated,
    LoginChallenge,
    LoginRequest,
    LoginResponse,
    LoginTwoFactorRequest,
    RecoveryCodesResponse,
    RevokedSessionsResponse,
    TwoFactorCodeRequest,
    TwoFactorCredentialRequest,
    TwoFactorSetupRequest,
    TwoFactorSetupResponse,
    TwoFactorStatusResponse,
    UnitPreferenceUpdate,
    UserCreate,
    UserPasswordUpdate,
    UserResponse,
    UserSelfUpdate,
)
from app.services.audit_logger import AuditLogger
from app.services.auth import (
    NOT_AN_ADMIN_DETAIL,
    acts_as_admin,
    authenticate_user,
    get_current_admin_user,
    get_current_user,
    hash_password,
    optional_auth,
    require_auth,
    verify_password,
)
from app.services.auth_sessions import (
    consume_auth_challenge,
    create_auth_challenge,
    issue_authenticated_session,
    purge_expired_auth_state,
    record_challenge_failure,
    resolve_auth_challenge,
    revoke_auth_session,
    revoke_auth_sessions_for_user,
    session_absolute_expiry,
)
from app.services.auth_settings import (
    admins_need_a_password,
    lock_auth_settings,
    lock_two_factor_policy,
    password_admin_filter,
)
from app.services.hashed_tokens import issue_csrf_token
from app.services.settings_service import parse_bool
from app.services.two_factor import (
    FactorMethod,
    InvalidTwoFactorCode,
    TwoFactorAlreadyEnabled,
    TwoFactorError,
    TwoFactorLocked,
    TwoFactorUnavailable,
    begin_enrollment,
    confirm_enrollment,
    delete_two_factor,
    factor_lock,
    fresh_two_factor_record,
    get_two_factor_policy,
    get_two_factor_record,
    is_two_factor_enabled,
    lockout_error,
    policy_requires_two_factor,
    regenerate_recovery_codes,
    register_step_up_failure,
    remaining_recovery_codes,
    verify_second_factor,
)
from app.services.user_emails import email_holders
from app.services.user_lock import (
    lock_user_row,
    reread_actor,
    share_user_rows,
    take_sqlite_write_lock,
)
from app.utils.auth_cookies import (
    clear_login_challenge_cookie,
    clear_session_cookie,
    read_login_challenge_cookie,
    set_login_challenge_cookie,
    set_session_cookie,
)
from app.utils.datetime_utils import utc_now
from app.utils.emails import normalize_email
from app.utils.logging_utils import sanitize_for_log
from app.utils.unit_resolution import new_user_unit_kwargs

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

# Initialize rate limiter for auth endpoints
limiter = Limiter(key_func=get_remote_address)

_LAST_ADMIN_UPDATE = "Cannot disable or demote the last active admin"
_LAST_ADMIN_DELETE = "Cannot delete the last active admin"
_LAST_PASSWORD_ADMIN_UPDATE = (
    "Cannot disable or demote the last active admin with a password while SSO is off "
    "or not set up: no other admin could sign in"
)
_LAST_PASSWORD_ADMIN_DELETE = (
    "Cannot delete the last active admin with a password while SSO is off or not set up: "
    "no other admin could sign in"
)

#: The 401's code when a step-up miss locked the factor and signed this browser
#: out, and the audit row's reason for that sign-out. The login page says why from it.
STEP_UP_LOCKOUT_CODE = "step_up_lockout"


def _login_error(detail: str, status_code: int = status.HTTP_401_UNAUTHORIZED) -> HTTPException:
    return HTTPException(status_code=status_code, detail=str(detail))


def _with_response_headers(exc: HTTPException, response: Response) -> HTTPException:
    """Keep the cookie deletion and no-store headers on an error response."""
    for header in ("cache-control", "set-cookie"):
        value = response.headers.get(header)
        if value:
            exc.headers = {**(exc.headers or {}), header: value}
    return exc


def _factor_error(
    exc: TwoFactorError,
    *,
    invalid_code_status: int = status.HTTP_401_UNAUTHORIZED,
) -> HTTPException:
    """Turn a factor refusal into the API's answer without exposing secrets.

    ``invalid_code_status`` is 400 on routes the caller already signed in to:
    the frontend treats every 401 as an expired session. The sign-in steps keep
    401 for a wrong code.
    """
    if isinstance(exc, InvalidTwoFactorCode):
        return _login_error("Invalid authentication code", invalid_code_status)
    if isinstance(exc, TwoFactorLocked):
        return lockout_error(exc)
    if isinstance(exc, TwoFactorUnavailable):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Two-factor verification is temporarily unavailable. "
                "Use a recovery code or contact an administrator."
            ),
        )
    if isinstance(exc, TwoFactorAlreadyEnabled):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Two-factor authentication is already enabled",
        )
    return _login_error("Two-factor authentication is not enabled", status.HTTP_400_BAD_REQUEST)


def _credentials_error() -> HTTPException:
    """The 401 `get_current_user` answers for an account or session that's gone."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
    )


def _current_auth_session(request: Request):
    """The live session the auth dependency resolved for this request."""
    session = getattr(request.state, "auth_session", None)
    if session is None:
        raise _login_error("Sign in again")
    return session


async def _audit(
    db: AsyncSession,
    request: Request,
    user: User | None,
    action: str,
    *,
    details: dict[str, object] | None = None,
    resource_type: str | None = None,
    resource_id: str | None = None,
) -> None:
    """Record a completed security action without turning a lost audit into a 500."""
    try:
        await AuditLogger.log_event(
            db,
            action=action,
            user=user,
            resource_type=resource_type
            if resource_type is not None
            else ("user" if user is not None else None),
            resource_id=resource_id
            if resource_id is not None
            else (str(user.id) if user is not None else None),
            details=details,
            request=request,
        )
    except Exception:  # noqa: BLE001 - the security change already committed
        logger.exception("Could not record security audit event %s", action)


def _no_store(response: Response) -> None:
    """Keep credentials, TOTP secrets, and recovery codes out of URL caches."""
    response.headers["Cache-Control"] = "no-store"


def _is_new_email(submitted: str, stored: str) -> bool:
    """Tell whether a submitted email really differs from the stored one.

    The submitted one already came through EmailStr, so only the stored one
    needs normalizing. That way a stored "...@EXAMPLE.com" isn't a change when
    the save sends back "...@example.com".
    """
    return submitted != normalize_email(stored)


def _no_local_password_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="This account signs in through SSO and has no local password",
    )


def _wrong_password_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Current password is incorrect",
    )


def _lockout_sign_out_error(request: Request, lock: TwoFactorLocked) -> SignedOutError:
    """The 401 for the step-up miss that locked the factor and signed this browser out.

    A 429 left the page looking signed in until its next click. The session is
    gone, so 401 is the truth, and it sends the page to sign in now with the code
    saying why. It keeps the lock's sentence and Retry-After, and drops the cookie.
    """
    locked = lockout_error(lock)
    cleared = Response()
    clear_session_cookie(cleared, request)
    return SignedOutError(
        str(locked.detail),
        STEP_UP_LOCKOUT_CODE,
        {**(locked.headers or {}), "set-cookie": cleared.headers["set-cookie"]},
    )


def _check_local_password(user: User, password: str | None) -> None:
    """Require the account's current password for an account-security change."""
    if user.hashed_password is None:
        raise _no_local_password_error()
    if not password or not verify_password(password, user.hashed_password):
        raise _wrong_password_error()


async def _check_step_up_password(
    db: AsyncSession, request: Request, user: User, password: str | None
) -> None:
    """Check a step-up password, counting a miss against a confirmed factor's lockout.

    Without a factor it's the plain password check. With one, the lock is read
    first, and a locked factor answers 429 without looking at the password. A
    missing password is a plain 400 and isn't counted. A wrong one is counted,
    and a miss that leaves the factor locked signs out the session that made it,
    in the same commit as the count, and answers 401 so the page goes to sign in
    straight away. It commits the session on a miss, so call it before the route
    writes anything. Call it after `_lock_signed_in_user`, too: the first lock read
    only stands because the caller holds the user's row.
    """
    if user.hashed_password is None:
        raise _no_local_password_error()
    record = await fresh_two_factor_record(db, user.id)
    if record is None or not is_two_factor_enabled(record):
        _check_local_password(user, password)
        return
    if (lock := factor_lock(record, utc_now())) is not None:
        # Already locked: don't even look at the password, so nothing is learned or counted.
        raise _factor_error(lock)
    if not password:
        # Nothing was guessed, so there's nothing to count.
        raise _wrong_password_error()
    if verify_password(password, user.hashed_password):
        # Every miss that could arm the lock takes this account's row first, and
        # the route holds it, so the first read still stands.
        return
    await register_step_up_failure(db, record)
    # Read the lock in the count's own transaction, so the count, the lock it may
    # arm and the sign-out land in one commit or not at all. A reset reads as None.
    lock = factor_lock(await fresh_two_factor_record(db, user.id), utc_now())
    session = getattr(request.state, "auth_session", None)
    if lock is not None and session is not None:
        # Otherwise a stolen session could keep re-arming the lock on the owner.
        await revoke_auth_session(db, session.token_hash)
    # The count has to survive the request's rollback.
    await db.commit()
    if lock is None:
        raise _wrong_password_error()
    if session is None:
        raise _factor_error(lock)
    await _audit(db, request, user, "session_revoked", details={"reason": STEP_UP_LOCKOUT_CODE})
    raise _lockout_sign_out_error(request, lock)


async def _action_factor_error(db: AsyncSession, user: User, exc: TwoFactorError) -> HTTPException:
    """Keep a signed-in action's code miss counted, and build its answer.

    The miss that arms the lock answers with it, as on the sign-in code step.
    A wrong code is still a 400, so it doesn't sign the browser out.
    """
    if isinstance(exc, InvalidTwoFactorCode):
        # The failure counter must survive the request's rollback.
        await db.commit()
        if (lock := factor_lock(await fresh_two_factor_record(db, user.id), utc_now())) is not None:
            exc = lock
    return _factor_error(exc, invalid_code_status=status.HTTP_400_BAD_REQUEST)


async def _verify_action_factor(db: AsyncSession, user: User, code: str | None) -> FactorMethod:
    """Verify a factor for an already signed-in account-security action."""
    if not code:
        raise _login_error(
            "A current two-factor code is required",
            status.HTTP_400_BAD_REQUEST,
        )
    try:
        return await verify_second_factor(db, user, code)
    except TwoFactorError as exc:
        raise await _action_factor_error(db, user, exc) from exc


async def _finish_login(
    db: AsyncSession,
    request: Request,
    response: Response,
    user: User,
    *,
    auth_method: str,
    two_factor_verified: bool,
    recovery_codes: list[str] | None = None,
) -> LoginAuthenticated:
    """Persist a completed sign-in and hand the browser its session cookie."""
    _no_store(response)
    user.last_login = utc_now()
    issued = await issue_authenticated_session(
        db,
        user,
        auth_method=auth_method,
        two_factor_verified=two_factor_verified,
    )
    await db.commit()
    set_session_cookie(response, request, issued.token)
    clear_login_challenge_cookie(response, request)
    logger.info("User logged in: %s", sanitize_for_log(user.username))
    return LoginAuthenticated(
        user=UserResponse.model_validate(user, from_attributes=True),
        csrf_token=issued.csrf_token,
        recovery_codes=recovery_codes,
    )


async def _resolve_login_challenge(
    db: AsyncSession,
    request: Request,
    response: Response,
    purpose: str,
):
    """The pending login for this cookie with its user's row locked, or a refusal.

    A refusal clears the cookie.
    """
    token = read_login_challenge_cookie(request)
    if not token:
        raise _with_response_headers(_login_error("Sign in again"), response)
    challenge = await resolve_auth_challenge(db, token, purpose)
    if challenge is None:
        clear_login_challenge_cookie(response, request)
        raise _with_response_headers(_login_error("Sign in again"), response)
    # The row before this step writes anything, so it waits for an admin change
    # instead of crossing it. One that matters revokes the challenge, so read it again.
    await take_sqlite_write_lock(db)
    user = await lock_user_row(db, challenge.user_id)
    if user is not None:
        challenge = await resolve_auth_challenge(db, token, purpose)
    if user is None or challenge is None:
        clear_login_challenge_cookie(response, request)
        raise _with_response_headers(_login_error("Sign in again"), response)
    if not user.is_active:
        clear_login_challenge_cookie(response, request)
        raise _with_response_headers(
            HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User account is inactive"),
            response,
        )
    return challenge, user


async def _record_challenge_failure(
    db: AsyncSession,
    request: Request,
    response: Response,
    challenge: AuthChallenge,
    exc: TwoFactorError,
) -> HTTPException:
    """Persist failure state and build the error raised to the caller.

    The miss that arms a confirmed factor's lock answers with the lock, the way
    a step-up does, so the fifth wrong code says how long to wait. A miss that
    uses up the challenge otherwise says to sign in again.
    """
    if isinstance(exc, InvalidTwoFactorCode):
        used_up = await record_challenge_failure(db, challenge.id) >= 5
        if used_up:
            await consume_auth_challenge(db, challenge.id)
            clear_login_challenge_cookie(response, request)
        # Read the lock in the count's own transaction. Only a confirmed factor's
        # lock is worth waiting out: signing in again restarts a pending one's
        # enrollment with its count cleared.
        lock = factor_lock(await fresh_two_factor_record(db, challenge.user_id), utc_now())
        # Factor counters and the challenge counter must outlive this failed
        # request (get_db rolls back on an exception).
        await db.commit()
        if lock is not None:
            exc = lock
        elif used_up:
            return _with_response_headers(_login_error("Sign in again"), response)
    return _with_response_headers(_factor_error(exc), response)


async def _required_login_step(db: AsyncSession, user: User) -> str | None:
    """What the password step must ask for before a session can exist."""
    record = await get_two_factor_record(db, user.id)
    if is_two_factor_enabled(record):
        return "totp_required"
    if policy_requires_two_factor(user, await get_two_factor_policy(db)):
        return "enrollment_required"
    return None


class _AdminCounts(NamedTuple):
    """What the guard's locked pre-read found."""

    active: int
    with_password: int


async def _locked_admin_counts(db: AsyncSession) -> _AdminCounts:
    """Count the active admins and those with a password, under the sign-in settings lock.

    The last-admin guard's one pre-read, for both halves. The route took
    `lock_auth_settings` first, so no other guard or sign-in settings save
    lands until it commits. No row locks: on PostgreSQL they made every
    admin's sign-in wait out the guard, and could deadlock with one.
    """
    result = await db.execute(
        select(User.id, password_admin_filter()).where(
            User.is_admin.is_(True), User.is_active.is_(True)
        )
    )
    rows = result.all()
    return _AdminCounts(
        active=len(rows), with_password=sum(1 for _, has_password in rows if has_password)
    )


async def _active_admin_count(db: AsyncSession) -> int:
    """Count the active admins with a plain count.

    The last-admin guard's re-count, run after its write is flushed. It's a
    separate function from the pre-read on purpose: tests patch the pre-read
    to a stale value and need this one to still see the truth.
    """
    result = await db.execute(
        select(func.count(User.id)).where(User.is_admin.is_(True), User.is_active.is_(True))
    )
    return result.scalar_one()


async def _password_admin_count(db: AsyncSession) -> int:
    """Count the active admins with a password with a plain count, for the re-count."""
    result = await db.execute(select(func.count(User.id)).where(password_admin_filter()))
    return result.scalar_one()


async def _password_guard_pre_read(
    db: AsyncSession, target: User, password_admins: int, detail: str
) -> None:
    """The password half's refusal, judged on the locked pre-read.

    In local mode with SSO off or not set up an SSO-only admin can't sign in,
    so the last active admin with a password has to stay. `password_admins` is
    counted in every mode for the re-count, the backstop for a settings writer
    that skips the guard's lock and turns SSO off before the flush.
    """
    if (
        await admins_need_a_password(db)
        and target.is_admin
        and target.is_active
        and target.hashed_password is not None
        and password_admins <= 1
    ):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


async def _password_guard_recount(db: AsyncSession, password_admins: int, detail: str) -> None:
    """The password half's re-count, once the write is flushed.

    It reads the sign-in settings again too. Every writer of those takes the
    guard's lock, so this is a backstop for one that doesn't. No password admin
    at the pre-read is the recovery path, left alone as the plain guard leaves
    it; that count was read under the lock, so no save can turn SSO off behind it.
    """
    if password_admins < 1:
        return
    await db.flush()
    if await admins_need_a_password(db) and await _password_admin_count(db) == 0:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


async def _locked_target(db: AsyncSession, user_id: int) -> User:
    """Re-read the guard's target after the pre-read, row-locked on PostgreSQL.

    The route's first read can be stale: a disabled admin might have been
    enabled since. PostgreSQL holds this row lock to commit, so the flags can't
    move again and a vehicle transfer to a user being deleted waits. SQLite's
    write lock is already held, so nothing moves there either.
    """
    result = await db.execute(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


async def _reread_admin(
    db: AsyncSession, actor: User | None, *, expected_created_at: datetime | None = None
) -> User | None:
    """The acting admin, re-read after the route's last wait, and still an active admin.

    The dependency checked them before the wait, and another admin can demote or
    disable them while it lasts. With auth off there's nobody to check. A route
    whose target can be the actor passes `expected_created_at`, as `reread_actor` takes it.

    Raises:
        HTTPException: 401 if they're gone, 403 if they're disabled or no longer an admin.
    """
    fresh = await reread_actor(db, actor, expected_created_at=expected_created_at)
    if not acts_as_admin(fresh):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=NOT_AN_ADMIN_DETAIL)
    return fresh


async def _lock_target_and_actor[T](
    db: AsyncSession, user_id: int, actor: User | None, lock_target: Callable[[], Awaitable[T]]
) -> T:
    """Take the target's row lock and key-share the acting admin's, in id order.

    `_reread_admin` needs the actor's row held, so a guard demoting them either
    landed already or waits for this. On a self-edit the target lock is that
    hold. SQLite's write lock already covers both, and the share runs nothing there.
    """
    other = actor.id if actor is not None and actor.id != user_id else None
    if other is not None and other < user_id:
        await share_user_rows(db, [other])
    target = await lock_target()
    if other is not None and other > user_id:
        await share_user_rows(db, [other])
    return target


async def _lock_user_for_save(
    db: AsyncSession, user_id: int, new_email: str | None, stored_email: str
) -> User | None:
    """`lock_user_row`, taken `FOR UPDATE` when the save changes the email.

    Judged on the read before the lock, then again on the locked row: if the
    address moved in between, the save is a change after all, so it locks the
    row again, still ahead of every auth row.
    """
    changing = new_email is not None and _is_new_email(new_email, stored_email)
    locked = await lock_user_row(db, user_id, key_update=changing)
    if (
        locked is not None
        and not changing
        and new_email is not None
        and _is_new_email(new_email, locked.email)
    ):
        locked = await lock_user_row(db, user_id, key_update=True)
    return locked


async def _lock_signed_in_user(
    db: AsyncSession, request: Request, user: User, *, new_email: str | None = None
) -> User:
    """Lock the signed-in user's row, then this request's own session, and return the row fresh.

    The first thing a self-service security change does. On SQLite it takes the
    write lock first, so the re-reads hold until the commit. The refusals come
    in `get_current_user`'s order, so a disabled account whose sessions went
    with it gets the 401. `new_email` is the address an email change sends.

    Raises:
        HTTPException: 401 when the account or this session is gone, 403 when
            the account has been turned off.
    """
    # The row before any auth row, so this waits for an admin change instead of
    # crossing it. Holding the session keeps it here to the commit, and the
    # step-up reads the factor under both.
    await take_sqlite_write_lock(db)
    locked = await _lock_user_for_save(db, user.id, new_email, user.email)
    if locked is None:
        raise _credentials_error()
    session = _current_auth_session(request)
    # The token hash, not the id: on SQLite a deleted session's id can go to the next one.
    held = await db.execute(
        select(AuthSession.id)
        .where(AuthSession.token_hash == session.token_hash)
        .with_for_update(key_share=True)
    )
    if held.scalar_one_or_none() is None:
        raise _credentials_error()
    if not locked.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="User account is inactive"
        )
    return locked


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_auth)
async def register(
    request: Request,
    user_data: UserCreate,
    db: AsyncSession = Depends(get_db),
):
    """Register a new user.

    First user is automatically an admin and activated.
    Registration is disabled after the first user is created for security.
    Subsequent users must be created by an admin via the admin user management endpoints.
    """
    # Check if any users exist
    result = await db.execute(select(func.count(User.id)))
    user_count = result.scalar_one()
    is_first_user = user_count == 0

    # Block registration after first user for security
    if not is_first_user:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Registration is disabled. Please contact an administrator to create an account.",
        )

    # Check if username already exists
    result = await db.execute(select(User).where(User.username == user_data.username))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already registered",
        )

    # Check if email already exists
    result = await db.execute(select(User).where(User.email == user_data.email))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Create first user as admin
    hashed_password = hash_password(user_data.password)
    unit_kwargs = await new_user_unit_kwargs(db)
    new_user = User(
        username=user_data.username,
        email=user_data.email,
        full_name=user_data.full_name,
        hashed_password=hashed_password,
        is_active=True,  # First user is auto-activated
        is_admin=True,  # First user is admin
        **unit_kwargs,
    )

    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    logger.info("First admin user registered: %s", sanitize_for_log(new_user.username))

    return new_user


@router.post("/login", response_model=LoginResponse)
@limiter.limit(settings.rate_limit_auth)
async def login(
    request: Request,
    response: Response,
    login_data: LoginRequest,
    db: AsyncSession = Depends(get_db),
):
    """Authenticate a password and start its session or second step."""
    _no_store(response)
    user = await authenticate_user(db, login_data.username, login_data.password)

    if not user:
        raise _with_response_headers(
            HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
            ),
            response,
        )

    if not user.is_active:
        raise _with_response_headers(
            HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is inactive",
            ),
            response,
        )

    # A sign-in for an account the policy sweep never locked waits here for the
    # new policy, whether or not the policy row exists.
    await lock_two_factor_policy(db, shared=True)
    # The row's locked after Argon2, not before, so a stranger typing a username
    # can't hold an account's row through a hash.
    verified_hash = user.hashed_password
    await take_sqlite_write_lock(db)
    locked = await lock_user_row(db, user.id)
    # A reset while this waited means the password Argon2 passed isn't the account's now.
    if locked is None or locked.hashed_password != verified_hash:
        raise _with_response_headers(_login_error("Incorrect username or password"), response)
    if not locked.is_active:
        raise _with_response_headers(
            _login_error("User account is inactive", status.HTTP_403_FORBIDDEN), response
        )
    user = locked

    # Opportunistic hygiene: expired rows are rejected on lookup anyway, but a
    # login is a cheap place to keep the table from growing without a cron.
    await purge_expired_auth_state(db)
    required = await _required_login_step(db, user)
    if required is not None:
        purpose = "totp" if required == "totp_required" else "enroll"
        challenge = await create_auth_challenge(db, user, purpose)
        await db.commit()
        set_login_challenge_cookie(response, request, challenge.token)
        return LoginChallenge(
            status="totp_required" if required == "totp_required" else "enrollment_required"
        )

    return await _finish_login(
        db,
        request,
        response,
        user,
        auth_method="local",
        two_factor_verified=False,
    )


@router.post("/login/2fa", response_model=LoginAuthenticated)
# Its own limit, above the lock: at the auth limit, a sign-in a moment earlier
# used one of the five, and the per-client 429 beat the fifth miss to the lock.
@limiter.limit(settings.rate_limit_login_code)
async def complete_two_factor_login(
    request: Request,
    response: Response,
    payload: LoginTwoFactorRequest,
    db: AsyncSession = Depends(get_db),
):
    """Complete a password sign-in with a TOTP or recovery code."""
    _no_store(response)
    challenge, user = await _resolve_login_challenge(db, request, response, "totp")
    try:
        method = await verify_second_factor(db, user, payload.code)
    except TwoFactorError as exc:
        raise await _record_challenge_failure(db, request, response, challenge, exc) from exc

    if not await consume_auth_challenge(db, challenge.id):
        await db.commit()
        raise _login_error("Sign in again")
    result = await _finish_login(
        db,
        request,
        response,
        user,
        auth_method="local",
        two_factor_verified=True,
    )
    if method == "recovery":
        await _audit(
            db,
            request,
            user,
            "two_factor_recovery_code_used",
            details={"username": user.username, "during": "login"},
        )
    return result


@router.post("/login/enroll", response_model=TwoFactorSetupResponse)
@limiter.limit(settings.rate_limit_auth)
async def begin_required_enrollment(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    """Return the pending secret for a sign-in that policy requires to enroll."""
    _no_store(response)
    _, user = await _resolve_login_challenge(db, request, response, "enroll")
    try:
        started = await begin_enrollment(db, user)
    except TwoFactorError as exc:
        raise _factor_error(exc) from exc
    await db.commit()
    return TwoFactorSetupResponse(
        secret=started.secret,
        otpauth_uri=started.otpauth_uri,
    )


@router.post("/login/enroll/confirm", response_model=LoginAuthenticated)
@limiter.limit(settings.rate_limit_auth)
async def confirm_required_enrollment(
    request: Request,
    response: Response,
    payload: TwoFactorCodeRequest,
    db: AsyncSession = Depends(get_db),
):
    """Confirm policy-required enrollment and finish the sign-in."""
    _no_store(response)
    challenge, user = await _resolve_login_challenge(db, request, response, "enroll")
    try:
        recovery_codes = await confirm_enrollment(db, user, payload.code)
    except TwoFactorError as exc:
        raise await _record_challenge_failure(db, request, response, challenge, exc) from exc

    if not await consume_auth_challenge(db, challenge.id):
        await db.commit()
        raise _login_error("Sign in again")
    # Enrolling a factor is a credential change: nothing that was signed in
    # before it keeps a session, including any other browser of this login.
    revoked_sessions = await revoke_auth_sessions_for_user(db, user.id)
    result = await _finish_login(
        db,
        request,
        response,
        user,
        auth_method="local",
        two_factor_verified=True,
        recovery_codes=recovery_codes,
    )
    await _audit(
        db,
        request,
        user,
        "two_factor_enabled",
        details={
            "username": user.username,
            "during": "login",
            "other_sessions_revoked": revoked_sessions,
        },
    )
    return result


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Logout the current browser session and clear its cookie."""
    session = getattr(request.state, "auth_session", None)
    # The row first, as every writer of this user's auth rows takes it. A
    # session that's gone by then is a miss, and logout still answers 200.
    await lock_user_row(db, current_user.id)
    if session is not None:
        await revoke_auth_session(db, session.token_hash)
    await db.commit()
    clear_session_cookie(response, request)
    clear_login_challenge_cookie(response, request)
    await _audit(
        db,
        request,
        current_user,
        "session_revoked",
        details={"reason": "logout"},
    )
    logger.info("User logged out: %s", sanitize_for_log(current_user.username))
    return {"message": "Successfully logged out"}


@router.get("/users/count", response_model=HasUsersResponse)
async def get_has_users(
    db: AsyncSession = Depends(get_db),
) -> HasUsersResponse:
    """Say whether anyone has registered yet.

    Public on purpose, since the Register page asks before anyone can log in.
    It's a yes or no, so strangers don't get the head count.
    """
    result = await db.execute(select(exists(select(User.id))))
    return HasUsersResponse(has_users=result.scalar_one())


@router.get("/relationship-presets")
async def get_relationship_presets():
    """Get list of available relationship presets for user management.

    Returns a list of relationship types that can be assigned to users
    to indicate their relationship to the admin/account owner.

    Available presets:
    - spouse: Spouse/Partner
    - child: Child
    - parent: Parent
    - sibling: Sibling
    - grandparent: Grandparent
    - grandchild: Grandchild
    - in_law: In-Law
    - friend: Friend
    - other: Other (allows custom text)
    """
    from app.schemas.user import RELATIONSHIP_PRESETS

    return {"presets": RELATIONSHIP_PRESETS}


@router.get("/csrf-token")
async def refresh_csrf_token(
    request: Request,
    response: Response,
    current_user: User | None = Depends(optional_auth),
    db: AsyncSession = Depends(get_db),
):
    """Get a fresh CSRF token for the current session.

    This allows recovery when sessionStorage loses the token
    without requiring full re-authentication. When auth is enabled,
    requires a live session cookie. When auth_mode='none', returns null.
    """
    # When auth_mode='none' or no credentials provided
    if not current_user:
        return {"csrf_token": None}
    _no_store(response)

    session = getattr(request.state, "auth_session", None)
    if session is None:
        return {"csrf_token": None}
    try:
        current_user = await _lock_signed_in_user(db, request, current_user)
    except HTTPException:
        # Signed out or turned off since the session was read. A normal return
        # would leave the fence's transaction open, so end it here.
        await db.rollback()
        return {"csrf_token": None}
    csrf_token_value = await issue_csrf_token(
        db,
        current_user.id,
        session.id,
        session_absolute_expiry(session),
    )
    await db.commit()

    logger.info("CSRF token refreshed for user: %s", sanitize_for_log(current_user.username))

    return {"csrf_token": csrf_token_value}


@router.get("/2fa", response_model=TwoFactorStatusResponse)
async def get_two_factor_status(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TwoFactorStatusResponse:
    """Whether this account has 2FA, whether policy requires it, and code count."""
    record = await get_two_factor_record(db, current_user.id)
    policy = await get_two_factor_policy(db)
    enabled = is_two_factor_enabled(record)
    remaining = await remaining_recovery_codes(db, current_user.id) if enabled else 0
    return TwoFactorStatusResponse(
        available=current_user.hashed_password is not None,
        enabled=enabled,
        required=policy_requires_two_factor(current_user, policy),
        recovery_codes_remaining=remaining,
    )


@router.post("/2fa/setup", response_model=TwoFactorSetupResponse)
@limiter.limit(settings.rate_limit_auth)
async def setup_two_factor(
    request: Request,
    response: Response,
    payload: TwoFactorSetupRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> TwoFactorSetupResponse:
    """Start an authenticator-app enrollment after re-entering the password."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    _no_store(response)
    # A confirmed factor gets its 409 before the password is looked at, or
    # setup becomes a free password oracle for whoever holds the session.
    if is_two_factor_enabled(await fresh_two_factor_record(db, current_user.id)):
        raise _factor_error(TwoFactorAlreadyEnabled())
    _check_local_password(current_user, payload.current_password)
    try:
        started = await begin_enrollment(db, current_user)
    except TwoFactorError as exc:
        raise _factor_error(exc) from exc
    await db.commit()
    return TwoFactorSetupResponse(secret=started.secret, otpauth_uri=started.otpauth_uri)


@router.post("/2fa/setup/confirm", response_model=RecoveryCodesResponse)
@limiter.limit(settings.rate_limit_auth)
async def confirm_two_factor(
    request: Request,
    response: Response,
    payload: TwoFactorCodeRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RecoveryCodesResponse:
    """Confirm enrollment, revoke other sessions, and show recovery codes once."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    _no_store(response)
    try:
        codes = await confirm_enrollment(db, current_user, payload.code)
    except TwoFactorError as exc:
        if isinstance(exc, InvalidTwoFactorCode):
            await db.commit()
        raise _factor_error(exc, invalid_code_status=status.HTTP_400_BAD_REQUEST) from exc

    session = _current_auth_session(request)
    session.two_factor_verified = True
    other_revoked = await revoke_auth_sessions_for_user(
        db,
        current_user.id,
        except_session_id=session.id,
    )
    await db.commit()
    await _audit(
        db,
        request,
        current_user,
        "two_factor_enabled",
        details={
            "username": current_user.username,
            "during": "settings",
            "other_sessions_revoked": other_revoked,
        },
    )
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/2fa/disable", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(settings.rate_limit_auth)
async def disable_two_factor(
    request: Request,
    response: Response,
    payload: TwoFactorCredentialRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Remove the factor after password and current-code verification."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    _no_store(response)
    await _check_step_up_password(db, request, current_user, payload.current_password)
    if policy_requires_two_factor(current_user, await get_two_factor_policy(db)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Two-factor authentication is required by the administrator",
        )
    try:
        method = await verify_second_factor(db, current_user, payload.code)
        await delete_two_factor(db, current_user.id)
    except TwoFactorError as exc:
        raise await _action_factor_error(db, current_user, exc) from exc

    session = _current_auth_session(request)
    session.two_factor_verified = False
    other_revoked = await revoke_auth_sessions_for_user(
        db,
        current_user.id,
        except_session_id=session.id,
    )
    await db.commit()
    await _audit(
        db,
        request,
        current_user,
        "two_factor_disabled",
        details={
            "username": current_user.username,
            "method": method,
            "other_sessions_revoked": other_revoked,
        },
    )


@router.post("/2fa/recovery-codes", response_model=RecoveryCodesResponse)
@limiter.limit(settings.rate_limit_auth)
async def replace_recovery_codes(
    request: Request,
    response: Response,
    payload: TwoFactorCredentialRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RecoveryCodesResponse:
    """Replace recovery codes after password and current-factor verification."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    _no_store(response)
    await _check_step_up_password(db, request, current_user, payload.current_password)
    try:
        codes, method = await regenerate_recovery_codes(db, current_user, payload.code)
    except TwoFactorError as exc:
        raise await _action_factor_error(db, current_user, exc) from exc
    await db.commit()
    await _audit(
        db,
        request,
        current_user,
        "two_factor_recovery_codes_regenerated",
        details={"username": current_user.username, "method": method},
    )
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/sessions/revoke-others", response_model=RevokedSessionsResponse)
async def revoke_other_sessions(
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RevokedSessionsResponse:
    """Sign out every other browser session for this account."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    session = _current_auth_session(request)
    revoked = await revoke_auth_sessions_for_user(
        db,
        current_user.id,
        except_session_id=session.id,
    )
    await db.commit()
    await _audit(
        db,
        request,
        current_user,
        "sessions_revoked",
        details={
            "username": current_user.username,
            "reason": "user_request",
            "count": revoked,
        },
    )
    return RevokedSessionsResponse(revoked=revoked)


@router.get("/me", response_model=UserResponse | None)
async def get_current_user_info(
    current_user: User | None = Depends(require_auth),
):
    """Get current authenticated user information.

    Uses the mode-aware require_auth dependency: returns the authenticated user
    normally, returns None (HTTP 200 with a null body) when auth_mode='none',
    and raises 401 only when auth is enabled but the caller is unauthenticated.
    Returning None instead of 401 in 'none' mode keeps auth-disabled clients off
    the login-redirect path (bug #98).
    """
    return current_user


@router.put("/me", response_model=UserResponse)
async def update_current_user(
    request: Request,
    user_update: UserSelfUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update current user information (non-admin fields only)."""
    current_user = await _lock_signed_in_user(
        db, request, current_user, new_email=user_update.email
    )
    # An omitted field keeps its value and an explicit null clears a nullable
    # one; the schema refuses null on the NOT NULL preferences. Every field
    # used to be `if x is not None`, so nothing here could be cleared.
    changes = user_update.model_dump(exclude_unset=True)
    supplied_password = changes.pop("current_password", None)
    supplied_code = changes.pop("two_factor_code", None)
    email_changing = "email" in changes and _is_new_email(changes["email"], current_user.email)
    if "email" in changes and not email_changing:
        # Same address, so keep the stored spelling. Writing the normalised one
        # could collide with a user who holds that exact spelling.
        changes.pop("email")
    factor_method: FactorMethod | None = None
    other_revoked = 0
    if email_changing:
        # Taken in any domain case counts. Our own row can't hold it, since the
        # address is new to us.
        if await email_holders(db, changes["email"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
    if email_changing and is_two_factor_enabled(await get_two_factor_record(db, current_user.id)):
        await _check_step_up_password(db, request, current_user, supplied_password)
        factor_method = await _verify_action_factor(db, current_user, supplied_code)
    if email_changing:
        # The current browser stays signed in; every other session must prove
        # itself again under the new address.
        session = _current_auth_session(request)
        other_revoked = await revoke_auth_sessions_for_user(
            db,
            current_user.id,
            except_session_id=session.id,
        )
    for field, value in changes.items():
        setattr(current_user, field, value)

    # Users cannot change their own is_active or is_admin status
    current_user.updated_at = utc_now()

    await db.commit()
    await db.refresh(current_user)

    logger.info("User updated their profile: %s", sanitize_for_log(current_user.username))

    if email_changing and factor_method == "recovery":
        await _audit(
            db,
            request,
            current_user,
            "two_factor_recovery_code_used",
            details={"username": current_user.username, "during": "email_change"},
        )
    if other_revoked:
        await _audit(
            db,
            request,
            current_user,
            "sessions_revoked",
            details={
                "username": current_user.username,
                "reason": "email_change",
                "count": other_revoked,
            },
        )

    # #211: the country and the inspection preference decide whether each of
    # this person's vehicles gets an automatic inspection reminder.
    if changes.keys() & {"country", "inspection_auto_schedule"}:
        from app.services.inspection_schedule_service import resync_user_vehicles

        await resync_user_vehicles(db, current_user.id)
        await refresh_if_expired(db, current_user)

    return current_user


@router.put("/me/units", response_model=UserResponse)
async def update_current_user_units(
    payload: UnitPreferenceUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Set the current user's units, clearing or materialising every override.

    Spec D3: a preset clears all eleven override columns, because
    `resolve_units` is "preset base, overrides on top" and a surviving override
    would mask the preset the user just chose. Custom materialises all eleven,
    so nothing resolves from the base.

    Which columns to write is `UnitPreferenceUpdate.column_values`'s decision,
    not this route's. It sits beside the validator that guarantees the
    clear-versus-materialise invariant, so the two cannot drift apart across
    two files, and it derives the column set from `UNIT_COLUMN_NAMES` so a
    twelfth quantity cannot silently escape either branch.
    """
    for column, value in payload.column_values().items():
        setattr(current_user, column, value)
    current_user.unit_preference = payload.unit_preference

    if payload.show_both_units is not None:
        current_user.show_both_units = payload.show_both_units

    current_user.updated_at = utc_now()
    await db.commit()
    await db.refresh(current_user)

    logger.info(
        "User set unit preference to %s: %s",
        sanitize_for_log(payload.unit_preference),
        sanitize_for_log(current_user.username),
    )

    return current_user


@router.put("/me/password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(settings.rate_limit_auth)
async def update_password(
    request: Request,
    password_update: UserPasswordUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update current user password."""
    current_user = await _lock_signed_in_user(db, request, current_user)
    # An SSO-only account has no password here to check or change.
    if current_user.hashed_password is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account signs in through SSO and has no password to change",
        )

    await _check_step_up_password(db, request, current_user, password_update.current_password)

    factor_method: FactorMethod | None = None
    if is_two_factor_enabled(await get_two_factor_record(db, current_user.id)):
        factor_method = await _verify_action_factor(
            db, current_user, password_update.two_factor_code
        )

    # Update password
    current_user.hashed_password = hash_password(password_update.new_password)
    current_user.updated_at = utc_now()
    session = _current_auth_session(request)
    other_revoked = await revoke_auth_sessions_for_user(
        db,
        current_user.id,
        except_session_id=session.id,
    )

    await db.commit()

    logger.info("User changed password: %s", sanitize_for_log(current_user.username))
    if factor_method == "recovery":
        await _audit(
            db,
            request,
            current_user,
            "two_factor_recovery_code_used",
            details={"username": current_user.username, "during": "password_change"},
        )
    if other_revoked:
        await _audit(
            db,
            request,
            current_user,
            "sessions_revoked",
            details={
                "username": current_user.username,
                "reason": "password_change",
                "count": other_revoked,
            },
        )


# Admin-only endpoints


@router.get("/users", response_model=list[UserResponse])
async def list_users(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """List all users (admin only)."""
    result = await db.execute(select(User).offset(skip).limit(limit))
    users = result.scalars().all()

    return users


@router.get("/users/shareable")
async def get_shareable_users(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get list of users available for vehicle sharing.

    Returns minimal user info (id, display_name, relationship) for all active
    users except the current user. This is used to populate the "Share with"
    dropdown when sharing vehicles.

    **Security:**
    - Requires authentication (any authenticated user)
    - Excludes current user and disabled users
    - Returns minimal data only (no email, admin status, etc.)
    """
    from app.services.sharing_service import SharingService

    service = SharingService(db)
    users = await service.get_shareable_users(current_user)
    return {"users": users}


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    user_data: AdminUserCreate,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a new user (admin only).

    This is the only way to create users after the first admin account is created.
    New users are created as inactive by default and must be activated by an admin.
    Requires multi_user_enabled setting to be true.

    Supports setting relationship type during creation:
    - relationship: One of spouse, child, parent, sibling, grandparent, grandchild, in_law, friend, other
    - relationship_custom: Custom text when relationship is 'other'
    - show_on_family_dashboard: Whether to show on family dashboard (default: false)
    """
    # Check if multi-user mode is enabled
    result = await db.execute(select(Setting).where(Setting.key == "multi_user_enabled"))
    multi_user_setting = result.scalar_one_or_none()

    # No row allows; a saved value must read as on, so a blank one refuses (R4).
    if multi_user_setting is not None and not parse_bool(multi_user_setting.value, default=False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Multi-user mode is disabled. Enable it in Settings > System to create additional users.",
        )

    # Check if username already exists
    result = await db.execute(select(User).where(User.username == user_data.username))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username already registered",
        )

    # Taken in any domain case counts, so an old uppercase row still blocks it.
    if await email_holders(db, user_data.email):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    # Create new user (inactive by default, non-admin by default)
    hashed_password = hash_password(user_data.password)
    unit_kwargs = await new_user_unit_kwargs(db)
    new_user = User(
        username=user_data.username,
        email=user_data.email,
        full_name=user_data.full_name,
        hashed_password=hashed_password,
        is_active=False,  # Inactive by default, admin must activate
        is_admin=False,  # Non-admin by default
        # Family/relationship fields
        relationship=user_data.relationship,
        relationship_custom=user_data.relationship_custom,
        show_on_family_dashboard=user_data.show_on_family_dashboard,
        **unit_kwargs,
    )

    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    logger.info(
        "Admin %s created new user: %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
        sanitize_for_log(new_user.username),
    )

    return new_user


@router.get("/users/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: int,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific user by ID (admin only)."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    return user


@router.get("/users/{user_id}/2fa", response_model=TwoFactorStatusResponse)
async def get_user_two_factor_status(
    user_id: int,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> TwoFactorStatusResponse:
    """An administrator's view of another account's local 2FA state."""
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    record = await get_two_factor_record(db, user_id)
    policy = await get_two_factor_policy(db)
    enabled = is_two_factor_enabled(record)
    remaining = await remaining_recovery_codes(db, user_id) if enabled else 0
    return TwoFactorStatusResponse(
        available=target.hashed_password is not None,
        enabled=enabled,
        required=policy_requires_two_factor(target, policy),
        recovery_codes_remaining=remaining,
    )


@router.post("/users/{user_id}/2fa/reset", status_code=status.HTTP_204_NO_CONTENT)
async def admin_reset_two_factor(
    user_id: int,
    request: Request,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Clear another account's factor and sign out all of its sessions."""
    # Noted before the lock, which refreshes this same object when the target is you.
    actor_created_at = current_user.created_at if current_user is not None else None
    # The target's row before its factor and sessions, the way its sign-in takes them.
    # The actor's key share keeps a demotion from landing behind the re-read below.
    await take_sqlite_write_lock(db)
    target = await _lock_target_and_actor(
        db, user_id, current_user, lambda: lock_user_row(db, user_id)
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    # Another admin can demote or disable this one while it waits.
    current_user = await _reread_admin(db, current_user, expected_created_at=actor_created_at)
    if current_user is not None and current_user.id == user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use the account security settings to reset your own two-factor authentication",
        )
    record = await get_two_factor_record(db, user_id)
    was_enabled = is_two_factor_enabled(record)
    await delete_two_factor(db, user_id)
    await revoke_auth_sessions_for_user(db, user_id)
    await AuditLogger.log_event(
        db,
        action="two_factor_reset",
        user=current_user,
        resource_type="user",
        resource_id=str(user_id),
        details={"username": target.username, "was_enabled": was_enabled},
        request=request,
    )


@router.put("/users/{user_id}", response_model=UserResponse)
async def update_user(
    request: Request,
    user_id: int,
    user_update: AdminUserUpdate,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Update a user (admin only).

    Cannot disable or demote the last active admin. In local sign-in with SSO off
    or missing its issuer URL or client ID, cannot disable or demote the last
    active admin with a password either, since no other admin could sign in.
    Both are a 400.
    """
    # Noted before any lock: on a self-edit the target's locked re-read refreshes
    # this same object, and the actor check needs the account that signed in.
    actor_created_at = current_user.created_at if current_user is not None else None
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    # An omitted field keeps its value and an explicit null clears a nullable
    # one. Every field used to be `if x is not None`, so the Edit User dialog's
    # null for an emptied name or a "None" relationship said saved and stayed.
    changes = user_update.model_dump(exclude_unset=True)
    requested_fields = sorted(changes)

    # Turning off an active admin could leave none. Any false flag takes the
    # lock, even when the first read says the target isn't an active admin:
    # it might have been enabled since, so it's judged from the re-read. The
    # dialog re-sends true on an untouched save, so only an actual false counts.
    active_admins = 0
    password_admins = 0
    if changes.get("is_active") is False or changes.get("is_admin") is False:
        # The sign-in settings saves take this lock too, so SSO can't go off
        # mid-guard. Only reads so far, so SQLite's BEGIN IMMEDIATE fits here.
        await lock_auth_settings(db)
        active_admins, password_admins = await _locked_admin_counts(db)
        # On PostgreSQL a target enabled between the two reads isn't in the
        # locked count, so this can 400 it. That fails closed; a retry works.
        user = await _lock_target_and_actor(
            db, user_id, current_user, lambda: _locked_target(db, user_id)
        )
        # Another admin can demote or disable this one while it waits.
        current_user = await _reread_admin(db, current_user, expected_created_at=actor_created_at)
        if user.is_admin and user.is_active and active_admins <= 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_LAST_ADMIN_UPDATE)
        await _password_guard_pre_read(db, user, password_admins, _LAST_PASSWORD_ADMIN_UPDATE)
    else:
        # The target's row before its sessions, the way its sign-in takes them.
        # Never ahead of lock_auth_settings: the guard above takes that, then the row.
        await take_sqlite_write_lock(db)
        stored_email = user.email
        user = await _lock_target_and_actor(
            db,
            user_id,
            current_user,
            lambda: _lock_user_for_save(db, user_id, changes.get("email"), stored_email),
        )
        if user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        # After the fence, so it holds to the commit on SQLite. On a self-edit the
        # dialog's untouched true flags would otherwise undo a demotion that
        # landed while this waited.
        current_user = await _reread_admin(db, current_user, expected_created_at=actor_created_at)

    # The email's judged on the locked row: after a wait the stored one may
    # have moved, and the first read would revoke sessions for nothing.
    is_self = current_user is not None and user.id == current_user.id
    email_changing = "email" in changes and _is_new_email(changes["email"], user.email)
    if "email" in changes and not email_changing:
        # Same address, so keep the stored spelling. The audit still lists the
        # field through requested_fields.
        changes.pop("email")
    if is_self and email_changing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Change your own email in Account security settings",
        )
    if email_changing:
        # Taken in any domain case counts. The target's own row can't hold it,
        # since the address is new to them.
        if await email_holders(db, changes["email"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )

    relationship_custom_sent = "relationship_custom" in changes
    relationship_custom = changes.pop("relationship_custom", None)
    was_active = user.is_active
    was_admin = user.is_admin
    for field, value in changes.items():
        setattr(user, field, value)
    # Clear the custom relationship when switching away from 'other', null
    # included; a custom value sent in the same request still wins.
    if "relationship" in changes and changes["relationship"] != "other":
        user.relationship_custom = None
    if relationship_custom_sent:
        user.relationship_custom = relationship_custom

    user.updated_at = utc_now()

    if active_admins >= 1:
        # A backstop for a writer that skips the lock: admins at the pre-read
        # and none now means this write took the last one. None at the pre-read
        # is the recovery path, and it's left alone.
        await db.flush()
        if await _active_admin_count(db) == 0:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_LAST_ADMIN_UPDATE)
    await _password_guard_recount(db, password_admins, _LAST_PASSWORD_ADMIN_UPDATE)

    revoked_sessions = 0
    if email_changing or user.is_active != was_active or user.is_admin != was_admin:
        # A role or activation change is a new authorization context. Nobody
        # keeps a session issued under the old one. An email change follows the
        # self-service rule too: every other session proves itself again.
        revoked_sessions = await revoke_auth_sessions_for_user(db, user.id)

    await db.commit()
    await db.refresh(user)

    if requested_fields:
        await _audit(
            db,
            request,
            current_user,
            "user_updated",
            resource_type="user",
            resource_id=str(user_id),
            details={
                "username": user.username,
                "fields": requested_fields,
                "sessions_revoked": revoked_sessions,
            },
        )

    logger.info(
        "Admin %s updated user: %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
        sanitize_for_log(user.username),
    )

    return user


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: int,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Delete a user (admin only).

    Cannot delete yourself or the last active admin. In local sign-in with SSO off
    or missing its issuer URL or client ID, cannot delete the last active admin
    with a password either, since no other admin could sign in. Each is a 400.
    """
    # None means auth is off, so there's no caller to compare against.
    if current_user is not None and user_id == current_user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete your own account",
        )

    # Same guard as update_user, and every delete takes it: a target that reads
    # as a disabled admin or a plain user might have been enabled or promoted
    # since. The locked re-read is also the 404. A disabled admin can still go.
    await lock_auth_settings(db)
    active_admins, password_admins = await _locked_admin_counts(db)
    # Same PostgreSQL race as update_user: a target enabled since the count can
    # 400 here. Fail closed, and a retry works.
    user = await _locked_target(db, user_id)
    # Another admin can demote or disable this one while the guard lock waits.
    # Every one of them holds that lock, so nothing changes this caller after it.
    current_user = await _reread_admin(db, current_user)
    if user.is_admin and user.is_active and active_admins <= 1:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_LAST_ADMIN_DELETE)
    await _password_guard_pre_read(db, user, password_admins, _LAST_PASSWORD_ADMIN_DELETE)

    # FK hygiene: shares GRANTED by this user (shared_by) and transfer-history
    # rows naming this user carry NOT NULL FKs with no ON DELETE action, so an
    # FK-enforcing engine (PG always; SQLite since foreign_keys=ON) rejects the
    # delete while they exist. Shares the user RECEIVED (user_id), their CSRF
    # tokens, widget keys, and their vehicles (with all child records) cascade
    # via the FKs themselves.
    from sqlalchemy import or_

    from app.models.fuel import FuelRecord
    from app.models.vehicle import Vehicle
    from app.models.vehicle_share import VehicleShare
    from app.models.vehicle_transfer import VehicleTransfer
    from app.services import vehicle_lock

    owned_query = select(Vehicle.vin, Vehicle.window_sticker_file_path).where(
        Vehicle.user_id == user_id
    )
    # Their vehicles' locks, so an attachment upload can't land between the
    # purge below and the cascade. SQLite's write lock is already ours, so only
    # PostgreSQL takes anything here. There a transfer away can commit before
    # the locks, hence the second read, and the user row lock holds one in back.
    owned = (await db.execute(owned_query)).all()
    await vehicle_lock.lock_vehicles_for_write(db, [v.vin for v in owned], write_lock_held=True)
    owned = (await db.execute(owned_query)).all()

    await db.execute(delete(VehicleShare).where(VehicleShare.shared_by == user_id))
    await db.execute(
        delete(VehicleTransfer).where(
            or_(
                VehicleTransfer.from_user_id == user_id,
                VehicleTransfer.to_user_id == user_id,
                VehicleTransfer.transferred_by == user_id,
            )
        )
    )

    # SQLite installs from before 054 have no FK on a fill-up's driver, so
    # nothing would clear it. Do what ON DELETE SET NULL does everywhere else.
    await db.execute(
        update(FuelRecord).where(FuelRecord.driver_user_id == user_id).values(driver_user_id=None)
    )

    # Their vehicles go by FK cascade, which never reaches the attachment rows
    # or anything on disk, so clean up the way a vehicle delete does.
    from app.services.attachment_cleanup import purge_vehicle_attachments, remove_attachment_files
    from app.services.vehicle_service import VehicleService

    attachment_paths = await purge_vehicle_attachments(db, [v.vin for v in owned])

    # The cascade would drop each vehicle's policy link but leave the premium
    # counting it, so the vehicles that stay wouldn't add up. Release them the
    # way a vehicle delete does: the premium drops by each one's share.
    from app.services.insurance_service import InsuranceService

    insurance = InsuranceService(db)
    for v in owned:
        await insurance.release_vehicle(v.vin)
        # Flushed one at a time: the next release reloads the policy, so an
        # unflushed cut would be undone. Done before the user goes, too, or the
        # cascade deletes the links first and the ORM's delete finds nothing.
        await db.flush()

    # Sessions before challenges, not whatever order the cascade picks.
    await revoke_auth_sessions_for_user(db, user_id)
    await db.delete(user)

    if active_admins >= 1:
        await db.flush()
        if await _active_admin_count(db) == 0:
            await db.rollback()
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=_LAST_ADMIN_DELETE)
    await _password_guard_recount(db, password_admins, _LAST_PASSWORD_ADMIN_DELETE)

    await db.commit()

    # Files only after the commit, so a refused or rolled-back delete keeps them.
    remove_attachment_files(attachment_paths)
    for v in owned:
        VehicleService.remove_vehicle_files(v.vin, [], v.window_sticker_file_path)

    logger.info(
        "Admin %s deleted user: %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
        sanitize_for_log(user.username),
    )


@router.put("/users/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit(settings.rate_limit_auth)
async def admin_reset_user_password(
    request: Request,
    user_id: int,
    password_data: AdminPasswordReset,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
):
    """Reset a user's password (admin only).

    Only available for local auth users (not OIDC users).
    """
    # Hashed first, so neither the row nor SQLite's write lock waits out Argon2.
    # Validation is the AdminPasswordReset schema's.
    new_hash = hash_password(password_data.new_password)
    # Noted before the lock, which refreshes this same object when the target is you.
    actor_created_at = current_user.created_at if current_user is not None else None
    # Then the target's row before its sessions, the way its sign-in takes them.
    # The actor's key share keeps a demotion from landing behind the re-read below.
    await take_sqlite_write_lock(db)
    user = await _lock_target_and_actor(
        db, user_id, current_user, lambda: lock_user_row(db, user_id)
    )

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    # Another admin can demote or disable this one while it waits.
    current_user = await _reread_admin(db, current_user, expected_created_at=actor_created_at)

    # Cannot reset password for OIDC users
    if user.auth_method == "oidc":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot reset password for OIDC users. Password is managed by identity provider.",
        )

    if current_user is not None and current_user.id == user.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use Account security settings to change your own password",
        )

    user.hashed_password = new_hash
    user.updated_at = utc_now()
    revoked_sessions = await revoke_auth_sessions_for_user(db, user.id)

    await db.commit()

    await _audit(
        db,
        request,
        current_user,
        "password_reset",
        resource_type="user",
        resource_id=str(user_id),
        details={"username": user.username, "sessions_revoked": revoked_sessions},
    )

    logger.info(
        "Admin %s reset password for user: %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
        sanitize_for_log(user.username),
    )


async def _set_oidc_relink(
    db: AsyncSession,
    request: Request,
    user_id: int,
    until: datetime | None,
    current_user: User | None,
) -> User:
    """Arm (a moment) or disarm (None) a user's SSO relink, audited in the same commit.

    Args:
        db: Database session
        request: The request, for the audit row's IP and user agent
        user_id: The account to arm or disarm
        until: When the relink closes, or None to cancel it
        current_user: The admin, or None when auth is off

    Returns:
        The updated user.

    Raises:
        HTTPException: 404 if there's no such user.
    """
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    user.oidc_relink_until = until
    user.updated_at = utc_now()
    # log_event commits, so the change and its audit row land together.
    await AuditLogger.log_event(
        db,
        action="oidc_relink_allowed" if until else "oidc_relink_revoked",
        user=current_user,
        resource_type="user",
        resource_id=str(user.id),
        details={"username": user.username, "until": until.isoformat() if until else None},
        request=request,
    )
    await db.refresh(user)

    logger.info(
        "Admin %s %s the SSO relink for user: %s",
        sanitize_for_log(current_user.username) if current_user else "<auth disabled>",
        "allowed" if until else "cancelled",
        sanitize_for_log(user.username),
    )
    return user


@router.post("/users/{user_id}/oidc-relink", response_model=UserResponse)
async def allow_oidc_relink(
    request: Request,
    user_id: int,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Allow a one-time SSO relink for a user (admin only).

    For the next 30 minutes, the first SSO login whose email or username matches
    this account links it to that sign-in without asking for a password, then the
    window closes. It's the way back in when the user's identity provider account
    was re-created. Allowing it again restarts the window.
    """
    until = utc_now() + timedelta(minutes=SSO_RELINK_WINDOW_MINUTES)
    return await _set_oidc_relink(db, request, user_id, until, current_user)


@router.delete("/users/{user_id}/oidc-relink", response_model=UserResponse)
async def cancel_oidc_relink(
    request: Request,
    user_id: int,
    current_user: User | None = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """Cancel an allowed SSO relink for a user (admin only)."""
    return await _set_oidc_relink(db, request, user_id, None, current_user)

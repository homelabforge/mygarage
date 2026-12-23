"""End-to-end auth API behavior for local TOTP two-factor authentication."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient, Response
from limits import parse as parse_limit
from pyotp.totp import TOTP
from sqlalchemy import Connection, delete, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.config import settings
from app.main import app
from app.models.audit_log import AuditLog
from app.models.auth_challenge import AuthChallenge
from app.models.auth_session import AuthSession
from app.models.csrf_token import CSRFToken
from app.models.settings import Setting
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.services.audit_logger import AuditLogger
from app.services.auth_sessions import create_auth_session
from app.services.two_factor import LOCKOUT_DURATION, MAX_FAILED_ATTEMPTS
from app.utils.auth_cookies import LOGIN_CHALLENGE_COOKIE_NAME
from app.utils.datetime_utils import utc_now
from app.utils.db_url import to_sync_url
from tests._engines import SyncEngine
from tests._users import TEST_PASSWORD_HASH

PASSWORD = "testpassword123"
LOCAL_USERNAME = "mfa_api_user"


@pytest.fixture(autouse=True)
async def _local_user(db_session: AsyncSession):
    target = (
        await db_session.execute(select(User).where(User.username == LOCAL_USERNAME))
    ).scalar_one_or_none()
    if target is None:
        target = User(
            username=LOCAL_USERNAME,
            email="mfa-api-user@example.com",
            hashed_password=TEST_PASSWORD_HASH,
            is_active=True,
            is_admin=False,
        )
        db_session.add(target)
        await db_session.commit()
        await db_session.refresh(target)
    else:
        target.email = "mfa-api-user@example.com"
        target.hashed_password = TEST_PASSWORD_HASH
        target.is_active = True
        target.is_admin = False
        await db_session.commit()

    admin = (
        await db_session.execute(select(User).where(User.username == "testuser"))
    ).scalar_one_or_none()
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.execute(delete(AuthChallenge))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(Setting).where(Setting.key == "two_factor_policy"))
    await db_session.commit()

    target_id = target.id
    admin_id = admin.id if admin is not None else None
    yield target

    await db_session.rollback()
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.execute(delete(AuthChallenge))
    await db_session.execute(delete(AuthSession))
    await db_session.execute(delete(Setting).where(Setting.key == "two_factor_policy"))
    target = await db_session.get(User, target_id)
    if target is not None:
        target.email = "mfa-api-user@example.com"
        target.hashed_password = TEST_PASSWORD_HASH
        target.is_active = True
        target.is_admin = False
    admin = await db_session.get(User, admin_id) if admin_id is not None else None
    if admin is not None:
        admin.hashed_password = TEST_PASSWORD_HASH
        admin.is_active = True
        admin.is_admin = True
    await db_session.commit()


@pytest.fixture
async def domain_twin(db_session: AsyncSession, _local_user: User):
    """Move the local user to an uppercase domain and park a second user on its old address.

    The local user goes first: emails are unique, so the twin can't take the
    lowercase spelling while the local user still holds it. This tears down
    before _local_user puts that spelling back.
    """
    lowercase = _local_user.email
    _local_user.email = lowercase.replace("@example.com", "@EXAMPLE.com")
    await db_session.commit()
    twin = User(
        username="mfa_api_twin",
        email=lowercase,
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=False,
    )
    db_session.add(twin)
    await db_session.commit()
    twin_id = twin.id
    yield _local_user.email
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.id == twin_id))
    await db_session.commit()


async def _login(client: AsyncClient, username: str = LOCAL_USERNAME):
    return await client.post("/api/auth/login", json={"username": username, "password": PASSWORD})


async def _enable(client: AsyncClient, db_session: AsyncSession, target: User):
    assert (await _login(client)).status_code == 200
    setup = await client.post("/api/auth/2fa/setup", json={"current_password": PASSWORD})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    confirmed = await client.post(
        "/api/auth/2fa/setup/confirm",
        json={"code": TOTP(secret).now()},
    )
    assert confirmed.status_code == 200, confirmed.text
    codes = confirmed.json()["recovery_codes"]
    assert len(codes) == 10
    await db_session.refresh(target)
    return secret, codes


async def _insert_policy(db_session: AsyncSession, value: str) -> None:
    db_session.add(
        Setting(
            key="two_factor_policy",
            value=value,
            category="security",
            description="Require local two-factor authentication",
            encrypted=False,
        )
    )
    await db_session.commit()


async def test_required_enrollment_creates_no_session_until_enrollment_is_confirmed(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    await _insert_policy(db_session, "all")
    await create_auth_session(db_session, _local_user)
    await db_session.commit()
    login = await _login(client)
    assert login.status_code == 200
    assert login.json() == {"status": "enrollment_required"}
    assert login.headers["cache-control"] == "no-store"
    assert client.cookies.get(settings.session_cookie_name) is None
    assert (await client.get("/api/auth/me")).status_code == 401

    setup = await client.post("/api/auth/login/enroll")
    assert setup.status_code == 200, setup.text
    assert setup.headers["cache-control"] == "no-store"
    secret = setup.json()["secret"]
    confirm = await client.post(
        "/api/auth/login/enroll/confirm",
        json={"code": TOTP(secret).now()},
    )
    assert confirm.status_code == 200, confirm.text
    payload = confirm.json()
    assert payload["status"] == "authenticated"
    assert payload["user"]["username"] == LOCAL_USERNAME
    assert len(payload["recovery_codes"]) == 10
    assert confirm.headers["cache-control"] == "no-store"
    assert (await client.get("/api/auth/me")).json()["username"] == LOCAL_USERNAME
    sessions = (
        (await db_session.execute(select(AuthSession).where(AuthSession.user_id == _local_user.id)))
        .scalars()
        .all()
    )
    assert len(sessions) == 1
    assert sessions[0].two_factor_verified is True


async def test_an_unknown_challenge_error_still_clears_the_cookie(client: AsyncClient) -> None:
    client.cookies.set(LOGIN_CHALLENGE_COOKIE_NAME, "stale-challenge")

    response = await client.post("/api/auth/login/2fa", json={"code": "123456"})

    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    cookie_header = response.headers.get("set-cookie", "")
    assert f"{LOGIN_CHALLENGE_COOKIE_NAME}=" in cookie_header
    assert "Max-Age=0" in cookie_header


async def test_a_confirmed_factor_gates_login_and_recovery_codes_complete_it(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    logout = await client.post("/api/auth/logout")
    assert logout.status_code == 200

    login = await _login(client)
    assert login.status_code == 200
    assert login.json() == {"status": "totp_required"}
    assert client.cookies.get(settings.session_cookie_name) is None
    assert (await client.get("/api/auth/me")).status_code == 401

    completed = await client.post("/api/auth/login/2fa", json={"code": codes[0]})
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "authenticated"
    assert (await client.get("/api/auth/me")).json()["username"] == LOCAL_USERNAME

    # The same recovery code cannot finish a second sign-in.
    await client.post("/api/auth/logout")
    assert (await _login(client)).status_code == 200
    reused = await client.post("/api/auth/login/2fa", json={"code": codes[0]})
    assert reused.status_code == 401


async def test_a_confirmed_factor_also_accepts_a_fresh_totp_at_login(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    secret, _ = await _enable(client, db_session, _local_user)
    await client.post("/api/auth/logout")
    record = await db_session.get(UserTwoFactor, _local_user.id)
    assert record is not None
    record.last_used_step = None
    await db_session.commit()

    assert (await _login(client)).status_code == 200
    completed = await client.post("/api/auth/login/2fa", json={"code": TOTP(secret).now()})
    assert completed.status_code == 200, completed.text


def _wrong_totp(secret: str) -> str:
    """Six digits that no step near now accepts, with room for a step to tick over."""
    totp = TOTP(secret)
    now = time.time()
    near = {totp.at(now, counter_offset=offset) for offset in range(-2, 3)}
    return next(code for code in (f"{n:06d}" for n in range(1_000_000)) if code not in near)


LOCKOUT_MINUTES = int(LOCKOUT_DURATION.total_seconds()) // 60


def _locked(minutes: int) -> dict[str, str]:
    """The lock's 429 body: how long is left, in whole minutes, rounded up."""
    unit = "minute" if minutes == 1 else "minutes"
    return {"detail": f"Too many authentication attempts. Try again in {minutes} {unit}."}


async def _forget_used_step(db_session: AsyncSession, user_id: int) -> None:
    """Forget the step _enable confirmed with, so TOTP.now() gets in unless the factor is locked."""
    await db_session.execute(
        update(UserTwoFactor).where(UserTwoFactor.user_id == user_id).values(last_used_step=None)
    )
    await db_session.commit()


async def _assert_locked(test_sessionmaker: async_sessionmaker[AsyncSession], user_id: int) -> None:
    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None
        assert record.locked_until is not None and record.locked_until > utc_now()


async def test_the_sign_in_miss_that_locks_the_factor_answers_the_lock(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    secret, _ = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await client.post("/api/auth/logout")
    wrong = _wrong_totp(secret)

    assert (await _login(client)).json() == {"status": "totp_required"}
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        miss = await client.post("/api/auth/login/2fa", json={"code": wrong})
        assert miss.status_code == 401, miss.text
        assert miss.json()["detail"] == "Invalid authentication code"
    locking = await client.post("/api/auth/login/2fa", json={"code": wrong})

    # The miss that arms the lock says so, with how long it lasts.
    assert locking.status_code == 429, locking.text
    assert locking.json() == _locked(LOCKOUT_MINUTES)
    assert locking.headers["retry-after"] == str(LOCKOUT_MINUTES * 60)
    await _assert_locked(test_sessionmaker, user_id)

    # The right code gets the same answer. A fresh sign-in, in case the misses
    # used up the challenge.
    assert (await _login(client)).json() == {"status": "totp_required"}
    await _forget_used_step(db_session, user_id)
    right = await client.post("/api/auth/login/2fa", json={"code": TOTP(secret).now()})

    assert right.status_code == 429, right.text
    assert right.json() == _locked(LOCKOUT_MINUTES)
    assert right.headers["retry-after"] == str(LOCKOUT_MINUTES * 60)
    assert client.cookies.get(settings.session_cookie_name) is None
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_an_earlier_code_step_in_the_same_minute_still_lets_every_miss_count(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    """Jamey's case: he'd signed in through the code step a moment before his misses."""
    secret, _ = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await client.post("/api/auth/logout")
    await _forget_used_step(db_session, user_id)
    assert (await _login(client)).json() == {"status": "totp_required"}
    signed_in = await client.post("/api/auth/login/2fa", json={"code": TOTP(secret).now()})
    assert signed_in.status_code == 200, signed_in.text
    await client.post("/api/auth/logout")
    wrong = _wrong_totp(secret)

    assert (await _login(client)).json() == {"status": "totp_required"}
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        miss = await client.post("/api/auth/login/2fa", json={"code": wrong})
        assert miss.status_code == 401, miss.text
    locking = await client.post("/api/auth/login/2fa", json={"code": wrong})

    # The per-account lock answers, not the per-client limit.
    assert locking.status_code == 429, locking.text
    assert locking.json() == _locked(LOCKOUT_MINUTES)
    await _assert_locked(test_sessionmaker, user_id)


async def test_the_enrollment_miss_that_uses_up_the_sign_in_says_to_sign_in_again(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    """A pending factor's lock is no reason to wait: signing in again starts enrollment over."""
    await _insert_policy(db_session, "all")
    assert (await _login(client)).json() == {"status": "enrollment_required"}
    secret = (await client.post("/api/auth/login/enroll")).json()["secret"]
    wrong = _wrong_totp(secret)

    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        miss = await client.post("/api/auth/login/enroll/confirm", json={"code": wrong})
        assert miss.status_code == 401, miss.text
        assert miss.json() == {"detail": "Invalid authentication code"}
    last = await client.post("/api/auth/login/enroll/confirm", json={"code": wrong})

    assert last.status_code == 401, last.text
    assert last.json() == {"detail": "Sign in again"}
    assert "retry-after" not in last.headers
    assert client.cookies.get(LOGIN_CHALLENGE_COOKIE_NAME) is None

    # And it's true: the next sign-in's enrollment starts with nothing counted.
    assert (await _login(client)).json() == {"status": "enrollment_required"}
    assert (await client.post("/api/auth/login/enroll")).status_code == 200
    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, _local_user.id)
        assert record is not None
        assert (record.failed_attempts, record.locked_until) == (0, None)


def _action_body(route: str, code: str) -> tuple[str, str, dict[str, str]]:
    """A signed-in Account security action with the right password and ``code``."""
    if route == "disable":
        return "post", "/api/auth/2fa/disable", {"current_password": PASSWORD, "code": code}
    if route == "recovery-codes":
        return "post", "/api/auth/2fa/recovery-codes", {"current_password": PASSWORD, "code": code}
    if route == "password":
        return (
            "put",
            "/api/auth/me/password",
            {
                "current_password": PASSWORD,
                "new_password": "NewPassword123!",
                "two_factor_code": code,
            },
        )
    return (
        "put",
        "/api/auth/me",
        {"email": "arming@example.com", "current_password": PASSWORD, "two_factor_code": code},
    )


@pytest.mark.parametrize("route", ["disable", "recovery-codes", "password", "email"])
async def test_the_account_security_miss_that_locks_the_factor_answers_the_lock(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
    route: str,
) -> None:
    """A signed-in code miss says so when it arms the lock, like the sign-in code step."""
    secret, _ = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    method, path, body = _action_body(route, _wrong_totp(secret))

    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        miss = await client.request(method, path, json=body)
        assert miss.status_code == 400, miss.text
        assert miss.json() == {"detail": "Invalid authentication code"}
    locking = await client.request(method, path, json=body)

    assert locking.status_code == 429, locking.text
    assert locking.json() == _locked(LOCKOUT_MINUTES)
    assert locking.headers["retry-after"] == str(LOCKOUT_MINUTES * 60)
    await _assert_locked(test_sessionmaker, user_id)
    # A 429, not a 401, so the browser stays signed in.
    assert (await client.get("/api/auth/me")).status_code == 200


@pytest.mark.parametrize(
    ("left", "minutes"),
    # Half a minute of slack either way: the exact edges are the unit test's.
    [
        (timedelta(seconds=30), 1),
        (timedelta(seconds=90), 2),
        (timedelta(minutes=14, seconds=30), 15),
    ],
    ids=["under-a-minute", "a-minute-and-a-half", "most-of-the-lock"],
)
async def test_the_lock_says_the_time_left_rounded_up_to_whole_minutes(
    client: AsyncClient,
    db_session: AsyncSession,
    _local_user: User,
    left: timedelta,
    minutes: int,
) -> None:
    """The sign-in code step and a step-up both read the lock the same way."""
    secret, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await _set_factor_lock(db_session, user_id, utc_now() + left)

    step_up = await client.put(
        "/api/auth/me",
        json={
            "email": "locked@example.com",
            "current_password": PASSWORD,
            "two_factor_code": codes[0],
        },
    )
    assert step_up.status_code == 429, step_up.text
    assert step_up.json() == _locked(minutes)
    assert step_up.headers["retry-after"] == str(minutes * 60)

    await client.post("/api/auth/logout")
    assert (await _login(client)).json() == {"status": "totp_required"}
    await _forget_used_step(db_session, user_id)
    code_step = await client.post("/api/auth/login/2fa", json={"code": TOTP(secret).now()})
    assert code_step.status_code == 429, code_step.text
    assert code_step.json() == _locked(minutes)
    assert code_step.headers["retry-after"] == str(minutes * 60)


async def test_the_sign_in_code_step_has_its_own_limit_above_the_lock(client: AsyncClient) -> None:
    """Enough room that MAX_FAILED_ATTEMPTS misses plus a sign-in a moment ago all reach the verifier."""
    code_step = parse_limit(settings.rate_limit_login_code)
    assert code_step.amount > MAX_FAILED_ATTEMPTS + 1
    assert code_step.get_expiry() == 60

    for _ in range(code_step.amount):
        refused = await client.post("/api/auth/login/2fa", json={"code": "123456"})
        assert refused.status_code == 401, refused.text
    limited = await client.post("/api/auth/login/2fa", json={"code": "123456"})
    assert limited.status_code == 429, limited.text
    assert limited.json()["code"] == "rate_limited"
    assert limited.headers["retry-after"] == "60"


async def test_policy_change_signs_out_unverified_local_sessions(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    assert (await _login(client, "testuser")).status_code == 200

    changed = await client.post(
        "/api/settings/batch", json={"settings": {"two_factor_policy": "all"}}
    )
    assert changed.status_code == 200, changed.text
    assert (await client.get("/api/auth/me")).status_code == 401

    login = await _login(client, "testuser")
    assert login.status_code == 200
    assert login.json() == {"status": "enrollment_required"}


async def test_the_admins_policy_only_gates_administrators(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    await _insert_policy(db_session, "admins")

    admin = await _login(client, "testuser")
    assert admin.json() == {"status": "enrollment_required"}
    client.cookies.clear()

    member = await _login(client)
    assert member.status_code == 200, member.text
    assert member.json()["status"] == "authenticated"
    assert member.json()["user"]["username"] == LOCAL_USERNAME


async def test_policy_update_route_enforces_immediately(
    client: AsyncClient, db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    await _insert_policy(db_session, "off")
    assert (await _login(client, "testuser")).status_code == 200

    changed = await client.put("/api/settings/two_factor_policy", json={"value": "all"})
    assert changed.status_code == 200, changed.text
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_creating_the_policy_setting_enforces_it(
    client: AsyncClient, test_user: dict[str, object]
) -> None:
    assert (await _login(client, "testuser")).status_code == 200

    created = await client.post(
        "/api/settings",
        json={"key": "two_factor_policy", "value": "all", "category": "security"},
    )
    assert created.status_code == 201, created.text
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_policy_prevents_disabling_an_enrolled_factor(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    user_id = _local_user.id
    _, codes = await _enable(client, db_session, _local_user)
    await _insert_policy(db_session, "all")

    disabled = await client.post(
        "/api/auth/2fa/disable",
        json={"current_password": PASSWORD, "code": codes[0]},
    )
    assert disabled.status_code == 403
    assert await db_session.get(UserTwoFactor, user_id) is not None


async def test_password_change_requires_a_factor_and_revokes_other_sessions(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    other = await create_auth_session(db_session, _local_user)
    other_id = other.session.id
    await db_session.commit()

    missing = await client.put(
        "/api/auth/me/password",
        json={"current_password": PASSWORD, "new_password": "NewPassword123!"},
    )
    assert missing.status_code == 400
    assert (await client.get("/api/auth/me")).status_code == 200

    changed = await client.put(
        "/api/auth/me/password",
        json={
            "current_password": PASSWORD,
            "new_password": "NewPassword123!",
            "two_factor_code": codes[0],
        },
    )
    assert changed.status_code == 204, changed.text
    assert await db_session.get(AuthSession, other_id) is None
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_email_change_requires_a_factor_and_revokes_other_sessions(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    other = await create_auth_session(db_session, _local_user)
    other_id = other.session.id
    await db_session.commit()

    missing = await client.put("/api/auth/me", json={"email": "new-mfa@example.com"})
    assert missing.status_code == 400
    assert (await client.get("/api/auth/me")).status_code == 200

    changed = await client.put(
        "/api/auth/me",
        json={
            "email": "new-mfa@example.com",
            "current_password": PASSWORD,
            "two_factor_code": codes[0],
        },
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["email"] == "new-mfa@example.com"
    assert await db_session.get(AuthSession, other_id) is None


async def test_resaving_an_email_with_an_uppercase_domain_needs_no_step_up(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    _local_user.email = "mfa-api-user@EXAMPLE.com"
    await db_session.commit()

    response = await client.put("/api/auth/me", json={"email": "mfa-api-user@EXAMPLE.com"})

    assert response.status_code == 200, response.text
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, user_id)
        assert saved is not None and saved.email == "mfa-api-user@EXAMPLE.com"


async def test_resaving_an_email_next_to_a_domain_case_twin_saves(
    client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
    domain_twin: str,
) -> None:
    user_id = _local_user.id
    assert (await _login(client)).status_code == 200

    response = await client.put("/api/auth/me", json={"email": domain_twin})

    assert response.status_code == 200, response.text
    async with test_sessionmaker() as fresh:
        saved = await fresh.get(User, user_id)
        assert saved is not None and saved.email == domain_twin


async def test_admin_can_reset_another_users_factor_and_sessions(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    await _enable(client, db_session, _local_user)
    admin_client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    async with admin_client:
        assert (await _login(admin_client, "testuser")).status_code == 200
        reset = await admin_client.post(f"/api/auth/users/{_local_user.id}/2fa/reset")
        assert reset.status_code == 204, reset.text

    assert await db_session.get(UserTwoFactor, _local_user.id) is None
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_revoke_other_sessions_keeps_the_current_browser_signed_in(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    assert (await _login(client)).status_code == 200
    other = await create_auth_session(db_session, _local_user)
    other_id = other.session.id
    await db_session.commit()

    revoked = await client.post("/api/auth/sessions/revoke-others")
    assert revoked.status_code == 200
    assert revoked.json()["revoked"] == 1
    assert await db_session.get(AuthSession, other_id) is None
    assert (await client.get("/api/auth/me")).status_code == 200


async def _set_factor_lock(db_session: AsyncSession, user_id: int, until: datetime) -> None:
    await db_session.execute(
        update(UserTwoFactor)
        .where(UserTwoFactor.user_id == user_id)
        .values(locked_until=until, failed_attempts=0)
    )
    await db_session.commit()


def _wrong_email_change(code: str) -> dict[str, str]:
    return {
        "email": "oracle@example.com",
        "current_password": "wrong-password",
        "two_factor_code": code,
    }


def _session_token(client: AsyncClient) -> str:
    token = client.cookies.get(settings.session_cookie_name)
    assert token is not None
    return token


def _assert_signed_out_by_the_lock(response: Response) -> None:
    """The step-up miss that armed the lock: a 401 that says why, when to come back, and drops the cookie."""
    assert response.status_code == 401, response.text
    # The code is the wire value the login page matches on, so it's spelled out here.
    assert response.json() == {**_locked(LOCKOUT_MINUTES), "code": "step_up_lockout"}
    assert response.headers["retry-after"] == str(LOCKOUT_MINUTES * 60)
    cookie_header = response.headers.get("set-cookie", "")
    assert f"{settings.session_cookie_name}=" in cookie_header
    assert "Max-Age=0" in cookie_header


async def _assert_old_cookie_refused(client: AsyncClient, token: str) -> None:
    # The client dropped the cookie when told to, so put it back: the server has to refuse it too.
    client.cookies.set(settings.session_cookie_name, token)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_the_fifth_wrong_password_locks_the_factor_and_signs_out_that_session(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    other = await create_auth_session(db_session, _local_user)  # the owner's other browser
    other_id = other.session.id
    await db_session.commit()
    # audit_logs isn't cleaned between tests, and other tests log the same reason for this user.
    last_audit = (await db_session.execute(select(func.max(AuditLog.id)))).scalar() or 0
    body = _wrong_email_change(codes[1])
    token = _session_token(client)

    for _ in range(4):
        wrong = await client.put("/api/auth/me", json=body)
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "Current password is incorrect"
    _assert_signed_out_by_the_lock(await client.put("/api/auth/me", json=body))
    await _assert_old_cookie_refused(client, token)

    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None
        assert record.locked_until is not None and record.locked_until > utc_now()
        user = await fresh.get(User, user_id)
        assert user is not None and user.email == "mfa-api-user@example.com"
        # Only the session that armed the lock goes.
        assert await fresh.get(AuthSession, other_id) is not None
        revoked = (
            (
                await fresh.execute(
                    select(AuditLog).where(
                        AuditLog.id > last_audit, AuditLog.action == "session_revoked"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert [(row.user_id, row.details) for row in revoked] == [
            (user_id, {"reason": "step_up_lockout"})
        ]


async def test_the_lockout_sign_out_survives_a_failed_audit_write(
    client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    body = _wrong_email_change(codes[1])
    token = _session_token(client)
    for _ in range(4):
        assert (await client.put("/api/auth/me", json=body)).status_code == 400

    async def audit_down(*args: object, **kwargs: object) -> None:
        raise RuntimeError("audit store down")

    # Patched only now, so _enable's own audit writes still go through.
    monkeypatch.setattr(AuditLogger, "log_event", staticmethod(audit_down))
    _assert_signed_out_by_the_lock(await client.put("/api/auth/me", json=body))
    # _audit swallows the error and the 401 rolls the request back, so the
    # revoke only sticks if it was committed on its own.
    await _assert_old_cookie_refused(client, token)


async def test_a_failed_lockout_sign_out_keeps_neither_the_miss_nor_the_lock(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    body = _wrong_email_change(codes[1])
    for _ in range(4):
        assert (await client.put("/api/auth/me", json=body)).status_code == 400

    async def revoke_fails(db: AsyncSession, session_id: int) -> None:
        raise OperationalError("DELETE FROM auth_sessions", {}, Exception("disk I/O error"))

    monkeypatch.setattr("app.routes.auth.revoke_auth_session", revoke_fails)
    response = await client.put("/api/auth/me", json=body)
    assert response.status_code == 500, response.text

    # The fifth miss, the lock it arms and the sign-out are one commit, so none of them stuck.
    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None
        assert (record.failed_attempts, record.locked_until) == (4, None)
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_a_locked_factor_answers_429_whatever_the_password(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await _set_factor_lock(db_session, user_id, utc_now() + timedelta(minutes=10))

    wrong = await client.put(
        "/api/auth/me",
        json={
            "email": "locked@example.com",
            "current_password": "wrong-password",
            "two_factor_code": codes[1],
        },
    )
    assert wrong.status_code == 429, wrong.text
    # Nobody was signed out here, so it's the plain lock: no code, and the cookie stays.
    assert "code" not in wrong.json()
    assert "set-cookie" not in wrong.headers
    right = await client.put(
        "/api/auth/me",
        json={
            "email": "locked@example.com",
            "current_password": PASSWORD,
            "two_factor_code": codes[0],
        },
    )
    assert right.status_code == 429, right.text
    # The lock is read before anything about the password, a missing one included.
    missing = await client.put(
        "/api/auth/me",
        json={"email": "locked@example.com", "two_factor_code": codes[0]},
    )
    assert missing.status_code == 429, missing.text
    # Meeting the lock at the first read signs nobody out.
    assert (await client.get("/api/auth/me")).status_code == 200

    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None and record.failed_attempts == 0
        user = await fresh.get(User, user_id)
        assert user is not None and user.email == "mfa-api-user@example.com"


def _during_password_check(
    monkeypatch: pytest.MonkeyPatch,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    *,
    user_id: int,
    verdict: bool,
    change: Callable[[Connection], None],
) -> Callable[[], None]:
    """Send `change` from another connection while the route checks the password.

    It takes the user's row first, as the admin reset, the self-service routes
    and now the sign-in steps (their misses too) do, so it waits for the route:
    on that row on PostgreSQL, on the write lock on SQLite. The SSO link's miss
    (Task 6) and the reset CLI (Task 7) don't take it yet.

    Call what this returns once the response is in. It waits for the change to
    land, and fails if it landed while the route was still checking.
    """
    other = sync_engine(to_sync_url(test_engine.url.render_as_string(hide_password=False)))
    pool = ThreadPoolExecutor(max_workers=1)
    sent: list[Future[None]] = []
    done_mid_check: list[bool] = []

    def run() -> None:
        with other.begin() as conn:
            conn.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))
            change(conn)

    def send_then_answer(password: str, hashed: str | None) -> bool:
        # Its own thread, so it can wait on the route without stopping it. The
        # second gives it time to land, which it did before the route locked first.
        if not sent:
            sent.append(pool.submit(run))
            wait(sent, timeout=1)
            done_mid_check.append(sent[0].done())
        return verdict

    monkeypatch.setattr("app.routes.auth.verify_password", send_then_answer)

    def landed() -> None:
        assert sent, "the route never checked the password"
        try:
            sent[0].result(timeout=30)
        finally:
            pool.shutdown(wait=False)
        assert done_mid_check == [False], "the change landed while the route checked the password"

    return landed


def _arm_lock(user_id: int) -> Callable[[Connection], None]:
    """What another request's fifth miss commits: the factor's lock."""

    def arm(conn: Connection) -> None:
        conn.execute(
            update(UserTwoFactor)
            .where(UserTwoFactor.user_id == user_id)
            .values(locked_until=utc_now() + timedelta(minutes=10))
        )

    return arm


def _admin_reset(user_id: int) -> Callable[[Connection], None]:
    """What an admin's two-factor reset commits: the factor, its codes and every session."""

    def reset(conn: Connection) -> None:
        conn.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
        conn.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
        # The app's CSRF rows go by cascade; this connection may not enforce foreign keys.
        conn.execute(delete(CSRFToken).where(CSRFToken.user_id == user_id))
        conn.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
        conn.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))

    return reset


def _disable_from_this_browser(user_id: int, session_id: int) -> Callable[[Connection], None]:
    """What turning two-factor off in this same browser commits: it keeps this session."""

    def disable(conn: Connection) -> None:
        conn.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
        conn.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
        conn.execute(
            delete(CSRFToken).where(
                CSRFToken.user_id == user_id, CSRFToken.session_id != session_id
            )
        )
        conn.execute(
            delete(AuthSession).where(AuthSession.user_id == user_id, AuthSession.id != session_id)
        )
        conn.execute(delete(AuthChallenge).where(AuthChallenge.user_id == user_id))

    return disable


async def _browser_session_id(db_session: AsyncSession, user_id: int) -> int:
    """The one session `_enable` leaves, which is this browser's."""
    rows = await db_session.execute(select(AuthSession.id).where(AuthSession.user_id == user_id))
    (session_id,) = rows.scalars().all()
    return session_id


async def _assert_the_reset_stands(
    test_sessionmaker: async_sessionmaker[AsyncSession], user_id: int
) -> None:
    async with test_sessionmaker() as fresh:
        assert await fresh.get(UserTwoFactor, user_id) is None
        for model in (AuthSession, AuthChallenge):
            rows = await fresh.execute(select(model.id).where(model.user_id == user_id))
            assert rows.scalars().all() == []
        user = await fresh.get(User, user_id)
        assert user is not None and user.hashed_password == TEST_PASSWORD_HASH


async def test_a_lock_armed_while_a_right_password_is_checked_waits_for_the_route(
    client: AsyncClient,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    # Another request's fifth miss, sent while this one checks the right password.
    landed = _during_password_check(
        monkeypatch,
        test_engine,
        sync_engine,
        user_id=user_id,
        verdict=True,
        change=_arm_lock(user_id),
    )
    # No code on purpose: the lock can't arm mid-check, so the route gets as
    # far as asking for one.
    response = await client.put(
        "/api/auth/me",
        json={"email": "race@example.com", "current_password": PASSWORD},
    )
    landed()
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "A current two-factor code is required"
    # A right password keeps its session.
    assert (await client.get("/api/auth/me")).status_code == 200

    async with test_sessionmaker() as fresh:
        user = await fresh.get(User, user_id)
        assert user is not None and user.email == "mfa-api-user@example.com"
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None and record.locked_until is not None


async def test_an_admin_reset_during_a_wrong_password_answers_the_plain_400(
    client: AsyncClient,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    landed = _during_password_check(
        monkeypatch,
        test_engine,
        sync_engine,
        user_id=user_id,
        verdict=False,
        change=_admin_reset(user_id),
    )

    response = await client.put(
        "/api/auth/me/password",
        json={
            "current_password": "wrong-password",
            "new_password": "NewPassword123!",
            "two_factor_code": "000000",
        },
    )
    landed()
    # The reset waits for the route, and one miss arms no lock: the plain answer.
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Current password is incorrect"
    # The reset signed this browser out, and nothing here brings it back.
    assert (await client.get("/api/auth/me")).status_code == 401
    await _assert_the_reset_stands(test_sessionmaker, user_id)


async def test_an_admin_reset_during_a_right_password_waits_for_the_route(
    client: AsyncClient,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    secret, _ = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    landed = _during_password_check(
        monkeypatch,
        test_engine,
        sync_engine,
        user_id=user_id,
        verdict=True,
        change=_admin_reset(user_id),
    )

    # A code that's wrong for sure: the answer turns on it now.
    response = await client.post(
        "/api/auth/2fa/disable",
        json={"current_password": PASSWORD, "code": _wrong_totp(secret)},
    )
    landed()
    # The factor can't vanish mid-check, so the code is judged against the one the route holds.
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Invalid authentication code"
    assert (await client.get("/api/auth/me")).status_code == 401
    await _assert_the_reset_stands(test_sessionmaker, user_id)


async def test_a_disable_in_this_browser_during_a_wrong_password_answers_the_plain_400(
    client: AsyncClient,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    """Only the factor row goes: the disable kept this browser's session."""
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    session_id = await _browser_session_id(db_session, user_id)
    landed = _during_password_check(
        monkeypatch,
        test_engine,
        sync_engine,
        user_id=user_id,
        verdict=False,
        change=_disable_from_this_browser(user_id, session_id),
    )

    response = await client.put(
        "/api/auth/me/password",
        json={
            "current_password": "wrong-password",
            "new_password": "NewPassword123!",
            "two_factor_code": "000000",
        },
    )
    landed()
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "Current password is incorrect"
    # One miss arms no lock, so nobody gets signed out.
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_a_disable_in_this_browser_during_a_right_password_waits_for_the_route(
    client: AsyncClient,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    sync_engine: SyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    _local_user: User,
) -> None:
    """The disable can't land mid-check, so the route still wants the factor's code."""
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    session_id = await _browser_session_id(db_session, user_id)
    landed = _during_password_check(
        monkeypatch,
        test_engine,
        sync_engine,
        user_id=user_id,
        verdict=True,
        change=_disable_from_this_browser(user_id, session_id),
    )

    response = await client.put(
        "/api/auth/me/password",
        json={"current_password": PASSWORD, "new_password": "NewPassword123!"},
    )
    landed()
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == "A current two-factor code is required"
    assert (await client.get("/api/auth/me")).status_code == 200

    async with test_sessionmaker() as fresh:
        user = await fresh.get(User, user_id)
        assert user is not None and user.hashed_password == TEST_PASSWORD_HASH
        assert await fresh.get(UserTwoFactor, user_id) is None


async def test_an_expired_lock_lets_the_right_password_through(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    _, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await _set_factor_lock(db_session, user_id, utc_now() - timedelta(minutes=1))

    response = await client.put(
        "/api/auth/me",
        json={
            "email": "after-lock@example.com",
            "current_password": PASSWORD,
            "two_factor_code": codes[0],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == "after-lock@example.com"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        (
            "post",
            "/api/auth/2fa/disable",
            {"current_password": "wrong-password", "code": "000000"},
        ),
        (
            "post",
            "/api/auth/2fa/recovery-codes",
            {"current_password": "wrong-password", "code": "000000"},
        ),
        (
            "put",
            "/api/auth/me/password",
            {
                "current_password": "wrong-password",
                "new_password": "NewPassword123!",
                "two_factor_code": "000000",
            },
        ),
    ],
    ids=["disable", "recovery-codes", "password"],
)
async def test_wrong_step_up_passwords_count_toward_the_lock(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
    method: str,
    path: str,
    body: dict[str, str],
) -> None:
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    token = _session_token(client)
    for _ in range(4):
        response = await client.request(method, path, json=body)
        assert response.status_code == 400
        assert response.json()["detail"] == "Current password is incorrect"
    # The fifth is still inside each route's 5/min limiter.
    _assert_signed_out_by_the_lock(await client.request(method, path, json=body))
    await _assert_old_cookie_refused(client, token)

    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None
        assert record.locked_until is not None and record.locked_until > utc_now()


@pytest.mark.parametrize("password", [None, ""], ids=["missing", "empty"])
async def test_a_missing_step_up_password_is_not_counted(
    client: AsyncClient,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    _local_user: User,
    password: str | None,
) -> None:
    # A stale tab that never showed the password field sends none. That's no guess.
    _, codes = await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    body = {"email": "stale-tab@example.com", "two_factor_code": codes[1]}
    if password is not None:
        body["current_password"] = password

    for _ in range(5):
        response = await client.put("/api/auth/me", json=body)
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "Current password is incorrect"
    assert (await client.get("/api/auth/me")).status_code == 200

    async with test_sessionmaker() as fresh:
        record = await fresh.get(UserTwoFactor, user_id)
        assert record is not None
        assert (record.failed_attempts, record.locked_until) == (0, None)


async def test_wrong_passwords_without_a_factor_lock_nothing(client: AsyncClient) -> None:
    assert (await _login(client)).status_code == 200
    for _ in range(5):
        response = await client.put(
            "/api/auth/me/password",
            json={"current_password": "wrong-password", "new_password": "NewPassword123!"},
        )
        assert response.status_code == 400
        assert response.json()["detail"] == "Current password is incorrect"
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_setup_with_a_confirmed_factor_is_409_whatever_the_password(
    client: AsyncClient, db_session: AsyncSession, _local_user: User
) -> None:
    await _enable(client, db_session, _local_user)
    user_id = _local_user.id
    await _set_factor_lock(db_session, user_id, utc_now() + timedelta(minutes=10))

    for password in ("wrong-password", PASSWORD):
        response = await client.post("/api/auth/2fa/setup", json={"current_password": password})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "Two-factor authentication is already enabled"


async def test_setup_without_a_factor_still_checks_the_password(client: AsyncClient) -> None:
    assert (await _login(client)).status_code == 200
    response = await client.post("/api/auth/2fa/setup", json={"current_password": "wrong-password"})
    assert response.status_code == 400
    assert response.json()["detail"] == "Current password is incorrect"

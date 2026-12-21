"""TOTP, recovery-code, and policy behavior for local 2FA."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pyotp.totp import TOTP
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import settings
from app.models.auth_session import AuthSession
from app.models.settings import Setting
from app.models.two_factor import UserRecoveryCode, UserTwoFactor
from app.models.user import User
from app.services.auth_sessions import create_auth_session
from app.services.two_factor import (
    LOCKOUT_DURATION,
    InvalidTwoFactorCode,
    TwoFactorAlreadyEnabled,
    TwoFactorLocked,
    TwoFactorNotEnabled,
    TwoFactorUnavailable,
    begin_enrollment,
    confirm_enrollment,
    enforce_two_factor_policy,
    get_two_factor_record,
    verify_second_factor,
)
from app.utils import settings_crypto

# Inside a 30-second TOTP step, far enough from both boundaries for the
# one-step tolerance tests below.
NOW = datetime(2026, 1, 1, 12, 0, 10)


def _code(secret: str, when: datetime) -> str:
    return TOTP(secret).at(when.replace(tzinfo=UTC))


async def _user(db_session: AsyncSession, test_user: dict[str, object]) -> User:
    user = await db_session.get(User, test_user["id"])
    assert user is not None
    return user


@pytest.fixture(autouse=True)
async def _clean_two_factor(db_session: AsyncSession):
    user = (
        await db_session.execute(select(User).where(User.username == "testuser"))
    ).scalar_one_or_none()
    user_id = user.id if user is not None else None
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.execute(delete(Setting).where(Setting.key == "two_factor_policy"))
    if user_id is not None:
        await db_session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.execute(delete(Setting).where(Setting.key == "two_factor_policy"))
    if user_id is not None:
        await db_session.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    await db_session.commit()


async def _enroll(
    db_session: AsyncSession, user: User, when: datetime = NOW
) -> tuple[str, list[str]]:
    started = await begin_enrollment(db_session, user, now=when)
    codes = await confirm_enrollment(db_session, user, _code(started.secret, when), now=when)
    await db_session.commit()
    return started.secret, codes


async def test_enrollment_stores_an_encrypted_secret_and_confirms_with_a_code(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    started = await begin_enrollment(db_session, user, now=NOW)
    await db_session.commit()

    record = await db_session.get(UserTwoFactor, user.id)
    assert record is not None
    assert record.confirmed_at is None
    assert record.secret_ciphertext.startswith("enc:v1:")
    assert started.secret not in record.secret_ciphertext
    assert started.otpauth_uri.startswith("otpauth://totp/")

    codes = await confirm_enrollment(db_session, user, _code(started.secret, NOW), now=NOW)
    await db_session.commit()

    assert len(codes) == 10
    await db_session.refresh(record)
    assert record.confirmed_at is not None
    assert record.pending_expires_at is None
    assert record.last_used_step is not None


async def test_a_used_totp_step_cannot_be_replayed(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    secret, _ = await _enroll(db_session, user)

    with pytest.raises(InvalidTwoFactorCode):
        await verify_second_factor(db_session, user, _code(secret, NOW), now=NOW)

    # The next step is accepted.
    later = NOW + timedelta(seconds=30)
    assert await verify_second_factor(db_session, user, _code(secret, later), now=later) == "totp"


async def test_totp_verification_fails_closed_without_the_settings_key(
    db_session: AsyncSession,
    test_user: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    user = await _user(db_session, test_user)
    secret, _ = await _enroll(db_session, user)
    monkeypatch.delenv(settings_crypto.ENV_KEY, raising=False)
    monkeypatch.delenv(settings_crypto.ENV_KEY_FILE, raising=False)
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    monkeypatch.setattr(settings, "data_dir", blocker / "data")
    settings_crypto._reset_keyring_for_tests()
    try:
        assert settings_crypto.current_kid() is None
        with pytest.raises(TwoFactorUnavailable):
            await verify_second_factor(db_session, user, _code(secret, NOW), now=NOW)
    finally:
        monkeypatch.undo()
        settings_crypto._reset_keyring_for_tests()


async def test_enrollment_fails_closed_without_the_settings_key(
    db_session: AsyncSession,
    test_user: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    user = await _user(db_session, test_user)
    monkeypatch.delenv(settings_crypto.ENV_KEY, raising=False)
    monkeypatch.delenv(settings_crypto.ENV_KEY_FILE, raising=False)
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    monkeypatch.setattr(settings, "data_dir", blocker / "data")
    settings_crypto._reset_keyring_for_tests()
    try:
        with pytest.raises(TwoFactorUnavailable):
            await begin_enrollment(db_session, user, now=NOW)
        assert await get_two_factor_record(db_session, user.id) is None
    finally:
        monkeypatch.undo()
        settings_crypto._reset_keyring_for_tests()


async def test_recovery_codes_are_single_use(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    _, codes = await _enroll(db_session, user)

    assert (
        await verify_second_factor(db_session, user, codes[0], now=NOW + timedelta(seconds=30))
        == "recovery"
    )
    with pytest.raises(InvalidTwoFactorCode):
        await verify_second_factor(db_session, user, codes[0], now=NOW + timedelta(seconds=60))


async def test_five_failures_lock_second_factor_verification(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    secret, _ = await _enroll(db_session, user)

    start = NOW + timedelta(seconds=30)
    for attempt in range(5):
        with pytest.raises(InvalidTwoFactorCode):
            await verify_second_factor(
                db_session, user, "111111", now=start + timedelta(seconds=30 * attempt)
            )
        await db_session.commit()

    with pytest.raises(TwoFactorLocked):
        await verify_second_factor(
            db_session,
            user,
            _code(secret, start + timedelta(minutes=5)),
            now=start + timedelta(minutes=5),
        )


async def test_confirmed_factor_rejects_a_pending_enrollment_overwrite(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    await _enroll(db_session, user)

    with pytest.raises(TwoFactorAlreadyEnabled):
        await begin_enrollment(db_session, user, now=NOW)


async def _reset_elsewhere(
    test_sessionmaker: async_sessionmaker[AsyncSession], user_id: int
) -> None:
    # Another request's admin reset: the row is deleted from another session.
    async with test_sessionmaker() as other:
        await other.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
        await other.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
        await other.commit()


async def test_a_reset_pending_enrollment_cannot_be_confirmed(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    test_user: dict[str, object],
) -> None:
    user = await _user(db_session, test_user)
    pending = await begin_enrollment(db_session, user, now=NOW)
    await db_session.commit()
    await _reset_elsewhere(test_sessionmaker, user.id)

    with pytest.raises(TwoFactorNotEnabled):
        await confirm_enrollment(db_session, user, _code(pending.secret, NOW), now=NOW)


async def test_a_reset_factor_reads_as_not_enabled(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    test_user: dict[str, object],
) -> None:
    user = await _user(db_session, test_user)
    secret, _ = await _enroll(db_session, user)
    await _reset_elsewhere(test_sessionmaker, user.id)

    later = NOW + timedelta(seconds=30)
    with pytest.raises(TwoFactorNotEnabled):
        await verify_second_factor(db_session, user, _code(secret, later), now=later)


async def test_policy_revokes_only_local_sessions_without_a_second_factor(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    user = await _user(db_session, test_user)
    unverified = await create_auth_session(db_session, user, auth_method="local")
    verified = await create_auth_session(
        db_session, user, auth_method="local", two_factor_verified=True
    )
    oidc = await create_auth_session(db_session, user, auth_method="oidc")
    await db_session.commit()

    removed = await enforce_two_factor_policy(db_session, "all")
    await db_session.commit()

    assert removed == 1
    remaining = {row.id for row in (await db_session.execute(select(AuthSession))).scalars()}
    assert unverified.session.id not in remaining
    assert verified.session.id in remaining
    assert oidc.session.id in remaining


async def test_non_ascii_digits_are_rejected_codes_not_server_errors(
    db_session: AsyncSession, test_user: dict[str, object]
) -> None:
    """Arabic-Indic digits satisfy isdigit() but not a six-digit TOTP."""
    user = await _user(db_session, test_user)
    await _enroll(db_session, user)
    non_ascii = "\u0661\u0662\u0663\u0664\u0665\u0666"

    with pytest.raises(InvalidTwoFactorCode):
        await verify_second_factor(db_session, user, non_ascii, now=NOW)

    # Enrollment confirmation passes the code straight to the TOTP comparer.
    await db_session.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id))
    await db_session.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user.id))
    await db_session.commit()
    await begin_enrollment(db_session, user, now=NOW)
    with pytest.raises(InvalidTwoFactorCode):
        await confirm_enrollment(db_session, user, non_ascii, now=NOW)


@pytest.mark.parametrize(
    ("left", "minutes"),
    [
        (timedelta(milliseconds=500), 1),
        (timedelta(seconds=60), 1),
        (timedelta(seconds=60, milliseconds=1), 2),
        (timedelta(minutes=15), 15),
    ],
    ids=["half-a-second", "exactly-a-minute", "a-minute-and-a-bit", "the-whole-lock"],
)
def test_a_lock_counts_the_minutes_left_rounded_up(left: timedelta, minutes: int) -> None:
    assert TwoFactorLocked(NOW + left).minutes_left(NOW) == minutes


def test_a_lock_with_no_end_on_record_says_the_whole_lockout() -> None:
    assert TwoFactorLocked().minutes_left(NOW) == LOCKOUT_DURATION // timedelta(minutes=1)
    # One that ended a moment ago still says at least a minute: the request already saw it locked.
    assert TwoFactorLocked(NOW - timedelta(seconds=1)).minutes_left(NOW) == 1

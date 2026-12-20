"""The startup secret sweep also re-keys encrypted TOTP secrets."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.two_factor import UserRecoveryCode, UserTwoFactor, two_factor_secret_name
from app.models.user import User
from app.services.settings_secrets import sweep_secret_settings
from app.utils.datetime_utils import utc_now
from app.utils.settings_crypto import CIPHERTEXT_PREFIX, decrypt, encrypt
from tests.integration._secret_helpers import keyring_entry

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

KEY_A = keyring_entry(b"totp sweep old key")
KEY_B = keyring_entry(b"totp sweep current key")


@pytest.fixture(autouse=True)
async def _clear_user_factor(db_session: AsyncSession, test_user: dict[str, object]):
    raw_user_id = test_user["id"]
    assert isinstance(raw_user_id, int)
    user_id = raw_user_id
    await db_session.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
    await db_session.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(UserRecoveryCode).where(UserRecoveryCode.user_id == user_id))
    await db_session.execute(delete(UserTwoFactor).where(UserTwoFactor.user_id == user_id))
    await db_session.commit()


async def test_rotating_the_settings_key_rekeys_the_totp_secret(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    test_user: dict[str, object],
    use_keys,
) -> None:
    user = await db_session.get(User, test_user["id"])
    assert user is not None
    name = two_factor_secret_name(user.id)
    use_keys(KEY_A)
    db_session.add(
        UserTwoFactor(
            user_id=user.id,
            secret_ciphertext=encrypt(name, "the-totp-secret"),
            confirmed_at=utc_now(),
            pending_expires_at=None,
            created_at=utc_now() - timedelta(days=1),
        )
    )
    await db_session.commit()

    current_kid = use_keys(KEY_B, KEY_A)
    report = await sweep_secret_settings(db_session)

    assert name in report.rekeyed
    async with test_sessionmaker() as fresh:
        row = await fresh.get(UserTwoFactor, user.id)
        assert row is not None
        assert row.secret_ciphertext.startswith(f"{CIPHERTEXT_PREFIX}{current_kid}:")
        opened = decrypt(name, row.secret_ciphertext)
        assert opened.plaintext == "the-totp-secret"

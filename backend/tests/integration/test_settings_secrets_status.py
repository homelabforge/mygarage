"""`GET /api/settings/secrets/status`: what the Settings banner reports (D3a).

It is admin-only, like the rest of `/api/settings`, and open on
`auth_mode=none`, where the one person using the app runs the instance. Every
field is computed live: `keyring` from the keyring itself, and
`unreadable_keys` and `unreadable_two_factor_users` from the rows as they are
now, not from the startup sweep.
"""

import uuid
from collections.abc import AsyncGenerator

import pytest
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.settings import Setting
from app.models.two_factor import UserRecoveryCode, UserTwoFactor, two_factor_secret_name
from app.models.user import User
from app.services.two_factor import TwoFactorUnavailable, verify_second_factor
from app.utils.datetime_utils import utc_now
from app.utils.settings_crypto import (
    CIPHERTEXT_PREFIX,
    ENV_KEY,
    _reset_keyring_for_tests,  # the suite's reset hook
    encrypt,
)
from tests.integration._secret_helpers import Keep, only_these_secret_rows, unreadable_ciphertext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

URL = "/api/settings/secrets/status"
TOTP_SECRET = "JBSWY3DPEHPK3PXP"


@pytest.fixture(autouse=True)
async def _no_factors(db_session: AsyncSession) -> AsyncGenerator[None]:
    # The route walks every factor, so start and end with none.
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.commit()
    yield
    await db_session.rollback()
    await db_session.execute(delete(UserRecoveryCode))
    await db_session.execute(delete(UserTwoFactor))
    await db_session.commit()


@pytest.fixture
async def made_users(db_session: AsyncSession) -> AsyncGenerator[list[str]]:
    """Usernames a test creates, deleted afterwards (their factors go with them)."""
    names: list[str] = []
    yield names
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.username.in_(names)))
    await db_session.commit()


def _user_id(test_user: dict[str, object]) -> int:
    user_id = test_user["id"]
    assert isinstance(user_id, int)
    return user_id


async def _set_auth_mode(db: AsyncSession, keep: Keep, mode: str) -> None:
    await keep("auth_mode")
    await db.execute(delete(Setting).where(Setting.key == "auth_mode"))
    db.add(Setting(key="auth_mode", value=mode))
    await db.commit()


async def test_an_admin_gets_ok_and_no_keys_when_everything_reads(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession, keep_rows: Keep
) -> None:
    await only_these_secret_rows(
        db_session,
        keep_rows,
        {"ntfy_token": encrypt("ntfy_token", "readable"), "gotify_token": "legacy-plaintext"},
    )

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "keyring": "ok",
        "keyring_source": None,
        "unreadable_keys": [],
        "unreadable_two_factor_users": [],
    }


async def test_unreadable_rows_are_listed_sorted(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession, keep_rows: Keep
) -> None:
    await only_these_secret_rows(
        db_session,
        keep_rows,
        {
            "tomtom_api_key": unreadable_ciphertext("tomtom_api_key"),
            "gotify_token": unreadable_ciphertext("gotify_token"),
            "ntfy_token": encrypt("ntfy_token", "readable"),
            "slack_webhook_url": "",
        },
    )

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "keyring": "ok",
        "keyring_source": None,
        "unreadable_keys": ["gotify_token", "tomtom_api_key"],
        "unreadable_two_factor_users": [],
    }
    assert CIPHERTEXT_PREFIX not in response.text


async def test_an_unavailable_keyring_is_reported_live(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    keep_rows: Keep,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await only_these_secret_rows(
        db_session,
        keep_rows,
        {"ntfy_token": encrypt("ntfy_token", "readable"), "gotify_token": "legacy-plaintext"},
    )
    response = await client.get(URL, headers=auth_headers)
    assert response.json() == {
        "keyring": "ok",
        "keyring_source": None,
        "unreadable_keys": [],
        "unreadable_two_factor_users": [],
    }

    # A present but broken source: unavailable, with no fallthrough.
    monkeypatch.setenv(ENV_KEY, "not-a-valid-key")
    _reset_keyring_for_tests()
    try:
        response = await client.get(URL, headers=auth_headers)
    finally:
        monkeypatch.undo()
        _reset_keyring_for_tests()

    assert response.status_code == 200, response.text
    # Nothing opens without a keyring, so the ciphertext row is unreadable too;
    # the legacy plaintext row still reads.
    assert response.json() == {
        "keyring": "unavailable",
        # The env var is what broke, so the banner names it (B2-21).
        "keyring_source": "env",
        "unreadable_keys": ["ntfy_token"],
        "unreadable_two_factor_users": [],
    }


async def test_a_non_admin_gets_a_403_when_sign_in_is_on(
    client: AsyncClient,
    non_admin_headers: dict[str, str],
    db_session: AsyncSession,
    keep_rows: Keep,
) -> None:
    await only_these_secret_rows(
        db_session, keep_rows, {"gotify_token": unreadable_ciphertext("gotify_token")}
    )
    await _set_auth_mode(db_session, keep_rows, "local")

    response = await client.get(URL, headers=non_admin_headers)
    assert response.status_code == 403, response.text
    assert "gotify_token" not in response.text

    anonymous = await client.get(URL)
    assert anonymous.status_code == 401, anonymous.text


async def test_auth_mode_none_answers_without_sign_in(
    client: AsyncClient, db_session: AsyncSession, keep_rows: Keep
) -> None:
    await only_these_secret_rows(
        db_session, keep_rows, {"gotify_token": unreadable_ciphertext("gotify_token")}
    )
    await _set_auth_mode(db_session, keep_rows, "none")

    response = await client.get(URL)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "keyring": "ok",
        "keyring_source": None,
        "unreadable_keys": ["gotify_token"],
        "unreadable_two_factor_users": [],
    }


async def test_an_unreadable_two_factor_secret_names_its_account(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_user: dict[str, object],
    keep_rows: Keep,
) -> None:
    # No secret settings at all, so unreadable_keys can only be empty if the factor stays out of it.
    await only_these_secret_rows(db_session, keep_rows, {})
    user_id = _user_id(test_user)
    db_session.add(
        UserTwoFactor(
            user_id=user_id,
            secret_ciphertext=unreadable_ciphertext(two_factor_secret_name(user_id)),
            confirmed_at=utc_now(),
        )
    )
    await db_session.commit()

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["unreadable_two_factor_users"] == ["testuser"]
    assert body["unreadable_keys"] == []
    assert "the-real-secret" not in response.text  # unreadable_ciphertext's plaintext


@pytest.mark.parametrize(
    "stored",
    [TOTP_SECRET, "", f"{CIPHERTEXT_PREFIX}no-payload"],
    ids=["unprefixed", "empty", "malformed"],
)
async def test_a_factor_the_verifier_cannot_read_names_its_account(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_user: dict[str, object],
    stored: str,
) -> None:
    # Sign-in only takes a secret that decrypts. Plaintext, even a valid one, doesn't count.
    user_id = _user_id(test_user)
    db_session.add(UserTwoFactor(user_id=user_id, secret_ciphertext=stored, confirmed_at=utc_now()))
    await db_session.commit()
    user = await db_session.get(User, user_id)
    assert user is not None
    with pytest.raises(TwoFactorUnavailable):
        await verify_second_factor(db_session, user, "123456")
    await db_session.rollback()

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["unreadable_two_factor_users"] == ["testuser"]
    assert TOTP_SECRET not in response.text


async def test_accounts_are_listed_sorted(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    made_users: list[str],
) -> None:
    # Made in reverse order, so the later name gets the lower id and the
    # factor rows come back unsorted unless the helper sorts them.
    suffix = uuid.uuid4().hex[:8]
    for name in (f"zz_totp_{suffix}", f"aa_totp_{suffix}"):
        user = User(
            username=name,
            email=f"{name}@example.com",
            hashed_password="x",
            is_active=True,
            is_admin=False,
        )
        db_session.add(user)
        made_users.append(name)
        await db_session.flush()
        db_session.add(
            UserTwoFactor(
                user_id=user.id,
                secret_ciphertext=unreadable_ciphertext(two_factor_secret_name(user.id)),
                confirmed_at=utc_now(),
            )
        )
    await db_session.commit()

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["unreadable_two_factor_users"] == [
        f"aa_totp_{suffix}",
        f"zz_totp_{suffix}",
    ]


async def test_a_pending_enrollment_is_not_listed(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_user: dict[str, object],
) -> None:
    # Nobody signs in with a factor that was never confirmed.
    user_id = _user_id(test_user)
    db_session.add(
        UserTwoFactor(
            user_id=user_id,
            secret_ciphertext=unreadable_ciphertext(two_factor_secret_name(user_id)),
            confirmed_at=None,
        )
    )
    await db_session.commit()

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["unreadable_two_factor_users"] == []


async def test_a_readable_factor_is_not_listed(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_user: dict[str, object],
) -> None:
    user_id = _user_id(test_user)
    db_session.add(
        UserTwoFactor(
            user_id=user_id,
            secret_ciphertext=encrypt(two_factor_secret_name(user_id), TOTP_SECRET),
            confirmed_at=utc_now(),
        )
    )
    await db_session.commit()

    response = await client.get(URL, headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["unreadable_two_factor_users"] == []


async def test_an_unavailable_keyring_lists_no_two_factor_accounts(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_user: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without a keyring every factor reads as unreadable, and resetting each
    # account wouldn't help. The keyring message already covers it.
    user_id = _user_id(test_user)
    db_session.add(
        UserTwoFactor(
            user_id=user_id,
            secret_ciphertext=encrypt(two_factor_secret_name(user_id), TOTP_SECRET),
            confirmed_at=utc_now(),
        )
    )
    await db_session.commit()

    monkeypatch.setenv(ENV_KEY, "not-a-valid-key")
    _reset_keyring_for_tests()
    try:
        response = await client.get(URL, headers=auth_headers)
    finally:
        monkeypatch.undo()
        _reset_keyring_for_tests()

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["keyring"] == "unavailable"
    assert body["unreadable_two_factor_users"] == []  # without the keyring gate: ["testuser"]

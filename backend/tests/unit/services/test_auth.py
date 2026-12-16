"""
Unit tests for authentication service.

Tests password hashing and the server-side session tokens that replaced JWTs.
"""

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.services import auth
from app.services.auth import hash_password, verify_password
from app.services.auth_sessions import create_auth_session, resolve_auth_session
from app.services.hashed_tokens import hash_token
from app.utils.datetime_utils import utc_now


@pytest.mark.unit
@pytest.mark.auth
class TestPasswordHashing:
    """Test password hashing and verification."""

    def test_hash_password_creates_argon2_hash(self):
        """Test that hash_password creates a valid Argon2id hash."""
        password = "SecurePassword123!"
        hashed = hash_password(password)

        # Argon2 hashes start with $argon2
        assert hashed.startswith("$argon2")
        assert len(hashed) > 50  # Argon2 hashes are long

    def test_hash_password_creates_unique_hashes(self):
        """Test that the same password produces different hashes (salt)."""
        password = "SecurePassword123!"
        hash1 = hash_password(password)
        hash2 = hash_password(password)

        assert hash1 != hash2  # Different salts

    def test_verify_password_valid_argon2(self):
        """Test password verification with valid Argon2 password."""
        password = "SecurePassword123!"
        hashed = hash_password(password)

        assert verify_password(password, hashed) is True

    def test_verify_password_invalid_argon2(self):
        """Test password verification with wrong password."""
        password = "SecurePassword123!"
        wrong_password = "WrongPassword456!"
        hashed = hash_password(password)

        assert verify_password(wrong_password, hashed) is False

    def test_verify_password_case_sensitive(self):
        """Test that password verification is case-sensitive."""
        password = "SecurePassword123!"
        hashed = hash_password(password)

        assert verify_password("securepassword123!", hashed) is False

    def test_verify_password_empty_password(self):
        """Test password verification with empty password."""
        password = "SecurePassword123!"
        hashed = hash_password(password)

        assert verify_password("", hashed) is False

    def test_hash_password_long_password(self):
        """Test that Argon2 handles long passwords (no 72-byte limit like bcrypt)."""
        # Create a password longer than 72 bytes (bcrypt limit)
        long_password = "A" * 100
        hashed = hash_password(long_password)

        assert hashed.startswith("$argon2")
        assert verify_password(long_password, hashed) is True

    def test_verify_password_legacy_bcrypt(self):
        """A pre-Argon2 bcrypt hash isn't supported: a plain miss, even with the right password."""
        bcrypt_hash = "$2b$12$K9v3M5qVxPZYH.fQz9J9/.kN7xN8YE9Xw5qKjN8QrXj9zKzN8QrX."
        assert verify_password("testpassword123", bcrypt_hash) is False


async def _user(db_session: AsyncSession, test_user: dict[str, object]) -> User:
    user = await db_session.get(User, test_user["id"])
    assert user is not None
    return user


@pytest.mark.unit
@pytest.mark.auth
class TestSessionTokens:
    """Server-side sessions replace signed JWTs."""

    def test_create_access_token_is_gone(self):
        """The bearer-token helper was removed with JWT auth."""
        assert not hasattr(auth, "create_access_token")

    async def test_create_auth_session_returns_an_opaque_token_and_stores_a_digest(
        self, db_session: AsyncSession, test_user: dict[str, object]
    ) -> None:
        user = await _user(db_session, test_user)

        issued = await create_auth_session(db_session, user)
        await db_session.commit()

        assert issued.token
        assert "." not in issued.token
        assert issued.session.token_hash == hash_token(issued.token)
        assert issued.session.token_hash != issued.token
        assert issued.session.user_id == user.id
        assert issued.session.auth_method == "local"
        assert issued.session.two_factor_verified is False

    async def test_resolve_accepts_a_live_token_and_rejects_an_unknown_one(
        self, db_session: AsyncSession, test_user: dict[str, object]
    ) -> None:
        user = await _user(db_session, test_user)
        issued = await create_auth_session(db_session, user)
        await db_session.commit()

        live = await resolve_auth_session(db_session, issued.token)
        assert live is not None
        assert live.id == issued.session.id
        assert await resolve_auth_session(db_session, "not-a-session") is None

    async def test_resolve_rejects_an_idle_expired_session(
        self, db_session: AsyncSession, test_user: dict[str, object]
    ) -> None:
        user = await _user(db_session, test_user)
        issued = await create_auth_session(db_session, user)
        await db_session.commit()

        now = utc_now()
        issued.session.last_seen_at = now - timedelta(days=31)
        await db_session.commit()

        assert await resolve_auth_session(db_session, issued.token, now=now) is None

    async def test_resolve_rejects_a_session_past_its_absolute_limit(
        self, db_session: AsyncSession, test_user: dict[str, object]
    ) -> None:
        user = await _user(db_session, test_user)
        issued = await create_auth_session(db_session, user)
        await db_session.commit()

        now = utc_now()
        issued.session.created_at = now - timedelta(days=181)
        issued.session.last_seen_at = now - timedelta(minutes=1)
        await db_session.commit()

        assert await resolve_auth_session(db_session, issued.token, now=now) is None

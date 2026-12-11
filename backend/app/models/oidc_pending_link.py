from __future__ import annotations

"""OIDC pending link model for password-confirmed account linking (email or username match)."""

from datetime import datetime, timedelta

from sqlalchemy import JSON, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.database import Base
from app.utils.datetime_utils import utc_now


class OIDCPendingLink(Base):
    """OIDC pending link model for password-confirmed account linking.

    Stores temporary tokens for linking OIDC accounts to existing local accounts
    when the email or username claim matches an account that has a password and
    no OIDC subject link. ``username`` is the matched account's, which for an
    email match can differ from the claim's. Requires password verification
    before linking.

    Security features:
    - Short expiration (5 minutes default)
    - Limited password attempts (3 default)
    - One-time use (token deleted after successful link)
    - Cryptographically random tokens, stored as their SHA-256 hex digest
      (``app.services.hashed_tokens``); the browser holds the token itself
    """

    __tablename__ = "oidc_pending_links"

    token: Mapped[str] = mapped_column(String(128), primary_key=True, index=True, nullable=False)
    username: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    # JSON columns, but linking.py stores json.dumps() text in them and
    # json.loads() it back, so what comes out is a str. Rows already in flight
    # read the same way, so no data change.
    oidc_claims: Mapped[str] = mapped_column(JSON, nullable=False)  # Full ID token claims
    userinfo_claims: Mapped[str | None] = mapped_column(
        JSON, nullable=True
    )  # Optional userinfo endpoint claims
    provider_name: Mapped[str] = mapped_column(String(100), nullable=False)  # Provider display name
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )  # Failed password attempts
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), default=utc_now, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Indexes for efficient queries and cleanup
    __table_args__ = (
        Index("ix_oidc_pending_link_username", "username"),
        Index("ix_oidc_pending_link_expires_at", "expires_at"),
    )

    def __repr__(self) -> str:
        return f"<OIDCPendingLink(token={self.token[:16]}..., username={self.username}, expires_at={self.expires_at})>"

    def is_expired(self) -> bool:
        """Check if the pending link token has expired."""
        now = utc_now()
        expires = self.expires_at
        if expires.tzinfo is not None:
            expires = expires.replace(tzinfo=None)
        return now > expires

    @classmethod
    def get_expiry_time(cls, minutes: int = 5) -> datetime:
        """Get expiry timestamp for a new pending link token (default 5 minutes)."""
        return utc_now() + timedelta(minutes=minutes)

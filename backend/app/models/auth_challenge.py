"""Short-lived authentication challenges for password sign-in."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.datetime_utils import utc_now


class AuthChallenge(Base):
    """The server-side half of a password sign-in waiting on a second factor.

    The random cookie value is never stored; only its SHA-256 digest is. A
    challenge is deleted on use or expiry, so it cannot authenticate a second
    request.
    """

    __tablename__ = "auth_challenges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    # "totp" for a confirmed factor, "enroll" for policy-required enrollment.
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    __table_args__ = (Index("ix_auth_challenges_user_purpose", "user_id", "purpose"),)

    def __repr__(self) -> str:
        return f"<AuthChallenge(id={self.id}, user_id={self.user_id}, purpose={self.purpose})>"

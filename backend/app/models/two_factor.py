"""Per-user TOTP credentials and one-time recovery codes."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.datetime_utils import utc_now


def two_factor_secret_name(user_id: int) -> str:
    """Associated data binding a TOTP ciphertext to its account."""
    return f"user_totp:{user_id}"


class UserTwoFactor(Base):
    """One TOTP factor per user, with an encrypted, recoverable secret.

    A row whose ``confirmed_at`` is NULL is an enrollment still waiting for its
    first valid code. ``pending_expires_at`` bounds that wait.
    """

    __tablename__ = "user_two_factor"

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    secret_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    pending_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_used_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:
        return f"<UserTwoFactor(user_id={self.user_id}, confirmed={self.confirmed_at is not None})>"


class UserRecoveryCode(Base):
    """A single-use 2FA recovery code, stored as its SHA-256 digest."""

    __tablename__ = "user_recovery_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_user_recovery_codes_user_used", "user_id", "used_at"),)

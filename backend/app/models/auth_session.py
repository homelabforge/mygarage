"""Server-side browser authentication sessions."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.datetime_utils import utc_now


class AuthSession(Base):
    """A revocable sign-in.

    The browser holds the random token in an HttpOnly cookie; only its SHA-256
    digest is stored here. Validity is derived from the timestamps and the
    current session settings, so shortening a timeout applies at once.
    """

    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, nullable=False)
    auth_method: Mapped[str] = mapped_column(String(20), default="local", nullable=False)
    two_factor_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )

    __table_args__ = (
        Index("ix_auth_sessions_user_last_seen", "user_id", "last_seen_at"),
        Index("ix_auth_sessions_last_seen", "last_seen_at"),
    )

    def __repr__(self) -> str:
        return f"<AuthSession(id={self.id}, user_id={self.user_id})>"

from __future__ import annotations

"""CSRF token model for cross-site request forgery protection."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.utils.datetime_utils import utc_now

if TYPE_CHECKING:
    from app.models.user import User


class CSRFToken(Base):
    """CSRF token model using synchronizer token pattern.

    Stores CSRF tokens associated with user sessions to prevent
    cross-site request forgery attacks on state-changing operations.
    ``token`` is the SHA-256 hex digest of what the browser holds
    (``app.services.hashed_tokens``), never the token itself.
    """

    __tablename__ = "csrf_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # A CSRF token authorizes requests made with the session that issued it.
    # Deleting that session (logout, revocation, expiry cleanup) drops its
    # tokens through this foreign key.
    session_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("auth_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), default=utc_now, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    # Relationship to user
    user: Mapped[User] = relationship("User", backref="csrf_tokens")

    # Composite index for efficient queries
    __table_args__ = (
        Index("ix_csrf_user_token", "user_id", "token"),
        Index("ix_csrf_session_token", "session_id", "token"),
    )

    def __repr__(self) -> str:
        return f"<CSRFToken(user_id={self.user_id}, expires_at={self.expires_at})>"

    def is_expired(self) -> bool:
        """Check if the CSRF token has expired."""
        return utc_now() > self.expires_at

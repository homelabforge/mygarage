"""The revocation generation: one counter the sweeps that end SSO sign-ins bump."""

from __future__ import annotations

from sqlalchemy import Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AuthRevocationGeneration(Base):
    """One row, id 1, whose generation moves every time a sweep ends SSO sign-ins.

    It's a table of its own, not a setting, so a settings restore or a settings
    PUT can never put back an old count. Only the bump writes it.
    """

    __tablename__ = "auth_revocation_generation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    generation: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    def __repr__(self) -> str:
        return f"<AuthRevocationGeneration(generation={self.generation})>"

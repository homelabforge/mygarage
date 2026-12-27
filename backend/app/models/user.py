from __future__ import annotations

"""User model for authentication."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func, true

from app.database import Base
from app.utils.datetime_utils import utc_now


class User(Base):
    """User model for authentication and authorization."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # Nullable for OIDC-only users
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # OIDC/SSO authentication fields. oidc_subject/oidc_provider have no bare
    # unique=True/index=True flags — the partial indexes below (matching
    # migration 011's names + predicates) replace the plain create_all indexes
    # create_all used to build from those flags.
    oidc_subject: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )  # 'sub' claim from OIDC provider
    oidc_provider: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )  # Provider name (e.g., 'Authentik', 'Keycloak')
    auth_method: Mapped[str] = mapped_column(
        String(20), default="local", nullable=False, index=True
    )  # 'local' or 'oidc'
    # Admin-approved SSO relink (migration 123). Until this moment, the next SSO
    # login matching this account by email or username links it with no
    # password, then clears it. NULL or past means not armed. Naive UTC.
    oidc_relink_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Unit preference
    unit_preference: Mapped[str] = mapped_column(
        String(20), default="imperial", nullable=False
    )  # 'imperial', 'metric', or 'custom' (see app/constants/units.py)
    show_both_units: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    time_format: Mapped[str] = mapped_column(
        String(10), default="12h", nullable=False
    )  # '12h' or '24h'
    # The order of day and month in numeric dates (migration 156). 'mdy' is
    # what the app has always shown in English (10/24/2026); 'dmy' shows
    # 24/10/2026. Languages whose own convention is day-first ignore it.
    date_format: Mapped[str] = mapped_column(
        String(10), default="mdy", server_default="mdy", nullable=False
    )  # 'mdy' or 'dmy'
    # The decimal mark they type and read (migration 170, #332). NULL means
    # the language's own mark; a phone keypad only offers the region's, so
    # an English UI on a comma phone needs this.
    decimal_separator: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )  # 'period' or 'comma'

    # Per-quantity unit overrides (issue #152, migration 093).
    #
    # NULL means "no override", NOT "derive from preset": unit_preference
    # supplies the base and any non-null column beats it (spec D3). That makes
    # the columns' default state a no-op, which is what keeps every pre-093 user
    # resolving exactly as they did before.
    #
    # All eleven are VARCHAR(12) for uniformity. The vocabularies live in
    # app/constants/units.py and are enforced by Pydantic, not by a DB CHECK;
    # PostgreSQL enforces the width, SQLite does not.
    unit_distance: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_speed: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_length: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_volume: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_consumption: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_pressure: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_temperature: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_mass: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_torque: Mapped[str | None] = mapped_column(String(12), nullable=True)
    unit_tread: Mapped[str | None] = mapped_column(String(12), nullable=True)

    # D4b: which gallon a forced gallon-based representation uses when the
    # primary unit does not itself say (show-both counterparts, and the widget
    # endpoints, which always emit MPG fields regardless of show_both_units).
    # Written for EVERY user by migration 093, metric ones included.
    secondary_gallon: Mapped[str | None] = mapped_column(String(12), nullable=True)

    # i18n preferences
    language: Mapped[str] = mapped_column(
        String(10), default="en", nullable=False
    )  # ISO 639-1 language code
    currency_code: Mapped[str] = mapped_column(
        String(3), default="USD", nullable=False
    )  # ISO 4217 currency code

    # Country (ISO 3166-1 alpha-2, validated by Pydantic against
    # app/constants/countries.py) and whether this person's vehicles get
    # their periodic technical inspection reminder scheduled automatically
    # from the country's profile (migration 143, #211). NULL country = not
    # set, which falls back to the instance's default_country setting.
    country: Mapped[str | None] = mapped_column(String(2), nullable=True)
    inspection_auto_schedule: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )

    # UI theme accent (per-account). The frontend also mirrors this to
    # localStorage for instant apply and the logged-out / auth-none case.
    # NULL = the user has never explicitly picked an accent, so the client's
    # localStorage seed / default wins and useAccentSync must NOT override it.
    # A non-null value is an explicit choice that syncs across devices.
    accent_color: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )  # one of the six keys in frontend src/constants/accents.ts

    # UI theme preference (per-account). Same nullable semantics as accent_color:
    # NULL = the user has never explicitly picked a theme, so the client's
    # localStorage seed / default wins and useThemeSync must NOT override it. A
    # non-null value ('light', 'dark', or 'system') is a choice that syncs across
    # devices. The frontend also mirrors this to localStorage for instant apply.
    theme: Mapped[str | None] = mapped_column(
        String(10), nullable=True
    )  # 'light', 'dark', or 'system' (see frontend src/constants/theme.ts)

    # The order this person's dashboard opens in (migration 120). The sort menu
    # overrides it for the rest of a browser tab's session.
    dashboard_sort: Mapped[str] = mapped_column(
        String(16), default="name", server_default="name", nullable=False
    )  # one of SUPPORTED_DASHBOARD_SORTS in app/constants/dashboard.py

    # Mobile experience
    mobile_quick_entry_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Fuel-tracking form defaults (issue #69 — extended fuel tracking).
    # Validated against PaymentMethod / TripType enums at the schema layer.
    default_payment_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    default_trip_type: Mapped[str | None] = mapped_column(String(20), nullable=True)

    # Family/relationship fields
    relationship: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # spouse, child, parent, sibling, grandparent, grandchild, in_law, friend, other
    relationship_custom: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )  # Custom text when relationship='other'
    show_on_family_dashboard: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    family_dashboard_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        server_default=func.now(),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )
    last_login: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    # Partial oidc indexes, matching migration 011's exact names + predicates
    # (071 drops the old plain create_all ones this supersedes).
    __table_args__ = (
        Index(
            "idx_users_oidc_subject",
            "oidc_subject",
            unique=True,
            sqlite_where=text("oidc_subject IS NOT NULL"),
            postgresql_where=text("oidc_subject IS NOT NULL"),
        ),
        Index(
            "idx_users_oidc_provider",
            "oidc_provider",
            sqlite_where=text("oidc_provider IS NOT NULL"),
            postgresql_where=text("oidc_provider IS NOT NULL"),
        ),
    )

    def __repr__(self) -> str:
        return f"<User(username={self.username}, email={self.email})>"

"""User schemas for authentication."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)

from app.constants.accents import SUPPORTED_ACCENTS
from app.constants.countries import UNKNOWN_COUNTRY, is_country_code, normalize_country_code
from app.constants.dashboard import DEFAULT_DASHBOARD_SORT, SUPPORTED_DASHBOARD_SORTS
from app.constants.fuel import (
    PAYMENT_METHOD_VALUES,
    TRIP_TYPE_VALUES,
    UNKNOWN_PAYMENT_METHOD,
    UNKNOWN_TRIP_TYPE,
)
from app.constants.i18n import SUPPORTED_CURRENCIES, SUPPORTED_LANGUAGES
from app.constants.theme import SUPPORTED_THEMES
from app.constants.units import (
    UNIT_COLUMN_NAMES,
    ConsumptionUnit,
    DistanceUnit,
    GallonFlavourPref,
    LengthUnit,
    MassUnit,
    PressureUnit,
    SpeedUnit,
    TemperatureUnit,
    TorqueUnit,
    TreadUnit,
    UnitPreference,
    UnitSet,
    VolumeUnit,
    field_to_column,
)
from app.schemas._nullability import reject_null
from app.utils.unit_resolution import resolve_units
from app.utils.validation_errors import FixedRuleError

# The vocabulary each raw unit column accepts, keyed by column name (which is
# also the UserResponse field name). Derived from UnitSet so a twelfth quantity
# is covered without touching this file.
_UNIT_VOCABULARIES: dict[str, frozenset[str]] = {
    field_to_column(name): frozenset(get_args(field.annotation))
    for name, field in UnitSet.model_fields.items()
}

# unit_preference's own vocabulary. Not part of _UNIT_VOCABULARIES above: that
# dict is keyed by UnitSet's quantities (distance, pressure, ...), and
# unit_preference is not a quantity UnitSet resolves, it is the base preset
# selector that picks which UnitSet to start from.
_UNIT_PREFERENCE_VALUES: frozenset[str] = frozenset(get_args(UnitPreference))

# Relationship type presets for family system
RELATIONSHIP_PRESETS: list[dict[str, str]] = [
    {"value": "spouse", "label": "Spouse/Partner"},
    {"value": "child", "label": "Child"},
    {"value": "parent", "label": "Parent"},
    {"value": "sibling", "label": "Sibling"},
    {"value": "grandparent", "label": "Grandparent"},
    {"value": "grandchild", "label": "Grandchild"},
    {"value": "in_law", "label": "In-Law"},
    {"value": "friend", "label": "Friend"},
    {"value": "other", "label": "Other"},
]

# Valid relationship values for validation
VALID_RELATIONSHIPS = {preset["value"] for preset in RELATIONSHIP_PRESETS}

RelationshipType = Literal[
    "spouse",
    "child",
    "parent",
    "sibling",
    "grandparent",
    "grandchild",
    "in_law",
    "friend",
    "other",
    None,
]


#: Shown as is in the form's banner, so plain words only.
CUSTOM_RELATIONSHIP_NEEDS_OTHER = "A custom relationship needs the relationship set to Other"


class UserBase(BaseModel):
    """Base user schema."""

    username: str = Field(..., min_length=3, max_length=100)
    email: EmailStr = Field(..., max_length=255)
    full_name: str | None = Field(default=None, max_length=255)


def check_password_strength(v: Any) -> Any:
    """Refuse a password that misses one of the strength rules.

    Each rule's message is fixed text, so it's a FixedRuleError: the 422 can
    say which rule failed without ever echoing the password.
    """
    if len(v) < 8:
        raise FixedRuleError("Password must be at least 8 characters long")
    if not re.search(r"[A-Z]", v):
        raise FixedRuleError("Password must contain at least one uppercase letter")
    if not re.search(r"[a-z]", v):
        raise FixedRuleError("Password must contain at least one lowercase letter")
    if not re.search(r"\d", v):
        raise FixedRuleError("Password must contain at least one digit")
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>]", v):
        raise FixedRuleError("Password must contain at least one special character")
    return v


class UserCreate(UserBase):
    """Schema for creating a new user."""

    password: str = Field(..., min_length=8, max_length=100)

    # Local accounts only, so not on the base. SSO keeps the identity provider's
    # username ("first.last"), and UserResponse reading that back through
    # this rule 500'd /auth/me for that user.
    @field_validator("username")
    @classmethod
    def validate_username(cls, v: Any) -> Any:
        """Validate username format."""
        if not re.match(r"^[a-zA-Z0-9_-]+$", v):
            raise ValueError("Username can only contain letters, numbers, underscores, and hyphens")
        return v

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: Any) -> Any:
        """Validate password strength."""
        return check_password_strength(v)


class UserSelfUpdate(BaseModel):
    """Schema for users updating their own profile. Rejects privileged fields.

    Carries no `unit_preference` (D9b). A preset written here would leave the
    eleven override columns masking it.
    Units are set through `PUT /auth/me/units` and `UnitPreferenceUpdate`,
    which writes all eleven or clears all eleven. `show_both_units` stays: it
    is a display toggle, not a choice of unit.
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr | None = Field(default=None, max_length=255)
    full_name: str | None = Field(default=None, max_length=255)
    show_both_units: bool | None = None
    time_format: str | None = Field(default=None, pattern="^(12h|24h)$")
    date_format: str | None = Field(default=None, pattern="^(mdy|dmy)$")
    # Null clears it back to the language's own mark.
    decimal_separator: str | None = Field(default=None, pattern="^(period|comma)$")
    mobile_quick_entry_enabled: bool | None = None
    # i18n preferences
    language: str | None = Field(default=None, max_length=10)
    currency_code: str | None = Field(default=None, max_length=3)
    # Country (ISO 3166-1 alpha-2); null clears it. Drives national defaults
    # (inspection cadence, pump names, tax types) for this person's vehicles.
    country: str | None = Field(default=None, max_length=2)
    # Keep the periodic technical inspection reminder up to date automatically.
    inspection_auto_schedule: bool | None = None
    # UI theme accent
    accent_color: str | None = Field(default=None, max_length=20)
    # UI theme preference
    theme: str | None = Field(default=None, max_length=10)
    # The order the dashboard opens in
    dashboard_sort: str | None = Field(default=None, max_length=16)
    # Fuel-tracking form defaults (issue #69)
    default_payment_method: str | None = Field(default=None, max_length=20)
    default_trip_type: str | None = Field(default=None, max_length=20)
    # Step-up fields, only meaningful (and only required) when the email is
    # changing on an account with a confirmed second factor. Never persisted.
    current_password: str | None = Field(default=None, max_length=100)
    two_factor_code: str | None = Field(default=None, max_length=64)

    # NOT NULL columns: omitted keeps the stored value, null is a 422.
    _no_null = reject_null(
        "email",
        "show_both_units",
        "time_format",
        "date_format",
        "mobile_quick_entry_enabled",
        "language",
        "currency_code",
        "dashboard_sort",
        "inspection_auto_schedule",
    )

    @field_validator("language")
    @classmethod
    def validate_language(cls, v: Any) -> Any:
        """Validate language against supported allowlist."""
        if v is not None and v not in SUPPORTED_LANGUAGES:
            raise ValueError("That language isn't one the app supports")
        return v

    @field_validator("country", mode="before")
    @classmethod
    def validate_country(cls, v: Any) -> Any:
        """Uppercase and check against the ISO 3166-1 alpha-2 list; null clears."""
        if v is None:
            return None
        code = normalize_country_code(str(v))
        if code is None:
            return None
        if not is_country_code(code):
            raise ValueError(UNKNOWN_COUNTRY)
        return code

    @field_validator("currency_code")
    @classmethod
    def validate_currency_code(cls, v: Any) -> Any:
        """Validate currency code against supported allowlist."""
        if v is not None and v not in SUPPORTED_CURRENCIES:
            raise ValueError("That currency isn't one the app supports")
        return v

    @field_validator("accent_color")
    @classmethod
    def validate_accent_color(cls, v: Any) -> Any:
        """Validate accent against the six-key allowlist."""
        if v is not None and v not in SUPPORTED_ACCENTS:
            raise ValueError("That accent color isn't one the app has")
        return v

    @field_validator("theme")
    @classmethod
    def validate_theme(cls, v: Any) -> Any:
        """Validate theme against the supported preferences."""
        if v is not None and v not in SUPPORTED_THEMES:
            raise ValueError("That theme isn't one the app has")
        return v

    @field_validator("dashboard_sort")
    @classmethod
    def validate_dashboard_sort(cls, v: Any) -> Any:
        """Validate against the orders the dashboard's sort menu offers."""
        if v is not None and v not in SUPPORTED_DASHBOARD_SORTS:
            raise ValueError("That dashboard order isn't one the app has")
        return v

    @field_validator("default_payment_method")
    @classmethod
    def validate_default_payment_method(cls, v: Any) -> Any:
        """Validate against the canonical PaymentMethod enum."""
        if v is not None and v not in PAYMENT_METHOD_VALUES:
            raise ValueError(UNKNOWN_PAYMENT_METHOD)
        return v

    @field_validator("default_trip_type")
    @classmethod
    def validate_default_trip_type(cls, v: Any) -> Any:
        """Validate against the canonical TripType enum."""
        if v is not None and v not in TRIP_TYPE_VALUES:
            raise ValueError(UNKNOWN_TRIP_TYPE)
        return v


class UnitPreferenceUpdate(BaseModel):
    """Schema for the dedicated unit-preference mutation (spec D9b).

    D3 requires that selecting a preset writes eleven explicit nulls in one
    step, derived from the preset rather than sent field by field, which is
    why unit preferences do not ride the generic profile route.

    The `units` field is required for `custom` and forbidden otherwise. A
    partial custom would leave some columns resolving from the base preset,
    which is the masking this phase exists to remove; a preset carrying a set
    would make the request's intent unknowable.
    """

    model_config = ConfigDict(extra="forbid")

    unit_preference: UnitPreference
    units: UnitSet | None = None
    show_both_units: bool | None = None

    # NOT NULL column: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("show_both_units")

    @model_validator(mode="after")
    def units_present_exactly_when_custom(self) -> UnitPreferenceUpdate:
        """Enforce D3's all-eleven-or-none rule."""
        is_custom = self.unit_preference == "custom"
        if is_custom and self.units is None:
            raise ValueError("A custom unit set needs every unit picked")
        if not is_custom and self.units is not None:
            raise ValueError("Units can only be picked for a custom unit set")
        return self

    def column_values(self) -> dict[str, str | None]:
        """Return the eleven ``users`` unit columns this request implies.

        Lives here, beside the validator that guarantees the invariant, rather
        than in the route. The clear case and the materialise case are two
        readings of one rule (D3), and a caller deciding between them has to
        re-derive which of ``unit_preference`` and ``units`` is authoritative.
        Reading it off ``units`` alone is correct only while
        ``units_present_exactly_when_custom`` holds; if that validator were ever
        relaxed to let ``custom`` mean "keep what I have", such a caller would
        silently take the CLEAR path, write eleven nulls, and resolve through
        ``base_preset_for("custom")`` to the imperial preset. A UK-gallon user
        pressing Custom would land on US gallons: this phase's own defect class,
        inverted. Keeping the mapping next to the invariant means the two cannot
        drift apart in separate files.

        Derived from ``UNIT_COLUMN_NAMES`` and ``UnitSet``, never hand-written,
        so a twelfth quantity extends both branches automatically.
        """
        if self.units is None:
            return dict.fromkeys(UNIT_COLUMN_NAMES, None)
        return {field_to_column(field): value for field, value in self.units.model_dump().items()}


class AdminUserUpdate(BaseModel):
    """Schema for admin updating any user. Includes privileged fields.

    Carries no `unit_preference`, for the reason `UserSelfUpdate` gives. Unlike
    that schema this one does not set `extra="forbid"`, so a stale client's key
    is ignored rather than rejected: forbidding extras here would change the
    rejection behaviour of every other admin field at the same time.
    """

    email: EmailStr | None = Field(default=None, max_length=255)
    full_name: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None
    is_admin: bool | None = None
    show_both_units: bool | None = None
    time_format: str | None = Field(default=None, pattern="^(12h|24h)$")
    date_format: str | None = Field(default=None, pattern="^(mdy|dmy)$")
    # Null clears it back to the language's own mark.
    decimal_separator: str | None = Field(default=None, pattern="^(period|comma)$")
    mobile_quick_entry_enabled: bool | None = None
    # i18n preferences
    language: str | None = Field(default=None, max_length=10)
    currency_code: str | None = Field(default=None, max_length=3)
    # UI theme accent
    accent_color: str | None = Field(default=None, max_length=20)
    # UI theme preference
    theme: str | None = Field(default=None, max_length=10)
    # Family/relationship fields
    relationship: RelationshipType = None
    relationship_custom: str | None = Field(default=None, max_length=100)
    show_on_family_dashboard: bool | None = None
    family_dashboard_order: int | None = Field(default=None, ge=0)

    # NOT NULL columns: omitted keeps the stored value, null is a 422.
    _no_null = reject_null(
        "email",
        "is_active",
        "is_admin",
        "show_both_units",
        "time_format",
        "date_format",
        "mobile_quick_entry_enabled",
        "language",
        "currency_code",
        "show_on_family_dashboard",
        "family_dashboard_order",
    )

    @field_validator("language")
    @classmethod
    def validate_language(cls, v: Any) -> Any:
        """Validate language against supported allowlist."""
        if v is not None and v not in SUPPORTED_LANGUAGES:
            raise ValueError("That language isn't one the app supports")
        return v

    @field_validator("currency_code")
    @classmethod
    def validate_currency_code(cls, v: Any) -> Any:
        """Validate currency code against supported allowlist."""
        if v is not None and v not in SUPPORTED_CURRENCIES:
            raise ValueError("That currency isn't one the app supports")
        return v

    @field_validator("accent_color")
    @classmethod
    def validate_accent_color(cls, v: Any) -> Any:
        """Validate accent against the six-key allowlist."""
        if v is not None and v not in SUPPORTED_ACCENTS:
            raise ValueError("That accent color isn't one the app has")
        return v

    @field_validator("theme")
    @classmethod
    def validate_theme(cls, v: Any) -> Any:
        """Validate theme against the supported preferences."""
        if v is not None and v not in SUPPORTED_THEMES:
            raise ValueError("That theme isn't one the app has")
        return v

    @model_validator(mode="after")
    def validate_relationship_custom(self) -> AdminUserUpdate:
        """Validate that relationship_custom is only set when relationship is 'other'."""
        if self.relationship_custom and self.relationship != "other":
            raise ValueError(CUSTOM_RELATIONSHIP_NEEDS_OTHER)
        return self


class AdminUserCreate(UserCreate):
    """Schema for admin creating a new user with additional fields."""

    relationship: RelationshipType = None
    relationship_custom: str | None = Field(default=None, max_length=100)
    show_on_family_dashboard: bool = False

    @model_validator(mode="after")
    def validate_relationship_custom(self) -> AdminUserCreate:
        """Validate that relationship_custom is only set when relationship is 'other'."""
        if self.relationship_custom and self.relationship != "other":
            raise ValueError(CUSTOM_RELATIONSHIP_NEEDS_OTHER)
        return self


class UserPasswordUpdate(BaseModel):
    """Schema for updating user password."""

    current_password: str = Field(..., min_length=1, max_length=100)
    new_password: str = Field(..., min_length=8, max_length=100)
    # Required when this account has a confirmed factor.
    two_factor_code: str | None = Field(default=None, max_length=64)

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: Any) -> Any:
        """Validate password strength."""
        return check_password_strength(v)


class AdminPasswordReset(BaseModel):
    """Schema for admin password reset."""

    new_password: str = Field(..., min_length=8, max_length=100)

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: Any) -> Any:
        """Validate password strength."""
        return check_password_strength(v)


class UserResponse(UserBase):
    """Schema for user response."""

    # Text without the input rules, so SSO's account reads back as the identity
    # provider gave it: a two-letter username, or an email at a local domain
    # that EmailStr refuses (test_response_contract).
    username: str
    email: str
    full_name: str | None = None
    id: int
    is_active: bool
    is_admin: bool
    # 'local' or 'oidc'. The admin user cards branch on it.
    auth_method: str = "local"
    # The SSO provider's display name (e.g. "Rauthy"), or None for a local
    # account. The Edit User dialog names it.
    oidc_provider: str | None = None
    # When an admin-approved SSO relink closes (naive UTC), or None if none was
    # armed. A past value means it expired unused.
    oidc_relink_until: datetime | None = None
    unit_preference: UnitPreference = "imperial"
    show_both_units: bool = False
    # Raw per-quantity overrides. NULL means "no override" (spec D3); the
    # resolved set below is what callers should format with.
    unit_distance: DistanceUnit | None = None
    unit_speed: SpeedUnit | None = None
    unit_length: LengthUnit | None = None
    unit_volume: VolumeUnit | None = None
    unit_consumption: ConsumptionUnit | None = None
    unit_pressure: PressureUnit | None = None
    unit_temperature: TemperatureUnit | None = None
    unit_mass: MassUnit | None = None
    unit_torque: TorqueUnit | None = None
    unit_tread: TreadUnit | None = None
    secondary_gallon: GallonFlavourPref | None = None
    time_format: str = "12h"
    date_format: str = "mdy"
    # None follows the language's own decimal mark.
    decimal_separator: str | None = None
    mobile_quick_entry_enabled: bool = True
    # i18n preferences
    language: str = "en"
    currency_code: str = "USD"
    # Country (ISO 3166-1 alpha-2) or None when never set; the inspection
    # auto-schedule preference (#211).
    country: str | None = None
    inspection_auto_schedule: bool = True
    # UI theme accent — None when the user has never explicitly picked one.
    accent_color: str | None = None
    # UI theme preference — None when the user has never explicitly picked one.
    theme: str | None = None
    # The order the dashboard opens in. A plain string, not narrowed: the client
    # validates it against its own menu and falls back to 'name'.
    dashboard_sort: str = DEFAULT_DASHBOARD_SORT
    # Fuel-tracking form defaults (issue #69)
    default_payment_method: str | None = None
    default_trip_type: str | None = None
    # Family/relationship fields
    relationship: str | None = None
    relationship_custom: str | None = None
    show_on_family_dashboard: bool = False
    family_dashboard_order: int = 0
    # Timestamps
    created_at: datetime
    updated_at: datetime
    last_login: datetime | None

    @field_validator(*UNIT_COLUMN_NAMES, mode="before", check_fields=False)
    @classmethod
    def discard_out_of_vocabulary_unit(cls, value: Any, info: ValidationInfo) -> Any:
        """Read a raw unit column outside its vocabulary as "no override".

        These columns carry no database CHECK, so a hand-edited row can hold
        anything. Without this, the strict `Literal | None` annotations below
        would raise before `resolve_units` ever ran, and FastAPI would turn that
        into a 500 on `/auth/me`, locking the account out of the frontend
        entirely. `None` already means "no override" (spec D3), so degrading to
        it is how the rest of the system answers this question: the field
        reports nothing stored, and `resolved_units` supplies the preset value
        for that quantity.

        `mode="before"` on purpose: coercing ahead of the Literal keeps the
        annotations strict, so the generated TypeScript still gets the narrow
        unions the frontend branches on.

        `check_fields=False` because this list is derived from UNIT_COLUMN_NAMES,
        so it can only name a field this model lacks when someone adds a twelfth
        quantity to `UnitSet` and has not yet added the matching column here.
        Pydantic would otherwise raise at class-definition time, which fails the
        whole suite at import and hides every guard written for exactly that
        moment (the arity tripwire in tests/unit/constants/test_units_vocabulary.py
        and the schema-parity tests). The reconciliation itself stays guarded by
        `test_response_exposes_all_eleven_raw_columns`.
        """
        # field_name is always one of UNIT_COLUMN_NAMES here; the default only
        # satisfies the type checker, which types it as `str | None`.
        vocabulary = _UNIT_VOCABULARIES.get(info.field_name or "", frozenset())
        return value if isinstance(value, str) and value in vocabulary else None

    @field_validator("unit_preference", mode="before")
    @classmethod
    def discard_out_of_vocabulary_unit_preference(cls, value: Any) -> Any:
        """Read an unrecognised ``unit_preference`` the way `base_preset_for`
        already does: fall back to "imperial" instead of raising.

        `unit_preference` is the twelfth field alongside the eleven raw unit
        columns above, and it sits over the same kind of unconstrained column
        (`String(20)`, no CHECK). But unlike the eleven, it has no `None`
        state to degrade to (the field is a bare `Literal`, always required),
        so it cannot reuse `discard_out_of_vocabulary_unit`'s "coerce to None"
        behaviour. `base_preset_for` (app.utils.unit_resolution) already
        answers the equivalent question for the resolver: anything that is not
        "metric" resolves to the imperial preset, including a half-written or
        hand-edited row, because imperial keeps behaviour identical to the
        historical default rather than silently flipping someone to metric.
        This validator makes the API response agree, so a corrupt column
        degrades the same way instead of 500ing `/auth/me`.

        A second, separate `field_validator` rather than folding this into
        `discard_out_of_vocabulary_unit` above: that one is deliberately
        `check_fields=False` because its field list (`UNIT_COLUMN_NAMES`) is
        derived and could, in principle, name a field this model has not
        grown yet. `"unit_preference"` is a literal, always-present field
        name with no such arity hazard, so a strict validator here is exactly
        what should catch a real typo instead of silently no-op-ing.

        `mode="before"`, matching the other validator, so the annotation
        stays the strict `Literal["imperial", "metric", "custom"]` the
        generated TypeScript needs, rather than widening to `str`.
        """
        return value if value in _UNIT_PREFERENCE_VALUES else "imperial"

    @computed_field
    @property
    def resolved_units(self) -> UnitSet:
        """The unit set that actually applies: preset base with overrides on top.

        Derived rather than stored so it cannot drift from the raw columns above.
        `resolve_units` is pure and synchronous for exactly this reason; if it
        ever needs the database, this field has to move to the route.

        This call is the only place a `UserResponse` is checked against the
        `UnitPreferenceShape` Protocol, so pyright fails here if it stops
        conforming.
        """
        return resolve_units(self)

    model_config = ConfigDict(from_attributes=True)


class LoginAuthenticated(BaseModel):
    """A complete sign-in. The credential itself is the HttpOnly cookie."""

    status: Literal["authenticated"] = "authenticated"
    user: UserResponse
    csrf_token: str
    # Returned exactly once by a complete enrollment step.
    recovery_codes: list[str] | None = None


class LoginChallenge(BaseModel):
    """Passwords succeeded; a TOTP check or enrollment is still required."""

    status: Literal["totp_required", "enrollment_required"]


LoginResponse = Annotated[
    LoginAuthenticated | LoginChallenge,
    Field(discriminator="status"),
]


class HasUsersResponse(BaseModel):
    """Public first-user check: whether anyone has registered yet."""

    has_users: bool


class LoginRequest(BaseModel):
    """Login request schema."""

    username: str = Field(..., min_length=1, max_length=100)
    password: str = Field(..., min_length=1, max_length=100)


class LoginTwoFactorRequest(BaseModel):
    """A TOTP or recovery code for a pending sign-in."""

    code: str = Field(..., min_length=1, max_length=64)


class TwoFactorSetupRequest(BaseModel):
    """Re-authenticate before starting a factor enrollment."""

    current_password: str = Field(..., min_length=1, max_length=100)


class TwoFactorCodeRequest(BaseModel):
    """A TOTP or recovery code for an account-security action."""

    code: str = Field(..., min_length=1, max_length=64)


class TwoFactorCredentialRequest(BaseModel):
    """Password plus a current factor for disabling or regenerating codes."""

    current_password: str = Field(..., min_length=1, max_length=100)
    code: str = Field(..., min_length=1, max_length=64)


class TwoFactorSetupResponse(BaseModel):
    """The pending secret and the URI used to render its QR code."""

    secret: str
    otpauth_uri: str


class TwoFactorStatusResponse(BaseModel):
    """The caller's (or an admin's target's) local factor state."""

    available: bool
    enabled: bool
    required: bool
    recovery_codes_remaining: int


class RecoveryCodesResponse(BaseModel):
    """One-time recovery codes; returned once and never retrievable again."""

    recovery_codes: list[str]


class RevokedSessionsResponse(BaseModel):
    """How many other browser sessions were signed out."""

    revoked: int

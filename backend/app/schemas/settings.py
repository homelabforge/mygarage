"""Settings Pydantic schemas for validation and serialization."""

import datetime as dt
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas._nullability import reject_null


class SettingBase(BaseModel):
    """Base setting schema."""

    value: str | None = Field(default=None, description="Setting value")
    category: str = Field(default="general", description="Setting category")
    description: str | None = Field(default=None, description="Setting description")
    encrypted: bool = Field(
        default=False,
        description=(
            "Whether the value is a secret: encrypted at rest and masked as "
            "'********' in API responses."
        ),
    )


class SettingCreate(SettingBase):
    """Schema for creating a setting."""

    key: str = Field(..., description="Setting key", min_length=1, max_length=50)


class SettingUpdate(BaseModel):
    """Schema for updating a setting."""

    value: str | None = Field(default=None, description="Setting value")
    category: str | None = Field(default=None, description="Setting category")
    description: str | None = Field(default=None, description="Setting description")
    encrypted: bool | None = Field(
        default=None, description="Whether the value is sensitive (masked in API responses)"
    )

    # NOT NULL columns: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("category", "encrypted")


class SettingResponse(SettingBase):
    """Schema for setting response."""

    key: str
    unreadable: bool = Field(
        default=False,
        description=(
            "True for a secret that is configured but can't be decrypted with the "
            "current settings key. Its value shows as '********'; saving that "
            "placeholder keeps the stored value, so restoring the right key "
            "recovers it. Re-enter the secret to replace it."
        ),
    )
    created_at: dt.datetime
    updated_at: dt.datetime

    model_config = ConfigDict(from_attributes=True)


class SettingsListResponse(BaseModel):
    """Schema for list of settings."""

    settings: list[SettingResponse]
    total: int


#: A setting key, as wide as the `settings.key` column (and `SettingCreate.key`).
SettingKey = Annotated[str, StringConstraints(min_length=1, max_length=50)]


class SettingsBatchUpdate(BaseModel):
    """Schema for batch updating settings."""

    settings: dict[SettingKey, str] = Field(
        ..., description="Dictionary of key-value pairs to update"
    )


class POIProviderCreate(BaseModel):
    """Adding a POI provider. The route keeps its own 400s for the name and key."""

    name: str = ""
    api_key: str = ""
    enabled: bool = True


class POIProviderUpdate(BaseModel):
    """Editing a POI provider: an omitted field keeps its stored value."""

    api_key: str | None = None
    enabled: bool | None = None

    # Both write settings rows a null has no meaning for.
    _no_null = reject_null("api_key", "enabled")


class SystemInfoResponse(BaseModel):
    """Schema for system information."""

    app_name: str
    app_version: str
    python_version: str
    database_url: str
    data_directory: str
    total_vehicles: int
    database_size_mb: float
    uptime_seconds: float


class SecretsStatusResponse(BaseModel):
    """Whether the secret settings can be read, for the Settings page banner.

    Computed live on each request, not from the startup sweep. Names setting
    keys and usernames, never secret values.
    """

    keyring: Literal["ok", "unavailable"] = Field(
        ...,
        description=(
            "'unavailable' when no usable settings encryption key is configured: secret "
            "settings can't be saved, and encrypted ones can't be read."
        ),
    )
    keyring_source: str | None = Field(
        default=None,
        description=(
            "Which key source broke while the keyring is unavailable: 'env' "
            "(MYGARAGE_SETTINGS_KEY), 'env_file' (MYGARAGE_SETTINGS_KEY_FILE) or 'data_dir' "
            "(the data directory's key file); null while it is usable."
        ),
    )
    unreadable_keys: list[str] = Field(
        ...,
        description=(
            "Secret setting keys, sorted, whose stored value can't be decrypted with the "
            "current keyring. Each reads as unset until its key is restored or it is re-entered."
        ),
    )
    unreadable_two_factor_users: list[str] = Field(
        default_factory=list,
        description=(
            "Usernames, sorted, whose confirmed two-factor secret can't be decrypted with the "
            "current keyring. Their authenticator codes fail until the key is restored or the "
            "factor is reset; recovery codes still work."
        ),
    )


class UploadKindLimits(BaseModel):
    """What one kind of upload accepts, as its validator checks it."""

    max_size_bytes: int = Field(..., description="The largest file accepted, in bytes.")
    extensions: list[str] = Field(
        ...,
        description="The file extensions accepted, sorted, without the leading dot.",
    )


class UploadStorageDirs(BaseModel):
    """Where uploads are stored on the server."""

    data_dir: str
    photos_dir: str
    attachments_dir: str
    documents_dir: str


class UploadLimitsResponse(BaseModel):
    """The upload limits in force, for the Settings Files tab (read-only).

    The sizes come from `MYGARAGE_MAX_UPLOAD_SIZE_MB` (photos and attachments)
    and `MYGARAGE_MAX_DOCUMENT_SIZE_MB` (documents). Each kind's file types
    come from the server's configuration, not from Settings: defaults in code,
    which the environment can override within what the MIME and content
    checks accept.
    """

    photos: UploadKindLimits
    attachments: UploadKindLimits
    documents: UploadKindLimits
    storage: UploadStorageDirs


class LlmTestResponse(BaseModel):
    """What ``POST /api/settings/test/llm`` reports (#211).

    ``vision_ok`` is null when the vision check did not run, which is the case
    while document reading is off; ``valid`` is the single verdict the card's
    button colours on.
    """

    valid: bool = Field(description="True when every check that ran succeeded")
    message: str = Field(description="A sentence for the operator, the endpoint's error included")
    text_ok: bool = Field(description="The text completion with llm_model succeeded")
    vision_ok: bool | None = Field(
        default=None,
        description="The vision completion succeeded; null when document reading is off",
    )
    model: str = Field(description="The text model that was tested")
    vision_model: str = Field(description="The vision model that was (or would be) tested")

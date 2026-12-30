"""Settings API endpoints."""

import logging
import re
import sys
import time
from collections.abc import Container
from enum import Enum
from typing import Final

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as app_settings
from app.database import engine, get_db, is_sqlite, sqlite_database_path
from app.models.settings import Setting
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.settings import (
    LlmTestResponse,
    POIProviderCreate,
    POIProviderUpdate,
    SecretsStatusResponse,
    SettingCreate,
    SettingResponse,
    SettingsBatchUpdate,
    SettingsListResponse,
    SettingUpdate,
    SystemInfoResponse,
    UploadKindLimits,
    UploadLimitsResponse,
    UploadStorageDirs,
)
from app.services import llm_client
from app.services.audit_logger import AuditLogger
from app.services.auth import get_current_admin_user
from app.services.auth_sessions import revoke_all_auth_sessions
from app.services.auth_settings import (
    AUTH_KEYS,
    AuthSettingsConflictError,
    disable_sso_for_non_sso_mode,
    ensure_local_mode_usable,
    ensure_sso_mode_usable,
    lock_auth_settings,
    lock_two_factor_policy,
    revoke_sso_sessions_if_needed,
)
from app.services.document_reader_service import reading_enabled as document_reading_enabled
from app.services.file_upload_service import (
    ATTACHMENT_UPLOAD_CONFIG,
    DOCUMENT_UPLOAD_CONFIG,
    PHOTO_UPLOAD_CONFIG,
    FileUploadConfig,
)
from app.services.oidc import MASKED_SECRET_PLACEHOLDER, display_mask_secret
from app.services.setting_rules import (
    GENERIC_WRITABLE_KEYS,
    canonical_setting_value,
    check_setting_value,
)
from app.services.settings_init import SENSITIVE_SETTING_KEYS
from app.services.settings_secrets import unreadable_two_factor_usernames
from app.services.settings_service import SettingsService
from app.services.two_factor import enforce_two_factor_policy
from app.utils.datetime_utils import utc_now
from app.utils.error_handlers import ciphertext_value_detail
from app.utils.household_time import (
    EFFECTIVE_TIMEZONE_KEY,
    household_zone,
)
from app.utils.logging_utils import sanitize_for_log
from app.utils.settings_crypto import CIPHERTEXT_PREFIX, keyring_status

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["Settings"])

# Track application start time for uptime calculation
START_TIME = time.time()


def _to_response(setting: Setting) -> SettingResponse:
    """Serialize a Setting, masking the value if the key is sensitive.

    Masking is driven by SENSITIVE_SETTING_KEYS (code), not the row's own
    `encrypted` column, which drifts. The mask is `_stored_secret_mask`'s: ""
    for an unset value, so callers can still tell "configured" from "not
    configured", and the placeholder for a secret that can't be decrypted,
    which reads as None but is still configured (D3a). `model_validate` reads
    the `unreadable` flag from the row's own property.

    `encrypted` comes from the key too, on every row: the column drifts, and a
    row the create route made reads its TEXT 'false' default back as true.
    """
    response = SettingResponse.model_validate(setting)
    response.encrypted = setting.key in SENSITIVE_SETTING_KEYS
    if response.encrypted:
        response.value = _stored_secret_mask(setting)
    return response


def _stored_secret_mask(setting: Setting | None) -> str:
    """The mask for a stored secret row: the placeholder when one is set, "" when none is.

    `_to_response` masks with it too. A secret that can't be decrypted reads as
    None but is still configured, so it shows the placeholder too (D3a).
    """
    if setting is None:
        return ""
    result = setting.decrypted()
    if result.unreadable:
        return MASKED_SECRET_PLACEHOLDER
    return display_mask_secret(result.plaintext or "")


class _KeepStored(Enum):
    """The type of `KEEP_STORED`: a one-member enum, so pyright narrows on `is`."""

    KEEP_STORED = "keep_stored"


#: "Write nothing": what `_resolve_write_value` returns for the mask placeholder.
KEEP_STORED: Final = _KeepStored.KEEP_STORED


def _resolve_write_value[V: str | None](key: str, new_value: V) -> V | _KeepStored:
    """Resolve an incoming value, honoring the mask placeholder as "keep stored".

    A client that read a masked value and saved the form unchanged sends the
    placeholder back; writing it would replace the secret with literal asterisks.
    Matching is exact — the placeholder is the only mask these endpoints emit, so
    a genuine secret that merely starts with '*' is still written normally. An
    empty string is a real clear, not a preserve.

    Returns:
        `KEEP_STORED` for the placeholder on a secret key, and the caller writes
        nothing. Writing back the decrypted copy instead would turn a secret that
        can't be decrypted (it reads as None) into a blank, destroying the
        ciphertext that the right key could still open (D3a, F-7). Otherwise
        `new_value`, unchanged.
    """
    if key in SENSITIVE_SETTING_KEYS and new_value == MASKED_SECRET_PLACEHOLDER:
        return KEEP_STORED
    return new_value


def _after_write(keys: Container[str]) -> None:
    """What a committed write of ``keys`` changes outside the settings table.

    A saved ``llm_base_url`` forgets the cached localities, so re-saving the
    same URL after its host moved makes the next vision read look it up again.
    """
    if llm_client.LLM_BASE_URL_SETTING in keys:
        llm_client.clear_locality_cache()


#: Computed and served with the public settings, never stored: the document
#: upload cap in bytes (`MYGARAGE_MAX_DOCUMENT_SIZE_MB`), so the window sticker
#: and document forms check the limit the server enforces (B5-7). Not in
#: DEFAULT_SETTINGS, so no write route accepts it.
DOCUMENT_MAX_BYTES_KEY = "document_upload_max_bytes"

#: The same for photos and attachments (`MYGARAGE_MAX_UPLOAD_SIZE_MB`).
UPLOAD_MAX_BYTES_KEY = "upload_max_bytes"


def _reject_reserved_key(key: str) -> None:
    """`effective_timezone` is computed and served, never stored (plan 4.4)."""
    if key == EFFECTIVE_TIMEZONE_KEY:
        raise HTTPException(
            status_code=422,
            detail=f"Setting '{key}' is computed and read-only",
        )


def _reject_unwritable_key(key: str) -> None:
    """Refuse a key the generic write routes do not own. Raises 422.

    Called first on all three write paths and the delete, before any lookup, so
    an unknown key is a 422 whether or not a row happens to exist. The list and
    its reasons live in `app.services.setting_rules`; the reserved-key check
    runs first so `effective_timezone` keeps its own message.
    """
    _reject_reserved_key(key)
    if key not in GENERIC_WRITABLE_KEYS:
        raise HTTPException(
            status_code=422,
            detail=f"Setting '{key}' cannot be written through this API",
        )


async def _refuse_unusable_sso(db: AsyncSession, pending: dict[str, str | None]) -> None:
    """409 when these writes would leave nobody able to sign in (S1c-01).

    That's SSO mode without usable SSO, or, with no admin who has a password, a
    switch to local mode or SSO taken away in it. Only for a request that took
    `lock_auth_settings`; `pending` holds the values the route is about to
    write, None for a row it deletes.
    """
    try:
        await ensure_sso_mode_usable(db, pending)
        await ensure_local_mode_usable(db, pending)
    except AuthSettingsConflictError as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from exc


SSO_CONFIG_SETTING_KEYS = ("oidc_enabled", "oidc_issuer_url", "oidc_client_id")


async def _sso_setting_values(db: AsyncSession) -> dict[str, str | None]:
    """The stored SSO configuration values, read as columns so the map is current."""
    result = await db.execute(
        select(Setting.key, Setting.stored_value).where(Setting.key.in_(SSO_CONFIG_SETTING_KEYS))
    )
    return {key: value for key, value in result.all()}


async def _apply_sso_side_effects(
    db: AsyncSession,
    before: dict[str, str | None],
    after: dict[str, str | None],
    request: Request,
) -> None:
    """Sign out SSO sessions when the SSO configuration changes.

    The admin making the change keeps their session, so a typo in the issuer
    or client ID can still be fixed. No session means auth_mode is none.
    """
    acting = getattr(request.state, "auth_session", None)
    await revoke_sso_sessions_if_needed(
        db, before, after, except_session_id=acting.id if acting is not None else None
    )


async def _disable_oidc_for_mode_change(
    db: AsyncSession, after: dict[str, str | None], auth_mode_changed: bool, new_mode: str
) -> None:
    """Turn OIDC off with the auth-mode write when leaving SSO mode."""
    if auth_mode_changed and await disable_sso_for_non_sso_mode(db, new_mode):
        after["oidc_enabled"] = "false"


def _reject_unwritable_value(key: str, value: str | None) -> None:
    """Refuse a settings write whose value the reader could not use.

    ★ CALLED FROM ALL THREE WRITE PATHS, not from the one the UI happens to use.
    `POST /settings`, `PUT /settings/{key}` and `POST /settings/batch` each
    write a client-chosen key, and validating one of them leaves the other two
    as back doors onto the same row. There is no single point they converge on:
    `_resolve_write_value` is called by two of the three, so this is called at
    each instead, and
    `tests/integration/routes/test_settings.py::_settings_value_write_endpoints`
    derives the list from the router so a fourth ROUTE fails there rather than
    shipping unguarded.

    ★ THAT DERIVATION WALKS THIS ROUTER AND ONLY THIS ROUTER, so it is not a
    guarantee about every writer of a settings value. One lives elsewhere:
    `BackupService.restore_settings_backup` writes an uploaded file's keys
    straight through `SettingsService.set`, and it applies this same rule at its
    own site rather than through here.

    Every caller runs `_reject_unwritable_key` first, which refuses
    `effective_timezone` (computed, never stored). A secret key given a value
    that already starts with `enc:v1:` is refused next (R2-9): the model would
    refuse it anyway, but here it is a 422 before any row is touched, which
    keeps the batch all-or-nothing. A `KEEP_STORED` resolve writes nothing, so
    callers skip this for it. The value rules shared with the restore
    (`app.services.setting_rules.check_setting_value`) run next; every refusal
    there is logged as a WARNING.

    Args:
        key: The settings key being written.
        value: The value as submitted.

    Raises:
        HTTPException: 422 when the value would not survive a read.
    """
    if key in SENSITIVE_SETTING_KEYS and value and value.startswith(CIPHERTEXT_PREFIX):
        raise HTTPException(status_code=422, detail=ciphertext_value_detail(key))
    try:
        check_setting_value(key, value)
    except ValueError as exc:
        # The message names the rule, never the value.
        logger.warning("Rejected a %s write: %s", sanitize_for_log(key), sanitize_for_log(str(exc)))
        raise HTTPException(status_code=422, detail=f"Setting '{key}' {exc}") from exc


@router.get("/public", response_model=SettingsListResponse)
async def get_public_settings(db: AsyncSession = Depends(get_db)) -> SettingsListResponse:
    """The settings every client reads at start-up. Anyone may call it, signed in or not.

    No login and no role check: the app reads it before it knows whether
    there's a user, and non-admins read it after, since `GET /settings` is
    admin-only. So it answers only the allowlisted rows that exist (auth_mode,
    app_name, theme, the feature switches, the unit and country defaults),
    never a secret, plus three read-only computed entries:
    `effective_timezone`, the household zone in effect,
    `document_upload_max_bytes`, the document upload cap, and
    `upload_max_bytes`, the photo and attachment upload cap.
    """
    # Whitelist of public settings safe for unauthenticated access
    public_keys = {
        "auth_mode",
        "app_name",
        "theme",
        "family_friends_enabled",
        # Read during frontend init by every user, not just admins. GET /settings
        # is admin-only, so serving these from there left non-admins on US gallons
        # while the admin had configured UK (every volume ~20% wrong) and hid the
        # receipt-parse / Ask My Garage panels from them entirely. These are
        # non-sensitive: a unit preference and feature flags.
        "imperial_gallon_standard",
        "llm_receipt_parse_enabled",
        "llm_garage_assistant_enabled",
        # The document import cards show only when a vision model may read a
        # photo; without it the same fields are typed by hand (#211).
        "llm_document_reading_enabled",
        # Replaces imperial_gallon_standard for clients with no user: anonymous
        # visitors and every client on an auth_mode=none instance skip /auth/me,
        # so they have no user row to resolve units from (spec D5). Non-sensitive:
        # it is a unit preference, not a credential.
        "default_unit_prefs",
        # GET /settings is admin-only, so a non-admin never saw the CarComplaints
        # link and couldn't tell NHTSA or the window sticker upload was switched
        # off. Non-sensitive: feature flags, like the llm_* ones above.
        "nhtsa_enabled",
        "carcomplaints_enabled",
        "window_sticker_enabled",
        "window_sticker_ocr_enabled",
        # Same reasoning: the country a client without a user resolves its
        # national defaults from (#211).
        "default_country",
    }

    result = await db.execute(
        select(Setting).where(Setting.key.in_(public_keys)).order_by(Setting.key)
    )
    settings = result.scalars().all()

    entries = [_to_response(s) for s in settings]
    # Computed, read-only: the zone in effect for this request. Never a
    # stored row; every write path rejects the key.
    now = utc_now()
    entries.append(
        SettingResponse(
            key=EFFECTIVE_TIMEZONE_KEY,
            value=household_zone().key,
            category="system",
            description="The household time zone in effect. Set 'timezone' to change it.",
            encrypted=False,
            created_at=now,
            updated_at=now,
        )
    )
    entries.append(
        SettingResponse(
            key=DOCUMENT_MAX_BYTES_KEY,
            value=str(app_settings.max_document_size_bytes),
            category="files",
            description="The document and window sticker upload cap in bytes. Read-only.",
            encrypted=False,
            created_at=now,
            updated_at=now,
        )
    )
    entries.append(
        SettingResponse(
            key=UPLOAD_MAX_BYTES_KEY,
            value=str(app_settings.max_upload_size_bytes),
            category="files",
            description="The photo and attachment upload cap in bytes. Read-only.",
            encrypted=False,
            created_at=now,
            updated_at=now,
        )
    )
    return SettingsListResponse(settings=entries, total=len(entries))


@router.get("", response_model=SettingsListResponse)
async def list_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Get all settings (admin only).

    Security Enhancement v2.10.0: Restricted to admin users only.
    Prevents unauthorized access to sensitive configuration including:
    - OIDC secrets
    - SMTP credentials
    - API keys
    - Authentication settings
    """
    result = await db.execute(select(Setting).order_by(Setting.key))
    settings = result.scalars().all()

    return SettingsListResponse(
        settings=[_to_response(s) for s in settings],
        total=len(settings),
    )


# POI Provider Management Endpoints


@router.get("/poi-providers")
async def get_poi_providers(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Get configured POI search providers (admin only).

    Returns ONLY providers that have been configured (have API keys).
    OSM is always included as the default fallback.

    Returns:
        List of provider configurations
    """
    from app.services.provider_usage import get_provider_usage

    providers = []

    # Provider metadata
    provider_metadata = {
        "tomtom": {
            "display_name": "TomTom Places API",
            "priority": 1,
            "api_limit": 2500,
        },
        "google_places": {
            "display_name": "Google Places",
            "priority": 2,
            "api_limit": None,  # Depends on user's Google Cloud plan
        },
        "yelp": {
            "display_name": "Yelp Fusion",
            "priority": 3,
            "api_limit": 5000,
        },
        "foursquare": {
            "display_name": "Foursquare",
            "priority": 4,
            "api_limit": None,  # Depends on user's plan
        },
    }

    # Check each provider - only include if API key exists
    for provider_name, metadata in provider_metadata.items():
        api_key_setting = await SettingsService.get(db, f"{provider_name}_api_key")
        if not api_key_setting:
            continue  # Skip if no API key configured

        enabled = await SettingsService.get_bool(db, f"{provider_name}_enabled", default=False)

        # Get usage tracking
        usage_stats = await get_provider_usage(db, provider_name)

        providers.append(
            {
                "name": provider_name,
                "display_name": metadata["display_name"],
                "enabled": enabled,
                "is_default": False,
                "api_key_configured": True,
                "api_key_masked": _stored_secret_mask(api_key_setting),
                "api_usage": usage_stats["usage"],
                "api_limit": metadata["api_limit"],
                "priority": metadata["priority"],
            }
        )

    # OSM is always available (default fallback)
    providers.append(
        {
            "name": "osm",
            "display_name": "OpenStreetMap (OSM)",
            "enabled": True,
            "is_default": True,
            "api_key_configured": True,  # No API key needed
            "api_key_masked": None,
            "api_usage": 0,
            "api_limit": None,  # Unlimited
            "priority": 99,  # Lowest priority (fallback)
        }
    )

    # Sort by priority
    providers.sort(key=lambda x: x["priority"])

    return {"providers": providers}


@router.post("/poi-providers")
async def add_poi_provider(
    provider_config: POIProviderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Add or update POI provider configuration (admin only).

    Args:
        provider_config: Provider configuration with name, api_key, enabled

    Returns:
        Updated provider configuration

    Raises:
        HTTPException: 400 if provider name invalid or API key validation fails
    """
    provider_name = provider_config.name
    api_key = provider_config.api_key
    enabled = provider_config.enabled

    if not provider_name:
        raise HTTPException(status_code=400, detail="Provider name is required")

    # Validate provider name
    valid_providers = ["tomtom", "google_places", "yelp", "foursquare"]
    if provider_name not in valid_providers:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid provider: {provider_name}. Must be one of: {', '.join(valid_providers)}",
        )

    # OSM cannot be configured (always available)
    if provider_name == "osm":
        raise HTTPException(
            status_code=400,
            detail="OSM provider cannot be configured (always available)",
        )

    # The placeholder means "keep the stored key", as on the PUT (D3a, R1-H2): writing
    # it would replace the key, readable or not, with literal asterisks. With no key
    # row it stands for no key, so the row is created blank, as the batch does.
    key_setting = f"{provider_name}_api_key"
    stored = await SettingsService.get(db, key_setting)
    resolved = _resolve_write_value(key_setting, api_key)
    if resolved is KEEP_STORED and stored is None:
        resolved = ""
    # A key left alone is masked as stored, unreadable included.
    api_key_masked = (
        _stored_secret_mask(stored) if resolved is KEEP_STORED else display_mask_secret(resolved)
    )

    # Enabling needs a key: the one sent, or the stored one the placeholder keeps.
    if enabled and not api_key_masked:
        raise HTTPException(status_code=400, detail="API key is required when enabling provider")

    # Save provider settings
    await SettingsService.set(db, f"{provider_name}_enabled", str(enabled).lower())
    if resolved is not KEEP_STORED:
        await SettingsService.set(db, key_setting, resolved)

    # Initialize usage tracking
    usage_setting = await SettingsService.get(db, f"{provider_name}_api_usage")
    if not usage_setting:
        await SettingsService.set(db, f"{provider_name}_api_usage", "0")
    # SettingsService only flushes and get_db never commits.
    await db.commit()

    logger.info(
        "Updated POI provider %s (enabled=%s)",
        sanitize_for_log(provider_name),
        sanitize_for_log(enabled),
    )

    # Return updated configuration (with masked key)
    return {
        "name": provider_name,
        "enabled": enabled,
        "api_key_masked": api_key_masked,
    }


@router.put("/poi-providers/{provider_name}")
async def update_poi_provider(
    provider_name: str,
    provider_config: POIProviderUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Update POI provider configuration (admin only).

    Args:
        provider_name: Provider name (tomtom, google_places, etc.)
        provider_config: Updated configuration with api_key, enabled

    Returns:
        Updated provider configuration

    Raises:
        HTTPException: 400 if provider name invalid
    """
    # Validate provider name
    valid_providers = ["tomtom", "google_places", "yelp", "foursquare"]
    if provider_name not in valid_providers:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid provider: {provider_name}. Must be one of: {', '.join(valid_providers)}",
        )

    # OSM cannot be configured
    if provider_name == "osm":
        raise HTTPException(
            status_code=400,
            detail="OSM provider cannot be configured (always available)",
        )

    # The body refuses an explicit null, so None here only means omitted.
    api_key = provider_config.api_key
    enabled = provider_config.enabled

    if enabled is not None:
        await SettingsService.set(db, f"{provider_name}_enabled", str(enabled).lower())

    # The placeholder means "keep the stored key": write nothing (D3a), so a key
    # that can't be decrypted survives for the right settings key to open.
    key_written = api_key is not None and api_key != MASKED_SECRET_PLACEHOLDER
    if key_written:
        await SettingsService.set(db, f"{provider_name}_api_key", api_key)
    await db.commit()

    logger.info("Updated POI provider %s", sanitize_for_log(provider_name))

    # A key left alone is masked as stored, unreadable included.
    api_key_masked = (
        display_mask_secret(api_key)
        if key_written
        else _stored_secret_mask(await SettingsService.get(db, f"{provider_name}_api_key"))
    )
    return {
        "name": provider_name,
        "enabled": enabled if enabled is not None else True,
        "api_key_masked": api_key_masked,
    }


@router.delete("/poi-providers/{provider_name}")
async def delete_poi_provider(
    provider_name: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Remove POI provider configuration (admin only).

    Args:
        provider_name: Provider name to remove

    Returns:
        None (204 No Content)

    Raises:
        HTTPException: 400 if trying to delete OSM (cannot be removed)
    """
    if provider_name == "osm":
        raise HTTPException(
            status_code=400, detail="OSM provider cannot be removed (default fallback)"
        )

    # Delete provider settings
    await SettingsService.delete(db, f"{provider_name}_enabled")
    await SettingsService.delete(db, f"{provider_name}_api_key")
    await db.commit()

    logger.info("Deleted POI provider %s", sanitize_for_log(provider_name))

    return Response(status_code=204)


@router.post("/poi-providers/{provider_name}/test")
async def test_poi_provider(
    provider_name: str,
    test_config: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Test POI provider API key (admin only).

    Makes a simple API call to validate the key works.

    Args:
        provider_name: Provider name to test
        test_config: Configuration with api_key to test

    Returns:
        dict with valid=True/False and error message if invalid

    Raises:
        HTTPException: 400 if provider name invalid
    """
    import httpx

    from app.utils.url_validation import validate_tomtom_url

    api_key = test_config.get("api_key", "")
    if not api_key:
        raise HTTPException(status_code=400, detail="API key is required for testing")

    # Test different providers
    try:
        if provider_name == "tomtom":
            # Test TomTom with simple search
            url = f"{app_settings.tomtom_api_base_url}/search/auto repair.json"
            validate_tomtom_url(url)
            params = {"key": api_key, "lat": 37.7749, "lon": -122.4194, "limit": 1}

            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()

            return {"valid": True, "message": "TomTom API key is valid"}

        elif provider_name == "google_places":
            # Test Google Places with simple search
            url = "https://maps.googleapis.com/maps/api/place/nearbysearch/json"
            params = {
                "location": "37.7749,-122.4194",
                "radius": 1000,
                "type": "car_repair",
                "key": api_key,
            }

            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, params=params)
                response.raise_for_status()
                data = response.json()

                status = data.get("status")
                if status == "OK" or status == "ZERO_RESULTS":
                    return {"valid": True, "message": "Google Places API key is valid"}
                else:
                    error_msg = data.get("error_message", "Unknown error")
                    return {"valid": False, "message": f"Google API error: {error_msg}"}

        elif provider_name == "yelp":
            # Test Yelp with simple business search
            url = "https://api.yelp.com/v3/businesses/search"
            params = {"latitude": 37.7749, "longitude": -122.4194, "limit": 1}
            headers = {"Authorization": f"Bearer {api_key}"}

            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, params=params, headers=headers)
                response.raise_for_status()

            return {"valid": True, "message": "Yelp API key is valid"}

        elif provider_name == "foursquare":
            # Test Foursquare with simple search
            url = "https://api.foursquare.com/v3/places/search"
            params = {"ll": "37.7749,-122.4194", "limit": 1}
            headers = {"Authorization": api_key}  # Foursquare doesn't use "Bearer"

            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(url, params=params, headers=headers)
                response.raise_for_status()

            return {"valid": True, "message": "Foursquare API key is valid"}

        elif provider_name == "osm":
            return {"valid": True, "message": "OSM requires no API key"}

        else:
            raise HTTPException(
                status_code=400,
                detail=f"Testing not supported for provider: {provider_name}",
            )

    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401 or e.response.status_code == 403:
            return {"valid": False, "message": "API key is invalid or unauthorized"}
        return {"valid": False, "message": f"API error: {e.response.status_code}"}
    except httpx.TimeoutException:
        logger.error(
            "Provider test timed out for %s",
            sanitize_for_log(provider_name),
        )
        return {
            "valid": False,
            "message": "Test timed out - provider may be slow or unavailable",
        }
    except httpx.ConnectError:
        logger.error(
            "Provider test connection failed for %s",
            sanitize_for_log(provider_name),
        )
        return {
            "valid": False,
            "message": "Connection failed - unable to reach provider",
        }
    except Exception as e:
        # Log the full error for debugging but return generic message to client
        logger.error(
            "Provider test failed for %s: %s",
            sanitize_for_log(provider_name),
            sanitize_for_log(str(e)),
        )
        return {
            "valid": False,
            "message": "Test failed - check server logs for details",
        }


def _upload_kind_limits(config: FileUploadConfig) -> UploadKindLimits:
    """One upload kind's limits, read from the config its validator checks against."""
    return UploadKindLimits(
        max_size_bytes=config.max_size_bytes,
        extensions=sorted(ext.removeprefix(".") for ext in config.allowed_extensions),
    )


# Declared before GET /{key}, which would otherwise take "upload-limits" as a key.
@router.get("/upload-limits", response_model=UploadLimitsResponse)
async def get_upload_limits(
    current_user: User | None = Depends(get_current_admin_user),
) -> UploadLimitsResponse:
    """The upload limits in force, read-only (admin only).

    Read from the configs the upload validators use, so it reports what an
    upload is actually checked against. The sizes are set by
    `MYGARAGE_MAX_UPLOAD_SIZE_MB` and `MYGARAGE_MAX_DOCUMENT_SIZE_MB`. Each
    kind's file types come from the server's configuration, not from
    Settings: defaults in code, which the environment can override within
    what the MIME and content checks accept.
    """
    return UploadLimitsResponse(
        photos=_upload_kind_limits(PHOTO_UPLOAD_CONFIG),
        attachments=_upload_kind_limits(ATTACHMENT_UPLOAD_CONFIG),
        documents=_upload_kind_limits(DOCUMENT_UPLOAD_CONFIG),
        # The directories each kind is written under, from the same configs.
        storage=UploadStorageDirs(
            data_dir=str(app_settings.data_dir),
            photos_dir=str(PHOTO_UPLOAD_CONFIG.base_dir),
            attachments_dir=str(ATTACHMENT_UPLOAD_CONFIG.base_dir),
            documents_dir=str(DOCUMENT_UPLOAD_CONFIG.base_dir),
        ),
    )


@router.post("/test/llm", response_model=LlmTestResponse)
async def test_llm_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
) -> LlmTestResponse:
    """Exercise the saved LLM settings once (admin only).

    Sends a one-word text completion to ``llm_base_url`` with ``llm_model``
    and, when document reading is enabled, a 64×64 image to the vision model,
    so an operator sees "text OK / vision OK" (or the endpoint's own error)
    before uploading a real document. Reads the stored settings: the card
    saves first, then tests. Writes nothing.
    """
    result = await llm_client.probe(db, check_vision=await document_reading_enabled(db))
    logger.info(
        "LLM connection test: text=%s vision=%s model=%s",
        result.text_ok,
        result.vision_ok,
        sanitize_for_log(result.model),
    )
    return LlmTestResponse(
        valid=result.valid,
        message=result.message,
        text_ok=result.text_ok,
        vision_ok=result.vision_ok,
        model=result.model,
        vision_model=result.vision_model,
    )


@router.get("/{key}", response_model=SettingResponse)
async def get_setting(
    key: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Get a specific setting by key (admin only)."""
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")

    return _to_response(setting)


@router.post("", response_model=SettingResponse, status_code=201)
async def create_setting(
    request: Request,
    setting: SettingCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Create a new setting (admin only)."""
    _reject_unwritable_key(setting.key)
    auth_key = setting.key in AUTH_KEYS
    policy_save = setting.key == "two_factor_policy"
    # A policy save takes the sign-in lock too, so every sweep's caller holds it.
    if auth_key or policy_save:
        await lock_auth_settings(db)
    if policy_save:
        await lock_two_factor_policy(db)
    # Check if setting already exists
    result = await db.execute(select(Setting).where(Setting.key == setting.key))
    existing = result.scalar_one_or_none()

    if existing:
        raise HTTPException(status_code=400, detail=f"Setting '{setting.key}' already exists")

    value = canonical_setting_value(setting.key, setting.value)
    _reject_unwritable_value(setting.key, value)
    if auth_key:
        await _refuse_unusable_sso(db, {setting.key: value})
        old_sso = await _sso_setting_values(db)
    else:
        old_sso = {}

    # Create new setting
    db_setting = Setting(
        key=setting.key,
        value=value,
        description=setting.description,
        updated_at=utc_now(),
    )

    db.add(db_setting)
    old_auth_mode = "local"
    new_auth_mode = (value if setting.key == "auth_mode" else old_auth_mode) or "local"
    old_policy = "off"
    new_policy = (value if setting.key == "two_factor_policy" else old_policy) or "off"
    auth_mode_changed = setting.key == "auth_mode" and old_auth_mode != new_auth_mode.lower()
    policy_changed = setting.key == "two_factor_policy" and old_policy != new_policy.lower()
    new_sso = dict(old_sso)
    if setting.key in SSO_CONFIG_SETTING_KEYS:
        new_sso[setting.key] = value
    # Sessions don't autoflush, so settings go out before users, as the restore writes them.
    await db.flush()
    await _disable_oidc_for_mode_change(db, new_sso, auth_mode_changed, new_auth_mode.lower())
    if auth_key:
        await _apply_sso_side_effects(db, old_sso, new_sso, request)
    if auth_mode_changed:
        await revoke_all_auth_sessions(db)
    if policy_changed:
        await enforce_two_factor_policy(db, new_policy.lower())
        await AuditLogger.log_event(
            db,
            action="two_factor_policy_changed",
            user=current_user,
            resource_type="setting",
            resource_id="two_factor_policy",
            details={"old": old_policy, "new": new_policy.lower()},
        )
    else:
        await db.commit()
    _after_write({setting.key})
    await db.refresh(db_setting)

    logger.info("Created setting: %s", sanitize_for_log(setting.key))
    return _to_response(db_setting)


@router.put("/{key}", response_model=SettingResponse)
async def update_setting(
    request: Request,
    key: str,
    setting_update: SettingUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Update a setting (admin only)."""
    _reject_unwritable_key(key)
    policy_save = key == "two_factor_policy"
    # A policy save takes the sign-in lock too, so every sweep's caller holds it.
    if key in AUTH_KEYS or policy_save:
        await lock_auth_settings(db)
    if policy_save:
        await lock_two_factor_policy(db)
    if key in AUTH_KEYS:
        old_sso = await _sso_setting_values(db)
    else:
        old_sso = {}
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")

    old_value = setting.value

    # Update fields
    update_data = setting_update.model_dump(exclude_unset=True)

    # Security: Log warning when disabling authentication
    if key == "auth_mode" and "value" in update_data:
        new_auth_mode = update_data["value"]
        if new_auth_mode == "none":
            logger.warning(
                "⚠️  SECURITY WARNING: Authentication is being disabled (auth_mode='none'). "
                "This exposes your application to unauthorized access. Use with caution!"
            )

    if "value" in update_data:
        # Popped, so the blanket loop below never writes it; put back only when
        # there is something to write.
        resolved = _resolve_write_value(key, update_data.pop("value"))
        if resolved is not KEEP_STORED:
            resolved = canonical_setting_value(key, resolved)
            _reject_unwritable_value(key, resolved)
            if key in AUTH_KEYS:
                await _refuse_unusable_sso(db, {key: resolved})
            update_data["value"] = resolved

    for field, value in update_data.items():
        setattr(setting, field, value)

    setting.updated_at = utc_now()

    old_auth_mode = ((old_value if key == "auth_mode" else None) or "local").lower()
    new_auth_mode = ((setting.value if key == "auth_mode" else None) or "local").lower()
    old_policy = ((old_value if key == "two_factor_policy" else None) or "off").lower()
    new_policy = ((setting.value if key == "two_factor_policy" else None) or "off").lower()
    auth_mode_changed = key == "auth_mode" and old_auth_mode != new_auth_mode
    policy_changed = key == "two_factor_policy" and old_policy != new_policy

    new_sso = dict(old_sso)
    if key in SSO_CONFIG_SETTING_KEYS:
        new_sso[key] = setting.value
    # Sessions don't autoflush, so settings go out before users, as the restore writes them.
    await db.flush()
    await _disable_oidc_for_mode_change(db, new_sso, auth_mode_changed, new_auth_mode)
    if key in AUTH_KEYS:
        await _apply_sso_side_effects(db, old_sso, new_sso, request)
    if auth_mode_changed:
        await revoke_all_auth_sessions(db)
    if policy_changed:
        await enforce_two_factor_policy(db, new_policy)

    if policy_changed:
        await AuditLogger.log_event(
            db,
            action="two_factor_policy_changed",
            user=current_user,
            resource_type="setting",
            resource_id="two_factor_policy",
            details={"old": old_policy, "new": new_policy},
        )
    else:
        await db.commit()
    _after_write({key})
    await db.refresh(setting)

    logger.info("Updated setting: %s", sanitize_for_log(key))
    return _to_response(setting)


@router.post("/batch", response_model=SettingsListResponse)
async def batch_update_settings(
    request: Request,
    batch: SettingsBatchUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Batch update or create multiple settings (admin only)."""

    # Security: Log warning when disabling authentication
    if "auth_mode" in batch.settings and batch.settings["auth_mode"] == "none":
        logger.warning(
            "⚠️  SECURITY WARNING: Authentication is being disabled (auth_mode='none'). "
            "This exposes your application to unauthorized access. Use with caution!"
        )

    # Before the first read, and only when a sign-in key or the policy is in it
    # (R8). A policy save takes the sign-in lock too, so every sweep's caller holds it.
    auth_batch = not AUTH_KEYS.isdisjoint(batch.settings)
    policy_save = "two_factor_policy" in batch.settings
    if auth_batch or policy_save:
        await lock_auth_settings(db)
    if policy_save:
        await lock_two_factor_policy(db)
    if auth_batch:
        old_sso = await _sso_setting_values(db)
    else:
        old_sso = {}

    # Resolve and validate EVERY key before mutating any row. A rejection raised
    # halfway through the apply loop would leave the earlier keys mutated on a
    # session the request never commits, which is a partial batch reported as a
    # failure. Two passes keep the batch all-or-nothing.
    resolved_writes: list[tuple[str, str | None, Setting | None]] = []
    old_values: dict[str, str | None] = {}
    # Rows the placeholder keeps as stored: left untouched, still in the response.
    kept: dict[str, Setting] = {}
    for key, value in batch.settings.items():
        _reject_unwritable_key(key)
        result = await db.execute(select(Setting).where(Setting.key == key))
        setting = result.scalar_one_or_none()
        old_values[key] = setting.value if setting is not None else None
        resolved = _resolve_write_value(key, value)
        if resolved is KEEP_STORED:
            if setting is not None:
                kept[key] = setting
                continue
            # Nothing stored yet, so a masked placeholder creates the row blank.
            resolved = ""
        resolved = canonical_setting_value(key, resolved)
        _reject_unwritable_value(key, resolved)
        resolved_writes.append((key, resolved, setting))

    if auth_batch:
        await _refuse_unusable_sso(db, {key: value for key, value, _ in resolved_writes})

    written: dict[str, Setting] = {}
    for key, resolved, setting in resolved_writes:
        if setting:
            # Update existing
            setting.value = resolved
            setting.updated_at = utc_now()
        else:
            setting = Setting(
                key=key,
                value=resolved,
                updated_at=utc_now(),
            )
            db.add(setting)

        written[key] = setting

    updated_settings = [written[key] if key in written else kept[key] for key in batch.settings]

    old_auth_mode = (old_values.get("auth_mode") or "local").lower()
    new_auth_mode = (
        (written["auth_mode"].value if "auth_mode" in written else None) or "local"
    ).lower()
    old_policy = (old_values.get("two_factor_policy") or "off").lower()
    new_policy = (
        (written["two_factor_policy"].value if "two_factor_policy" in written else None) or "off"
    ).lower()
    auth_mode_changed = "auth_mode" in written and old_auth_mode != new_auth_mode
    policy_changed = "two_factor_policy" in written and old_policy != new_policy

    new_sso = dict(old_sso)
    for key, resolved, _setting in resolved_writes:
        if key in SSO_CONFIG_SETTING_KEYS:
            new_sso[key] = resolved
    # Sessions don't autoflush, so settings go out before users, as the restore writes them.
    await db.flush()
    await _disable_oidc_for_mode_change(db, new_sso, auth_mode_changed, new_auth_mode)
    if auth_batch:
        await _apply_sso_side_effects(db, old_sso, new_sso, request)
    if auth_mode_changed:
        await revoke_all_auth_sessions(db)
    if policy_changed:
        await enforce_two_factor_policy(db, new_policy)

    if policy_changed:
        await AuditLogger.log_event(
            db,
            action="two_factor_policy_changed",
            user=current_user,
            resource_type="setting",
            resource_id="two_factor_policy",
            details={"old": old_policy, "new": new_policy},
        )
    else:
        await db.commit()
    _after_write(written)

    # Refresh all settings
    for setting in updated_settings:
        await db.refresh(setting)

    logger.info("Batch updated %s settings", len(updated_settings))

    return SettingsListResponse(
        settings=[_to_response(s) for s in updated_settings],
        total=len(updated_settings),
    )


@router.delete("/{key}", status_code=204)
async def delete_setting(
    request: Request,
    key: str,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Delete a setting (admin only)."""
    # Same keys as the writes: deleting the Telegram offset or the telemetry
    # retention is a write too.
    _reject_unwritable_key(key)
    if key in AUTH_KEYS:
        await lock_auth_settings(db)
        old_sso = await _sso_setting_values(db)
    else:
        old_sso = {}
    result = await db.execute(select(Setting).where(Setting.key == key))
    setting = result.scalar_one_or_none()

    if not setting:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")

    if key in AUTH_KEYS:
        await _refuse_unusable_sso(db, {key: None})

    old_auth_mode = ((setting.value if key == "auth_mode" else None) or "local").lower()
    old_policy = ((setting.value if key == "two_factor_policy" else None) or "off").lower()
    auth_mode_changed = key == "auth_mode" and old_auth_mode != "local"
    policy_changed = key == "two_factor_policy" and old_policy != "off"

    await db.delete(setting)
    new_sso = dict(old_sso)
    if key in SSO_CONFIG_SETTING_KEYS:
        new_sso.pop(key, None)
    # Sessions don't autoflush, so settings go out before users, as the restore writes them.
    await db.flush()
    await _disable_oidc_for_mode_change(db, new_sso, auth_mode_changed, "local")
    if key in AUTH_KEYS:
        await _apply_sso_side_effects(db, old_sso, new_sso, request)
    if auth_mode_changed:
        await revoke_all_auth_sessions(db)
    if policy_changed:
        await AuditLogger.log_event(
            db,
            action="two_factor_policy_changed",
            user=current_user,
            resource_type="setting",
            resource_id="two_factor_policy",
            details={"old": old_policy, "new": "off"},
        )
    else:
        await db.commit()
    _after_write({key})

    logger.info("Deleted setting: %s", sanitize_for_log(key))
    return Response(status_code=204)


@router.get("/secrets/status", response_model=SecretsStatusResponse)
async def get_secrets_status(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
) -> SecretsStatusResponse:
    """Whether the keyring is usable, and which secrets can't be decrypted (admin only).

    Computed live, so the Settings banner reflects a key fixed or a secret
    re-entered since the last start. Names setting keys and usernames only.
    """
    # One read: an unavailable keyring isn't cached, so two could disagree.
    keyring = keyring_status()
    rows = (
        (await db.execute(select(Setting).where(Setting.key.in_(SENSITIVE_SETTING_KEYS))))
        .scalars()
        .all()
    )
    # With no keyring every factor reads as unreadable and per-account resets
    # can't help, so leave it to the keyring message.
    two_factor_users = await unreadable_two_factor_usernames(db) if keyring.kid is not None else []
    return SecretsStatusResponse(
        keyring="ok" if keyring.kid is not None else "unavailable",
        keyring_source=keyring.source,
        unreadable_keys=sorted(row.key for row in rows if row.unreadable),
        unreadable_two_factor_users=two_factor_users,
    )


@router.get("/system/info", response_model=SystemInfoResponse)
async def get_system_info(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_admin_user),
):
    """Get system information and statistics (admin only)."""
    # Count total vehicles
    result = await db.execute(select(func.count(Vehicle.vin)))
    total_vehicles = result.scalar() or 0

    # Get database size and redacted URL (dialect-aware)
    if is_sqlite:
        # 2.1 percent-escapes str(engine.url), so read the path the engine opens.
        database_path = sqlite_database_path(engine.url)
        database_size_mb = (
            round(database_path.stat().st_size / (1024 * 1024), 2)
            if database_path is not None and database_path.exists()
            else 0.0
        )
        redacted_url = f"{engine.url.drivername}:///***"
    else:
        # PostgreSQL: query database size via existing connection
        size_result = await db.execute(text("SELECT pg_database_size(current_database())"))
        size_bytes = size_result.scalar() or 0
        database_size_mb = round(size_bytes / (1024 * 1024), 2)
        # Redact credentials from PostgreSQL URL
        redacted_url = re.sub(r"://[^:]+:[^@]+@", "://***:***@", str(engine.url))

    # Calculate uptime
    uptime_seconds = time.time() - START_TIME

    return SystemInfoResponse(
        app_name=app_settings.app_name,
        app_version=app_settings.app_version,
        python_version=sys.version.split()[0],
        database_url=redacted_url,
        data_directory=str(app_settings.data_dir),
        total_vehicles=total_vehicles,
        database_size_mb=database_size_mb,
        uptime_seconds=round(uptime_seconds, 0),
    )

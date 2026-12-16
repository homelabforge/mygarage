"""Settings initialization service."""

import json
import logging
from typing import NotRequired, TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings as app_settings
from app.models.settings import Setting
from app.utils.default_unit_prefs import DEFAULT_UNIT_PREFS_KEY, default_unit_prefs_for_instance
from app.utils.secret_setting_keys import SECRET_SETTING_KEYS

logger = logging.getLogger(__name__)


class SettingSeed(TypedDict):
    """One default setting. `value` is missing only where it's derived at seed time."""

    value: NotRequired[str]
    category: str
    description: str
    encrypted: bool


# Default settings with categories
DEFAULT_SETTINGS: dict[str, SettingSeed] = {
    # Application settings
    "app_version": {
        "value": app_settings.app_version,
        "category": "general",
        "description": "Application version",
        "encrypted": False,
    },
    "auth_mode": {
        "value": "none",
        "category": "security",
        "description": "Authentication mode (none, local, oidc)",
        "encrypted": False,
    },
    "two_factor_policy": {
        "value": "off",
        "category": "security",
        "description": "Require local two-factor authentication (off, admins, all)",
        "encrypted": False,
    },
    # OIDC/SSO Authentication settings
    "oidc_enabled": {
        "value": "false",
        "category": "security",
        "description": "Enable OIDC/SSO authentication",
        "encrypted": False,
    },
    "oidc_provider_name": {
        "value": "",
        "category": "security",
        "description": "OIDC provider name (e.g., Authentik, Keycloak, Auth0)",
        "encrypted": False,
    },
    "oidc_issuer_url": {
        "value": "",
        "category": "security",
        "description": "OIDC issuer/discovery URL (e.g., https://auth.example.com/application/o/mygarage/)",
        "encrypted": False,
    },
    "oidc_client_id": {
        "value": "",
        "category": "security",
        "description": "OIDC client ID",
        "encrypted": False,
    },
    "oidc_client_secret": {
        "value": "",
        "category": "security",
        "description": "OIDC client secret",
        "encrypted": True,  # Must be encrypted!
    },
    "oidc_redirect_uri": {
        "value": "",
        "category": "security",
        "description": (
            "OIDC redirect URI (callback URL). Set this to your public callback URL "
            "and register exactly that URL at your identity provider; never a "
            "wildcard. Left empty, it's built from each request's X-Forwarded-Host "
            "or Host header. Include any subpath prefix (MYGARAGE_ROOT_PATH), e.g. "
            "https://host/mygarage/api/auth/oidc/callback; it's used verbatim, not rewritten."
        ),
        "encrypted": False,
    },
    "oidc_scopes": {
        "value": "openid profile email",
        "category": "security",
        "description": "OIDC scopes to request (space-separated)",
        "encrypted": False,
    },
    "oidc_auto_create_users": {
        "value": "true",
        "category": "security",
        "description": "Automatically create users from OIDC claims on first login",
        "encrypted": False,
    },
    "oidc_admin_group": {
        "value": "",
        "category": "security",
        "description": "OIDC group name for admin users (optional, checks 'groups' claim)",
        "encrypted": False,
    },
    "oidc_username_claim": {
        "value": "preferred_username",
        "category": "security",
        "description": "OIDC claim to use for username",
        "encrypted": False,
    },
    "oidc_email_claim": {
        "value": "email",
        "category": "security",
        "description": "OIDC claim to use for email address",
        "encrypted": False,
    },
    "oidc_name_claim": {
        "value": "name",
        "category": "security",
        "description": "OIDC claim to use for full name",
        "encrypted": False,
    },
    "oidc_link_token_expire_minutes": {
        "value": "5",
        "category": "security",
        "description": "Pending link token expiration in minutes for username-based account linking",
        "encrypted": False,
    },
    "oidc_link_max_password_attempts": {
        "value": "3",
        "category": "security",
        "description": "Maximum password attempts per pending link token for username-based account linking",
        "encrypted": False,
    },
    "multi_user_enabled": {
        "value": "false",
        "category": "security",
        "description": "Enable multi-user mode (allows creating additional users beyond first admin)",
        "encrypted": False,
    },
    # NHTSA Integration
    "nhtsa_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Enable NHTSA recall integration",
        "encrypted": False,
    },
    "nhtsa_auto_check": {
        "value": "true",
        "category": "integrations",
        "description": "Automatically check for recalls on schedule",
        "encrypted": False,
    },
    "nhtsa_recall_check_interval": {
        "value": "7",
        "category": "integrations",
        "description": "Days between automatic recall checks (default: weekly)",
        "encrypted": False,
    },
    "nhtsa_last_check": {
        "value": "",
        "category": "integrations",
        "description": "Timestamp of last NHTSA recall check",
        "encrypted": False,
    },
    "nhtsa_recalls_api_url": {
        "value": "https://api.nhtsa.gov/recalls",
        "category": "integrations",
        "description": "NHTSA Recalls API base URL",
        "encrypted": False,
    },
    # RappelConso, the French product recall register (#211)
    "rappelconso_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Check RappelConso (France) for recalls of vehicles registered in France",
        "encrypted": False,
    },
    "rappelconso_api_url": {
        "value": (
            "https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/"
            "rappelconso-v2-gtin-espaces/records"
        ),
        "category": "integrations",
        "description": "RappelConso records API URL (data.economie.gouv.fr)",
        "encrypted": False,
    },
    "rappelconso_last_check": {
        "value": "",
        "category": "integrations",
        "description": "Timestamp of last RappelConso recall check",
        "encrypted": False,
    },
    # Fuel prices from the French open-data feed (#211)
    "fuel_prices_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Show the pump prices reported near a saved station (France: prix des carburants)",
        "encrypted": False,
    },
    "fuel_prices_api_url": {
        "value": (
            "https://data.economie.gouv.fr/api/explore/v2.1/catalog/datasets/"
            "prix-des-carburants-en-france-flux-instantane-v2/records"
        ),
        "category": "integrations",
        "description": "Fuel prices records API URL (data.economie.gouv.fr)",
        "encrypted": False,
    },
    # Window Sticker Integration
    "window_sticker_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Enable window sticker upload and OCR extraction",
        "encrypted": False,
    },
    "window_sticker_ocr_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Automatically extract data from uploaded window stickers using OCR",
        "encrypted": False,
    },
    # ============================================
    # Multi-Service Notification Settings
    # ============================================
    # Retry settings (global)
    "notification_retry_attempts": {
        "value": "3",
        "category": "notifications",
        "description": "Max retry attempts for high-priority notifications",
        "encrypted": False,
    },
    "notification_retry_delay": {
        "value": "2.0",
        "category": "notifications",
        "description": "Base delay between retry attempts (seconds)",
        "encrypted": False,
    },
    # ntfy service
    "ntfy_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable ntfy notifications",
        "encrypted": False,
    },
    "ntfy_server": {
        "value": "",
        "category": "notifications",
        "description": "ntfy server URL (e.g., https://ntfy.sh)",
        "encrypted": False,
    },
    "ntfy_topic": {
        # Blank, not a shared default: on a public server anyone who knows
        # the topic can read it (B2-4).
        "value": "",
        "category": "notifications",
        "description": "ntfy topic name",
        "encrypted": False,
    },
    "ntfy_token": {
        "value": "",
        "category": "notifications",
        "description": "ntfy API token (optional, for authentication)",
        "encrypted": True,
    },
    # Gotify service
    "gotify_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Gotify notifications",
        "encrypted": False,
    },
    "gotify_server": {
        "value": "",
        "category": "notifications",
        "description": "Gotify server URL",
        "encrypted": False,
    },
    "gotify_token": {
        "value": "",
        "category": "notifications",
        "description": "Gotify application token",
        "encrypted": True,
    },
    # Pushover service
    "pushover_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Pushover notifications",
        "encrypted": False,
    },
    "pushover_user_key": {
        "value": "",
        "category": "notifications",
        "description": "Pushover user key",
        "encrypted": True,
    },
    "pushover_api_token": {
        "value": "",
        "category": "notifications",
        "description": "Pushover API token",
        "encrypted": True,
    },
    # Slack service
    "slack_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Slack notifications",
        "encrypted": False,
    },
    "slack_webhook_url": {
        "value": "",
        "category": "notifications",
        "description": "Slack incoming webhook URL",
        "encrypted": True,
    },
    # Discord service
    "discord_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Discord notifications",
        "encrypted": False,
    },
    "discord_webhook_url": {
        "value": "",
        "category": "notifications",
        "description": "Discord webhook URL",
        "encrypted": True,
    },
    # Matrix service
    "matrix_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Matrix notifications",
        "encrypted": False,
    },
    "matrix_homeserver": {
        "value": "",
        "category": "notifications",
        "description": "Matrix homeserver base URL (e.g., https://matrix.example.com)",
        "encrypted": False,
    },
    "matrix_access_token": {
        "value": "",
        "category": "notifications",
        "description": "Matrix access token for the notifying account",
        "encrypted": True,
    },
    "matrix_room_id": {
        "value": "",
        "category": "notifications",
        "description": "Matrix room ID to post notifications to (e.g., !abc:example.com)",
        "encrypted": False,
    },
    # Telegram service
    "telegram_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable Telegram notifications",
        "encrypted": False,
    },
    "telegram_bot_token": {
        "value": "",
        "category": "notifications",
        "description": "Telegram bot token from @BotFather",
        "encrypted": True,
    },
    "telegram_chat_id": {
        "value": "",
        "category": "notifications",
        "description": "Telegram chat/group/channel ID",
        "encrypted": False,
    },
    "telegram_inbound_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Accept fuel commands sent to the Telegram bot (fetched by polling)",
        "encrypted": False,
    },
    "telegram_update_offset": {
        "value": "",
        "category": "notifications",
        "description": "Where Telegram fuel commands resume (bot id:next update id); written by MyGarage",
        "encrypted": False,
    },
    "webhook_ingest_token": {
        "value": "",
        "category": "integrations",
        "description": "Shared secret for POST /api/v1/webhooks/* (Home Assistant, n8n)",
        "encrypted": True,
    },
    # Email service
    "email_enabled": {
        "value": "false",
        "category": "notifications",
        "description": "Enable email notifications",
        "encrypted": False,
    },
    "email_smtp_host": {
        "value": "",
        "category": "notifications",
        "description": "SMTP server hostname",
        "encrypted": False,
    },
    "email_smtp_port": {
        "value": "587",
        "category": "notifications",
        "description": "SMTP server port",
        "encrypted": False,
    },
    "email_smtp_user": {
        "value": "",
        "category": "notifications",
        "description": "SMTP username",
        "encrypted": False,
    },
    "email_smtp_password": {
        "value": "",
        "category": "notifications",
        "description": "SMTP password",
        "encrypted": True,
    },
    "email_smtp_tls": {
        "value": "true",
        "category": "notifications",
        "description": "Use STARTTLS for SMTP connection",
        "encrypted": False,
    },
    "email_from": {
        "value": "",
        "category": "notifications",
        "description": "Email from address",
        "encrypted": False,
    },
    "email_to": {
        "value": "",
        "category": "notifications",
        "description": "Email recipient address",
        "encrypted": False,
    },
    # Event notification toggles
    "notify_recalls": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when new recalls are detected",
        "encrypted": False,
    },
    "notify_service_due": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when service is due",
        "encrypted": False,
    },
    "notify_service_overdue": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when service is overdue",
        "encrypted": False,
    },
    "notify_insurance_expiring": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when insurance is expiring",
        "encrypted": False,
    },
    "notify_warranty_expiring": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when warranty is expiring",
        "encrypted": False,
    },
    "notify_milestones": {
        "value": "false",
        "category": "notifications",
        "description": "Notify on odometer milestones",
        "encrypted": False,
    },
    "notify_insurance_days": {
        "value": "30",
        "category": "notifications",
        "description": "Days before insurance expiration to notify",
        "encrypted": False,
    },
    "notify_warranty_days": {
        "value": "30",
        "category": "notifications",
        "description": "Days before warranty expiration to notify",
        "encrypted": False,
    },
    "notify_def_low": {
        "value": "true",
        "category": "notifications",
        "description": "Notify when DEF (Diesel Exhaust Fluid) level is low",
        "encrypted": False,
    },
    # 25%: fill_level readings are coarse (quarter-tank steps), so a lower
    # threshold risks being skipped entirely between readings.
    "notify_def_low_threshold_percent": {
        "value": "25",
        "category": "notifications",
        "description": "DEF level percentage at or below which to notify",
        "encrypted": False,
    },
    # Opt-in LLM features (local/self-hosted OpenAI-compatible API)
    "llm_receipt_parse_enabled": {
        "value": "false",
        "category": "integrations",
        "description": "Enable opt-in LLM-assisted fuel receipt parsing (draft only)",
        "encrypted": False,
    },
    "llm_base_url": {
        "value": "http://127.0.0.1:11434/v1",
        "category": "integrations",
        "description": "OpenAI-compatible LLM API base URL (default: local Ollama)",
        "encrypted": False,
    },
    "llm_model": {
        "value": "llama3.2",
        "category": "integrations",
        "description": "LLM model name for receipt parse and Ask My Garage",
        "encrypted": False,
    },
    "llm_api_key": {
        "value": "",
        "category": "integrations",
        "description": "Optional API key for the LLM endpoint",
        "encrypted": True,
    },
    "llm_garage_assistant_enabled": {
        "value": "false",
        "category": "integrations",
        "description": "Enable opt-in Ask My Garage assistant (specs + diagnostics Q&A)",
        "encrypted": False,
    },
    "llm_document_reading_enabled": {
        "value": "false",
        "category": "integrations",
        "description": (
            "Read uploaded documents (registration certificate, insurance) with a vision "
            "model; images of the documents are sent to the configured LLM endpoint"
        ),
        "encrypted": False,
    },
    "llm_vision_model": {
        "value": "",
        "category": "integrations",
        "description": "Vision-capable model for document reading; blank = llm_model",
        "encrypted": False,
    },
    "llm_provider_preset": {
        "value": "custom",
        "category": "integrations",
        "description": "Which preset the LLM card shows (custom, openrouter, ollama, openai); UI only",
        "encrypted": False,
    },
    # CarComplaints Integration
    "carcomplaints_enabled": {
        "value": "true",
        "category": "integrations",
        "description": "Enable CarComplaints.com integration for vehicle issue research",
        "encrypted": False,
    },
    # TomTom Places API (Shop Discovery)
    "tomtom_enabled": {
        "value": "false",
        "category": "integrations",
        "description": "Enable TomTom Places API for shop discovery (falls back to OpenStreetMap)",
        "encrypted": False,
    },
    "tomtom_api_key": {
        "value": "",
        "category": "integrations",
        "description": "TomTom API key for Places API (2,500 free requests/day)",
        "encrypted": True,
    },
    "autoref_enabled": {
        "value": "false",
        "category": "integrations",
        "description": "Decode European VINs with AutoRef (needs an API key)",
        "encrypted": False,
    },
    "autoref_api_key": {
        "value": "",
        "category": "integrations",
        "description": "AutoRef API key (paid; a free Test plan of 50 requests/month from info@autoref.eu)",
        "encrypted": True,
    },
    # ============================================
    # LiveLink MQTT Settings
    # ============================================
    "livelink_mqtt_enabled": {
        "value": "false",
        "category": "livelink",
        "description": "Enable MQTT subscription for WiCAN devices (alternative to HTTPS POST)",
        "encrypted": False,
    },
    "livelink_mqtt_broker_host": {
        "value": "",
        "category": "livelink",
        "description": "MQTT broker hostname or IP address (e.g., 10.10.1.11 or mqtt.local)",
        "encrypted": False,
    },
    "livelink_mqtt_broker_port": {
        "value": "1883",
        "category": "livelink",
        "description": "MQTT broker port (default: 1883, TLS: 8883)",
        "encrypted": False,
    },
    "livelink_mqtt_username": {
        "value": "",
        "category": "livelink",
        "description": "MQTT broker username (optional, leave empty for anonymous)",
        "encrypted": False,
    },
    "livelink_mqtt_password": {
        "value": "",
        "category": "livelink",
        "description": "MQTT broker password (optional)",
        "encrypted": True,
    },
    "livelink_mqtt_topic_prefix": {
        "value": "wican",
        "category": "livelink",
        "description": "MQTT topic prefix (default: wican). Subscribes to {prefix}/{device_id}/#",
        "encrypted": False,
    },
    "livelink_mqtt_use_tls": {
        "value": "false",
        "category": "livelink",
        "description": "Use TLS/SSL for MQTT connection",
        "encrypted": False,
    },
    "family_friends_enabled": {
        "value": "false",
        "category": "general",
        "description": "Show Family & Friends reference vehicles on the garage (shared vehicles always appear)",
        "encrypted": False,
    },
    "auto_archive_inactive_days": {
        "value": "0",
        "category": "general",
        "description": (
            "Auto-archive vehicles with no activity after N days (0 = disabled). "
            "Applies to every vehicle on this instance, including other users'."
        ),
        "encrypted": False,
    },
    "imperial_gallon_standard": {
        "value": "us",
        "category": "general",
        "description": "Imperial gallon standard: us (3.785 L) or uk (4.546 L)",
        "encrypted": False,
    },
    # The country whose rules apply to users and vehicles that have none of
    # their own (ISO 3166-1 alpha-2, blank = none). Drives defaults only:
    # inspection cadence, fuel pump names, tax types. Never hides a feature.
    "default_country": {
        "value": "",
        "category": "general",
        "description": (
            "Default country for users and vehicles without one "
            "(ISO 3166-1 alpha-2 code, blank = none)"
        ),
        "encrypted": False,
    },
    # Instance-wide fallback for the per-user preference of the same name:
    # vehicles without an owner (auth_mode=none) read this one.
    "inspection_auto_schedule": {
        "value": "true",
        "category": "general",
        "description": (
            "Keep periodic technical inspection reminders up to date automatically "
            "for vehicles whose owner has no preference"
        ),
        "encrypted": False,
    },
    # No static "value": the seeded value is derived per instance below, from
    # the live gallon flavour. `category` and `description` must stay
    # byte-identical to what migration 093 writes, or the update branch below
    # issues a pointless UPDATE on every boot.
    "default_unit_prefs": {
        "category": "general",
        "description": (
            "Default unit set for anonymous clients and new accounts (JSON, keyed by quantity)"
        ),
        "encrypted": False,
    },
}


# Settings whose values must never leave the API in a response body, and which
# the model encrypts at rest: one set for both (D6a), so masking covers the three
# POI provider keys too. It lives in a leaf module because the model needs it
# and this module imports the model; tests/unit/utils/test_secret_setting_keys.py
# pins it to the `encrypted: True` flags above. It is deliberately NOT read from
# the `settings.encrypted` column: that column is only written when a row is
# first seeded, so rows created or updated through other paths carry stale
# values (production has an `encrypted` column holding 0, 1, and the string
# 'false'). Code is the source of truth.
SENSITIVE_SETTING_KEYS: frozenset[str] = SECRET_SETTING_KEYS


async def initialize_default_settings(db: AsyncSession) -> None:
    """Initialize default settings if they don't exist.

    Args:
        db: Database session
    """
    logger.info("Checking and initializing default settings...")

    settings_added = 0
    settings_updated = 0

    for key, config in DEFAULT_SETTINGS.items():
        # Check if setting exists
        result = await db.execute(select(Setting).where(Setting.key == key))
        setting = result.scalar_one_or_none()

        if setting is None:
            # Create new setting
            if key == DEFAULT_UNIT_PREFS_KEY:
                # This key has no static default: a created row must derive
                # from the instance's real gallon flavour. Migration 093
                # normally seeds this row correctly on the dialect that matters
                # (production SQLite runs it before this function ever
                # executes), but the key can also be removed through the
                # generic, admin-only DELETE /api/settings/{key} endpoint,
                # which has no per-key protection. Migration 093 is a one-shot,
                # stamped migration: it will never re-run to repair a deleted
                # row, so this is the only remaining path standing between a UK
                # instance and a silently-wrong US reseed (task-3 review,
                # Fix 1). See default_unit_prefs_for_instance's docstring for
                # the one-shot caveat (this does not live-track later changes
                # to imperial_gallon_standard).
                unit_set = await default_unit_prefs_for_instance(db)
                value = json.dumps(unit_set.model_dump(), sort_keys=True)
            elif "value" in config:
                value = config["value"]
            else:
                raise KeyError(key)
            setting = Setting(
                key=key,
                value=value,
                category=config["category"],
                description=config["description"],
                encrypted=config["encrypted"],
            )
            db.add(setting)
            settings_added += 1
            # A secret's value never reaches the log, even a default (Task 2 review, M4).
            logged_value = "<secret>" if key in SECRET_SETTING_KEYS else value
            logger.info("Added default setting: %s = %s", key, logged_value)
        else:
            # Update category and description if they don't match
            # (preserves user-modified values)
            needs_update = False

            if setting.category != config["category"]:
                setting.category = config["category"]
                needs_update = True

            if setting.description != config["description"]:
                setting.description = config["description"]
                needs_update = True

            if setting.encrypted != config["encrypted"]:
                setting.encrypted = config["encrypted"]
                needs_update = True

            # Special case: always update app_version
            if key == "app_version" and setting.value != app_settings.app_version:
                old_version = setting.value
                setting.value = app_settings.app_version
                needs_update = True
                logger.info(
                    "Updated app version: %s -> %s",
                    old_version,
                    app_settings.app_version,
                )

            if needs_update:
                settings_updated += 1

    await db.commit()

    logger.info(
        f"Settings initialization complete. Added: {settings_added}, Updated: {settings_updated}"
    )

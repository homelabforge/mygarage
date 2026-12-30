"""LiveLink service for token generation and device management."""

import hashlib
import ipaddress
import logging
import secrets
import socket
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.drive_session import DriveSession
from app.models.livelink_device import LiveLinkDevice
from app.models.livelink_topic_map import LiveLinkTopicMap
from app.models.odometer import OdometerRecord
from app.models.vehicle_telemetry import VehicleTelemetry, VehicleTelemetryLatest
from app.schemas.livelink import DeviceStatusType, ECUStatusType
from app.services.livelink_sources.base import Capability
from app.services.livelink_sources.presets import PRESETS
from app.services.livelink_sources.presets.sensors import (
    delete_sensor_readings,
    rename_sensor_parameters,
    stage_contents_change,
)
from app.services.livelink_sources.registry import default_registry
from app.services.session_service import SessionService
from app.services.settings_service import SettingsService
from app.utils.datetime_utils import to_naive_utc, utc_now
from app.utils.logging_utils import sanitize_for_log
from app.utils.movement_keys import is_parked_heartbeat_key, is_speed_param_key
from app.utils.odometer_units import is_odometer_param_key, is_recorded_odometer_key

logger = logging.getLogger(__name__)

#: How recently a device must have published something for "it reports no
#: readable movement" to be worth saying. A dongle left in a drawer has no
#: movement either, and is not a misconfiguration anyone can act on.
OPERATING_RECENTLY_DAYS = 7

# Token prefix for easy identification
TOKEN_PREFIX = "ll_"
TOKEN_LENGTH = 32  # 32 bytes = 256 bits of entropy

# Strong references to in-flight SD backfill tasks — prevents GC before completion.
_sd_backfill_tasks: set = set()


def enqueue_sd_backfill(device_id: str) -> None:
    """Fire-and-forget a one-shot SD backfill (non-blocking)."""
    import asyncio

    from app.tasks.livelink_tasks import run_sd_backfill  # deferred: avoids circular import

    task = asyncio.create_task(run_sd_backfill(device_id))
    _sd_backfill_tasks.add(task)
    task.add_done_callback(_sd_backfill_tasks.discard)


def _stored_odometer_unit(requested: str) -> str | None:
    """The column value for a requested unit: 'auto' clears the override."""
    return None if requested == "auto" else requested


def _stored_odometer_param_key(requested: str) -> str | None:
    """The column value for a requested key, normalised the way stored keys are; "" clears it."""
    return requested.upper().replace(" ", "_") or None


def _refuse_torque_odometer_in_miles(device: LiveLinkDevice, changes: dict[str, Any]) -> None:
    """Refuse a Torque device into, or out of, `mi` with TORQUE_ODOMETER (O-T6).

    Torque sends that total in km, always, so `mi` stores every reading 1.609x
    high. Leaving the pair through the API is refused too: the inflated history
    stays behind either way, and the repair tool fixes it and clears the unit.
    A request that keeps the pair as it is (a rename) goes through.

    Runs before the history guards, so this message wins over their generic one.
    """
    if device.kind != "torque":
        return
    unit = changes.get("odometer_unit")
    key = changes.get("odometer_param_key")
    after_unit = device.odometer_unit if unit is None else _stored_odometer_unit(unit)
    after_key = device.odometer_param_key if key is None else _stored_odometer_param_key(key)
    in_pair = device.odometer_unit == "mi" and device.odometer_param_key == "TORQUE_ODOMETER"
    if in_pair == (after_unit == "mi" and after_key == "TORQUE_ODOMETER"):
        return

    message = "Torque sends TORQUE_ODOMETER in km, so a Torque device can't read it as miles."
    # Only a device already in the pair has inflated history. On `mi` with
    # another key, its TORQUE_ODOMETER rows went in undeclared, so as km.
    if in_pair:
        message += (
            " This device has been reading it as miles, so what it stored since it was"
            " set that way is 1.609x high. Repair it with python tools/repair_wican_odometer_unit.py"
            f" --device-id {device.device_id} --key TORQUE_ODOMETER --to km (a dry run"
            " unless you add --apply), which also clears the unit."
        )
    else:
        message += " Use auto or km as the odometer unit with this parameter."
    raise ValueError(message)


class LiveLinkService:
    """Service for LiveLink token management and device operations."""

    def __init__(self, db: AsyncSession):
        """Initialize with database session."""
        self.db = db

    # =========================================================================
    # Token Management
    # =========================================================================

    @staticmethod
    def generate_token() -> str:
        """Generate a new API token.

        Returns the plaintext token (shown to user once).
        Token format: ll_<base64url-encoded-random-bytes>
        """
        random_bytes = secrets.token_urlsafe(TOKEN_LENGTH)
        return f"{TOKEN_PREFIX}{random_bytes}"

    @staticmethod
    def hash_token(token: str) -> str:
        """Hash a token for storage using SHA-256.

        API tokens are high-entropy secrets, so SHA-256 is appropriate
        (unlike passwords which need slow hashes like Argon2).
        """
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def mask_token(token: str) -> str:
        """Mask a token for display.

        Returns first 6 and last 4 characters with *** in between.
        """
        if len(token) < 12:
            return "***"
        return f"{token[:6]}***{token[-4:]}"

    async def generate_global_token(self) -> str:
        """Generate and store a new global API token.

        Returns the plaintext token (shown to user once).
        The token is immediately hashed and stored.
        """
        token = self.generate_token()
        token_hash = self.hash_token(token)

        await SettingsService.set(
            self.db,
            "livelink_global_token_hash",
            token_hash,
            category="livelink",
            description="SHA-256 hash of global LiveLink API token",
        )
        await self.db.commit()

        logger.info("Generated new global LiveLink token")
        return token

    async def validate_global_token(self, token: str) -> bool:
        """Validate a token against the stored global token hash."""
        stored_hash = await SettingsService.get(self.db, "livelink_global_token_hash")
        if not stored_hash or not stored_hash.value:
            return False

        provided_hash = self.hash_token(token)
        return secrets.compare_digest(provided_hash, stored_hash.value)

    async def generate_device_token(self, device_id: str) -> str | None:
        """Generate and store a per-device API token.

        Returns the plaintext token (shown to user once), or None if device not found.
        """
        device = await self.get_device_by_id(device_id)
        if not device:
            return None

        token = self.generate_token()
        token_hash = self.hash_token(token)

        device.device_token_hash = token_hash
        device.updated_at = utc_now()
        await self.db.commit()

        logger.info("Generated new device token for device %s", sanitize_for_log(device_id))
        return token

    async def revoke_device_token(self, device_id: str) -> bool:
        """Revoke a per-device token (falls back to global token).

        Returns True if successful, False if device not found.
        """
        device = await self.get_device_by_id(device_id)
        if not device:
            return False

        device.device_token_hash = None
        device.updated_at = utc_now()
        await self.db.commit()

        logger.info("Revoked device token for device %s", sanitize_for_log(device_id))
        return True

    async def validate_device_token(self, device_id: str, token: str) -> bool:
        """Validate a token against a device's per-device token hash."""
        device = await self.get_device_by_id(device_id)
        if not device or not device.device_token_hash:
            return False

        provided_hash = self.hash_token(token)
        return secrets.compare_digest(provided_hash, device.device_token_hash)

    async def validate_token(self, token: str, device_id: str | None = None) -> bool:
        """Validate a token (per-device first, then global).

        Args:
            token: The Bearer token to validate
            device_id: Optional device_id from payload for per-device token check

        Returns:
            True if token is valid
        """
        # Check per-device token first if device_id provided
        if device_id:
            if await self.validate_device_token(device_id, token):
                return True

        # Fall back to global token
        return await self.validate_global_token(token)

    # =========================================================================
    # Device Management
    # =========================================================================

    async def get_device_by_id(self, device_id: str) -> LiveLinkDevice | None:
        """Get a device by its device_id."""
        result = await self.db.execute(
            select(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id)
        )
        return result.scalar_one_or_none()

    async def get_device_by_vin(self, vin: str) -> LiveLinkDevice | None:
        """Most-recently-active device linked to a vehicle (a vin may have >1: WiCAN + Torque)."""
        result = await self.db.execute(
            select(LiveLinkDevice)
            .where(LiveLinkDevice.vin == vin)
            .order_by(LiveLinkDevice.last_seen.desc().nullslast())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_devices_by_vin(self, vin: str) -> list[LiveLinkDevice]:
        """Every device linked to a vehicle, most-recently-active first.

        `get_device_by_vin` returns only the first of these. Capability
        questions need all of them: a trailer carrying both a WiCAN and a
        propane gateway supports drive sessions via one and telemetry via
        both, and answering from a single device would hide whichever one
        reported second.
        """
        result = await self.db.execute(
            select(LiveLinkDevice)
            .where(LiveLinkDevice.vin == vin)
            .order_by(LiveLinkDevice.last_seen.desc().nullslast())
        )
        return list(result.scalars().all())

    async def list_devices(self) -> list[LiveLinkDevice]:
        """List all discovered devices."""
        result = await self.db.execute(
            select(LiveLinkDevice).order_by(LiveLinkDevice.created_at.desc())
        )
        return list(result.scalars().all())

    async def movement_unreadable_device_ids(self, devices: Sequence[LiveLinkDevice]) -> set[str]:
        """Device ids whose movement this codebase cannot read, by vocabulary.

        A device recording no drives is either parked, not driven yet, or
        publishing its speed under a name nothing here recognises. Only the last
        is a problem, and it is a fact about the device's KEYS, not about time:

        * it is publishing something beyond the parked battery heartbeat, and
        * none of what it publishes is a speed or an odometer this codebase
          knows.

        RPM does not count as readable, though it is a movement signal. An
        engine turning with the vehicle stationary is a remote start or a
        warm-up, so RPM opens a PENDING drive and never confirms one
        (`session_boundaries`). A device whose RPM is legible but whose speed
        arrives under an unrecognised name still records no sessions at all,
        which is precisely the cohort this names.

        Deliberately NOT ``last_movement_at IS NULL``, and not that paired with
        recent telemetry either. Both have been tried and both named entire
        fleets on the first boot after upgrading. The bare column is true for
        every device migration 098 touches, by construction. Pairing it with
        seven days of telemetry HISTORY is worse for being subtler: the column
        can only be written by telemetry arriving AFTER the migration while the
        history is almost entirely from before it, so the two halves measure
        different time bases and every device driven in the last week but not
        since the upgrade comes out flagged.

        Asking about the vocabulary removes time from the question. A device
        that has never moved is not misdescribed, because "can this be read" and
        "has this moved yet" are different questions and only the first has an
        action attached.

        One query per candidate, reading DISTINCT keys off
        `uq_telemetry_dedup` (`device_id`, `param_key`, `timestamp`) so it is an
        index-only scan returning a device's key vocabulary (tens of rows), not
        its telemetry. Candidates are filtered in Python first, from columns
        already loaded, so a fleet with nothing to answer costs no SQL at all.
        """
        cutoff = utc_now() - timedelta(days=OPERATING_RECENTLY_DAYS)
        candidates = [
            device.device_id
            for device in devices
            # A dongle dormant in a drawer publishes nothing and is not
            # misconfigured. An unset `last_seen` still asks: SD-card backfill
            # inserts telemetry without going through `store_telemetry`, so it
            # is not proof of an unused device.
            if device.enabled
            and device.vin is not None
            and (device.last_seen is None or device.last_seen >= cutoff)
        ]
        if not candidates:
            return set()

        unreadable = set()
        for device_id in candidates:
            rows = await self.db.execute(
                select(VehicleTelemetry.param_key)
                .where(VehicleTelemetry.device_id == device_id)
                .where(VehicleTelemetry.timestamp >= cutoff)
                .distinct()
            )
            keys = [key for (key,) in rows.all()]
            operating = any(not is_parked_heartbeat_key(key) for key in keys)
            readable = any(is_speed_param_key(key) or is_odometer_param_key(key) for key in keys)
            if operating and not readable:
                unreadable.add(device_id)
        return unreadable

    # =========================================================================
    # SD-Card Backfill Helpers
    # =========================================================================

    @staticmethod
    def is_private_address(address: str) -> bool:
        """True only if `address` points exclusively to a private/LAN host.

        See `address_reach`, which this answers ``== "private"`` from.
        """
        return LiveLinkService.address_reach(address) == "private"

    @staticmethod
    def address_reach(address: str) -> Literal["private", "not_private", "unresolved"]:
        """Where `address` points: only private/LAN hosts, anything else, or nowhere.

        Parses the host with urlsplit (same URL semantics the HTTP client uses;
        handles IPv6 brackets, userinfo, ports), rejects loopback/link-local/
        reserved/unspecified, and for non-IP hostnames resolves EVERY address
        and requires them all to be private, closing the over-broad-hostname
        SSRF class. Admin-only setter; defence in depth. A hostname that won't
        resolve is "unresolved", so the SD pull can say a lookup failed rather
        than that the address went public (wave B review M-6).
        """
        if not address:
            return "not_private"
        raw = address if "://" in address else f"http://{address}"
        host = urlsplit(raw).hostname  # lowercased; strips scheme/userinfo/port/[]
        if not host or host == "localhost":
            return "not_private"

        def _ip_ok(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
            return (
                ip.is_private
                and not ip.is_loopback
                and not ip.is_link_local
                and not ip.is_reserved
                and not ip.is_unspecified
            )

        try:
            return "private" if _ip_ok(ipaddress.ip_address(host)) else "not_private"
        except ValueError:
            pass  # not a literal IP: resolve the hostname and check every result

        try:
            infos = socket.getaddrinfo(host, None)
        except socket.gaierror:
            return "unresolved"
        resolved = {info[4][0] for info in infos}
        if not resolved:
            return "unresolved"
        return (
            "private" if all(_ip_ok(ipaddress.ip_address(a)) for a in resolved) else "not_private"
        )

    async def update_device_address(
        self, device_id: str, address: str | None, enabled: bool
    ) -> None:
        """Set device_address and sd_backfill_enabled on a LiveLinkDevice.

        Raises LookupError for no such device and ValueError for a kind with
        no SD card to pull (Fable F5-1), unless the call only clears both
        fields. Checked here rather than in the route so the route's tests can
        keep patching this class whole.
        """
        kind = (
            await self.db.execute(
                select(LiveLinkDevice.kind).where(LiveLinkDevice.device_id == device_id)
            )
        ).scalar_one_or_none()
        if kind is None:
            raise LookupError(f"Device {device_id} not found")
        # A pure clear always goes through, so a stray saved before this check
        # can still be removed.
        clearing = not address and not enabled
        if not clearing and Capability.SD_BACKFILL not in default_registry().capabilities_for(kind):
            raise ValueError(f"A {kind} device has no SD card to pull")
        await self.db.execute(
            update(LiveLinkDevice)
            .where(LiveLinkDevice.device_id == device_id)
            .values(device_address=address, sd_backfill_enabled=enabled)
        )
        await self.db.commit()

    async def get_device_id_by_token(self, authorization: str | None) -> str | None:
        """Resolve device ID from a telemetry-only payload (no status.device_id).

        Resolution order:
        1. If a WiCAN's per-device token matches, return that device, enabled
           or not (authoritative). Only a WiCAN: this is the WiCAN ingest, and
           a Torque phone's token must not name the phone here (carry 8).
        2. If using global token and exactly one enabled device exists, return it.
        3. Otherwise return None (ambiguous — caller should reject).

        Args:
            authorization: The Authorization header (Bearer token)

        Returns:
            device_id if unambiguously resolved, None otherwise
        """
        # Extract raw token from "Bearer <token>"
        token: str | None = None
        if authorization:
            parts = authorization.split()
            if len(parts) == 2 and parts[0].lower() == "bearer":
                token = parts[1]

        # Step 1: Try per-device token match (authoritative). A disabled
        # device's own token still names it, so the pipeline can answer
        # "disabled" and keep the units it declares (A-4).
        if token:
            token_hash = self.hash_token(token)
            result = await self.db.execute(
                select(LiveLinkDevice).where(
                    LiveLinkDevice.device_token_hash == token_hash,
                    LiveLinkDevice.kind == "wican",
                )
            )
            device = result.scalar_one_or_none()
            if device:
                return device.device_id

        # Step 2: Global token — only resolve if exactly one enabled WiCAN device.
        # Torque devices are excluded: they always carry their own per-device
        # token (Step 1), so adding a Torque source must not turn a
        # previously-unambiguous single-WiCAN install into "ambiguous".
        result = await self.db.execute(
            select(LiveLinkDevice).where(
                LiveLinkDevice.enabled.is_(True),
                LiveLinkDevice.kind == "wican",
            )
        )
        devices = list(result.scalars().all())

        if len(devices) == 1:
            return devices[0].device_id

        if len(devices) > 1:
            logger.warning(
                "Ambiguous device resolution: %d enabled WiCAN devices with global token. "
                "Use per-device tokens for multi-device setups.",
                len(devices),
            )

        return None

    async def auto_discover_device(
        self,
        device_id: str,
        hw_version: str | None = None,
        fw_version: str | None = None,
        git_version: str | None = None,
        sta_ip: str | None = None,
    ) -> tuple[LiveLinkDevice, bool]:
        """Auto-discover a new device or get existing one.

        Returns (device, is_new) tuple.
        """
        existing = await self.get_device_by_id(device_id)
        if existing:
            # Update device info from payload
            existing.hw_version = hw_version or existing.hw_version
            existing.fw_version = fw_version or existing.fw_version
            existing.git_version = git_version or existing.git_version
            existing.sta_ip = sta_ip or existing.sta_ip
            existing.updated_at = utc_now()
            return existing, False

        # Create new unlinked device
        device = LiveLinkDevice(
            device_id=device_id,
            vin=None,  # Unlinked
            hw_version=hw_version,
            fw_version=fw_version,
            git_version=git_version,
            sta_ip=sta_ip,
            device_status="online",
            ecu_status="unknown",
            enabled=True,
            last_seen=utc_now(),
        )
        self.db.add(device)
        await self.db.flush()

        logger.info("Auto-discovered new WiCAN device: %s", sanitize_for_log(device_id))
        return device, True

    async def link_device_to_vehicle(self, device_id: str, vin: str) -> bool:
        """Link a device to a vehicle.

        Returns True if successful, False if device not found.
        """
        device = await self.get_device_by_id(device_id)
        if not device:
            return False

        if vin != device.vin:
            await self._end_drive_for_relink(device)
        device.vin = vin
        device.updated_at = utc_now()
        await self.db.commit()

        logger.info(
            "Linked device %s to vehicle %s", sanitize_for_log(device_id), sanitize_for_log(vin)
        )
        return True

    async def update_device(self, device_id: str, changes: dict[str, Any]) -> LiveLinkDevice | None:
        """Update device settings.

        ``changes`` holds only the fields the request sent (``exclude_unset``).
        An omitted field keeps its value. A null or blank ``label`` clears it;
        separate parameters defaulting to None couldn't tell that from omitted,
        so a cleared label said saved and stayed. A name is stored stripped.

        ``vin``: ``""`` unlinks, None leaves the link alone. Changing it ends
        a drive in progress on the old vehicle and drops a warm-up
        (`_end_drive_for_relink`).

        ``odometer_unit`` accepts 'km', 'mi', or 'auto' to clear the override
        back to key-shape inference. None leaves the current value untouched.

        ``odometer_param_key`` names the parameter carrying this device's
        odometer. `""` clears it; None leaves it untouched. The empty string is
        this field's equivalent of odometer_unit's ``'auto'`` sentinel, and it
        is the SERVICE that maps it to NULL: if the schema coerced `""` to None
        the route could no longer tell "clear it" from "not supplied" and
        clearing would silently no-op.

        ``tank_contents`` sets what a preset sensor's tank holds, and between a
        supply and a holding tank resets its level's lines
        (`stage_contents_change`, which raises 422 for contents the device's
        preset doesn't offer and 409 when another change committed since this
        request loaded the device; the schema refuses a null). Staged last, so
        a ValueError from the checks above leaves nothing of it.

        A preset sensor's rename carries into its readings' names
        (`rename_sensor_parameters`). Everything here lands in one commit, so a
        failure anywhere leaves the device, its contents and its level's lines
        as they were.
        """
        device = await self.get_device_by_id(device_id)
        if not device:
            return None
        old_label = device.label

        _refuse_torque_odometer_in_miles(device, changes)

        if "label" in changes:
            # An emptied name box is no name. Stored as blanks it beat the
            # device id fallback, so the sensor showed up nameless.
            device.label = (changes["label"] or "").strip() or None
        vin = changes.get("vin")
        if vin is not None:
            # "" is the unlink sentinel (schemas.livelink.LiveLinkDeviceUpdate.vin).
            new_vin = vin or None
            if new_vin != device.vin:
                await self._end_drive_for_relink(device)
            device.vin = new_vin
        if "enabled" in changes:
            device.enabled = changes["enabled"]
        odometer_unit = changes.get("odometer_unit")
        if odometer_unit is not None:
            resolved = _stored_odometer_unit(odometer_unit)
            if resolved != device.odometer_unit and await self.device_has_odometer_history(device):
                raise ValueError(
                    "Odometer readings have already been recorded under this device's "
                    "current unit, by this device, or another device on this vehicle since "
                    "this one was added. Changing the unit now would leave that history in "
                    "one unit and write new readings in the other, and an inflated odometer "
                    "record is kept as a floor rather than corrected by later readings. If "
                    "the history holds raw miles from before the v2.26 conversion, convert "
                    "it first with python tools/normalize_telemetry_odometer_units.py and "
                    "tools/fix_session_odometer_units.py, then set the unit. If a WiCAN with no "
                    "unit set was read in the wrong unit, repair that key instead with "
                    "python tools/repair_wican_odometer_unit.py: --to km if it really "
                    "reports km but was read as miles, --to mi if it really reports miles "
                    "but was read as km."
                )
            device.odometer_unit = resolved

        odometer_param_key = changes.get("odometer_param_key")
        if odometer_param_key is not None:
            resolved_key = _stored_odometer_param_key(odometer_param_key)
            # Same reasoning as the unit guard above: changing which parameter
            # IS the odometer mid-stream splits the history between two keys.
            # The predicate reads the CURRENT declaration, or it falls back to
            # name matching and answers False for exactly the devices this
            # feature serves.
            if resolved_key != device.odometer_param_key and await self.device_has_odometer_history(
                device
            ):
                raise ValueError(
                    "Odometer readings have already been recorded under this device's "
                    "current parameter, by this device, or another device on this vehicle "
                    "since this one was added. Changing it now would split that history. "
                    "Normalise the stored data first, then change the parameter."
                )
            device.odometer_param_key = resolved_key

        preset = PRESETS.get(device.preset_key or "")
        # A preset sensor's readings are named after it ("Front tank level").
        if preset is not None and old_label and device.label != old_label:
            await rename_sensor_parameters(self.db, preset, device, old_label)
        if "tank_contents" in changes:
            await stage_contents_change(self.db, preset, device, changes["tank_contents"])

        device.updated_at = utc_now()
        await self.db.commit()

        return device

    async def _end_drive_for_relink(self, device: LiveLinkDevice) -> None:
        """Let go of the old vehicle's drive state before the device moves (R8).

        An open session is ended at its last movement, or the last contact when
        it has none, the way the timeout clocks would have closed it. Left open,
        it never closed, and the device's next movement on the new vehicle
        reopened a drive belonging to the old one. A pointer held on a closed
        session (awaiting a reopen) is just dropped.

        A warm-up in progress is dropped too, session or not: its baseline is
        the old car's odometer, so the new car's first reading would be judged
        against it. `pending_offline_at` stays. It's the ECU going quiet, a fact
        about the device, and its finalizer still has to mark the device offline;
        with the pointer gone it has no session to close.

        The ECU status goes back to unknown: it was the old car's, and an
        unlinked device's isn't written (carry 7). Kept `online`, the new car's
        first drive never opened in contact mode, since the detector only acts
        on a change (wave B review M-5).
        """
        SessionService.clear_movement_state(device)
        device.ecu_status = "unknown"
        if not device.current_session_id:
            return
        session = await self.db.get(DriveSession, device.current_session_id)
        if session is not None and session.ended_at is None:
            end_at = session.movement_ended_at or device.last_seen or utc_now()
            # Never before it started, or the duration goes negative.
            end_at = max(to_naive_utc(end_at), to_naive_utc(session.started_at))
            await SessionService(self.db).end_session(device, end_at)
        device.current_session_id = None

    async def device_has_odometer_history(self, device: LiveLinkDevice) -> bool:
        """Whether odometer readings were recorded that this device could have written.

        Any of: an odometer-key `vehicle_telemetry` row from the device; an
        odometer-key `vehicle_telemetry_latest` row on its VIN; a
        `source='livelink'` odometer record on its VIN. The last two survive
        `prune_old_telemetry`, so a car parked past the 90-day retention keeps
        its guard (Fable F3-1). They're keyed by VIN, so they only count from
        the device's `created_at` on: a replacement dongle isn't blocked by a
        dead one's history (Fable F4-2). A second device live on the same VIN
        still blocks it; accepted.

        Odometer keys match by the device's `odometer_param_key` when it has
        one, by name otherwise, the way the device's kind records odometers
        (`is_recorded_odometer_key`): a WiCAN by the scan, so `ODOMETER_KM`
        history counts (FW-A-r2), any other kind only its declared key, so a
        Torque phone's undeclared `TORQUE_ODOMETER` doesn't (FW-A-r3). Nor
        does the phone's declared one count for a WiCAN on the same car: the
        scan skips another source's own keys (FW-A-r4a).
        """
        declared = device.odometer_param_key
        kind = device.kind
        raw = await self.db.execute(
            select(VehicleTelemetry.param_key)
            .where(VehicleTelemetry.device_id == device.device_id)
            .distinct()
        )
        if any(is_recorded_odometer_key(key, kind, declared) for (key,) in raw.all()):
            return True
        if not device.vin:
            return False

        since = device.created_at
        latest = select(VehicleTelemetryLatest.param_key).where(
            VehicleTelemetryLatest.vin == device.vin
        )
        if since is not None:
            latest = latest.where(VehicleTelemetryLatest.timestamp >= since)
        if any(
            is_recorded_odometer_key(key, kind, declared)
            for (key,) in (await self.db.execute(latest))
        ):
            return True

        # No key or kind filter here, on purpose. The repair tool's Torque record
        # branch counts on this refusing a declaration whenever any livelink
        # record landed on the VIN since the device arrived.
        record = select(OdometerRecord.id).where(
            OdometerRecord.vin == device.vin, OdometerRecord.source == "livelink"
        )
        if since is not None:
            record = record.where(OdometerRecord.created_at >= since)
        return (await self.db.execute(record.limit(1))).first() is not None

    async def device_reported_param_keys(self, device_id: str) -> list[str]:
        """Distinct parameter keys THIS device has reported.

        Per-device on purpose. `vehicle_telemetry_latest` has no `device_id`
        column and is keyed (vin, param_key), so a per-vehicle list would offer
        a Torque phone the WiCAN dongle's `A6-ODOMETER`, which it never emits.
        """
        from app.models.vehicle_telemetry import VehicleTelemetry

        result = await self.db.execute(
            select(VehicleTelemetry.param_key)
            .where(VehicleTelemetry.device_id == device_id)
            .distinct()
            .order_by(VehicleTelemetry.param_key)
        )
        return [key for (key,) in result.all()]

    async def delete_device(self, device_id: str) -> bool:
        """Delete a device record.

        Historical telemetry, sessions, and DTCs are retained (keyed on vehicle_id),
        except a preset sensor's: its keys are its own, so its readings go with it
        (`delete_sensor_readings`).
        Returns True if device was deleted, False if not found.
        """
        device = await self.get_device_by_id(device_id)
        if not device:
            return False

        # Before the topic maps go: they name the sensor's keys.
        await delete_sensor_readings(self.db, device)

        # Topic maps are CONFIGURATION, not history. Telemetry, sessions and
        # DTCs are deliberately retained above; a mapping row for a deleted
        # device is dead weight that would keep a broker subscription alive
        # forever. The caller must also await mqtt_subscriber.reload() after
        # this commit, or the broker keeps sending topics that resolve to no
        # module.
        await self.db.execute(
            delete(LiveLinkTopicMap).where(LiveLinkTopicMap.device_id == device_id)
        )

        await self.db.delete(device)
        await self.db.commit()

        logger.info("Deleted device %s", sanitize_for_log(device_id))
        return True

    async def update_device_status(
        self,
        device_id: str,
        device_status: DeviceStatusType | None = None,
        ecu_status: ECUStatusType | None = None,
        rssi: int | None = None,
        battery_voltage: float | None = None,
        sta_ip: str | None = None,
        touch_last_seen: bool = True,
    ) -> None:
        """Update device status fields from payload.

        `touch_last_seen=False` is for a retained LWT `offline`: the broker
        replaying it is not the device talking, so `last_seen` stays put.
        """
        # Read prior state only when transitioning to "online" — keeps the extra
        # SELECT off every non-online status update.  Capture scalar values
        # before the bulk UPDATE runs so the SQLAlchemy identity-map expiry
        # that follows the UPDATE cannot corrupt our transition check.
        should_backfill = False
        if device_status == "online":
            row = await self.db.execute(
                select(
                    LiveLinkDevice.kind,
                    LiveLinkDevice.device_status,
                    LiveLinkDevice.device_address,
                    LiveLinkDevice.sd_backfill_enabled,
                ).where(LiveLinkDevice.device_id == device_id)
            )
            prior_row = row.one_or_none()
            # The kind check matters now that a generic reading says 'online':
            # a stray address on a sensor would queue a pull it can't answer.
            if (
                prior_row is not None
                and prior_row.device_status != "online"
                and prior_row.device_address
                and prior_row.sd_backfill_enabled
                and Capability.SD_BACKFILL in default_registry().capabilities_for(prior_row.kind)
            ):
                should_backfill = True

        now = utc_now()
        await self.db.execute(
            update(LiveLinkDevice)
            .where(LiveLinkDevice.device_id == device_id)
            .values(
                device_status=device_status or LiveLinkDevice.device_status,
                ecu_status=ecu_status or LiveLinkDevice.ecu_status,
                rssi=rssi if rssi is not None else LiveLinkDevice.rssi,
                battery_voltage=battery_voltage
                if battery_voltage is not None
                else LiveLinkDevice.battery_voltage,
                sta_ip=sta_ip or LiveLinkDevice.sta_ip,
                last_seen=now if touch_last_seen else LiveLinkDevice.last_seen,
                updated_at=now,
            )
        )

        if should_backfill:
            enqueue_sd_backfill(device_id)

    async def set_device_offline(self, device_id: str, clear_ecu: bool = True) -> None:
        """Mark a device offline, and its ECU too unless `clear_ecu` is False.

        The sweep passes False for a kind without DRIVE_SESSION: a sensor has
        no ECU, and none of its batches would ever reset one.
        """
        values: dict[str, Any] = {"device_status": "offline", "updated_at": utc_now()}
        if clear_ecu:
            values["ecu_status"] = "offline"
        await self.db.execute(
            update(LiveLinkDevice).where(LiveLinkDevice.device_id == device_id).values(**values)
        )

    # =========================================================================
    # Settings Helpers
    # =========================================================================

    async def is_enabled(self) -> bool:
        """Check if LiveLink is globally enabled."""
        return await SettingsService.get_bool(self.db, "livelink_enabled", default=False)

    async def get_session_timeout_minutes(self) -> int:
        """Get session timeout in minutes."""
        setting = await SettingsService.get(self.db, "livelink_session_timeout_minutes")
        return int(setting.value) if setting and setting.value else 5

    async def get_device_offline_timeout_minutes(self) -> int:
        """Get device offline timeout in minutes."""
        setting = await SettingsService.get(self.db, "livelink_device_offline_timeout_minutes")
        return int(setting.value) if setting and setting.value else 15

    async def get_retention_days(self) -> int:
        """Get telemetry retention period in days."""
        setting = await SettingsService.get(self.db, "livelink_telemetry_retention_days")
        return int(setting.value) if setting and setting.value else 90

    async def get_alert_cooldown_minutes(self) -> int:
        """Get alert cooldown period in minutes."""
        setting = await SettingsService.get(self.db, "livelink_alert_cooldown_minutes")
        return int(setting.value) if setting and setting.value else 30

    async def get_session_gap_minutes(self) -> int:
        """Minutes stationary-but-connected before a stop becomes a separate drive.

        Its own setting, NOT the session timeout. The two answer different
        questions -- "has this device gone quiet?" is not "was that the same
        drive?" -- and conflating them means an admin cannot fix trip grouping
        without also changing failure detection.

        Five minutes would also be actively wrong for the vehicles the movement
        predicate exists to rescue. An ICE vehicle idling at a light keeps RPM
        and survives a movement-measured timeout; a stationary EV reports
        neither speed nor RPM, so every EV stop over five minutes -- a
        drive-through, a school pickup, a charging stop, a drawbridge -- would
        split the drive.

        Governs BOTH the live path and SD replay, so a drive that arrived off
        the card and a live drive are cut the same way.
        """
        setting = await SettingsService.get(self.db, "livelink_session_gap_minutes")
        return int(setting.value) if setting and setting.value else 15

    async def get_session_boundary_mode(self) -> str:
        """``'movement'`` (default) or ``'contact'`` (the pre-v3.3.0 rule).

        An escape hatch, not a feature. For a device whose signals nothing
        recognises, ``contact`` keeps producing REAL drives rather than phantom
        ones -- and it gives an operator a way to bisect a bad upgrade on an
        instance where downgrading is not possible.
        """
        setting = await SettingsService.get(self.db, "livelink_session_boundary_mode")
        value = (setting.value or "").strip().lower() if setting else ""
        return value if value in {"movement", "contact"} else "movement"

    async def get_session_grace_period_seconds(self) -> int:
        """Get session grace period in seconds (0 = disabled)."""
        setting = await SettingsService.get(self.db, "livelink_session_grace_period_seconds")
        return int(setting.value) if setting and setting.value else 60

    async def set_pending_offline(self, device_id: str) -> None:
        """Mark a device as pending offline (grace period started)."""
        await self.db.execute(
            update(LiveLinkDevice)
            .where(LiveLinkDevice.device_id == device_id)
            .values(
                pending_offline_at=utc_now(),
                updated_at=utc_now(),
            )
        )

    async def clear_pending_offline(self, device_id: str) -> None:
        """Clear pending offline state (device recovered)."""
        await self.db.execute(
            update(LiveLinkDevice)
            .where(LiveLinkDevice.device_id == device_id)
            .values(
                pending_offline_at=None,
                updated_at=utc_now(),
            )
        )

    async def get_devices_pending_offline(self) -> list[LiveLinkDevice]:
        """Get all devices with pending offline state."""
        result = await self.db.execute(
            select(LiveLinkDevice).where(
                LiveLinkDevice.pending_offline_at.isnot(None),
            )
        )
        return list(result.scalars().all())

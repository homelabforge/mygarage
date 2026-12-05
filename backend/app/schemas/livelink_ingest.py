"""Pydantic schemas for WiCAN payload ingestion.

These schemas validate the incoming HTTPS POST payloads from WiCAN devices.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator

from app.schemas.livelink import ECUStatusType
from app.utils.autopid_normalizer import normalize_autopid_data
from app.utils.datetime_utils import to_naive_utc


class WiCANConfigEntry(BaseModel):
    """Schema for a single parameter config entry from WiCAN.

    Example:
        {"class": "temperature", "unit": "°C"}
    """

    param_class: str | None = Field(default=None, alias="class", description="Parameter class")
    unit: str | None = Field(default=None, description="Unit of measurement")

    model_config = {"populate_by_name": True}


class WiCANStatus(BaseModel):
    """Schema for WiCAN device status block.

    Example:
        {
            "device_id": "aabbccddeeff",
            "fw_version": "4.45",
            "git_version": "v4.45p",
            "hw_version": "WiCAN-OBD-PRO",
            "ecu_status": "online",
            "sta_ip": "192.168.1.50",
            "battery_voltage": 12.6,
            "rssi": -45
        }
    """

    device_id: str = Field(..., description="Device ID (12-char hex from MAC)")
    fw_version: str | None = Field(default=None, description="Firmware version")
    git_version: str | None = Field(default=None, description="Git version tag")
    hw_version: str | None = Field(default=None, description="Hardware version")
    ecu_status: ECUStatusType = Field(default="unknown", description="ECU status: online/offline")
    sta_ip: str | None = Field(default=None, description="Device IP on local network")
    battery_voltage: float | None = Field(default=None, description="Vehicle battery voltage")
    rssi: int | None = Field(default=None, description="WiFi signal strength")

    @field_validator("device_id")
    @classmethod
    def validate_device_id(cls, v: str) -> str:
        """Validate and normalize device ID."""
        # Strip whitespace and convert to lowercase
        v = v.strip().lower()
        # Remove any colons or dashes (some devices include MAC separators)
        v = v.replace(":", "").replace("-", "")
        if len(v) < 6 or len(v) > 20:
            raise ValueError("A device ID is 6 to 20 characters")
        return v

    @field_validator("ecu_status", mode="before")
    @classmethod
    def validate_ecu_status(cls, v: object) -> object:
        """Normalize ECU status to known values."""
        # Before the Literal, so a device's "ON" still lands. Anything that
        # isn't text goes through untouched and the Literal 422s it.
        if not isinstance(v, str):
            return v
        v = v.strip().lower()
        if v in ("online", "on", "1", "true"):
            return "online"
        elif v in ("offline", "off", "0", "false"):
            return "offline"
        return "unknown"

    @field_validator("fw_version", "hw_version", "git_version", "sta_ip", mode="before")
    @classmethod
    def blank_means_unsaid(cls, v: object) -> object:
        """Turn a blank version or IP into None."""
        # A blank is the device not saying. Stored as '', a firmware version
        # sorted below every release and got an update notice for each one.
        # Same rule as ecu_status: anything that isn't text goes through untouched.
        if isinstance(v, str) and not v.strip():
            return None
        return v


class WiCANPayload(BaseModel):
    """Schema for complete WiCAN HTTPS POST payload.

    WiCAN devices send two types of payloads:
    1. Status payloads (include device info), with `config` on the first POST
       after a cold boot (upstream v1.2 sends `status` + `config` once per boot)
    2. Telemetry-only payloads (just autopid_data) - sent every cycle

    Example with status:
        {
            "autopid_data": {"ENGINE_RPM": 2150, "SPEED": 65},
            "status": {"device_id": "aabbccddeeff", "ecu_status": "online"}
        }

    Example telemetry-only:
        {
            "autopid_data": {"0C-EngineRPM": 750, "0D-VehicleSpeed": 0}
        }
    """

    autopid_data: dict[str, float | int | str | None] = Field(
        ..., description="Decoded OBD2 parameter values"
    )
    config: dict[str, WiCANConfigEntry] = Field(
        default_factory=dict, description="Parameter metadata"
    )
    status: WiCANStatus | None = Field(
        default=None, description="Device status (optional; sent with config once per cold boot)"
    )

    # Optional timestamp for future replay/buffer support
    timestamp: datetime | None = Field(
        default=None,
        description="Optional device timestamp for replay support; naive values are read as UTC",
    )

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, v: datetime | None) -> datetime | None:
        """Store the UTC wall clock: the telemetry columns are naive UTC."""
        return to_naive_utc(v) if v is not None else None

    @field_validator("autopid_data", mode="before")
    @classmethod
    def validate_autopid_data(
        cls,
        v: Any,
    ) -> dict[str, float | int | str | None]:
        """Validate and normalize autopid_data values.

        Accepts flat, grouped, and array-grouped formats.
        Numeric values are preserved. String values are preserved
        only for allowlisted keys (e.g., DIAGNOSTIC_TROUBLE_CODES).
        All other non-numeric values are silently dropped.
        """
        if not isinstance(v, (dict, list)):
            raise ValueError("The readings have to be a list or a set of named values")
        return normalize_autopid_data(v)


class IngestError(BaseModel):
    """Schema for ingestion error response."""

    success: bool = Field(default=False)
    error: str = Field(..., description="Error message")
    error_code: str = Field(..., description="Error code for client handling")

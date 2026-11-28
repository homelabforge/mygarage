"""Pydantic schemas for Odometer Record operations.

Canonical units (since v2.26.2): kilometers (Decimal NUMERIC(10,2)).
"""

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.schemas._nullability import reject_null


class OdometerRecordBase(BaseModel):
    """Base odometer record schema with common fields."""

    date: date_type = Field(..., description="Reading date")
    odometer_km: Decimal = Field(
        ..., description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    notes: str | None = Field(default=None, description="Additional notes")


class OdometerRecordCreate(OdometerRecordBase):
    """Schema for creating a new odometer record."""

    vin: str = Field(..., description="Vehicle VIN", min_length=17, max_length=17)

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "vin": "ML32A5HJ9KH009478",
                    "date": "2025-01-15",
                    "odometer_km": 72420.33,
                    "notes": "Monthly reading",
                }
            ]
        }
    }


class OdometerRecordUpdate(BaseModel):
    """Schema for updating an existing odometer record."""

    date: date_type | None = Field(default=None, description="Reading date")
    odometer_km: Decimal | None = Field(
        default=None, description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    notes: str | None = Field(default=None, description="Additional notes")

    # NOT NULL columns: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("date", "odometer_km")

    model_config = {
        "json_schema_extra": {"examples": [{"odometer_km": 72420.33, "notes": "Corrected reading"}]}
    }


class OdometerRecordResponse(OdometerRecordBase):
    """Schema for odometer record response."""

    # No input bounds, so a stored reading past today's rules still reads
    # instead of 500ing (test_response_contract).
    odometer_km: Decimal = Field(..., description="Odometer reading in kilometers")
    id: int
    vin: str
    source: str = Field(..., description="Where the reading came from: manual, livelink, fuel...")
    synced: bool = Field(
        ..., description="A source record owns this reading, so editing that record moves it"
    )
    created_at: datetime

    # The column is nullable on old installs, and a NULL there was always a hand entry.
    @field_validator("source", mode="before")
    @classmethod
    def _null_source_is_manual(cls, value: object) -> object:
        return "manual" if value is None else value

    model_config = {
        "from_attributes": True,
        "json_schema_extra": {
            "examples": [
                {
                    "id": 1,
                    "vin": "ML32A5HJ9KH009478",
                    "date": "2025-01-15",
                    "odometer_km": 72420.33,
                    "notes": "Monthly reading",
                    "source": "manual",
                    "synced": False,
                    "created_at": "2025-01-15T09:00:00",
                }
            ]
        },
    }


class OdometerRecordListResponse(BaseModel):
    """Schema for odometer record list response."""

    records: list[OdometerRecordResponse]
    total: int
    latest_odometer_km: Decimal | None = Field(
        default=None, description="Most recent odometer reading in kilometers"
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "records": [
                        {
                            "id": 1,
                            "vin": "ML32A5HJ9KH009478",
                            "date": "2025-01-15",
                            "odometer_km": 72420.33,
                            "notes": "Monthly reading",
                            "source": "manual",
                            "synced": False,
                            "created_at": "2025-01-15T09:00:00",
                        }
                    ],
                    "total": 1,
                    "latest_odometer_km": 72420.33,
                }
            ]
        }
    }


class NearestOdometerResponse(BaseModel):
    """The reading closest to a requested day, for the tire dialogs' suggestion."""

    date: date_type
    odometer_km: Decimal
    source: str
    #: Signed days from the requested date to the reading. Negative is before.
    days_away: int

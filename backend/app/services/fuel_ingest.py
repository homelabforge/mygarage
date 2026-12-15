"""Creating a fuel record from an outside source: the fuel webhook and Telegram.

Moved out of ``routes/webhooks.py`` so the Telegram poller, a service, does not
import a route module's private helpers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date as date_type
from decimal import Decimal
from typing import Any, Self

from fastapi import HTTPException, status
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.fuel import FUEL_GRADE_VALUES, FUEL_TYPE_VALUES
from app.models.fuel import FuelRecord
from app.models.vehicle import Vehicle
from app.schemas._money import OptionalMoney, OptionalUnitPrice
from app.schemas.fuel import (
    CHARGE_LEVEL_VALUES,
    CHARGE_LOCATION_VALUES,
    DIESEL_GRADE_VALUES,
    PRICE_BASIS_VALUES,
    _validate_charge_level,
    _validate_charge_location,
    _validate_diesel_grade,
    _validate_fuel_grade,
    _validate_fuel_type_enum,
    _validate_octane,
    _validate_price_basis,
)
from app.services.fuel_side_effects import apply_fuel_record_side_effects
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.household_time import household_today


def _one_of(values: tuple[str, ...]) -> str:
    """A field description naming what it takes, for /openapi.json: the 422 doesn't list it."""
    return "One of: " + ", ".join(values)


class WebhookVehicleRef(BaseModel):
    """Which vehicle a webhook names: `vin` (a VIN or nickname, as before), or
    `vehicle` (a nickname, serial, HIN or asset tag, up to 100 characters), for
    equipment without a VIN (#226). One of the two is required."""

    vin: str | None = Field(default=None, max_length=17)
    vehicle: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _one_reference(self) -> Self:
        if not (self.vin or "").strip() and not (self.vehicle or "").strip():
            raise ValueError("Say which vehicle: give its VIN or its name")
        return self

    @property
    def vehicle_ref(self) -> str:
        """The reference to resolve: `vin` when given, else `vehicle`."""
        return (self.vin or "").strip() or (self.vehicle or "").strip()


class WebhookFuelPayload(WebhookVehicleRef):
    """Inbound fuel/charge payload.

    Numeric bounds mirror FuelRecordBase. Without them SQLite stores an absurd
    value silently, and on PostgreSQL the driver raises a DataError that
    surfaces as a 500 rather than a 4xx.

    Unlike FuelRecordCreate, odometer and amount are both optional: a charge
    session legitimately arrives with neither.
    """

    date: date_type | None = None
    odometer_km: Decimal | None = Field(default=None, ge=0, le=99999999.99)
    liters: Decimal | None = Field(default=None, ge=0, le=9999.999)
    kwh: Decimal | None = Field(default=None, ge=0, le=99999.999)
    cost: OptionalMoney = None
    price_per_unit: OptionalUnitPrice = None
    price_basis: str | None = Field(
        default=None, max_length=12, description=_one_of(PRICE_BASIS_VALUES)
    )
    is_full_tank: bool = True
    notes: str | None = None
    soc_start_pct: Decimal | None = Field(default=None, ge=0, le=100)
    soc_end_pct: Decimal | None = Field(default=None, ge=0, le=100)
    charge_level: str | None = Field(
        default=None, max_length=10, description=_one_of(CHARGE_LEVEL_VALUES)
    )
    charge_location: str | None = Field(
        default=None, max_length=20, description=_one_of(CHARGE_LOCATION_VALUES)
    )
    battery_soh_pct: Decimal | None = Field(default=None, ge=0, le=100)
    fuel_type_used: str | None = Field(
        default=None, max_length=20, description=_one_of(FUEL_TYPE_VALUES)
    )
    # #164 — same validators as the fuel input schemas.
    octane: int | None = Field(default=None, description="A whole number from 50 to 150")
    diesel_grade: str | None = Field(
        default=None, max_length=10, description=_one_of(DIESEL_GRADE_VALUES)
    )

    @field_validator("octane")
    @classmethod
    def _check_octane(cls, v: int | None) -> int | None:
        return _validate_octane(v)

    @field_validator("diesel_grade")
    @classmethod
    def _check_diesel_grade(cls, v: str | None) -> str | None:
        return _validate_diesel_grade(v)

    # #211 — EN 16942 pump label, same validator as the fuel input schemas.
    fuel_grade: str | None = Field(
        default=None,
        max_length=10,
        description="An EN 16942 pump label, any case. " + _one_of(FUEL_GRADE_VALUES),
    )

    @field_validator("fuel_grade")
    @classmethod
    def _check_fuel_grade(cls, v: str | None) -> str | None:
        return _validate_fuel_grade(v)

    @field_validator("charge_level")
    @classmethod
    def _check_charge_level(cls, v: str | None) -> str | None:
        return _validate_charge_level(v)

    @field_validator("charge_location")
    @classmethod
    def _check_charge_location(cls, v: str | None) -> str | None:
        return _validate_charge_location(v)

    # Nothing on the read side checks these, so this is what keeps a typo out
    # of the database.
    @field_validator("price_basis")
    @classmethod
    def _check_price_basis(cls, v: str | None) -> str | None:
        return _validate_price_basis(v)

    @field_validator("fuel_type_used")
    @classmethod
    def _check_fuel_type_used(cls, v: str | None) -> str | None:
        return _validate_fuel_type_enum(v)


async def resolve_vehicle(db: AsyncSession, vin_or_nick: str) -> Vehicle:
    """The vehicle a VIN, a nickname or an identifier names (case ignored but for the VIN).

    The identifier (a tractor's serial, a boat's HIN, #226) is tried last.
    Raises ``HTTPException`` 404 when nothing matches and 409 when a nickname
    or an identifier matches more than one vehicle.
    """
    key = vin_or_nick.strip()
    result = await db.execute(select(Vehicle).where(Vehicle.vin == key.upper()))
    vehicle = result.scalar_one_or_none()
    if vehicle:
        return vehicle
    result = await db.execute(
        select(Vehicle).where(func.lower(Vehicle.nickname) == key.lower()).limit(2)
    )
    matches = result.scalars().all()
    if len(matches) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Ambiguous nickname '{vin_or_nick}' matches multiple vehicles; use VIN instead",
        )
    if not matches:
        result = await db.execute(
            select(Vehicle).where(func.lower(Vehicle.identifier) == key.lower()).limit(2)
        )
        matches = result.scalars().all()
        if len(matches) > 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Ambiguous identifier '{vin_or_nick}' matches multiple vehicles",
            )
    if not matches:
        raise HTTPException(status_code=404, detail=f"Vehicle not found: {vin_or_nick}")
    return matches[0]


async def create_fuel_record(
    db: AsyncSession,
    payload: WebhookFuelPayload,
    *,
    before_commit: Callable[[], Awaitable[None]] | None = None,
) -> dict[str, Any]:
    """Log a fill-up and its side effects in ONE commit; returns its id, VIN and date.

    Takes the vehicle's write lock before anything writes, so the session must
    hold no write yet. A caller with its own write to ride along (the Telegram
    poller's offset) passes it as `before_commit`, which runs inside the lock
    just before the commit. No date means today in the household zone.
    """
    vehicle = await resolve_vehicle(db, payload.vehicle_ref)
    # The odometer sync's claim reads the day before it writes.
    await lock_vehicle_for_write(db, vehicle.vin)
    fill_date = payload.date or household_today()
    price_basis = payload.price_basis
    # kWh is a charge unless it's a 0 beside litres: a petrol fill from a sender that fills every field.
    charge = payload.kwh is not None and (payload.kwh > 0 or not payload.liters)
    if price_basis is None and charge:
        price_basis = "per_kwh"
    elif price_basis is None and payload.liters is not None:
        price_basis = "per_volume"

    record = FuelRecord(
        vin=vehicle.vin,
        date=fill_date,
        odometer_km=payload.odometer_km,
        liters=payload.liters,
        kwh=payload.kwh,
        cost=payload.cost,
        price_per_unit=payload.price_per_unit,
        price_basis=price_basis,
        is_full_tank=payload.is_full_tank,
        notes=payload.notes,
        soc_start_pct=payload.soc_start_pct,
        soc_end_pct=payload.soc_end_pct,
        charge_level=payload.charge_level,
        charge_location=payload.charge_location,
        battery_soh_pct=payload.battery_soh_pct,
        fuel_type_used=payload.fuel_type_used or ("electric" if charge else None),
        octane=payload.octane,
        diesel_grade=payload.diesel_grade,
        fuel_grade=payload.fuel_grade,
    )
    db.add(record)
    await db.flush()  # populate record.id without committing
    await apply_fuel_record_side_effects(db, record)
    if before_commit is not None:
        await before_commit()
    await db.commit()
    await db.refresh(record)
    return {"id": record.id, "vin": record.vin, "date": str(record.date)}

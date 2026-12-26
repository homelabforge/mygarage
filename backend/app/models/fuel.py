from __future__ import annotations

"""Fuel record database model."""

import datetime as dt
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models._types import ScaledNumeric


class FuelRecord(Base):
    """Fuel record model for tracking fill-ups and L/100km calculations."""

    __tablename__ = "fuel_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vin: Mapped[str] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    # Optional fill-up timestamp. Drives DriveSession matching for OBC auto-suggest.
    # When set, application code mirrors `filled_at.date()` into `date` so
    # legacy date-only consumers (lists, reports, CSV export) keep working.
    filled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    odometer_km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 2))
    # Engine-hours reading at this fill-up (hour-metered vehicles). Dimensionless
    # — no unit conversion. Migration 083.
    engine_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1))
    liters: Mapped[Decimal | None] = mapped_column(ScaledNumeric(9, 3))
    propane_liters: Mapped[Decimal | None] = mapped_column(ScaledNumeric(9, 3))
    tank_size_kg: Mapped[Decimal | None] = mapped_column(ScaledNumeric(7, 3))
    tank_quantity: Mapped[int | None] = mapped_column(Integer)
    kwh: Mapped[Decimal | None] = mapped_column(ScaledNumeric(8, 3))
    # EV / PHEV charge-session fields (migration 086). Optional; gasoline
    # fill-ups leave these null. price_per_unit + price_basis='per_kwh' is the
    # energy rate — no separate rate column.
    soc_start_pct: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2))
    soc_end_pct: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2))
    charge_level: Mapped[str | None] = mapped_column(String(10))  # L1 / L2 / DCFC
    charge_location: Mapped[str | None] = mapped_column(String(20))  # home / public
    battery_soh_pct: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2))
    cost: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    # Rebate/discount/points redeemed on this fill-up. `cost` stores the NET
    # (price × volume − rebate); this keeps the redeemed amount for display and
    # export/import round-trips.
    rebate: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    price_per_unit: Mapped[Decimal | None] = mapped_column(ScaledNumeric(13, 4))
    # Per-row classifier added by migration 053. Drives unit-aware price math.
    price_basis: Mapped[str | None] = mapped_column(String(12))
    # Per-fillup actual fuel dispensed. Surfaced in UI only when the vehicle
    # has a non-null `fuel_type_secondary` (PHEV / flex / dual-fuel).
    fuel_type_used: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # #164 — per-fillup fuel grade. Octane for gasoline/E85 (AKI or RON, so
    # inputs accept 50-150); diesel_grade is the US clear-vs-dyed distinction
    # ('onroad' | 'offroad'). Both prefilled client-side from the last fillup.
    octane: Mapped[int | None] = mapped_column(Integer)
    # B4 — the scale that octane was read on, 'RON' or 'AKI' (migration 151).
    # NULL on every pre-existing row and never inferred: the form defaults a
    # NEW fill-up to the country profile's scale and an edit keeps the pair.
    octane_scale: Mapped[str | None] = mapped_column(String(3))
    # Tank blend after this fill, 0-100 (migration 178). Economy by blend reads
    # it off the fill that STARTS a tank.
    tank_ethanol_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diesel_grade: Mapped[str | None] = mapped_column(String(10))
    # #211 — the EN 16942 pump label (E10, B7, XTL…), a FuelGradeEnum value
    # validated by Pydantic (migration 144). Prefilled from the last fill-up
    # like the two above; NULL on every pre-existing row.
    fuel_grade: Mapped[str | None] = mapped_column(String(10))
    is_full_tank: Mapped[bool] = mapped_column(Boolean, default=True)
    missed_fillup: Mapped[bool] = mapped_column(Boolean, default=False)
    is_hauling: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        comment="Vehicle was towing/hauling during this fuel cycle",
    )
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Extended metadata (issue #69).
    # Station: optional FK to address_book (POI), with a freetext fallback
    # used when the user checks "one-time visit" or no FK is set.
    station_address_book_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("address_book.id", ondelete="SET NULL"), nullable=True
    )
    station_name_freetext: Mapped[str | None] = mapped_column(String(150), nullable=True)
    # Driver: optional FK to a household user, with a freetext fallback for
    # non-account drivers.
    driver_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    driver_name_freetext: Mapped[str | None] = mapped_column(String(100), nullable=True)
    payment_method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    trip_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Outside temperature in Celsius (canonical, per migration 053 metric pattern).
    outside_temp_c: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2), nullable=True)
    # On-board computer reported metrics. Optional manual entry; can be
    # auto-suggested from a matching DriveSession when filled_at is set.
    obc_l_per_100km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(7, 4), nullable=True)
    obc_avg_speed_kmh: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 1), nullable=True)
    obc_trip_duration_s: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Relationships
    vehicle: Mapped[Vehicle] = relationship("Vehicle", back_populates="fuel_records")
    # Two or three fuels at one stop. The parent keeps the totals so economy never
    # looks here, and lazy="raise" makes a missed selectinload loud instead of an N+1.
    # passive_deletes leaves the delete to the FK's ON DELETE CASCADE.
    lines: Mapped[list[FuelRecordLine]] = relationship(
        "FuelRecordLine",
        cascade="all, delete-orphan",
        order_by="FuelRecordLine.position",
        lazy="raise",
        passive_deletes=True,
    )

    __table_args__ = (
        Index("idx_fuel_records_vin", "vin"),
        Index("idx_fuel_records_date", "date"),
        Index("idx_fuel_records_odometer_km", "odometer_km"),  # For mileage-based queries
        Index("idx_fuel_vin_date", "vin", "date"),  # Composite for common queries
        Index("idx_fuel_is_full_tank", "is_full_tank"),  # For MPG calculations
        Index("idx_fuel_full_tank_vin", "vin", "is_full_tank"),  # Optimized MPG queries
        Index("idx_fuel_hauling", "is_hauling"),  # For filtering hauling records
        Index("idx_fuel_normal_mpg", "vin", "is_full_tank", "is_hauling"),
        # Issue #69 — extended fuel tracking
        Index("idx_fuel_records_station_id", "station_address_book_id"),
        Index("idx_fuel_records_driver_id", "driver_user_id"),
        Index("idx_fuel_records_trip_type", "trip_type"),
        Index("idx_fuel_records_filled_at", "filled_at"),
    )


class FuelRecordLine(Base):
    """One fuel pumped at a fill-up, in pump order (#344, migration 179)."""

    __tablename__ = "fuel_record_lines"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    fuel_record_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("fuel_records.id", ondelete="CASCADE"), nullable=False
    )
    # 0, 1 or 2: the line's place at the pump.
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # gasoline or e85. No CHECK, like octane: the API validates it.
    fuel_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # The pump's blend, 0 to 100. Unknown is fine.
    ethanol_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)
    liters: Mapped[Decimal] = mapped_column(ScaledNumeric(9, 3), nullable=False)
    price_per_unit: Mapped[Decimal] = mapped_column(ScaledNumeric(13, 4), nullable=False)
    # Gross at the pump. A rebate comes off the parent's cost, never a line's.
    cost: Mapped[Decimal] = mapped_column(ScaledNumeric(12, 2), nullable=False)

    # The unique index doubles as the fuel_record_id index, so there's no other.
    __table_args__ = (
        Index("uq_fuel_record_lines_record_position", "fuel_record_id", "position", unique=True),
    )


from app.models.vehicle import Vehicle

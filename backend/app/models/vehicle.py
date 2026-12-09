from __future__ import annotations

"""Vehicle database models."""

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    select,
)
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models._types import ScaledNumeric

if TYPE_CHECKING:
    from app.models.def_record import DEFRecord
    from app.models.document import Document
    from app.models.financing import FinancingRecord
    from app.models.fuel import FuelRecord
    from app.models.hours import HoursRecord
    from app.models.insurance import InsurancePolicyVehicle
    from app.models.maintenance_rule import MaintenanceRule
    from app.models.note import Note
    from app.models.odometer import OdometerRecord
    from app.models.photo import VehiclePhoto
    from app.models.recall import Recall
    from app.models.reminder import Reminder
    from app.models.service_visit import ServiceVisit
    from app.models.spot_rental import SpotRental
    from app.models.tax import TaxRecord
    from app.models.toll import TollTag, TollTransaction
    from app.models.user import User
    from app.models.warranty import WarrantyRecord


class Vehicle(Base):
    """Main vehicle model."""

    __tablename__ = "vehicles"

    # The vehicle's key. The VIN for a vehicle that has one; for equipment and
    # vehicles without one, a generated "Q" key (never a VIN, never shown).
    # identifier_type says which (#226, migration 150); see app/utils/vehicle_key.py.
    vin: Mapped[str] = mapped_column(String(17), primary_key=True)
    identifier_type: Mapped[str] = mapped_column(
        String(10), nullable=False, default="vin", server_default="vin"
    )
    identifier: Mapped[str | None] = mapped_column(String(64))
    nickname: Mapped[str] = mapped_column(String(100), nullable=False)
    vehicle_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # Usage tracking dimension: 'distance' (odometer, km-canonical) or 'hours'
    # (engine-hour meter). Per-vehicle; 'distance' is the default. current_hours
    # holds the latest hour reading when usage_unit == 'hours'. See migration 080.
    usage_unit: Mapped[str] = mapped_column(String(10), default="distance", nullable=False)
    current_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1), nullable=True)
    # Whether this vehicle also tracks the *other* usage dimension (the one that
    # isn't ``usage_unit``). Default off → existing vehicles stay single-track.
    # See migration 083.
    secondary_usage_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The unit this vehicle's odometer reads: 'km', 'mi', or NULL for "Account
    # default" (the viewer's own units). Display and entry only; storage stays
    # km. Distance and speed follow it, nothing else does (#172, migration 119).
    distance_unit: Mapped[str | None] = mapped_column(String(2), nullable=True)
    year: Mapped[int | None] = mapped_column(Integer)
    make: Mapped[str | None] = mapped_column(String(50))
    model: Mapped[str | None] = mapped_column(String(50))
    license_plate: Mapped[str | None] = mapped_column(String(20))
    # Where the vehicle is registered when that differs from the owner's
    # country (ISO 3166-1 alpha-2, validated by Pydantic), and field B of its
    # EU registration certificate, which inspection cadences count from
    # (migration 143, #211). NULL = not set.
    registration_country: Mapped[str | None] = mapped_column(String(2))
    first_registration_date: Mapped[date | None] = mapped_column(Date)
    # Field X.1 of the certificate: the date the next periodic inspection is
    # due by (« visite avant le »), never a passed one. The inspection engine
    # holds its reminder to it while no inspection is on record (migration
    # 152, #211).
    inspection_due_date: Mapped[date | None] = mapped_column(Date)
    # The other EU registration-certificate fields (migration 147, #211):
    # V.9 Euro class, P.6 fiscal power, V.7 CO₂ g/km, P.2 power kW, J EU
    # category (M1, N1, L3e), J.1 national kind (VP, CTTE), and the
    # low-emission-zone class a person sets by hand when the computed one
    # is wrong. Bounds and vocabularies are Pydantic's, not a CHECK.
    euro_emission_class: Mapped[str | None] = mapped_column(String(12))
    fiscal_power: Mapped[int | None] = mapped_column(Integer)
    co2_g_km: Mapped[int | None] = mapped_column(Integer)
    power_kw: Mapped[int | None] = mapped_column(Integer)
    eu_category: Mapped[str | None] = mapped_column(String(5))
    national_category: Mapped[str | None] = mapped_column(String(10))
    lez_class: Mapped[str | None] = mapped_column(String(10))
    color: Mapped[str | None] = mapped_column(String(30))
    purchase_date: Mapped[date | None] = mapped_column(Date)
    purchase_price: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    sold_date: Mapped[date | None] = mapped_column(Date)
    sold_price: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    main_photo: Mapped[str | None] = mapped_column(String(255))
    # VIN decoded fields
    trim: Mapped[str | None] = mapped_column(String(50))
    body_class: Mapped[str | None] = mapped_column(String(100))
    drive_type: Mapped[str | None] = mapped_column(String(30))
    doors: Mapped[int | None] = mapped_column(Integer)
    gvwr_class: Mapped[str | None] = mapped_column(String(50))
    displacement_l: Mapped[str | None] = mapped_column(String(20))
    cylinders: Mapped[int | None] = mapped_column(Integer)
    fuel_type: Mapped[str | None] = mapped_column(String(50))
    fuel_type_secondary: Mapped[str | None] = mapped_column(String(20))
    transmission_type: Mapped[str | None] = mapped_column(String(50))
    transmission_speeds: Mapped[str | None] = mapped_column(String(20))
    # Window sticker fields
    window_sticker_file_path: Mapped[str | None] = mapped_column(String(255))
    window_sticker_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime)
    msrp_base: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    msrp_options: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    msrp_total: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    fuel_economy_city_l_per_100km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(7, 4))
    fuel_economy_highway_l_per_100km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(7, 4))
    fuel_economy_combined_l_per_100km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(7, 4))
    standard_equipment: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    optional_equipment: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    assembly_location: Mapped[str | None] = mapped_column(String(100))
    # Enhanced window sticker fields
    destination_charge: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    window_sticker_options_detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    window_sticker_packages: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    exterior_color: Mapped[str | None] = mapped_column(String(100))
    interior_color: Mapped[str | None] = mapped_column(String(100))
    sticker_engine_description: Mapped[str | None] = mapped_column(String(150))
    sticker_transmission_description: Mapped[str | None] = mapped_column(String(150))
    sticker_drivetrain: Mapped[str | None] = mapped_column(String(50))
    wheel_specs: Mapped[str | None] = mapped_column(String(100))
    # Which tire and brake corners it has (#272, migration 153). NULL follows
    # the type's default; no CHECK, so the response reads it leniently.
    wheel_layout: Mapped[str | None] = mapped_column(String(20))
    tire_specs: Mapped[str | None] = mapped_column(String(100))
    warranty_powertrain: Mapped[str | None] = mapped_column(String(100))
    warranty_basic: Mapped[str | None] = mapped_column(String(100))
    environmental_rating_ghg: Mapped[str | None] = mapped_column(String(10))
    environmental_rating_smog: Mapped[str | None] = mapped_column(String(10))
    window_sticker_parser_used: Mapped[str | None] = mapped_column(String(50))
    window_sticker_confidence_score: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2))
    window_sticker_extracted_vin: Mapped[str | None] = mapped_column(String(17))
    # Multi-user support
    user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    # Archive fields. timezone=True because the route code writes
    # `utc_now()` (TZ-aware); a naive column rejects under PG/asyncpg.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archive_reason: Mapped[str | None] = mapped_column(
        String(50)
    )  # Sold, Totaled, Gifted, Trade-in, Other
    archive_sale_price: Mapped[Decimal | None] = mapped_column(ScaledNumeric(12, 2))
    archive_sale_date: Mapped[date | None] = mapped_column(Date)
    archive_notes: Mapped[str | None] = mapped_column(String(1000))
    archived_visible: Mapped[bool] = mapped_column(Boolean, server_default="1")
    # GPS location tracking opt-out (default on), migration 075, #118
    location_tracking_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="1"
    )
    # DEF tracking
    def_tank_capacity_liters: Mapped[Decimal | None] = mapped_column(ScaledNumeric(6, 2))
    # Structured maintenance specs (migration 095) — oil / torque / fluids
    oil_viscosity: Mapped[str | None] = mapped_column(String(30))
    oil_capacity_liters: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2))
    oil_filter_part_number: Mapped[str | None] = mapped_column(String(50))
    # Migration 099. Not gated on fuel type: a diesel's filters are a scheduled
    # item, and an older petrol vehicle's inline filter is a real one too.
    fuel_filter_part_number: Mapped[str | None] = mapped_column(String(50))
    lug_nut_torque_nm: Mapped[Decimal | None] = mapped_column(ScaledNumeric(6, 1))
    coolant_type: Mapped[str | None] = mapped_column(String(50))
    brake_fluid_type: Mapped[str | None] = mapped_column(String(30))
    transmission_fluid_type: Mapped[str | None] = mapped_column(String(50))
    maintenance_specs_notes: Mapped[str | None] = mapped_column(String(500))
    # Milestone notification tracking (km, per migration 053)
    last_milestone_notified_km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 2))
    # DEF-low crossing dedup marker (migration 064); Task 16 consumer
    def_low_notified_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, onupdate=func.now())

    # Relationships
    user: Mapped[User | None] = relationship("User", foreign_keys="[Vehicle.user_id]")
    trailer_details: Mapped[TrailerDetails | None] = relationship(
        "TrailerDetails",
        back_populates="vehicle",
        cascade="all, delete-orphan",
        uselist=False,
        foreign_keys="[TrailerDetails.vin]",
    )
    if TYPE_CHECKING:
        # Read-only copies of the trailer_details row, so the layout and brakes
        # resolve with no extra query. Mapped below TrailerDetails; declared here
        # for pyright only, so declarative never makes them real columns.
        trailer_axle_count: Mapped[int | None]  # pyright: ignore[reportUninitializedInstanceVariable]  # mapped below TrailerDetails
        trailer_brake_type: Mapped[str | None]  # pyright: ignore[reportUninitializedInstanceVariable]  # mapped below TrailerDetails
    spot_rentals: Mapped[list[SpotRental]] = relationship(
        "SpotRental", back_populates="vehicle", cascade="all, delete-orphan"
    )
    def_records: Mapped[list[DEFRecord]] = relationship(
        "DEFRecord", back_populates="vehicle", cascade="all, delete-orphan"
    )
    fuel_records: Mapped[list[FuelRecord]] = relationship(
        "FuelRecord", back_populates="vehicle", cascade="all, delete-orphan"
    )
    # passive_deletes on these two: a vehicle delete leaves them to the `vin`
    # ON DELETE CASCADE. Rows synced from a fuel record or service visit also
    # cascade with their source, which the ORM deletes first, so the ORM's own
    # DELETE for them matched nothing and warned on every such delete.
    odometer_records: Mapped[list[OdometerRecord]] = relationship(
        "OdometerRecord",
        back_populates="vehicle",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    hours_records: Mapped[list[HoursRecord]] = relationship(
        "HoursRecord",
        back_populates="vehicle",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    tax_records: Mapped[list[TaxRecord]] = relationship(
        "TaxRecord", back_populates="vehicle", cascade="all, delete-orphan"
    )
    notes: Mapped[list[Note]] = relationship(
        "Note", back_populates="vehicle", cascade="all, delete-orphan"
    )
    recalls: Mapped[list[Recall]] = relationship(
        "Recall", back_populates="vehicle", cascade="all, delete-orphan"
    )
    photos: Mapped[list[VehiclePhoto]] = relationship(
        "VehiclePhoto", back_populates="vehicle", cascade="all, delete-orphan"
    )
    documents: Mapped[list[Document]] = relationship(
        "Document", back_populates="vehicle", cascade="all, delete-orphan"
    )
    warranty_records: Mapped[list[WarrantyRecord]] = relationship(
        "WarrantyRecord", back_populates="vehicle", cascade="all, delete-orphan"
    )
    #: This vehicle's places on household insurance policies (migration 107).
    #: Deleting the vehicle removes its links, never the policy, which may
    #: cover other vehicles.
    insurance_links: Mapped[list[InsurancePolicyVehicle]] = relationship(
        "InsurancePolicyVehicle", back_populates="vehicle", cascade="all, delete-orphan"
    )
    toll_tags: Mapped[list[TollTag]] = relationship(
        "TollTag", back_populates="vehicle", cascade="all, delete-orphan"
    )
    toll_transactions: Mapped[list[TollTransaction]] = relationship(
        "TollTransaction", back_populates="vehicle", cascade="all, delete-orphan"
    )
    financing_records: Mapped[list[FinancingRecord]] = relationship(
        "FinancingRecord", back_populates="vehicle", cascade="all, delete-orphan"
    )
    service_visits: Mapped[list[ServiceVisit]] = relationship(
        "ServiceVisit", back_populates="vehicle", cascade="all, delete-orphan"
    )
    reminders: Mapped[list[Reminder]] = relationship(
        "Reminder", back_populates="vehicle", cascade="all, delete-orphan"
    )
    maintenance_rules: Mapped[list[MaintenanceRule]] = relationship(
        "MaintenanceRule", back_populates="vehicle", cascade="all, delete-orphan"
    )

    # No DB-level CHECK on vehicle_type: it is validated by the Pydantic
    # VehicleType Literal on every write path (the sole writer). Dropped in
    # migration 079 so new types are code-only additions, not table rebuilds.
    __table_args__ = (
        Index("idx_vehicles_type", "vehicle_type"),
        Index("idx_vehicles_nickname", "nickname"),
    )


class TrailerDetails(Base):
    """Trailer-specific details model."""

    __tablename__ = "trailer_details"

    vin: Mapped[str] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="CASCADE"), primary_key=True
    )
    gvwr_kg: Mapped[Decimal | None] = mapped_column(ScaledNumeric(8, 3))
    hitch_type: Mapped[str | None] = mapped_column(String(30))
    axle_count: Mapped[int | None] = mapped_column(Integer)
    brake_type: Mapped[str | None] = mapped_column(String(20))
    length_m: Mapped[Decimal | None] = mapped_column(ScaledNumeric(6, 3))
    width_m: Mapped[Decimal | None] = mapped_column(ScaledNumeric(6, 3))
    height_m: Mapped[Decimal | None] = mapped_column(ScaledNumeric(6, 3))
    tow_vehicle_vin: Mapped[str | None] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="SET NULL")
    )

    # Relationships
    vehicle: Mapped[Vehicle] = relationship(
        "Vehicle", back_populates="trailer_details", foreign_keys="[TrailerDetails.vin]"
    )

    __table_args__ = (
        CheckConstraint(
            "hitch_type IN ('Ball', 'Pintle', 'Fifth Wheel', 'Gooseneck')",
            name="check_hitch_type",
        ),
        CheckConstraint("brake_type IN ('None', 'Electric', 'Hydraulic')", name="check_brake_type"),
    )


# Correlated subqueries, so they ride in every Vehicle SELECT. correlate_except
# because the towed-trailers list joins trailer_details itself. Saving the
# vehicle can't change its trailer details, so a flush keeps the loaded copy;
# expiring it would make the next read a lazy load, and that raises in async.
# A trailer_details write doesn't touch a Vehicle the session already holds, so
# after one read `vehicle_wheels` or refresh the vehicle.
Vehicle.trailer_axle_count = column_property(
    select(TrailerDetails.axle_count)
    .where(TrailerDetails.vin == Vehicle.vin)
    .correlate_except(TrailerDetails)
    .scalar_subquery(),
    expire_on_flush=False,
)
Vehicle.trailer_brake_type = column_property(
    select(TrailerDetails.brake_type)
    .where(TrailerDetails.vin == Vehicle.vin)
    .correlate_except(TrailerDetails)
    .scalar_subquery(),
    expire_on_flush=False,
)

from __future__ import annotations

"""Odometer record database model."""

import datetime as dt
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models._types import ScaledNumeric
from app.utils.datetime_utils import utc_now
from app.utils.reading_owner import owner_columns


class OdometerRecord(Base):
    """Odometer reading model."""

    __tablename__ = "odometer_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vin: Mapped[str] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    odometer_km: Mapped[Decimal] = mapped_column(ScaledNumeric(10, 2), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    # What wrote the row: manual, livelink, webhook, or an owner kind from
    # utils/reading_owner. For an owner kind, that kind's column below says
    # which record owns it; NULL there means nothing does anymore.
    source: Mapped[str] = mapped_column(String(20), default="manual")
    # The owner columns, one per parent table. Deleting the parent deletes the
    # row, except a tire set, whose fit reading stays.
    fuel_record_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("fuel_records.id", ondelete="CASCADE"), nullable=True, index=True
    )
    service_visit_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_visits.id", ondelete="CASCADE"), nullable=True
    )
    def_record_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("def_records.id", ondelete="CASCADE"), nullable=True
    )
    tire_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tires.id", ondelete="CASCADE"), nullable=True
    )
    tire_mount_period_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tire_mount_periods.id", ondelete="CASCADE"), nullable=True
    )
    tire_set_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tire_sets.id", ondelete="SET NULL"), nullable=True
    )
    #: The app clock as well as the server default, so the odometer-history
    #: bound compares it with telemetry timestamps on one clock (Fable F5-6).
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), default=utc_now
    )

    # Relationships
    vehicle: Mapped[Vehicle] = relationship("Vehicle", back_populates="odometer_records")

    @property
    def synced(self) -> bool:
        """Whether a source record owns this reading, so editing that record moves it."""
        return any(getattr(self, c) is not None for c in owner_columns(type(self)))

    __table_args__ = (
        Index("idx_odometer_records_vin", "vin"),
        Index("idx_odometer_records_date", "date"),
        Index("idx_odometer_records_odometer_km", "odometer_km"),  # For mileage queries
        Index("idx_odometer_vin_date", "vin", "date"),  # Composite for common queries
        Index("idx_odometer_vin_odometer_km", "vin", "odometer_km"),  # For mileage tracking
        Index("idx_odometer_source", "source"),  # For filtering by source
        Index("idx_odometer_service_visit_id", "service_visit_id"),
        Index("idx_odometer_def_record_id", "def_record_id"),
        Index("idx_odometer_tire_id", "tire_id"),
        Index("idx_odometer_tire_mount_period_id", "tire_mount_period_id"),
        Index("idx_odometer_tire_set_id", "tire_set_id"),
    )


from app.models.vehicle import Vehicle

"""Engine-hours record database model.

Parallel to :class:`~app.models.odometer.OdometerRecord` for hour-metered
vehicles (ATVs, side-by-sides, equipment). Distance rows live in
``odometer_records``; engine-hour rows live here. Both tables find a synced
row's owner by foreign key, so deleting the owner removes the row by cascade.
"""

from __future__ import annotations

import datetime as dt
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.database import Base
from app.models._types import ScaledNumeric
from app.utils.reading_owner import owner_columns


class HoursRecord(Base):
    """Engine-hours reading model."""

    __tablename__ = "hours_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vin: Mapped[str] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[dt.date] = mapped_column(Date, nullable=False)
    engine_hours: Mapped[Decimal] = mapped_column(ScaledNumeric(10, 1), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    # What wrote the row: manual, webhook, or an owner kind from
    # utils/reading_owner (no DEF here). For an owner kind, that kind's column
    # below says which record owns it; NULL there means nothing does anymore.
    source: Mapped[str] = mapped_column(String(20), default="manual")
    # The owner columns, one per parent table. Deleting the parent deletes the
    # row, except a tire set, whose fit reading stays.
    fuel_record_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("fuel_records.id", ondelete="CASCADE"), nullable=True, index=True
    )
    service_visit_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_visits.id", ondelete="CASCADE"), nullable=True, index=True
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
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    # Relationships
    vehicle: Mapped[Vehicle] = relationship("Vehicle", back_populates="hours_records")

    @property
    def synced(self) -> bool:
        """Whether a source record owns this reading, so editing that record moves it."""
        return any(getattr(self, c) is not None for c in owner_columns(type(self)))

    __table_args__ = (
        Index("idx_hours_records_vin", "vin"),
        Index("idx_hours_records_date", "date"),
        Index("idx_hours_records_engine_hours", "engine_hours"),  # For hours queries
        Index("idx_hours_vin_date", "vin", "date"),  # Composite for common queries
        Index("idx_hours_vin_engine_hours", "vin", "engine_hours"),  # For hours tracking
        Index("idx_hours_source", "source"),  # For filtering by source
        Index("idx_hours_tire_id", "tire_id"),
        Index("idx_hours_tire_mount_period_id", "tire_mount_period_id"),
        Index("idx_hours_tire_set_id", "tire_set_id"),
    )


from app.models.vehicle import Vehicle

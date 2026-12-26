from __future__ import annotations

"""Vehicle reminder database model."""

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    inspect,
    text,
)
from sqlalchemy.orm import NO_VALUE, Mapped, mapped_column, relationship, validates
from sqlalchemy.sql import false, func

from app.database import Base
from app.models._types import ScaledNumeric, scaled_type

if TYPE_CHECKING:
    from app.models.maintenance_rule import MaintenanceRule
    from app.models.service_line_item import ServiceLineItem
    from app.models.vehicle import Vehicle


class Reminder(Base):
    """Vehicle reminder model for date/mileage/smart reminders."""

    __tablename__ = "vehicle_reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vin: Mapped[str] = mapped_column(
        String(17), ForeignKey("vehicles.vin", ondelete="CASCADE"), nullable=False
    )
    line_item_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_line_items.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    reminder_type: Mapped[str] = mapped_column(String(10), nullable=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_mileage_km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 2), nullable=True)
    # Hours target for reminder_type='hours' (hour-metered vehicles). Migration 083.
    due_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1), nullable=True)
    # Which tire this reminder is about, for tire-sourced reminders (097).
    # Part of a COMPOSITE FK to `tires (id, vin)` declared in __table_args__,
    # so a reminder cannot name a tire belonging to a different vehicle.
    #
    # That FK deliberately carries NO `ON DELETE` action. A referential action
    # applies to every column in the FK, so SET NULL would try to null `vin`
    # too -- and `vin` is NOT NULL, which makes SQLite reject the tire deletion
    # outright. The service nulls `tire_id` explicitly in the same transaction
    # as the delete instead, which keeps the reminder as history.
    tire_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What created this reminder: 'low_tread' for the tire sync, NULL for a
    # reminder a human made. The sync never adopts a row whose source is NULL.
    source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Canonical tread figures on a low-tread reminder. The sync sets them when it
    # raises the reminder and keeps them current while it's pending, and the
    # notification renders them in the reader's units.
    tread_depth_mm: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2), nullable=True)
    tread_threshold_mm: Mapped[Decimal | None] = mapped_column(ScaledNumeric(5, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Snooze (migration 103): while household_today() < snoozed_until the
    # pending reminder is excluded from overdue/due-soon counts, the inbox,
    # fleet next-due and scheduled notifications. The due fields stay
    # untouched; the value goes inert the day it passes. `_complete()`
    # clears it; `_reanchor` deliberately does NOT (reconcile re-anchors on
    # no-op paths, and clearing there would wipe a snooze on every vehicle
    # reconcile).
    snoozed_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    # --- Maintenance lifecycle (migration 101) ------------------------------
    # The rule this reminder is derived from, if any. A rule has at most ONE
    # pending reminder (`uq_reminders_rule_pending` below).
    rule_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("vehicle_maintenance_rules.id", ondelete="SET NULL"), nullable=True
    )
    # Canonical type (app.utils.maintenance_types), copied from the rule or
    # chosen/classified for a hand-made reminder. Duplicates are detected on it.
    maintenance_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # What the thresholds count from. `line_item_id` above is the anchor line
    # item when `anchor_kind == 'service'`. 'completion': the owner said done
    # (with or without a service record). 'baseline': nothing was known, so
    # today's readings were stored once as a placeholder. NULL: a legacy
    # reminder with no anchor on record; it keeps its thresholds until the
    # first service.
    anchor_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)
    anchor_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    anchor_odometer_km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 2), nullable=True)
    anchor_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1), nullable=True)
    # What an unanchored reminder counts from: the readings when it was made
    # (migration 129). Not an anchor, so adoption and reconcile never read them.
    start_odometer_km: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 2), nullable=True)
    start_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1), nullable=True)
    # How and when it was closed. `completed_line_item_id` is the work that
    # closed it, which the successor then counts from.
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    completed_odometer_km: Mapped[Decimal | None] = mapped_column(
        ScaledNumeric(10, 2), nullable=True
    )
    completed_hours: Mapped[Decimal | None] = mapped_column(ScaledNumeric(10, 1), nullable=True)
    completed_line_item_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("service_line_items.id", ondelete="SET NULL"), nullable=True
    )
    # The inspection engine's re-test reminder (#211, migration 177). Done with
    # the flag still on, it was ticked off without a service record, which
    # still counts as the pass. A Python default too, so an insert never leans
    # on the table's own default (models/supply.py does the same).
    retest: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Set when duplicate reconciliation folded this reminder into another one
    # (status becomes 'dismissed'; the vocabulary is unchanged on purpose).
    superseded_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("vehicle_reminders.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    # Relationships. Two FKs point at service_line_items, so each relationship
    # names its column.
    vehicle: Mapped[Vehicle] = relationship("Vehicle", back_populates="reminders")
    source_line_item: Mapped[ServiceLineItem | None] = relationship(
        "ServiceLineItem", foreign_keys=[line_item_id]
    )
    completed_line_item: Mapped[ServiceLineItem | None] = relationship(
        "ServiceLineItem", foreign_keys=[completed_line_item_id]
    )
    # selectin, not lazy: every read path (list, refresh, the scheduler) builds a
    # ReminderResponse that embeds the rule, and an async lazy load would raise
    # MissingGreenlet the first time a path forgot to eager-load it.
    rule: Mapped[MaintenanceRule | None] = relationship(
        "MaintenanceRule", back_populates="reminders", lazy="selectin"
    )
    superseded_by: Mapped[Reminder | None] = relationship(
        "Reminder", remote_side=[id], foreign_keys=[superseded_by_id]
    )

    @validates("due_date", "due_mileage_km", "due_hours")
    def _rearm_heads_up(self, key: str, value: date | Decimal | None) -> date | Decimal | None:
        """Clear ``last_notified_at`` when a due value changes, so the new target
        gets its own due-soon heads-up (the notifier sends one per stamp).

        Runs on every attribute write, whoever writes, and never on load. A bulk
        ``UPDATE`` of these columns skips it and has to clear the stamp itself.
        A new object is left alone, so a stamp passed to the constructor stays
        whatever the kwarg order. The current value is read from what's loaded,
        never through the attribute, which would lazy-load an expired one (and
        raise under async). Not loaded, it clears without comparing: an extra
        heads-up beats a missed one. Both sides are compared as they'd be
        stored, so 55000, 55000.00 and 55000.004 are the same target.
        """
        state = inspect(self)
        if state.transient:
            return value
        current = state.attrs[key].loaded_value
        if current is NO_VALUE:
            self.last_notified_at = None
            return value
        column_type = scaled_type(self.__table__.c[key].type)
        if column_type is not None:
            if column_type.rounded(current) != column_type.rounded(value):
                self.last_notified_at = None
        elif current != value:
            self.last_notified_at = None
        return value

    __table_args__ = (
        # Declared in the TABLE-level form on purpose: SQLAlchemy's SQLite
        # reflection parses `ON DELETE` only out of this form, so an inline
        # declaration reflects as `options: {}` and diverges from create_all
        # (measured in migration 094).
        ForeignKeyConstraint(
            ["tire_id", "vin"], ["tires.id", "tires.vin"], name="fk_reminders_tire_vin"
        ),
        # All three CHECKs, matching what migration 083 wrote. The ORM declared
        # NONE of them before v3.3.0, so a `create_all` database had zero while
        # a migrated one had three -- a divergence that let the legacy JSON
        # importer write a negative `due_mileage_km` on fresh installs only.
        CheckConstraint(
            "reminder_type IN ('date','mileage','both','smart','hours')",
            name="check_reminder_type",
        ),
        CheckConstraint("status IN ('pending','done','dismissed')", name="check_reminder_status"),
        CheckConstraint(
            "due_mileage_km IS NULL OR due_mileage_km > 0", name="check_due_mileage_km"
        ),
        Index("ix_reminders_vin_status", "vin", "status"),
        Index("ix_reminders_due_date", "due_date"),
        Index("ix_reminders_due_mileage_km", "due_mileage_km"),
        # One pending reminder per rule, enforced by the database on both
        # dialects. Rows with a NULL rule are unconstrained.
        Index(
            "uq_reminders_rule_pending",
            "rule_id",
            unique=True,
            sqlite_where=text("status = 'pending'"),
            postgresql_where=text("status = 'pending'"),
        ),
        # One live low-tread reminder per tire (migration 140). Manual and rule
        # reminders have no source or tire, so they're never caught by it.
        Index(
            "uq_reminder_source_tire_live",
            "source",
            "tire_id",
            unique=True,
            sqlite_where=text("source IS NOT NULL AND tire_id IS NOT NULL AND status = 'pending'"),
            postgresql_where=text(
                "source IS NOT NULL AND tire_id IS NOT NULL AND status = 'pending'"
            ),
        ),
    )

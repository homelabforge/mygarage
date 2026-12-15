"""Aggregation queries that back /api/widget/* endpoints.

Built deliberately separate from `routes/dashboard.py` / `calculate_vehicle_stats`,
which performs many serial queries plus a filesystem scan per vehicle — fine for
an interactive dashboard load, wasteful when homepage polls every 60 seconds.

Design rules:

1. **No fan-out joins.** Joining `service_visits + fuel_records + documents +
   notes + photos + vehicle_reminders` in one query would multiply COUNT/MAX
   values via the classic aggregate-fan-out bug. Each child table gets its own
   indexed, scoped query instead.
2. **Request-time ownership filter.** `allowed_vins` on the key is a filter
   only; every lookup re-derives the VIN set from current `vehicles.user_id`
   ownership so transfer/archive changes invalidate access immediately.
3. **Economy on the card's model.** Scored by `fuel_service.economy_periods`
   over the last 10 full tanks by odometer, leaving out towing and implausible
   tanks: recent = the last 3 of those, average = all of them, each total fuel
   over total distance. Unlike the card's average this one is bounded, so the
   two differ on a long history. Three indexed queries fix and load the span.
"""

from dataclasses import dataclass
from datetime import date as date_type
from decimal import Decimal

from sqlalchemy import case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.constants.units import UnitSet
from app.models.document import Document
from app.models.fuel import FuelRecord
from app.models.note import Note
from app.models.odometer import OdometerRecord
from app.models.photo import VehiclePhoto
from app.models.reminder import Reminder
from app.models.service_visit import ServiceVisit
from app.models.vehicle import Vehicle
from app.schemas.widget import (
    WidgetSummary,
    WidgetVehicle,
    WidgetVehicleRef,
    WidgetVehicleV2,
)
from app.services.fuel_service import (
    average_l_per_100km,
    calculate_average_hours_economy,
    economy_periods,
    non_liquid_fill_clause,
)
from app.services.hours_service import latest_engine_hours_and_date
from app.services.reminder_service import classify_pending_reminders, get_current_hours
from app.utils.household_time import household_today
from app.utils.unit_adapters import ADAPTERS, UnitAdapter
from app.utils.unit_counterparts import forced_mpg_adapter
from app.utils.vehicle_key import display_identifier

RECENT_MPG_WINDOW = 3
AVERAGE_MPG_WINDOW = 10

# D7 freezes widget field MEANINGS, not only names. `odometer` is MILES for
# every owner and `odometer_km` is KILOMETRES; the v2 consumption pair names
# its own unit too. Those fields therefore take a FORCED adapter, never
# `adapter_for(units, ...)`: resolving the owner's `distance` here would hand a
# metric owner kilometres under the key `odometer`, which is the same key set
# with a silently different meaning. Only `recent_mpg`/`average_mpg` take their
# context from the owner, and only for the gallon flavour (D4b).
_MILES = ADAPTERS["mi"]
_KILOMETRES = ADAPTERS["km"]
_L_PER_100KM = ADAPTERS["l_100km"]
_KM_PER_L = ADAPTERS["km_l"]


def _as_int(adapter: UnitAdapter, canonical: Decimal | None) -> int | None:
    """Render `canonical` in `adapter`'s unit as a whole number.

    The odometer fields are `int | None` (frozen by D7), so they round to
    units rather than to the adapter's own precision.
    """
    display = adapter.to_display(canonical)
    return int(round(display)) if display is not None else None


def _as_float(adapter: UnitAdapter, canonical: Decimal | None) -> float | None:
    """Render `canonical` in `adapter`'s unit at that adapter's precision.

    `to_display` deliberately does no rounding, returning an unrounded
    `Decimal`, while these fields are `float | None` with an established
    number of decimals: MPG to one, the metric consumption pair to two.
    Rounding here preserves that contract instead of exposing a
    28-significant-digit quotient. A reciprocal adapter returns `None` for a
    zero canonical value, matching the guard the previous `UnitConverter`
    helpers applied.
    """
    display = adapter.to_display(canonical)
    return float(round(display, adapter.precision)) if display is not None else None


def _vehicle_label(vehicle: Vehicle) -> str:
    """Human-readable label: year/make/model, else the nickname, else the identifier.

    Never the key: a vehicle without a VIN is keyed by a generated value that
    means nothing to anyone (#226).
    """
    parts = [str(vehicle.year)] if vehicle.year else []
    if vehicle.make:
        parts.append(vehicle.make)
    if vehicle.model:
        parts.append(vehicle.model)
    if parts:
        return " ".join(parts)
    return vehicle.nickname or display_identifier(vehicle)[1] or "Vehicle"


def _visible_vehicle_filter():
    """Visibility predicate matching dashboard UI: active OR archived-but-visible.

    Archived vehicles with `archived_visible=False` are hidden from the user's
    dashboard ([routes/dashboard.py:204-208]); widgets follow the same rule so
    polled data mirrors what the user actually sees.
    """
    return or_(Vehicle.archived_at.is_(None), Vehicle.archived_visible.is_(True))


@dataclass(frozen=True)
class _VehicleCore:
    """Raw per-vehicle widget primitives in canonical metric units.

    v1 (imperial) and v2 (both unit systems) format this identically-sourced
    data differently. Computed once so the odometer/consumption pairing logic
    lives in a single place.

    ``latest_hours``/``average_l_per_hr``/``average_cost_per_hr`` (Task 8) are
    hours-only additions: v1's ``vehicle()`` formatter never reads them (v1 is
    frozen), only ``vehicle_v2()`` does. They are fetched here regardless of
    which caller invoked ``_vehicle_core`` so ``latest_hours`` can double as
    the current-hours reading for the overdue-count check below — one fetch,
    not two.
    """

    label: str
    year: int | None
    make: str | None
    model: str | None
    odometer_km: Decimal | None
    odometer_date: date_type | None
    recent_l100km: Decimal | None
    average_l100km: Decimal | None
    latest_hours: Decimal | None
    average_l_per_hr: Decimal | None
    average_cost_per_hr: Decimal | None
    upcoming_maintenance: int
    overdue_maintenance: int
    service_records: int
    fuel_records: int
    last_service_date: date_type | None
    last_fuel_date: date_type | None
    documents: int
    notes: int
    photos: int


class WidgetAggregationService:
    """SQL-first widget data access scoped to a single user."""

    def __init__(self, db: AsyncSession):
        self.db = db

    # -------------------------------------------------------------------------
    # Ownership scoping
    # -------------------------------------------------------------------------

    async def _effective_vins(self, user_id: int, allowed_vins: list[str] | None) -> list[str]:
        """Currently-owned, user-visible VINs the key is allowed to see.

        Re-derived per request so ownership transfers and archive visibility
        changes invalidate access without any key-side bookkeeping. Archived
        vehicles with `archived_visible=False` are excluded to match the
        dashboard UI's filter.
        """
        stmt = (
            select(Vehicle.vin).where(Vehicle.user_id == user_id).where(_visible_vehicle_filter())
        )
        if allowed_vins is not None:
            stmt = stmt.where(Vehicle.vin.in_(allowed_vins))
        return list((await self.db.execute(stmt)).scalars().all())

    # -------------------------------------------------------------------------
    # Summary (garage-wide)
    # -------------------------------------------------------------------------

    async def summary(self, user_id: int, allowed_vins: list[str] | None) -> WidgetSummary:
        """Return aggregate counts across all vehicles the key can see."""
        # archived_vehicles counts only archived-but-visible rows; hidden
        # archives are not part of the user's garage view so they don't count.
        vehicles_stmt = (
            select(
                func.count().label("total"),
                func.sum(case((Vehicle.archived_at.is_(None), 1), else_=0)).label("active"),
                func.sum(case((Vehicle.archived_at.is_not(None), 1), else_=0)).label("archived"),
            )
            .where(Vehicle.user_id == user_id)
            .where(_visible_vehicle_filter())
        )
        if allowed_vins is not None:
            vehicles_stmt = vehicles_stmt.where(Vehicle.vin.in_(allowed_vins))
        row = (await self.db.execute(vehicles_stmt)).one()
        total_vehicles = int(row.total or 0)
        active_vehicles = int(row.active or 0)
        archived_vehicles = int(row.archived or 0)

        vins = await self._effective_vins(user_id, allowed_vins)
        if not vins:
            return WidgetSummary(
                total_vehicles=total_vehicles,
                active_vehicles=active_vehicles,
                archived_vehicles=archived_vehicles,
                total_overdue_maintenance=0,
                total_upcoming_maintenance=0,
                total_service_records=0,
                total_fuel_records=0,
                total_documents=0,
                total_notes=0,
                total_photos=0,
            )

        total_service = await self._scalar_count(ServiceVisit.vin, vins)
        total_fuel = await self._scalar_count(FuelRecord.vin, vins)
        total_documents = await self._scalar_count(Document.vin, vins)
        total_notes = await self._scalar_count(Note.vin, vins)
        total_photos = await self._scalar_count(VehiclePhoto.vin, vins)
        overdue, upcoming = await self._reminder_totals(vins)

        return WidgetSummary(
            total_vehicles=total_vehicles,
            active_vehicles=active_vehicles,
            archived_vehicles=archived_vehicles,
            total_overdue_maintenance=overdue,
            total_upcoming_maintenance=upcoming,
            total_service_records=total_service,
            total_fuel_records=total_fuel,
            total_documents=total_documents,
            total_notes=total_notes,
            total_photos=total_photos,
        )

    # -------------------------------------------------------------------------
    # Vehicle list (discovery)
    # -------------------------------------------------------------------------

    async def list_vehicles(
        self, user_id: int, allowed_vins: list[str] | None
    ) -> list[WidgetVehicleRef]:
        """Minimal VIN + label list for UI discovery.

        Excludes archived vehicles with `archived_visible=False`.
        """
        stmt = select(Vehicle).where(Vehicle.user_id == user_id).where(_visible_vehicle_filter())
        if allowed_vins is not None:
            stmt = stmt.where(Vehicle.vin.in_(allowed_vins))
        vehicles = (await self.db.execute(stmt)).scalars().all()
        return [WidgetVehicleRef(vin=v.vin, label=_vehicle_label(v)) for v in vehicles]

    # -------------------------------------------------------------------------
    # Single vehicle
    # -------------------------------------------------------------------------

    async def _vehicle_core(
        self, user_id: int, vin: str, allowed_vins: list[str] | None
    ) -> _VehicleCore | None:
        """Fetch all per-vehicle widget primitives once, in canonical metric.

        Returns None if the VIN is not owned/allowed. The v1/v2 vehicle methods
        format this into their respective unit representations.
        """
        stmt = (
            select(Vehicle)
            .where(Vehicle.vin == vin, Vehicle.user_id == user_id)
            .where(_visible_vehicle_filter())
        )
        if allowed_vins is not None:
            stmt = stmt.where(Vehicle.vin.in_(allowed_vins))
        vehicle = (await self.db.execute(stmt)).scalar_one_or_none()
        if vehicle is None:
            return None

        service_count, last_service_date = await self._count_and_latest(
            ServiceVisit.vin, ServiceVisit.date, vin
        )
        fuel_count, last_fuel_date = await self._count_and_latest(
            FuelRecord.vin, FuelRecord.date, vin
        )
        documents = await self._scalar_count(Document.vin, [vin])
        notes = await self._scalar_count(Note.vin, [vin])
        photos = await self._scalar_count(VehiclePhoto.vin, [vin])

        odometer_km, odometer_date = await self._latest_odometer_reading(vin)
        recent_l100km, average_l100km = await self._consumption_l100km(vin)

        # Canonical latest engine-hours reading (Task 8 §1 helper) + hours
        # economy. Null for a pure-distance vehicle (no hours_records rows).
        # Fetched once and reused below for the overdue-count check so the
        # displayed reading and the reminder evaluation can never disagree —
        # no extra query per vehicle for the hours-reminder check.
        latest_hours, _latest_hours_date = await latest_engine_hours_and_date(self.db, vin)
        average_l_per_hr, average_cost_per_hr = await calculate_average_hours_economy(self.db, vin)

        overdue, upcoming = await self._overdue_upcoming([vin], odometer_km, latest_hours)

        return _VehicleCore(
            label=_vehicle_label(vehicle),
            year=vehicle.year,
            make=vehicle.make,
            model=vehicle.model,
            odometer_km=odometer_km,
            odometer_date=odometer_date,
            recent_l100km=recent_l100km,
            average_l100km=average_l100km,
            latest_hours=latest_hours,
            average_l_per_hr=average_l_per_hr,
            average_cost_per_hr=average_cost_per_hr,
            upcoming_maintenance=upcoming,
            overdue_maintenance=overdue,
            service_records=service_count,
            fuel_records=fuel_count,
            last_service_date=last_service_date,
            last_fuel_date=last_fuel_date,
            documents=documents,
            notes=notes,
            photos=photos,
        )

    async def vehicle(
        self, user_id: int, vin: str, allowed_vins: list[str] | None, *, units: UnitSet
    ) -> WidgetVehicle | None:
        """Per-vehicle rollup (imperial). Returns None if VIN not owned/allowed.

        The route maps None → 404 (not 403) to avoid confirming existence.
        v1's ``WidgetVehicle`` schema intentionally has no hours fields — the
        legacy endpoint is frozen (Task 8). Hours land in v2 only, below.

        ``units`` is the key owner's resolved unit set, supplied by the route
        (D7). This service never resolves it and never reads the instance-wide
        ``imperial_gallon_standard``, so the conversion context can only be
        the one the caller passed in. ``odometer`` stays miles regardless;
        only the MPG pair's gallon flavour follows ``units`` (D4b).
        """
        core = await self._vehicle_core(user_id, vin, allowed_vins)
        if core is None:
            return None
        mpg = forced_mpg_adapter(units)
        return WidgetVehicle(
            label=core.label,
            year=core.year,
            make=core.make,
            model=core.model,
            odometer=_as_int(_MILES, core.odometer_km),
            odometer_date=core.odometer_date,
            recent_mpg=_as_float(mpg, core.recent_l100km),
            average_mpg=_as_float(mpg, core.average_l100km),
            upcoming_maintenance=core.upcoming_maintenance,
            overdue_maintenance=core.overdue_maintenance,
            service_records=core.service_records,
            fuel_records=core.fuel_records,
            last_service_date=core.last_service_date,
            last_fuel_date=core.last_fuel_date,
            documents=core.documents,
            notes=core.notes,
            photos=core.photos,
        )

    async def vehicle_v2(
        self, user_id: int, vin: str, allowed_vins: list[str] | None, *, units: UnitSet
    ) -> WidgetVehicleV2 | None:
        """Per-vehicle rollup exposing both metric and imperial units.

        A strict superset of the v1 `vehicle()` shape. The route maps None → 404.

        ``units`` is the key owner's resolved unit set, supplied by the route
        (D7), exactly as in `vehicle()` above. v2 deliberately exposes BOTH
        systems, so every field here keeps the meaning its name states and
        only the MPG pair's gallon flavour follows ``units``.
        """
        core = await self._vehicle_core(user_id, vin, allowed_vins)
        if core is None:
            return None
        mpg = forced_mpg_adapter(units)
        return WidgetVehicleV2(
            label=core.label,
            year=core.year,
            make=core.make,
            model=core.model,
            odometer=_as_int(_MILES, core.odometer_km),
            odometer_km=_as_int(_KILOMETRES, core.odometer_km),
            odometer_date=core.odometer_date,
            recent_l_per_100km=_as_float(_L_PER_100KM, core.recent_l100km),
            average_l_per_100km=_as_float(_L_PER_100KM, core.average_l100km),
            recent_km_per_l=_as_float(_KM_PER_L, core.recent_l100km),
            average_km_per_l=_as_float(_KM_PER_L, core.average_l100km),
            recent_mpg=_as_float(mpg, core.recent_l100km),
            average_mpg=_as_float(mpg, core.average_l100km),
            latest_hours=core.latest_hours,
            average_l_per_hr=core.average_l_per_hr,
            average_cost_per_hr=core.average_cost_per_hr,
            upcoming_maintenance=core.upcoming_maintenance,
            overdue_maintenance=core.overdue_maintenance,
            service_records=core.service_records,
            fuel_records=core.fuel_records,
            last_service_date=core.last_service_date,
            last_fuel_date=core.last_fuel_date,
            documents=core.documents,
            notes=core.notes,
            photos=core.photos,
        )

    # -------------------------------------------------------------------------
    # Internal query helpers (each hits a single indexed path)
    # -------------------------------------------------------------------------

    async def _scalar_count(self, column: InstrumentedAttribute[str], vins: list[str]) -> int:
        if not vins:
            return 0
        stmt = select(func.count()).where(column.in_(vins))
        return int((await self.db.execute(stmt)).scalar_one() or 0)

    async def _count_and_latest(
        self,
        vin_col: InstrumentedAttribute[str],
        date_col: InstrumentedAttribute[date_type],
        vin: str,
    ) -> tuple[int, date_type | None]:
        stmt = select(func.count(), func.max(date_col)).where(vin_col == vin)
        count, latest = (await self.db.execute(stmt)).one()
        return int(count or 0), latest

    async def _latest_odometer_reading(self, vin: str) -> tuple[Decimal | None, date_type | None]:
        """Latest odometer reading for `vin` as canonical km (Decimal) + date.

        The single metric source for both the v1 (miles) and v2 (km + miles)
        response formatting and the mileage-based reminder comparison.
        """
        stmt = (
            select(OdometerRecord.odometer_km, OdometerRecord.date)
            .where(OdometerRecord.vin == vin)
            .order_by(
                OdometerRecord.date.desc(),
                OdometerRecord.odometer_km.desc(),
                OdometerRecord.id.desc(),
            )
            .limit(1)
        )
        row = (await self.db.execute(stmt)).first()
        if row is None:
            return None, None
        return row.odometer_km, row.date

    async def _latest_odometer_km(self, vin: str) -> Decimal | None:
        """Internal: latest odometer reading for `vin` in km, fraction and all.

        Not cut to whole km: 10000.8 read as 10000 left a reminder due at
        10000.4 not yet overdue here while the dashboard said it was.
        """
        stmt = (
            select(OdometerRecord.odometer_km)
            .where(OdometerRecord.vin == vin)
            .order_by(
                OdometerRecord.date.desc(),
                OdometerRecord.odometer_km.desc(),
                OdometerRecord.id.desc(),
            )
            .limit(1)
        )
        row = (await self.db.execute(stmt)).first()
        if row is None or row.odometer_km is None:
            return None
        return row.odometer_km

    async def _reminder_totals(self, vins: list[str]) -> tuple[int, int]:
        """Sum overdue and upcoming pending reminders across `vins`.

        Overdue derivation per reminder (Task 8: routed through the shared
        `is_reminder_overdue` helper, so this now also honors ``due_hours``):
          (due_date <= today) OR (due_mileage_km <= current odometer_km)
          OR (due_hours <= current engine hours)
        Each VIN's current odometer_km / engine hours comes from its own
        latest-reading query, fetched ONCE per VIN here (not per reminder) —
        the reminder query then classifies with a per-VIN comparison.
        """
        if not vins:
            return 0, 0

        # Per-VIN latest odometer_km / engine hours for mileage/hours-based
        # overdue checks — one fetch per VIN, reused for every reminder.
        odometer_by_vin: dict[str, Decimal] = {}
        hours_by_vin: dict[str, Decimal] = {}
        for vin in vins:
            current_km = await self._latest_odometer_km(vin)
            if current_km is not None:
                odometer_by_vin[vin] = current_km
            current_hours = await get_current_hours(vin, self.db)
            if current_hours is not None:
                hours_by_vin[vin] = current_hours

        overdue_total = 0
        upcoming_total = 0
        for vin in vins:
            current_odometer_km = odometer_by_vin.get(vin)
            current_hours = hours_by_vin.get(vin)
            overdue, upcoming = await self._overdue_upcoming(
                [vin], current_odometer_km, current_hours
            )
            overdue_total += overdue
            upcoming_total += upcoming
        return overdue_total, upcoming_total

    async def _overdue_upcoming(
        self,
        vins: list[str],
        current_odometer_km: Decimal | None,
        current_hours: Decimal | None,
    ) -> tuple[int, int]:
        """Classify pending reminders for the given VIN(s).

        The shared `classify_pending_reminders` split (date, mileage, OR
        hours overdue; snoozed in no count), so a pure `hours` reminder counts
        here exactly like it does on the dashboard/detail-stats surfaces.
        """
        if not vins:
            return 0, 0
        today = household_today()
        stmt = select(Reminder).where(Reminder.vin.in_(vins), Reminder.status == "pending")
        reminders = (await self.db.execute(stmt)).scalars().all()
        # No rates: the widget has no due-soon figure, so no projection is needed.
        counts = classify_pending_reminders(
            reminders, current_odometer_km, current_hours, None, None, today
        )
        return counts.overdue, counts.upcoming

    async def _consumption_l100km(self, vin: str) -> tuple[Decimal | None, Decimal | None]:
        """Return (recent, average) consumption in L/100km over the last 10 full
        tanks, towing tanks left out.

        The single metric source for both the legacy MPG output (v1) and the
        metric/km-per-L output (v2). Scored by `fuel_service.economy_periods`,
        the model every other surface uses (partials fold in, a missed fill-up
        re-anchors, towing tanks are tagged). Recent is the last 3 non-towing,
        plausible tanks in the window, average all of them, each total fuel over
        total distance. Conversion to MPG / km-per-L happens at the response
        boundary.

        Bounded: the 11 highest full-tank odometers (one more than
        AVERAGE_MPG_WINDOW, to anchor the oldest) fix the span, and only the
        fill-ups inside it are loaded. Chosen by odometer, the axis the tanks
        are scored on, so a misdated fill-up can neither drop the newest tank
        nor stretch the span over the whole history. Bottle refills and
        charges can't take a slot: they never close a tank (#337).

        Three queries: the span's ends, the fill-ups inside it, and the ones
        with no odometer dated from the span's oldest fill-up on, which
        economy_periods places by date (#337). On consistently dated data that
        date bound gives exactly what the full history gives. A misdated tank
        inside the window can move it, the same limit the placement has
        everywhere: the window's oldest tank typo'd into the past pulls every
        older reading-less fill-up into the window's first tank, and typo'd
        into the future it leaves some of that tank's out. The fuel tab is
        right either way, and the window itself is still picked by odometer.
        """
        span_ends = [
            km
            for km in (
                await self.db.execute(
                    select(FuelRecord.odometer_km)
                    .where(
                        FuelRecord.vin == vin,
                        FuelRecord.is_full_tank.is_(True),
                        FuelRecord.odometer_km.is_not(None),
                        not_(non_liquid_fill_clause()),
                    )
                    .order_by(FuelRecord.odometer_km.desc(), FuelRecord.id.desc())
                    .limit(AVERAGE_MPG_WINDOW + 1)
                )
            )
            .scalars()
            .all()
            # The query already drops nulls; this just tells pyright.
            if km is not None
        ]
        if len(span_ends) < 2:
            return None, None

        span = list(
            (
                await self.db.execute(
                    select(FuelRecord)
                    .where(
                        FuelRecord.vin == vin,
                        FuelRecord.odometer_km.is_not(None),
                        FuelRecord.odometer_km >= min(span_ends),
                        FuelRecord.odometer_km <= max(span_ends),
                    )
                    .order_by(
                        FuelRecord.odometer_km.asc(), FuelRecord.date.asc(), FuelRecord.id.asc()
                    )
                )
            )
            .scalars()
            .all()
        )
        # On PostgreSQL each statement sees the latest commit, so a delete can
        # empty the span after its ends were read (Codex R1-M1).
        if not span:
            return None, None
        readingless = list(
            (
                await self.db.execute(
                    select(FuelRecord).where(
                        FuelRecord.vin == vin,
                        FuelRecord.odometer_km.is_(None),
                        FuelRecord.date >= min(record.date for record in span),
                    )
                )
            )
            .scalars()
            .all()
        )
        ordinary = [
            period
            for period in economy_periods(span + readingless)
            if not period.towing and period.plausible
        ]
        return (
            average_l_per_100km(ordinary[-RECENT_MPG_WINDOW:]),
            average_l_per_100km(ordinary),
        )

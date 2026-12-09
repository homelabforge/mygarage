"""Brake tracking business logic: axle setup, measurements, brake jobs and the axle reminders (#202)."""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import get_args

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.wheel_layouts import BrakePosition, VehicleWheels, layout_axles, wheels_for
from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark
from app.models.reminder import Reminder
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.brake import (
    DISC_MEASURES,
    DRUM_MEASURES,
    MEASURES,
    BrakeAxleResponse,
    BrakeAxleUpdate,
    BrakeCornerResponse,
    BrakeJobCreate,
    BrakeJobResponse,
    BrakeJobUpdate,
    BrakeMeasurementBatchCreate,
    BrakeMeasurementResponse,
    BrakeMeasurementUpdate,
    BrakeOverviewResponse,
)
from app.services.brake_wear import (
    AXLE_OF,
    AXLES,
    Axle,
    AxleSetup,
    BrakeCondition,
    BrakeWear,
    BrakeWearStatus,
    axle_setup,
    brake_condition,
    estimate_reads,
    history_type,
    latest_job,
    pad_checks,
    project_brake_wear,
    reminder_due,
    surface_reading,
)
from app.services.reminder_service import start_readings
from app.services.tire_service import TireService
from app.services.usage_axis import NO_USAGE_ON_TRAILER, UsageAxis, VehicleAxes
from app.services.vehicle_lock import lock_vehicle_for_write
from app.services.wheel_layout_service import refuse_off_layout, vehicle_wheels
from app.utils.household_time import household_today
from app.utils.logging_utils import sanitize_for_log

logger = logging.getLogger(__name__)

#: `vehicle_reminders.source` for each axle's "brake pads low" reminder. The
#: sync finds its reminder by this and never adopts a row a person wrote.
REMINDER_SOURCE: dict[Axle, str] = {
    "front": "low_brakes_front",
    "middle": "low_brakes_middle",
    "rear": "low_brakes_rear",
    "single": "low_brakes_single",
}

#: The 409 for a new brake row, or a new figure, on an axle with no brakes.
NO_BRAKES_ON_AXLE = "This axle has no brakes"
#: The 422 for No brakes on a motor vehicle's axle.
NO_BRAKES_ON_MOTOR_VEHICLE = "Only a trailer axle can be set to no brakes"
#: The 409 for a disc or drum setup on a trailer with no brakes. Every read
#: says none there, so the saved row would never show.
NO_BRAKES_ON_TRAILER = "This trailer has no brakes. Set its Brake Type first."

_LOW = (BrakeCondition.DUE_SOON, BrakeCondition.REPLACE_NOW)
#: What the corners are judged on. The rotor and drum limits only flag a figure.
_JUDGED_SETUP = ("brake_type", "min_thickness_mm", "new_thickness_mm")
#: What a job writes into its corners' measurements, and moves when it moves.
_JOB_CONTEXT = ("performed_on", "odometer_km", "engine_hours")
#: The axles a motor vehicle's setup always took, whatever its layout (a boat on none, say).
_MOTOR_AXLES: frozenset[Axle] = frozenset({"front", "rear"})


@dataclass(frozen=True)
class _Corner:
    """One corner worked out: what its card and its axle reminder read."""

    position: BrakePosition
    #: False for a corner the layout doesn't have that still has history.
    on_layout: bool
    setup: AxleSetup
    wear: BrakeWear
    condition: BrakeCondition
    measurements: list[BrakeMeasurement]
    jobs: list[BrakeJob]
    #: The measurements its estimate runs on (`pad_checks`).
    checks: list[BrakeMeasurement]


def _news(marks: dict[str, BrakeReminderMark], low: Sequence[_Corner]) -> bool:
    """Whether a closed reminder has something new to say about a LOW corner.

    A corner it never covered, a pad check entered since, found by id (the
    clocks stamp whole seconds and a person can edit the reminder), or replace
    now it hasn't covered, which a setup change can bring without a measurement.
    """
    for corner in low:
        mark = marks.get(corner.position)
        if mark is None:
            return True
        if any(m.id > mark.seen_through_id for m in corner.checks):
            return True
        if corner.condition is BrakeCondition.REPLACE_NOW and not mark.covered_replace_now:
            return True
    return False


def _newest_first[R: BrakeMeasurement | BrakeJob](rows: Iterable[R]) -> list[R]:
    def key(row: R) -> tuple[dt.date, int]:
        day = row.recorded_at if isinstance(row, BrakeMeasurement) else row.performed_on
        return (day, row.id or 0)

    return sorted(rows, key=key, reverse=True)


def _reminder_title(setup: AxleSetup) -> str:
    """Title of an axle's low-brakes reminder, read in the calendar and the notification.

    A one-axle trailer's has no axle word. Never asked for an axle with no
    brakes: the sync closes that one's reminder instead.
    """
    part = "shoes" if setup.brake_type == "drum" else "pads"
    if setup.axle == "single":
        return f"Brake {part} low"
    return f"{setup.axle.capitalize()} brake {part} low"


UNTRACKED_DISTANCE = (
    "This vehicle doesn't track distance, so a brake record can't take an odometer reading. "
    "Use the hour meter instead."
)
UNTRACKED_HOURS = (
    "This vehicle doesn't track engine hours, so a brake record can't take an hour meter reading."
)


def _refuse_untracked(
    axes: VehicleAxes, odometer_km: object | None, engine_hours: object | None
) -> None:
    """422 a brake write carrying a figure for an axis the vehicle doesn't track. A null is fine."""
    # A trailer takes neither, so it gets its own message, not "use the other one".
    if axes.untracked and (odometer_km is not None or engine_hours is not None):
        raise HTTPException(status_code=422, detail=NO_USAGE_ON_TRAILER)
    if odometer_km is not None and not axes.tracks("distance"):
        raise HTTPException(status_code=422, detail=UNTRACKED_DISTANCE)
    if engine_hours is not None and not axes.tracks("hours"):
        raise HTTPException(status_code=422, detail=UNTRACKED_HOURS)


def _refuse_no_brakes(setups: dict[Axle, AxleSetup], positions: Iterable[BrakePosition]) -> None:
    """409 a new brake row on an axle with no brakes, before anything is written.

    Goes ahead of `_refuse_other_type`, which reads anything but disc as drum.
    """
    if any(setups[AXLE_OF[position]].brake_type == "none" for position in positions):
        raise HTTPException(status_code=409, detail=NO_BRAKES_ON_AXLE)


def _refuse_other_type(position: str, setup: AxleSetup, figures: dict[str, object]) -> None:
    """422 a figure the corner's brake type doesn't take. A null is fine on any."""
    foreign = DRUM_MEASURES if setup.brake_type == "disc" else DISC_MEASURES
    wrong = sorted(name for name in foreign if figures.get(name) is not None)
    if wrong:
        raise HTTPException(
            status_code=422,
            detail=(
                f"{position} is set up as {setup.brake_type} brakes and doesn't take "
                f"{', '.join(wrong)}. Change Axle setup first if that's wrong."
            ),
        )


#: A row a write left, and the fields an edit gave it. None for a new row.
_Written = tuple[BrakeMeasurement | BrakeJob, Collection[str] | None]


def _given(row: BrakeMeasurement | BrakeJob, changes: dict[str, object]) -> set[str]:
    """The fields an edit gives a new value. Run it before the edit lands.

    Clearing one takes away instead: a delete in effect, so it's left out.
    (Turning the pad job off is kept, but no news anyway: the job is no longer
    the pad job, so the estimate reads nothing of it.) The drawers send every
    field, so this reads the values, not the keys.
    """
    return {
        name for name, value in changes.items() if value is not None and getattr(row, name) != value
    }


def _pad_news(
    written: Iterable[_Written], corners: Sequence[_Corner], axis: UsageAxis
) -> set[Axle]:
    """The axles a write brought pad news: something their estimate reads.

    A new row if the estimate reads it at all, an edit if it gave a value to
    a field the estimate reads from the row (`estimate_reads`). So a
    rotor-only check, history from before the pad job, the other brake
    type's records, an older pad job, notes, the reading the rate doesn't run
    on, or an edit that only takes something away is no news.
    """
    by_position = {c.position: c for c in corners}
    news: set[Axle] = set()
    for row, given in written:
        corner = by_position[row.position]
        reads = estimate_reads(row, corner.measurements, corner.jobs, corner.setup, axis)
        if reads if given is None else reads.intersection(given):
            news.add(AXLE_OF[row.position])
    return news


class BrakeService:
    """Reads and writes one vehicle's brakes, and keeps its axle reminders in step."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def _lock(self, vin: str, current_user: User | None) -> VehicleAxes:
        """The vehicle lock, then the axes, for a write already past its access check.

        In the tire order: the access check runs in each public method itself
        (the CI authz tripwire reads one call level down from the route), the
        lock comes next, and only then any brake read, so every read after it
        sees the last committed writer.
        """
        await lock_vehicle_for_write(self.db, vin)
        return await TireService(self.db).request_axes(current_user, vin)

    async def _load(self, vin: str) -> tuple[list[BrakeMeasurement], list[BrakeJob]]:
        """Every measurement and job of the vehicle, read fresh from the database."""
        fresh = {"populate_existing": True}
        measurements = (
            (
                await self.db.execute(
                    select(BrakeMeasurement)
                    .where(BrakeMeasurement.vin == vin)
                    .execution_options(**fresh)
                )
            )
            .scalars()
            .all()
        )
        jobs = (
            (
                await self.db.execute(
                    select(BrakeJob).where(BrakeJob.vin == vin).execution_options(**fresh)
                )
            )
            .scalars()
            .all()
        )
        return list(measurements), list(jobs)

    async def _axle_setups(
        self,
        vin: str,
        wheels: VehicleWheels,
        measurements: Sequence[BrakeMeasurement] | None = None,
    ) -> dict[Axle, AxleSetup]:
        """Every axle's setup. The one rule the corners, the reminders and Axle setup read.

        A saved row wins, else the vehicle's starting type. Only on a trailer
        does an unsaved axle go by its own pad history first, and a trailer
        with no brakes reads none on every axle whatever is saved (the rows
        stay). A motor vehicle reads a saved none, left from when it was a
        trailer, as not set up. `measurements` are the vehicle's, read here
        when not given.
        """
        rows = {
            row.axle: row
            for row in (
                await self.db.execute(
                    select(BrakeAxle)
                    .where(BrakeAxle.vin == vin)
                    .execution_options(populate_existing=True)
                )
            ).scalars()
        }
        if not wheels.is_trailer:
            braked = {axle: row for axle, row in rows.items() if row.brake_type != "none"}
            return {
                axle: axle_setup(axle, braked.get(axle), wheels.default_brake_type)
                for axle in AXLES
            }
        if not wheels.brakes_tracked:
            return {axle: axle_setup(axle, None, "none") for axle in AXLES}
        if measurements is None:
            measurements = (
                (await self.db.execute(select(BrakeMeasurement).where(BrakeMeasurement.vin == vin)))
                .scalars()
                .all()
            )
        return {
            axle: axle_setup(
                axle,
                rows.get(axle),
                wheels.default_brake_type,
                history_type=history_type(m for m in measurements if AXLE_OF[m.position] == axle),
            )
            for axle in AXLES
        }

    async def _corners(
        self, vin: str, axes: VehicleAxes, wheels: VehicleWheels
    ) -> tuple[dict[Axle, AxleSetup], tuple[Axle, ...], list[_Corner]]:
        """Every axle's setup, the axles listed, and each corner worked out, from what is stored now.

        The layout's axles and corners first, then any other corner that still
        has rows (the type, layout or axle count changed under it) and its
        axle, in vocabulary order. A corner on an axle with no brakes shows
        only while it has rows. The reminder sync reads all of them, so old
        low pads keep their reminder.
        """
        measurements, jobs = await self._load(vin)
        setups = await self._axle_setups(vin, wheels, measurements)
        layout = wheels.layout
        today = household_today()
        used = {row.position for row in (*measurements, *jobs)}
        off_layout = [
            p for p in get_args(BrakePosition) if p in used and p not in layout.brake_positions
        ]
        own_axles = layout_axles(layout)
        stranded = {AXLE_OF[p] for p in off_layout}
        listed: tuple[Axle, ...] = (
            *own_axles,
            *(a for a in AXLES if a in stranded and a not in own_axles),
        )
        corners: list[_Corner] = []
        for position in (*layout.brake_positions, *off_layout):
            setup = setups[AXLE_OF[position]]
            own_measurements = [m for m in measurements if m.position == position]
            own_jobs = [j for j in jobs if j.position == position]
            if setup.brake_type == "none" and not own_measurements and not own_jobs:
                continue
            wear = project_brake_wear(
                own_measurements,
                own_jobs,
                setup,
                axes.primary,
                usage_tracked=not axes.untracked,
            )
            corners.append(
                _Corner(
                    position=position,
                    on_layout=position in layout.brake_positions,
                    setup=setup,
                    wear=wear,
                    condition=brake_condition(wear, setup, today),
                    measurements=own_measurements,
                    jobs=own_jobs,
                    checks=pad_checks(own_measurements, own_jobs, setup),
                )
            )
        return setups, listed, corners

    @staticmethod
    def _corner_response(corner: _Corner) -> BrakeCornerResponse:
        wear, setup = corner.wear, corner.setup
        latest = wear.latest
        surface = surface_reading(corner.measurements, corner.jobs, setup)
        last_job = latest_job(corner.jobs, lambda _job: True)
        projected = wear.status in (
            BrakeWearStatus.PROJECTED,
            BrakeWearStatus.AT_OR_BELOW_MINIMUM,
        )
        return BrakeCornerResponse(
            position=corner.position,
            on_layout=corner.on_layout,
            axle=setup.axle,
            brake_type=setup.brake_type,
            condition=corner.condition.value,
            wear_status=wear.status.value,
            thinnest_mm=wear.thinnest_mm,
            inner_pad_mm=wear.inner_pad_mm,
            outer_pad_mm=wear.outer_pad_mm,
            shoe_mm=wear.shoe_mm,
            inner_pad_measured_on=wear.inner_measured_on,
            outer_pad_measured_on=wear.outer_measured_on,
            measured_on=latest.recorded_at if latest is not None else None,
            measured_odometer_km=latest.odometer_km if latest is not None else None,
            measured_hours=latest.engine_hours if latest is not None else None,
            surface_mm=surface.value_mm if surface is not None else None,
            surface_measured_on=surface.measured_on if surface is not None else None,
            surface_past_limit=surface.past_limit if surface is not None else False,
            projected_usage_remaining=wear.usage_remaining if projected else None,
            projected_wear_date=wear.wear_date if projected else None,
            reading_needed_on=wear.reading_needed_on,
            worn_by=wear.worn_by,
            last_job=BrakeJobResponse.model_validate(last_job) if last_job is not None else None,
            measurements=[
                BrakeMeasurementResponse.model_validate(m)
                for m in _newest_first(corner.measurements)
            ],
            jobs=[BrakeJobResponse.model_validate(j) for j in _newest_first(corner.jobs)],
        )

    async def _respond(
        self, vin: str, axes: VehicleAxes, wheels: VehicleWheels
    ) -> BrakeOverviewResponse:
        setups, listed, corners = await self._corners(vin, axes, wheels)
        return BrakeOverviewResponse(
            wheel_layout=wheels.layout.id,
            usage_axis=axes.primary.kind,
            tracks_distance=axes.tracks("distance"),
            tracks_hours=axes.tracks("hours"),
            no_brakes_allowed=wheels.is_trailer,
            axles=[
                BrakeAxleResponse(
                    axle=setup.axle,
                    brake_type=setup.brake_type,
                    min_thickness_mm=setup.min_thickness_mm,
                    new_thickness_mm=setup.new_thickness_mm,
                    rotor_min_mm=setup.rotor_min_mm,
                    drum_max_mm=setup.drum_max_mm,
                    configured=setup.configured,
                    due_soon_mm=setup.due_soon_mm,
                )
                for setup in (setups[axle] for axle in listed)
            ],
            corners=[self._corner_response(c) for c in corners],
        )

    async def _finish(
        self,
        vin: str,
        axes: VehicleAxes,
        *,
        evidence: Collection[Axle] = (),
        written: Iterable[_Written] = (),
        wheels: VehicleWheels | None = None,
    ) -> BrakeOverviewResponse:
        """Sync the axle reminders from what this write left, commit once, and answer.

        The axles the write brings pad news about are the ones it can complete
        (see `_sync_axle_reminders`): `evidence`, and each axle whose estimate
        reads what the write gave a row in `written` (`_pad_news`). A delete
        passes neither. `wheels` is for a write that already read them.
        """
        await self.db.flush()
        if wheels is None:
            wheels = await vehicle_wheels(self.db, vin)
        setups, listed, corners = await self._corners(vin, axes, wheels)
        news: set[Axle] = {*evidence, *_pad_news(written, corners, axes.primary)}
        await self._sync_axle_reminders(vin, wheels, setups, listed, corners, evidence=news)
        await self.db.commit()
        return await self._respond(vin, axes, wheels)

    async def _sync_axle_reminders(
        self,
        vin: str,
        wheels: VehicleWheels,
        setups: dict[Axle, AxleSetup],
        listed: Sequence[Axle],
        corners: Sequence[_Corner],
        *,
        evidence: Collection[Axle],
        raise_only: bool = False,
    ) -> None:
        """Raise, keep current, or complete each axle's "brake pads low" reminder.

        A corner is LOW (due soon or replace now), OK (measured above the
        band, or its pads replaced since), or unknown. Any LOW corner raises
        the axle's reminder; it completes only when none is LOW and at least
        one is OK. An axle with nothing known leaves it alone: not knowing is
        not a measurement of healthy pads.

        Only pad news on the axle completes one (`evidence`): a change to its
        brake type, minimum or new thickness, or a write that gives one of its
        corners' estimates something it reads (`_pad_news`): a pad check or the
        pad job, or an edit that sets a check's figure, date or reading, the
        pad job's date or the pads on, or a job's date or reading that moves a
        check it wrote.
        A delete is no evidence, and nor is an edit that only takes something
        away. Taking away the low figure is not news that the pads are fine,
        and deleting one to re-enter it would otherwise close the reminder and
        open a new one, losing its snooze and notifying again. Nor is a write
        to the other axle, or one the estimate doesn't read (a rotor-only
        check, older history): after a delete leaves no corner LOW, the next
        write anywhere on the vehicle would complete it.

        A reminder the user closed stays closed until there is something new
        (`_news`). Done, dismissed or deleted, it's all one: that is read from
        the corners' marks (`BrakeReminderMark`), never from the reminder row,
        which the user can edit. A write with evidence that leaves the axle OK
        deletes its marks, and completes the reminder if one is pending: an
        axle that went OK and then LOW again raises, whoever closed it. The
        daily pass only raises (`raise_only`): a pending reminder is left as
        the user may have edited it.

        It visits the axles listed, plus any other with a pending reminder or
        marks. An axle with no brakes never raises, and nor does one on a
        trailer that has gone (off the layout, its history deleted): no brake
        write can reach that one again. Outside the daily pass either gets its
        pending reminder completed and its marks deleted, news or not. A motor
        vehicle's gone axle keeps today's rule, since its pads were real.
        """
        all_marks: dict[BrakePosition, BrakeReminderMark] = {
            row.position: row
            for row in (
                await self.db.execute(select(BrakeReminderMark).where(BrakeReminderMark.vin == vin))
            ).scalars()
        }
        pending_sources = set(
            (
                await self.db.execute(
                    select(Reminder.source).where(
                        Reminder.vin == vin,
                        Reminder.source.in_(REMINDER_SOURCE.values()),
                        Reminder.status == "pending",
                    )
                )
            ).scalars()
        )
        marked = {AXLE_OF[position] for position in all_marks}
        visit = list(listed)
        visit.extend(
            axle
            for axle in AXLES
            if axle not in listed and (REMINDER_SOURCE[axle] in pending_sources or axle in marked)
        )
        for axle in visit:
            source = REMINDER_SOURCE[axle]
            setup = setups[axle]
            on_axle = [c for c in corners if AXLE_OF[c.position] == axle]
            low = [c for c in on_axle if c.condition in _LOW]
            ok = [c for c in on_axle if c.condition is BrakeCondition.OK]
            marks = {p: m for p, m in all_marks.items() if AXLE_OF[p] == axle}

            owned = (
                (
                    await self.db.execute(
                        select(Reminder)
                        .where(
                            Reminder.vin == vin,
                            Reminder.source == source,
                            Reminder.status == "pending",
                        )
                        .order_by(Reminder.id)
                    )
                )
                .scalars()
                .all()
            )
            existing = owned[0] if owned else None
            if not raise_only:
                for duplicate in owned[1:]:
                    duplicate.status = "done"

            if setup.brake_type == "none" or (wheels.is_trailer and axle not in listed):
                # Nothing left that could ever be LOW or OK here, so a write
                # closes it. The daily pass leaves it: a day passing is no news.
                if not raise_only:
                    if existing is not None:
                        existing.status = "done"
                    for mark in marks.values():
                        await self.db.delete(mark)
                continue
            if low:
                # Every LOW corner has a thinnest figure and its date, so each
                # has a due date; none falls back to today (that would slide).
                dues = [
                    d for c in low if (d := reminder_due(c.wear, c.condition, c.setup)) is not None
                ]
                assert dues, "a LOW corner always has a measured thinnest figure"
                due = min(dues)
                title = _reminder_title(setup)
                if existing is None:
                    if not _news(marks, low):
                        continue
                    start_km, start_hours = await start_readings(self.db, vin)
                    self.db.add(
                        Reminder(
                            vin=vin,
                            source=source,
                            title=title,
                            # A date: the wear estimate is distance REMAINING,
                            # not an odometer to be due at.
                            reminder_type="date",
                            due_date=due,
                            status="pending",
                            start_odometer_km=start_km,
                            start_hours=start_hours,
                        )
                    )
                elif not raise_only:
                    existing.title = title
                    existing.due_date = due
                # Pending now, so every LOW corner has been told. Only those: a
                # corner that was fine then and goes LOW later is news. The daily
                # pass writes them too, for a reminder that has no marks yet.
                for corner in low:
                    newest = max(m.id for m in corner.checks)
                    replace_now = corner.condition is BrakeCondition.REPLACE_NOW
                    mark = marks.get(corner.position)
                    if mark is None:
                        self.db.add(
                            BrakeReminderMark(
                                vin=vin,
                                position=corner.position,
                                seen_through_id=newest,
                                covered_replace_now=replace_now,
                            )
                        )
                        continue
                    # Never back: a job or a setup change made while pending,
                    # then undone after the close, is nothing new.
                    mark.seen_through_id = max(mark.seen_through_id, newest)
                    mark.covered_replace_now = mark.covered_replace_now or replace_now
            elif raise_only:
                continue
            elif ok and axle in evidence:
                if existing is not None:
                    existing.status = "done"
                # Pending or closed: an axle seen OK forgets what it was told.
                for mark in marks.values():
                    await self.db.delete(mark)
            elif existing is not None and existing.title != _reminder_title(setup):
                # Left pending: still name the axle's brakes as they're set up now.
                existing.title = _reminder_title(setup)

    async def overview(self, vin: str, current_user: User | None) -> BrakeOverviewResponse:
        """The vehicle's axles and corners (plus any old off-layout ones), with history."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db)
        axes = await TireService(self.db).request_axes(current_user, vin)
        return await self._respond(vin, axes, await vehicle_wheels(self.db, vin))

    async def raise_reminders_for(self, vin: str) -> None:
        """The daily pass for one vehicle: raise only, no lock, no commit.

        The caller holds the vehicle lock. Archived or gone, the vehicle is
        skipped, judged here so the lock has been taken first.
        """
        vehicle = await self.db.get(Vehicle, vin, populate_existing=True)
        if vehicle is None or vehicle.archived_at is not None:
            return
        axes = VehicleAxes.for_vehicle(
            vehicle.usage_unit, vehicle.secondary_usage_enabled, vehicle_type=vehicle.vehicle_type
        )
        # The row was just read fresh, its trailer copies included.
        wheels = wheels_for(
            vehicle_type=vehicle.vehicle_type,
            wheel_layout=vehicle.wheel_layout,
            axle_count=vehicle.trailer_axle_count,
            trailer_brake_type=vehicle.trailer_brake_type,
            vin=vin,
        )
        setups, listed, corners = await self._corners(vin, axes, wheels)
        await self._sync_axle_reminders(
            vin, wheels, setups, listed, corners, evidence=(), raise_only=True
        )

    async def sync_trailer_brakes(self, vin: str) -> None:
        """Bring the axle reminders in step with a saved axle count or Brake Type. No lock, no commit.

        The trailer panel's save calls it holding the vehicle lock, with its
        write flushed. A trailer details write leaves the old copies on any
        Vehicle the session holds, so the wheels come from `vehicle_wheels`.
        It's no pad news: nothing completes on an OK axle, but an axle with no
        brakes (every axle, once the brakes are off) closes its reminder, and
        a LOW one keeps its title and due date current. A motor vehicle's
        brakes never read trailer details, so it's left alone.
        """
        wheels = await vehicle_wheels(self.db, vin)
        if not wheels.is_trailer:
            return
        await self._sync_stored(vin, wheels)

    async def low_axles(self, vin: str) -> frozenset[Axle]:
        """The axles with a LOW corner, as stored now. No lock, no commit.

        The vehicle PUT reads it under the vehicle lock before a type change
        lands, for `sync_after_type_change`.
        """
        wheels = await vehicle_wheels(self.db, vin)
        _, _, corners = await self._corners(vin, await self._stored_axes(vin), wheels)
        return frozenset(AXLE_OF[c.position] for c in corners if c.condition in _LOW)

    async def sync_after_type_change(self, vin: str, low_before: Collection[Axle]) -> None:
        """Bring the axle reminders in step with a flushed change into or out of a trailer.

        No lock, no commit: the vehicle PUT holds the vehicle lock and commits
        the type with this, so a sync that fails fails the save and the same
        PUT can just go again. Every axle is synced for whatever the vehicle is
        now, and a motor vehicle gets the motor rules.

        The type change judges every corner again (a trailer has no odometer,
        so no projection), so an axle it took out of LOW has news, and its
        reminder closes once a corner reads OK. That's `low_before`, read
        before the change landed. An axle that wasn't LOW has none: its
        reminder is pending for something the type didn't touch, like a low
        figure that was deleted.
        """
        await self._sync_stored(vin, await vehicle_wheels(self.db, vin), evidence=low_before)

    async def _stored_axes(self, vin: str) -> VehicleAxes:
        """The vehicle's axes off its row, read fresh: a copy the session holds can predate the lock.

        Refreshes the session's Vehicle too, so the caller flushes first.
        """
        vehicle = await self.db.get(Vehicle, vin, populate_existing=True)
        assert vehicle is not None, "vehicle_wheels just found it"
        return VehicleAxes.for_vehicle(
            vehicle.usage_unit, vehicle.secondary_usage_enabled, vehicle_type=vehicle.vehicle_type
        )

    async def _sync_stored(
        self, vin: str, wheels: VehicleWheels, *, evidence: Collection[Axle] = ()
    ) -> None:
        """Every axle's reminder from what's stored now. No lock, no commit.

        No pad news unless the caller brings some (`evidence`).
        """
        setups, listed, corners = await self._corners(vin, await self._stored_axes(vin), wheels)
        await self._sync_axle_reminders(
            vin, wheels, setups, listed, corners, evidence=evidence, raise_only=False
        )

    async def refresh_reminders(self) -> None:
        """Raise the axle reminders that time alone has made due. The daily job, at 08:00.

        A corner turns due soon once its projected wear date is within
        `DUE_SOON_DAYS`, and nothing gets written for that to happen, so the
        sync on writes alone would leave the tab saying due soon with no
        reminder. Raise only: a day passing is not a measurement, so it's no
        evidence and never completes one (the delete rule), and it leaves a
        pending one as it is, title and due date included (`raise_only`). It
        still writes the axle's marks, so a reminder raised before the marks
        existed stays closed once the user closes it.

        No request and no user, so no access check: the scheduler works for
        the whole household. Archived vehicles are skipped, like the odometer
        milestones, judged after the lock so one archived or deleted while the
        pass runs is skipped too. One vehicle failing is logged and the rest
        still run.
        """
        vins = (
            (
                await self.db.execute(
                    select(BrakeMeasurement.vin).distinct().order_by(BrakeMeasurement.vin)
                )
            )
            .scalars()
            .all()
        )
        # No commit before the first lock: on SQLite a bare SELECT leaves the
        # driver outside a transaction, which is what the lock needs.
        for vin in vins:
            try:
                await lock_vehicle_for_write(self.db, vin)
                await self.raise_reminders_for(vin)
                # Ends the lock's transaction, so the next vehicle can take its own.
                await self.db.commit()
            except Exception as e:
                await self.db.rollback()
                logger.error("Brake reminder refresh failed for %s: %s", sanitize_for_log(vin), e)

    async def update_axle(
        self, vin: str, axle: Axle, data: BrakeAxleUpdate, current_user: User | None
    ) -> BrakeOverviewResponse:
        """Save an axle's setup. Measurements of the other brake type stay in history.

        Only an axle the vehicle lists: its layout's, or one that still has
        history. A motor vehicle also takes front and rear whatever its layout,
        as it always has. Only a trailer's can be set to no brakes, and a
        trailer with no brakes takes nothing else.
        """
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        wheels = await vehicle_wheels(self.db, vin)
        setups, listed, _ = await self._corners(vin, axes, wheels)
        if axle not in listed and (wheels.is_trailer or axle not in _MOTOR_AXLES):
            raise HTTPException(status_code=422, detail=f"This vehicle has no {axle} axle")
        if data.brake_type == "none" and not wheels.is_trailer:
            raise HTTPException(status_code=422, detail=NO_BRAKES_ON_MOTOR_VEHICLE)
        if data.brake_type != "none" and not wheels.brakes_tracked:
            raise HTTPException(status_code=409, detail=NO_BRAKES_ON_TRAILER)
        row = (
            await self.db.execute(
                select(BrakeAxle).where(BrakeAxle.vin == vin, BrakeAxle.axle == axle)
            )
        ).scalar_one_or_none()
        # Saved as it already reads (the guess shown, say), or only a rotor or
        # drum limit changed, it's no news about the pads.
        before = setups[axle]
        values = data.model_dump()
        changed = any(getattr(before, name) != values[name] for name in _JUDGED_SETUP)
        if row is None:
            row = BrakeAxle(vin=vin, axle=axle)
            self.db.add(row)
        for name, value in values.items():
            setattr(row, name, value)
        return await self._finish(vin, axes, evidence={axle} if changed else (), wheels=wheels)

    async def log_measurements(
        self, vin: str, data: BrakeMeasurementBatchCreate, current_user: User | None
    ) -> BrakeOverviewResponse:
        """Record one to six corners measured on one day, all on the layout and braked."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        _refuse_untracked(axes, data.odometer_km, data.engine_hours)
        wheels = await vehicle_wheels(self.db, vin)
        positions: list[BrakePosition] = [c.position for c in data.corners]
        refuse_off_layout(wheels.layout, positions, "brake")
        setups = await self._axle_setups(vin, wheels)
        _refuse_no_brakes(setups, positions)
        written: list[_Written] = []
        for corner in data.corners:
            figures = corner.model_dump(include=set(MEASURES))
            _refuse_other_type(corner.position, setups[AXLE_OF[corner.position]], figures)
            row = BrakeMeasurement(
                vin=vin,
                position=corner.position,
                recorded_at=data.recorded_at,
                odometer_km=data.odometer_km,
                engine_hours=data.engine_hours,
                notes=corner.notes,
                **figures,
            )
            self.db.add(row)
            written.append((row, None))
        return await self._finish(vin, axes, written=written, wheels=wheels)

    async def update_measurement(
        self,
        vin: str,
        measurement_id: int,
        data: BrakeMeasurementUpdate,
        current_user: User | None,
    ) -> BrakeOverviewResponse:
        """Correct one measurement, judged on the merged row."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        changes = data.model_dump(exclude_unset=True)
        _refuse_untracked(axes, changes.get("odometer_km"), changes.get("engine_hours"))
        row = await self._measurement(vin, measurement_id)
        if row.brake_job_id is not None:
            moved = sorted(
                {"recorded_at", "odometer_km", "engine_hours"} & changes.keys(),
            )
            if moved:
                raise HTTPException(
                    status_code=422,
                    detail=(
                        "This measurement was recorded with a brake job; change the job's "
                        f"date, odometer or hours instead ({', '.join(moved)})"
                    ),
                )
        wheels = await vehicle_wheels(self.db, vin)
        setup = (await self._axle_setups(vin, wheels))[AXLE_OF[row.position]]
        # Its date, notes and reading stay editable, but no brakes take no figure.
        if setup.brake_type == "none" and any(changes.get(name) is not None for name in MEASURES):
            raise HTTPException(status_code=409, detail=NO_BRAKES_ON_AXLE)
        _refuse_other_type(row.position, setup, changes)
        if all(changes.get(name, getattr(row, name)) is None for name in MEASURES):
            raise HTTPException(status_code=422, detail="A measurement needs at least one figure")
        given = _given(row, changes)
        for name, value in changes.items():
            setattr(row, name, value)
        return await self._finish(vin, axes, written=[(row, given)], wheels=wheels)

    async def delete_measurement(
        self, vin: str, measurement_id: int, current_user: User | None
    ) -> None:
        """Delete one measurement. A brake job it came with stays."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        row = await self._measurement(vin, measurement_id)
        await self.db.delete(row)
        # No news: taking the low figure away is not news that the pads are fine.
        await self._finish(vin, axes)

    async def create_job(
        self, vin: str, data: BrakeJobCreate, current_user: User | None
    ) -> BrakeOverviewResponse:
        """Record a brake job on one to six corners, with the new pads' figures.

        Only on the layout's corners, and only braked ones: a job always
        copies its axle's disc or drum. Editing or deleting an old job stays
        open, since that never moves it.
        """
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        _refuse_untracked(axes, data.odometer_km, data.engine_hours)
        wheels = await vehicle_wheels(self.db, vin)
        positions: list[BrakePosition] = [c.position for c in data.corners]
        refuse_off_layout(wheels.layout, positions, "brake")
        setups = await self._axle_setups(vin, wheels)
        # Before the first job is flushed, and before one could carry `none`.
        _refuse_no_brakes(setups, positions)
        written: list[_Written] = []
        for corner in data.corners:
            setup = setups[AXLE_OF[corner.position]]
            job = BrakeJob(
                vin=vin,
                position=corner.position,
                brake_type=setup.brake_type,
                performed_on=data.performed_on,
                odometer_km=data.odometer_km,
                engine_hours=data.engine_hours,
                friction_replaced=data.friction_replaced,
                surface=data.surface,
                notes=data.notes,
            )
            self.db.add(job)
            written.append((job, None))
            if corner.new_thickness_mm is None:
                continue
            await self.db.flush()
            fresh = corner.new_thickness_mm
            pads = (
                {"shoe_mm": fresh}
                if setup.brake_type == "drum"
                else {"inner_pad_mm": fresh, "outer_pad_mm": fresh}
            )
            self.db.add(
                BrakeMeasurement(
                    vin=vin,
                    position=corner.position,
                    recorded_at=data.performed_on,
                    odometer_km=data.odometer_km,
                    engine_hours=data.engine_hours,
                    brake_job_id=job.id,
                    **pads,
                )
            )
        # The jobs alone: the new-pads figure is news only as part of its job.
        return await self._finish(vin, axes, written=written, wheels=wheels)

    async def update_job(
        self, vin: str, job_id: int, data: BrakeJobUpdate, current_user: User | None
    ) -> BrakeOverviewResponse:
        """Correct one corner's brake job; the measurement it wrote follows it."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        changes = data.model_dump(exclude_unset=True)
        _refuse_untracked(axes, changes.get("odometer_km"), changes.get("engine_hours"))
        job = await self._job(vin, job_id)
        if not changes.get("friction_replaced", job.friction_replaced) and (
            changes.get("surface", job.surface) is None
        ):
            raise HTTPException(
                status_code=422,
                detail="A brake job replaces the pads or shoes, or does the rotor or drum",
            )
        given = _given(job, changes)
        for name, value in changes.items():
            setattr(job, name, value)
        if not job.friction_replaced:
            await self.db.execute(
                delete(BrakeMeasurement).where(
                    BrakeMeasurement.vin == vin, BrakeMeasurement.brake_job_id == job.id
                )
            )
        else:
            moved = {name: changes[name] for name in _JOB_CONTEXT if name in changes}
            if moved:
                linked = (
                    (
                        await self.db.execute(
                            select(BrakeMeasurement).where(
                                BrakeMeasurement.vin == vin,
                                BrakeMeasurement.brake_job_id == job.id,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for row in linked:
                    if "performed_on" in moved:
                        row.recorded_at = moved["performed_on"]
                    if "odometer_km" in moved:
                        row.odometer_km = moved["odometer_km"]
                    if "engine_hours" in moved:
                        row.engine_hours = moved["engine_hours"]
        return await self._finish(vin, axes, written=[(job, given)])

    async def delete_job(self, vin: str, job_id: int, current_user: User | None) -> None:
        """Delete one corner's brake job and the measurement it wrote."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
        axes = await self._lock(vin, current_user)
        job = await self._job(vin, job_id)
        await self.db.execute(
            delete(BrakeMeasurement).where(
                BrakeMeasurement.vin == vin, BrakeMeasurement.brake_job_id == job.id
            )
        )
        await self.db.delete(job)
        # No news, like a measurement deleted.
        await self._finish(vin, axes)

    async def _measurement(self, vin: str, measurement_id: int) -> BrakeMeasurement:
        row = (
            await self.db.execute(
                select(BrakeMeasurement).where(
                    BrakeMeasurement.id == measurement_id, BrakeMeasurement.vin == vin
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Brake measurement not found")
        return row

    async def _job(self, vin: str, job_id: int) -> BrakeJob:
        row = (
            await self.db.execute(
                select(BrakeJob).where(BrakeJob.id == job_id, BrakeJob.vin == vin)
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Brake job not found")
        return row

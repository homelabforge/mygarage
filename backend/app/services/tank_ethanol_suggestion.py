"""The LiveLink tank ethanol suggestion (OBD PID 0x52), offered and never saved.

R16 to R18 and R25 of the ethanol blend plan. The form asks about one fill-up
(:func:`tank_ethanol_suggestion`) and the fill-up list about a page of stored
ones (:func:`tank_ethanol_suggestions`); both go through
:func:`suggest_for_fill`, so a stored fill-up gets the same answer from either.

A fill-up owns the readings from its own time (the end of its day when it has
no time) up to the next fill-up that could follow it, at most a week. The
first reading proves the engine ran; the ten minutes after it are the drive
away from the pump while the PCM re-learns. The suggestion is the median of the
first five readings after that.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import ColumnElement, Row, Select, Subquery, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fuel import FuelRecord
from app.models.vehicle_telemetry import VehicleTelemetry, VehicleTelemetryLatest
from app.schemas.fuel import TankEthanolReading
from app.services.fuel_service import non_liquid_fill_clause
from app.services.livelink_service import LiveLinkService
from app.utils.ethanol_keys import is_ethanol_param_key
from app.utils.household_time import household_wall_clock_to_utc

#: The drive away from the pump: readings this soon after the first one are skipped.
RELEARN = timedelta(minutes=10)
#: No window runs past a week after the fill-up.
WINDOW_CAP = timedelta(days=7)
#: Readings the median is taken over.
SAMPLE_COUNT = 5
#: A fill dated up to this many days after the last date asked about can still end
#: a window. Eight, not seven: in the week the clocks go forward, a fill on D+8
#: can land inside the cap.
BOUNDING_DAYS_AFTER = 8
#: Most distinct fill-ups one batch request asks about: the list's page.
SUGGESTION_BATCH_MAX = 50
#: The fuel_records.id INTEGER range. A bigger id reaches PG's driver as a 500.
RECORD_ID_MAX = 2**31 - 1
#: Most keys one telemetry statement reads. Each key is a UNION ALL member, and
#: SQLite refuses a compound past 500 of them.
KEY_GROUP_MAX = 100

#: The odometer column's scale; a stop is compared at it.
_ODOMETER_GRAIN = Decimal("0.01")
#: A reading outside this is no reading.
_LOWEST_PCT = 0
_HIGHEST_PCT = 100


@dataclass(frozen=True)
class FillPoint:
    """A fill-up as the window rules see it. ``id`` is None for one not saved yet.

    ``filled_at`` is the household wall clock, naive. Only its clock counts:
    a date-only edit leaves it on its old day, so ``date`` is the day.
    """

    id: int | None
    date: date
    filled_at: datetime | None
    odometer_km: Decimal | None
    is_full_tank: bool | None


@dataclass(frozen=True)
class SuggestionContext:
    """What a request reads once: the ethanol keys and the fills that can bound a window."""

    keys: tuple[str, ...]
    fills: tuple[FillPoint, ...]


#: What the window rules read of a stored fill-up, in FillPoint's order.
_FILL_COLUMNS = (
    FuelRecord.id,
    FuelRecord.date,
    FuelRecord.filled_at,
    FuelRecord.odometer_km,
    FuelRecord.is_full_tank,
)


def _fill_point(row: Row[*tuple[Any, ...]]) -> FillPoint:
    """A stored fill-up, read through ``_FILL_COLUMNS``."""
    return FillPoint(row.id, row.date, row.filled_at, row.odometer_km, row.is_full_tank)


async def _ethanol_keys(db: AsyncSession, vin: str) -> tuple[str, ...]:
    """The VIN's ethanol keys, none while the master switch is off.

    Read from the latest table, which every insert path writes (SD backfill
    included, which never registers a parameter), so every device that ever
    reported for the VIN counts, deleted ones too.
    """
    if not await LiveLinkService(db).is_enabled():
        return ()
    stored = await db.scalars(
        select(VehicleTelemetryLatest.param_key).where(VehicleTelemetryLatest.vin == vin)
    )
    return tuple(sorted(key for key in stored if is_ethanol_param_key(key)))


async def _bounding_fills(
    db: AsyncSession, vin: str, fill_dates: Sequence[date]
) -> tuple[FillPoint, ...]:
    """Fills that could end a window for these dates: liquid ones, first date to last + 8 days.

    A fill dated before the first date is always before it, and one dated
    nine days past the last starts beyond every cap. A charge or a propane
    bottle doesn't change the petrol tank, so it ends nothing.
    """
    last = max(fill_dates)
    room = date.max - last
    until = last + timedelta(days=min(BOUNDING_DAYS_AFTER, room.days))
    rows = await db.execute(
        select(*_FILL_COLUMNS).where(
            FuelRecord.vin == vin,
            ~non_liquid_fill_clause(),
            FuelRecord.date >= min(fill_dates),
            FuelRecord.date <= until,
        )
    )
    return tuple(_fill_point(row) for row in rows)


async def load_suggestion_context(
    db: AsyncSession, vin: str, fill_dates: Sequence[date]
) -> SuggestionContext | None:
    """The keys and bounding fills for fill-ups on these dates.

    None when the master switch is off or the VIN has no ethanol key, before
    any fill is read.
    """
    if not fill_dates:
        return None
    keys = await _ethanol_keys(db, vin)
    if not keys:
        return None
    return SuggestionContext(keys, await _bounding_fills(db, vin, fill_dates))


def _instant(day: date, filled_at: datetime) -> datetime:
    """A timed fill as naive UTC: its own date plus the clock of filled_at, to the minute.

    The form sends "HH:mm", so a stored 10:00:20 and 10:00:40 share a minute.
    """
    clock = filled_at.time().replace(second=0, microsecond=0)
    return household_wall_clock_to_utc(datetime.combine(day, clock))


def _day_end(day: date) -> datetime:
    """When a household day ends, in naive UTC.

    Only the end: on 0001-01-01 east of UTC the day's start is before year 1.
    """
    return household_wall_clock_to_utc(datetime.combine(day + timedelta(days=1), time.min))


def _day_start(day: date) -> datetime:
    """When a household day starts, in naive UTC.

    Only the start: the end of 9999-12-31 is past the calendar.
    """
    return household_wall_clock_to_utc(datetime.combine(day, time.min))


def _start(fill: FillPoint) -> datetime:
    """When a fill starts as a neighbour: its time, or the start of its day."""
    if fill.filled_at is not None:
        return _instant(fill.date, fill.filled_at)
    return _day_start(fill.date)


def _same_stop(a: FillPoint, b: FillPoint) -> bool:
    """One stop: the same date and odometer, compared at the column's two decimals."""
    return (
        a.date == b.date
        and a.odometer_km is not None
        and b.odometer_km is not None
        and a.odometer_km.quantize(_ODOMETER_GRAIN, rounding=ROUND_HALF_UP)
        == b.odometer_km.quantize(_ODOMETER_GRAIN, rounding=ROUND_HALF_UP)
    )


def _stop_order(fill: FillPoint) -> tuple[bool, bool, int]:
    """The economy walk's order inside a stop: partial before full, then id, unsaved last.

    Never time: the walk doesn't look at it for a fill with an odometer.
    """
    return (bool(fill.is_full_tank), fill.id is None, fill.id or 0)


def _window(ctx: SuggestionContext, fill: FillPoint) -> tuple[datetime, datetime] | None:
    """[L, U) in naive UTC (R17), or None when it's empty or a neighbour's order is unknown."""
    try:
        if fill.filled_at is not None:
            start = _instant(fill.date, fill.filled_at)
        else:
            # A reading earlier on the day may predate a fill with no time.
            start = _day_end(fill.date)
        end = start + WINDOW_CAP
        for other in ctx.fills:
            if other.id == fill.id:
                continue
            # The single route only loads this day to 8 days on, so skip the rest. The
            # batch's longer list then can't trip over some far-off date.
            if not 0 <= (other.date - fill.date).days <= BOUNDING_DAYS_AFTER:
                continue
            if _same_stop(fill, other):
                if _stop_order(other) > _stop_order(fill):
                    # The stop's last fill owns the readings after it.
                    return None
                continue
            other_start = _start(other)
            if fill.filled_at is not None and other.filled_at is not None:
                if other_start == start:
                    return None
                if other_start > start:
                    end = min(end, other_start)
            elif other.date == fill.date:
                # Same day and one of the two has no time: either could be first.
                return None
            elif other.date > fill.date:
                end = min(end, other_start)
    except OverflowError:
        # A date at the very end of the calendar has nothing to read.
        return None
    return (start, end) if end > start else None


def _median_pct(values: Sequence[float]) -> int:
    """The median as a whole percent, half up; an even count averages the middle pair."""
    ordered = sorted(Decimal(str(value)) for value in values)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return int(median.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def _key_before(vin: str, key: str, end: datetime) -> tuple[ColumnElement[bool], ...]:
    """One key's readings before ``end``: what idx_telemetry_param_time walks in order."""
    return (
        VehicleTelemetry.vin == vin,
        VehicleTelemetry.param_key == key,
        VehicleTelemetry.timestamp < end,
    )


def _stacked[*Columns](queries: Iterable[Select[*Columns]]) -> Subquery:
    """Each key's query as its own subselect, stacked with UNION ALL into one statement.

    Each member keeps its ORDER BY and LIMIT, so each still reads the index in order.
    SQLite won't take those on a bare UNION member, hence the wrap.
    """
    members = [select(*query.subquery().c) for query in queries]
    return union_all(*members).subquery()


def _key_groups(keys: Sequence[str]) -> list[Sequence[str]]:
    """The keys in runs of at most ``KEY_GROUP_MAX``, one statement each."""
    return [keys[at : at + KEY_GROUP_MAX] for at in range(0, len(keys), KEY_GROUP_MAX)]


async def _anchor(
    db: AsyncSession, vin: str, keys: Sequence[str], start: datetime, end: datetime
) -> datetime | None:
    """The first reading in [start, end) on any key, whatever its value: the engine ran.

    Each key's first reading on its own, then the earliest of those. An IN over two
    keys would sort the whole window first.
    """
    earliest: list[datetime] = []
    for group in _key_groups(keys):
        firsts = _stacked(
            select(VehicleTelemetry.timestamp, VehicleTelemetry.id)
            .where(*_key_before(vin, key, end), VehicleTelemetry.timestamp >= start)
            .order_by(VehicleTelemetry.timestamp, VehicleTelemetry.id)
            .limit(1)
            for key in group
        )
        first = await db.scalar(
            select(firsts.c.timestamp).order_by(firsts.c.timestamp, firsts.c.id).limit(1)
        )
        if first is not None:
            earliest.append(first)
    return min(earliest, default=None)


async def _samples(
    db: AsyncSession, vin: str, keys: Sequence[str], since: datetime, end: datetime
) -> list[Row[datetime, int, float, str]]:
    """The first ``SAMPLE_COUNT`` readings from 0 to 100 in [since, end), over every key.

    Each key's first few, merged by (timestamp, id) as one query would order them.
    """
    found: list[Row[datetime, int, float, str]] = []
    for group in _key_groups(keys):
        firsts = _stacked(
            select(
                VehicleTelemetry.timestamp,
                VehicleTelemetry.id,
                VehicleTelemetry.value,
                VehicleTelemetry.param_key,
            )
            .where(
                *_key_before(vin, key, end),
                VehicleTelemetry.timestamp >= since,
                VehicleTelemetry.value >= _LOWEST_PCT,
                VehicleTelemetry.value <= _HIGHEST_PCT,
            )
            .order_by(VehicleTelemetry.timestamp, VehicleTelemetry.id)
            .limit(SAMPLE_COUNT)
            for key in group
        )
        rows = await db.execute(
            select(firsts.c.timestamp, firsts.c.id, firsts.c.value, firsts.c.param_key)
            .order_by(firsts.c.timestamp, firsts.c.id)
            .limit(SAMPLE_COUNT)
        )
        found += rows.all()
    # Each group is in order already; this puts the groups together the same way.
    found.sort(key=lambda row: (row.timestamp, row.id))
    return found[:SAMPLE_COUNT]


async def suggest_for_fill(
    db: AsyncSession, vin: str, ctx: SuggestionContext, fill: FillPoint
) -> TankEthanolReading | None:
    """The suggestion for one fill-up (R17, R18), against the context's other fills."""
    window = _window(ctx, fill)
    if window is None:
        return None
    start, end = window
    anchor = await _anchor(db, vin, ctx.keys, start, end)
    if anchor is None:
        return None
    if end - anchor <= RELEARN:
        # The re-learn runs to the window's end, so there's nothing left to read.
        return None
    samples = await _samples(db, vin, ctx.keys, anchor + RELEARN, end)
    if not samples:
        return None
    first = samples[0]
    return TankEthanolReading(
        ethanol_pct=_median_pct([sample.value for sample in samples]),
        first_read_at=first.timestamp,
        minutes_after_fill=(
            None if fill.filled_at is None else (first.timestamp - start) // timedelta(minutes=1)
        ),
        reading_count=len(samples),
        param_key=first.param_key,
        # Nothing read is before the fill's own day, so it's that day until the day ends.
        # Kept in UTC: on the household clock a late reading can pass year 9999.
        same_day_as_fill=first.timestamp < _day_end(fill.date),
    )


async def tank_ethanol_suggestion(
    db: AsyncSession, vin: str, fill: FillPoint
) -> TankEthanolReading | None:
    """R16: the form's question about one fill-up, saved or not.

    A stored charge or propane bottle gets nothing: the distance walk skips
    them, so their figure is never read.
    """
    if fill.id is not None:
        non_liquid = await db.scalar(
            select(FuelRecord.id).where(
                FuelRecord.id == fill.id, FuelRecord.vin == vin, non_liquid_fill_clause()
            )
        )
        if non_liquid is not None:
            return None
    ctx = await load_suggestion_context(db, vin, [fill.date])
    if ctx is None:
        return None
    return await suggest_for_fill(db, vin, ctx, fill)


async def tank_ethanol_suggestions(
    db: AsyncSession, vin: str, record_ids: Collection[int]
) -> dict[int, TankEthanolReading]:
    """R25: suggestions for the VIN's stored fill-ups among the ids, by id, hits only.

    Only liquid fill-ups with no figure are asked about, each as the edit form
    would ask with nothing touched. The switch and the keys are read first, so
    with no ethanol key nothing else is.
    """
    if not record_ids:
        return {}
    keys = await _ethanol_keys(db, vin)
    if not keys:
        return {}
    rows = (
        await db.execute(
            select(*_FILL_COLUMNS)
            .where(
                FuelRecord.vin == vin,
                FuelRecord.id.in_(sorted(record_ids)),
                FuelRecord.tank_ethanol_pct.is_(None),
                ~non_liquid_fill_clause(),
            )
            .order_by(FuelRecord.id)
        )
    ).all()
    if not rows:
        return {}
    fills = [_fill_point(row) for row in rows]
    ctx = SuggestionContext(keys, await _bounding_fills(db, vin, [fill.date for fill in fills]))
    found: dict[int, TankEthanolReading] = {}
    for fill in fills:
        suggestion = await suggest_for_fill(db, vin, ctx, fill)
        if suggestion is not None and fill.id is not None:
            found[fill.id] = suggestion
    return found

"""Fuel record business logic service layer with L/100km calculation.

Canonical units (since v2.26.2): SI metric. Fuel economy surfaces as
L/100 km (lower is better). Imperial display is done client-side via the
frontend UnitFormatter.
"""

import logging
from bisect import bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date as date_type
from datetime import time
from decimal import Decimal
from itertools import accumulate
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AddressBookEntry
from app.models.fuel import FuelRecord
from app.models.user import User
from app.models.vehicle import Vehicle
from app.schemas.fuel import (
    READING_AND_AMOUNT_FIELDS,
    FuelLineOut,
    FuelRecordCreate,
    FuelRecordResponse,
    FuelRecordUpdate,
    check_reading_and_amount,
)
from app.services.attachment_cleanup import purge_record_attachments, remove_attachment_files
from app.services.attachment_counts import attachment_counts
from app.services.fuel_lines import (
    INCOMPATIBLE_FIELDS,
    FuelLinesError,
    LineUpdate,
    LineValues,
    build_lines,
    check_compatible,
    conflict_error,
    derive_parent,
    derived_conflicts,
    require_flex,
    resolve_line_update,
    settle_lines,
    stored_line_values,
)
from app.services.vehicle_lock import lock_vehicle_after_users, lock_vehicle_for_write
from app.utils.def_sync import (
    delete_def_for_fuel_record,
    ensure_def_capable,
    follow_fuel_edit,
    sync_def_from_fuel_record,
)
from app.utils.fuel_station_sync import resolve_fuel_station
from app.utils.hours_sync import remove_synced_hours, sync_hours_from_record
from app.utils.logging_utils import sanitize_for_log
from app.utils.odometer_sync import remove_synced_odometer, sync_odometer_from_record

logger = logging.getLogger(__name__)


# Propane-by-weight → liters conversion factor.
# Derived from: gal = lb/4.24 (old imperial formula, 4.24 lb/gal density of propane)
#   L_per_kg = (1/0.45359237) / 4.24 * 3.785411784  ≈  1.96826 L/kg
# (a separately rounded figure; the stored constant below is unchanged)
PROPANE_LITERS_PER_KG = Decimal("1.9685")


async def resolve_station_names(
    db: AsyncSession, records: list[FuelRecord]
) -> dict[int, str | None]:
    """Map ``record.id`` -> the station name to display for that record.

    A record either links an address-book entry (FK, freetext nulled by
    ``resolve_fuel_station`` case 1) or carries a one-time-visit freetext name.
    Neither alone is a reliable display value, so callers get the resolved
    name: address-book ``business_name`` first, freetext as fallback.

    Address-book names are fetched in one batched query, so this stays O(1)
    queries regardless of how many records are passed (issue #108).
    """
    station_ids = {r.station_address_book_id for r in records if r.station_address_book_id}
    names: dict[int, str] = {}
    if station_ids:
        result = await db.execute(
            select(AddressBookEntry.id, AddressBookEntry.business_name).where(
                AddressBookEntry.id.in_(station_ids)
            )
        )
        names = {entry_id: name for entry_id, name in result.all()}

    # A null FK has no name, so it falls back to freetext.
    return {
        r.id: (names.get(r.station_address_book_id) if r.station_address_book_id else None)
        or r.station_name_freetext
        for r in records
    }


async def build_fuel_response(
    db: AsyncSession,
    record: FuelRecord,
    l_per_100km: Decimal | None,
    l_per_hr: Decimal | None = None,
) -> FuelRecordResponse:
    """Build the API response for a single fuel record, station name resolved.

    Uses ``db.get`` rather than the batched lookup: on create/update the
    address-book row is already in the session's identity map (the write path
    just loaded or created it), so this usually resolves without any query.

    ``l_per_hr`` is the hours-economy analog of ``l_per_100km`` (L/hr over the
    full-tank interval's Δengine_hours); ``None`` for pure-distance vehicles.
    """
    station_name = record.station_name_freetext
    if record.station_address_book_id:
        entry = await db.get(AddressBookEntry, record.station_address_book_id)
        station_name = (entry.business_name if entry else None) or record.station_name_freetext
    counts = await attachment_counts(db, "fuel", [record.id])
    return _fuel_response(record, l_per_100km, l_per_hr, station_name, counts.get(record.id, 0))


def _fuel_response(
    record: FuelRecord,
    l_per_100km: Decimal | None,
    l_per_hr: Decimal | None,
    station_name: str | None,
    attachment_count: int,
) -> FuelRecordResponse:
    """Assemble a response from an ORM row plus its derived fields.

    The row's lines have to be loaded: reading them raises if they weren't, so
    a missed selectinload fails loudly instead of answering an empty list.
    """
    record_dict = record.__dict__.copy()
    record_dict["l_per_100km"] = l_per_100km
    record_dict["l_per_hr"] = l_per_hr
    record_dict["station_name"] = station_name
    record_dict["attachment_count"] = attachment_count
    record_dict["lines"] = [FuelLineOut.model_validate(line) for line in record.lines]
    return FuelRecordResponse(**record_dict)


#: Computed L/100km keeps the four places the consumption columns hold, so a
#: tank's figure and a typed OBC one compare at the same grain, and an MPG
#: reader's conversion doesn't start from a figure already rounded off.
L_PER_100KM_PLACES = 4


def calculate_l_per_100km(
    current_record: FuelRecord,
    previous_record: FuelRecord | None,
    interval_liters: Decimal | None = None,
) -> Decimal | None:
    """Calculate L/100km for a full-tank fuel record.

    Logic:
    - Only calculate for full tank fill-ups
    - Skip if no previous full tank fill-up
    - Skip if no odometer recorded
    - L/100km = fuel_since_previous_full / (distance_km / 100)

    ``interval_liters`` is the total fuel added since the previous full tank —
    every partial fill-up in between PLUS this full fill-up. This is the
    correct numerator: the distance was covered on all that fuel, not just the
    volume of the final full fill-up. When the caller can't supply it we fall
    back to ``current_record.liters`` alone, which under-reports consumption
    whenever partial fill-ups exist (issue #113); callers on the display and
    average paths always pass it.

    Lower values are better fuel economy.
    """
    # Only calculate for full tank fill-ups
    if not current_record.is_full_tank:
        return None

    # A missed fill-up means the distance since the previous record includes
    # fuel that was never recorded — no valid economy figure exists for this
    # record. It still re-anchors the sequence for the NEXT fill-up.
    if current_record.missed_fillup:
        return None

    # Need odometer_km and liters on current record. A zero odometer counts as
    # missing: it is far more often a placeholder than a brand-new vehicle, and
    # anchoring on one would make the next real tank span the whole odometer.
    if not current_record.odometer_km or not current_record.liters:
        return None

    # Need a previous record to calculate distance
    if not previous_record or not previous_record.odometer_km:
        return None

    distance_km = current_record.odometer_km - previous_record.odometer_km

    # Sanity check
    if distance_km <= 0 or current_record.liters <= 0:
        return None

    liters = interval_liters if interval_liters is not None else current_record.liters
    if liters <= 0:
        return None

    l_per_100km = (liters / distance_km) * Decimal("100")
    return round(l_per_100km, L_PER_100KM_PLACES)


def calculate_hours_economy(
    current_record: FuelRecord,
    previous_record: FuelRecord | None,
    interval_liters: Decimal,
    interval_cost: Decimal,
) -> tuple[Decimal | None, Decimal] | None:
    """L/hr + cost/hr for a full-tank record, over the engine-hours delta.

    The hours analog of :func:`calculate_l_per_100km`: same full-tank / missed /
    previous-endpoint guards, but the axis is ``engine_hours`` (dimensionless —
    no unit conversion) instead of ``odometer_km``, and it yields TWO figures
    from TWO interval numerators over the same Δhours:

    - ``interval_liters`` = every liter added since the previous full-tank
      endpoint (partials + this fill), so ``l_per_hr = interval_liters / Δhours``
      — UNLESS ``interval_liters <= 0``, in which case ``l_per_hr`` is
      ``None`` (P3 backlog fix): a zero-liters interval has no fuel-economy
      figure at all, and letting it compute to ``0.00`` would drag
      ``average_l_per_hr`` toward zero instead of being excluded from it.
    - ``interval_cost`` = every net cost since that endpoint, so
      ``cost_per_hr = interval_cost / Δhours`` — ALWAYS computed when the
      interval itself is valid (non-increasing-meter guards above still
      apply). Unlike liters, a zero/near-zero cost is a legitimate figure
      (e.g. a free top-off), so ``cost_per_hr`` is never suppressed for
      want of liters. ``cost`` is already net of any rebate (see
      :class:`~app.models.fuel.FuelRecord`), so no rebate math here.

    Because there are two numerators, this does NOT gate on either being
    present (unlike the distance calc's single ``liters`` guard): a valid
    interval always yields a ``cost_per_hr`` figure, and an ``l_per_hr``
    figure whenever ``interval_liters`` is positive — so a cost figure is
    never dropped for want of liters. The endpoint / missed / towing rules
    (every full tank is an endpoint, a missed fill re-anchors without a
    figure, a towing tank is tagged) live in
    :func:`hours_economy_periods` and match the distance calc
    exactly. Returns ``None`` (no figure at all) for a partial, a missed
    fill-up, a missing endpoint, or a non-increasing meter.
    """
    # Only full-tank endpoints score (defensive; the accumulator only calls
    # this at endpoints). Mirrors calculate_l_per_100km.
    if not current_record.is_full_tank:
        return None

    # A missed fill-up covers unmeasured fuel: no valid figure, but it still
    # re-anchors the next interval (handled by the caller).
    if current_record.missed_fillup:
        return None

    # Need this record's own hours reading and a previous endpoint to delta from.
    if current_record.engine_hours is None:
        return None
    if previous_record is None or previous_record.engine_hours is None:
        return None

    delta_hours = current_record.engine_hours - previous_record.engine_hours
    if delta_hours <= 0:
        return None

    l_per_hr = round(interval_liters / delta_hours, 2) if interval_liters > 0 else None
    cost_per_hr = round(interval_cost / delta_hours, 2)
    return l_per_hr, cost_per_hr


#: Realistic L/100km band (~5-100 MPG). A tank outside it is almost always a
#: data-entry slip (a mistyped odometer or volume). Averages leave it out, since
#: weighting by distance would let one slip swamp them; its own figure still
#: shows in the fuel list, where the slip can be seen and fixed.
MIN_REALISTIC_L_PER_100KM = Decimal("2.35")
MAX_REALISTIC_L_PER_100KM = Decimal("47")


@dataclass(frozen=True)
class EconomyPeriod:
    """One full tank: the fill-up that closed it, and what it burned over what.

    ``towing`` is set when the closing fill-up or any partial fill-up within the
    tank is marked towing: that fuel was burned towing, so the whole tank was.

    A stop is an endpoint plus every fill since the endpoint before it at the
    same odometer reading. After a top-off (two full tanks at one reading) the
    second stop takes in the first.
    """

    record: FuelRecord
    #: The closing fill-up's odometer (never None here, unlike the column).
    odometer_km: Decimal
    liters: Decimal
    distance_km: Decimal
    l_per_100km: Decimal
    towing: bool
    #: The endpoint before this one. This period burned the tank it left.
    start: FuelRecord
    #: The stop that made that tank, ``start`` last.
    start_stop: tuple[FuelRecord, ...]
    #: Every fill walked since ``start``, the closing fill last.
    fills: tuple[FuelRecord, ...]

    @property
    def plausible(self) -> bool:
        """Whether the figure is inside the realistic band."""
        return MIN_REALISTIC_L_PER_100KM <= self.l_per_100km <= MAX_REALISTIC_L_PER_100KM


#: The reading a fill-up is placed by: distance or engine hours.
EconomyAxis = Literal["odometer_km", "engine_hours"]


def _reading(record: FuelRecord, axis: EconomyAxis) -> Decimal | None:
    return record.odometer_km if axis == "odometer_km" else record.engine_hours


def _wall_time(record: FuelRecord) -> time | None:
    # Only the clock: the date column is the one people see and edit, and a PUT
    # of the date alone leaves filled_at on the old day. .time() also drops an
    # aware time's zone, so it compares with a naive one.
    return record.filled_at.time() if record.filled_at is not None else None


def _in_order_run(days: Sequence[date_type]) -> list[int]:
    """Indexes of the longest run of ``days`` that's in date order.

    These are the full tanks whose dates we trust. Odometer order is the truth
    and a date can be a typo: a running max over every tank lets one dated 2033
    pull every later fill-up into it (a running min does the same for a past
    typo). The longest in-order run drops the odd one out instead. Patience
    sort, so O(n log n), and the smallest-tail pick keeps it deterministic.
    """
    tails: list[date_type] = []
    tail_at: list[int] = []
    prev: list[int | None] = []
    for i, day in enumerate(days):
        slot = bisect_right(tails, day)
        prev.append(tail_at[slot - 1] if slot else None)
        if slot == len(tails):
            tails.append(day)
            tail_at.append(i)
        else:
            tails[slot] = day
            tail_at[slot] = i
    run: list[int] = []
    at = tail_at[-1] if tail_at else None
    while at is not None:
        run.append(at)
        at = prev[at]
    run.reverse()
    return run


def economy_sequence(records: Iterable[FuelRecord], axis: EconomyAxis) -> list[FuelRecord]:
    """The order the economy accumulators walk a vehicle's fill-ups in.

    Takes every fill-up, in any order. Ones with a reading on ``axis`` walk by
    ``(reading, date, is_full_tank, id)``, so at the same reading and date a
    partial comes before the full tank. A fill-up with no reading goes in right
    before the first trusted full tank (see :func:`_in_order_run`) it came
    before by date, so its fuel counts toward the tank it was bought in (#337).
    On the same date it goes first unless both have times and its time isn't
    earlier: a tie goes after the tank. Only the date and the clock count, so
    a filled_at left on another day by a date-only edit can't move it. One
    before the first trusted tank, or after the last, counts toward nothing,
    like fuel after the last full tank always has. The placement keys carry no
    ids, so an export/import round trip can't move a fill-up.

    Non-liquid fills (:func:`is_non_liquid_fill`) are left out on the distance
    axis, and on the hours axis when they have no hours. On the hours axis a
    propane or electric machine logs its fills with hours, and those still
    give it a cost per hour.
    """
    on_axis: list[tuple[Decimal, FuelRecord]] = []
    off_axis: list[FuelRecord] = []
    for record in records:
        reading = _reading(record, axis)
        if is_non_liquid_fill(record) and (axis == "odometer_km" or reading is None):
            continue
        if reading is None:
            off_axis.append(record)
        else:
            on_axis.append((reading, record))
    on_axis.sort(
        key=lambda pair: (pair[0], pair[1].date, bool(pair[1].is_full_tank), pair[1].id or 0)
    )
    walk = [record for _, record in on_axis]

    endpoints = [i for i, record in enumerate(walk) if record.is_full_tank]
    anchors = [endpoints[k] for k in _in_order_run([walk[i].date for i in endpoints])]
    # Dates are in order along the anchors, so this only shuffles keys within
    # one day: a later tank's real time caps an earlier untimed one that day.
    bounds = list(
        accumulate(
            reversed([(walk[i].date, _wall_time(walk[i]) or time.max) for i in anchors]),
            min,
        )
    )[::-1]

    def placement(record: FuelRecord) -> tuple[date_type, time]:
        return (record.date, _wall_time(record) or time.min)

    goes_before: dict[int, list[FuelRecord]] = {}
    for record in sorted(off_axis, key=lambda r: (placement(r), r.id or 0)):
        slot = bisect_right(bounds, placement(record))
        if 0 < slot < len(anchors):
            goes_before.setdefault(anchors[slot], []).append(record)

    sequence: list[FuelRecord] = []
    for i, record in enumerate(walk):
        sequence.extend(goes_before.get(i, ()))
        sequence.append(record)
    return sequence


def economy_periods(records: Iterable[FuelRecord]) -> list[EconomyPeriod]:
    """Every full tank's economy, in one pass over :func:`economy_sequence`.

    ``records`` is every fill-up for the vehicle, in any order. Full tanks with
    an odometer are the endpoints and tile the odometer axis; a running
    accumulator collects the liters of everything since the previous endpoint
    and folds them, plus the endpoint's own fill, into that tank's numerator
    (issue #113). This is the single source of truth for the per-record,
    vehicle-average, dashboard, analytics and widget surfaces so they can't
    drift apart. O(n log n), for the ordering.

    Every full tank is an endpoint, towing or not. A towing tank is TAGGED, never
    merged: when it stopped being an endpoint, its fuel and distance folded into
    the next tank and the "excluding towing" figure still carried the towing
    fuel (issue #181 follow-up). A missed fill-up anywhere in a tank (amount
    unknown) voids that tank's figure; a missed endpoint still anchors the next
    tank.

    Each period also carries its start, the stop that made its tank and the
    fills walked inside it; economy by blend reads those (``fuel_blend``).

    Returns one period per endpoint that produced a valid figure, in odometer
    order.
    """
    results: list[EconomyPeriod] = []
    prev_endpoint: FuelRecord | None = None
    # The stop prev_endpoint closed. A list a top-off extends in place, so a run of
    # them at one reading isn't copied over and over; a period gets it as a tuple.
    prev_stop: list[FuelRecord] = []
    fills_since: list[FuelRecord] = []  # every fill-up strictly after prev_endpoint
    liters_since = Decimal(0)  # fuel added strictly after prev_endpoint
    towing_since = False  # any fill-up since prev_endpoint marked towing
    missed_since = False  # any fill-up since prev_endpoint marked missed

    for record in economy_sequence(records, "odometer_km"):
        fills_since.append(record)
        if record.liters is not None:
            liters_since += record.liters
        towing_since = towing_since or bool(record.is_hauling)
        missed_since = missed_since or bool(record.missed_fillup)

        if record.odometer_km is None or not record.is_full_tank:
            continue

        # Every fill here at this reading, wherever the walk put it, so a readingless
        # partial in between can't split the stop. A top-off keeps the stop before it.
        stop = [fill for fill in fills_since if fill.odometer_km == record.odometer_km]
        top_off = prev_endpoint is not None and prev_endpoint.odometer_km == record.odometer_km

        # `record` is an endpoint; its own liters are already in `liters_since`.
        value = None if missed_since else calculate_l_per_100km(record, prev_endpoint, liters_since)
        if (
            value is not None
            and prev_endpoint is not None
            and prev_endpoint.odometer_km is not None
        ):
            results.append(
                EconomyPeriod(
                    record=record,
                    odometer_km=record.odometer_km,
                    liters=liters_since,
                    distance_km=record.odometer_km - prev_endpoint.odometer_km,
                    l_per_100km=value,
                    towing=towing_since,
                    start=prev_endpoint,
                    start_stop=tuple(prev_stop),
                    fills=tuple(fills_since),
                )
            )

        # Out here, not in the if: a missed or void endpoint still starts the next tank.
        prev_endpoint = record
        if top_off:
            prev_stop.extend(stop)
        else:
            prev_stop = stop
        fills_since = []
        liters_since = Decimal(0)
        towing_since = False
        missed_since = False

    return results


def compute_full_tank_economy(
    records: Iterable[FuelRecord],
    exclude_hauling: bool = False,
) -> list[tuple[FuelRecord, Decimal]]:
    """``(record, l_per_100km)`` for each full tank, from :func:`economy_periods`.

    With ``exclude_hauling`` the towing tanks are left out; the others keep the
    figures they have either way.
    """
    return [
        (period.record, period.l_per_100km)
        for period in economy_periods(records)
        if not (exclude_hauling and period.towing)
    ]


def average_l_per_100km(periods: Sequence[EconomyPeriod]) -> Decimal | None:
    """Total fuel over total distance across the plausible ``periods``.

    Not a mean of the per-tank figures, which would count a 100 km tank as much
    as a 400 km one. Tanks outside the realistic band are left out (see
    ``MIN_REALISTIC_L_PER_100KM``); None when none is left.
    """
    periods = [period for period in periods if period.plausible]
    if not periods:
        return None
    liters = sum((period.liters for period in periods), Decimal(0))
    distance_km = sum((period.distance_km for period in periods), Decimal(0))
    return round(liters / distance_km * Decimal(100), L_PER_100KM_PLACES)


# A trailer has no odometer, so a bottle refill's consumption is volume over
# TIME. Months are how people quote propane use ("a bottle a month in winter"),
# and 365.25 / 12 keeps a 30-day gap and a 31-day gap comparable.
DAYS_PER_MONTH = Decimal("30.4375")


def is_bottle_refill(record: FuelRecord) -> bool:
    """Whether a fuel record is a propane bottle refill.

    The schema's ``is_tank_refill`` rule: propane with no ``liters`` and no
    ``kwh``. Propane alongside either is a propane-POWERED vehicle's fill-up
    and belongs to the distance economy. One spelling, shared with the
    analytics propane figures so the two surfaces cannot classify a record
    differently.
    """
    return (
        record.propane_liters is not None
        and record.propane_liters > 0
        and record.liters is None
        and record.kwh is None
    )


#: The charging-section fields. Any one of them on a fill-up with no liters
#: makes it a charge, even with no kWh (a webhook charge can arrive without).
_CHARGE_FIELDS = (
    "kwh",
    "soc_start_pct",
    "soc_end_pct",
    "charge_level",
    "charge_location",
    "battery_soh_pct",
)


def is_non_liquid_fill(record: FuelRecord) -> bool:
    """Whether a fill-up is something other than liquid fuel.

    No liters (None or 0) and signs of something else: a charging session (any
    charging field, ``fuel_type_used`` electric, or a per-kWh price) or a
    propane bottle (by volume, or a tank pair). One with no sign either way is
    a missed-fill-up marker, not one of these. None of them can give a litres figure, and as a
    distance endpoint one only split the tank (a plug-in hybrid's charge, a
    motorhome's bottle), so the distance economy leaves them all out.
    """
    if record.liters:
        return False
    return (
        any(getattr(record, field) is not None for field in _CHARGE_FIELDS)
        or record.fuel_type_used == "electric"
        or record.price_basis == "per_kwh"
        or (record.propane_liters is not None and record.propane_liters > 0)
        or (record.tank_size_kg is not None and record.tank_quantity is not None)
    )


def non_liquid_fill_clause() -> ColumnElement[bool]:
    """SQL twin of :func:`is_non_liquid_fill`.

    Never NULL, so a no-amount missed full tank stays in under a ``~``.
    """
    return and_(
        func.coalesce(FuelRecord.liters, 0) == 0,
        or_(
            *(getattr(FuelRecord, field).is_not(None) for field in _CHARGE_FIELDS),
            func.coalesce(FuelRecord.fuel_type_used, "") == "electric",
            func.coalesce(FuelRecord.price_basis, "") == "per_kwh",
            func.coalesce(FuelRecord.propane_liters, 0) > 0,
            and_(FuelRecord.tank_size_kg.is_not(None), FuelRecord.tank_quantity.is_not(None)),
        ),
    )


def propane_fills(records: Iterable[FuelRecord]) -> list[tuple[date_type, Decimal]]:
    """Bottle refills as ``(date, litres)``, oldest first."""
    fills = [
        (record.date, record.propane_liters)
        for record in records
        if is_bottle_refill(record) and record.propane_liters is not None
    ]
    fills.sort(key=lambda fill: fill[0])
    return fills


def propane_l_per_month(fills: Sequence[tuple[date_type, Decimal]]) -> Decimal | None:
    """Litres of propane per average month across ``fills`` (oldest first).

    The first refill only starts the clock: its litres were burned before the
    window, exactly like the first full tank of a distance economy. Everything
    put in afterwards is spread over the days from the first refill to the
    last, so a partial top-up counts by its volume rather than as a bottle.
    None with fewer than two refills, or when they all share a day.
    """
    if len(fills) < 2:
        return None
    span_days = (fills[-1][0] - fills[0][0]).days
    if span_days <= 0:
        return None
    liters = sum((liters for _, liters in fills[1:]), Decimal(0))
    return round(liters * DAYS_PER_MONTH / span_days, 2)


@dataclass(frozen=True)
class HoursEconomyPeriod:
    """One full tank on the engine-hours axis: the hours mirror of
    :class:`EconomyPeriod`. ``l_per_hr`` is None for a zero-liters tank, whose
    ``cost_per_hr`` still counts."""

    record: FuelRecord
    liters: Decimal
    cost: Decimal
    hours: Decimal
    l_per_hr: Decimal | None
    cost_per_hr: Decimal
    towing: bool


def hours_economy_periods(records: Iterable[FuelRecord]) -> list[HoursEconomyPeriod]:
    """Every full tank's L/hr + cost/hr, in one pass over :func:`economy_sequence`.

    The engine-hours mirror of :func:`economy_periods`. ``records`` is every
    fill-up for the vehicle, in any order. Full tanks with ``engine_hours`` are
    the endpoints and tile the hours axis; a running accumulator collects the
    liters AND the net cost of everything since the previous endpoint and folds
    them, plus the endpoint's own fill, into that tank's two numerators
    (design-review finding R1-H5: cost/hr must accumulate all partials, not
    just the endpoint fill).

    Endpoint rules are IDENTICAL to the distance function:
    - Every full tank is an endpoint; a towing tank is tagged, never merged.
    - A missed fill-up anywhere in a tank voids both its figures; a missed
      endpoint still anchors the next tank.
    - A fill-up with no ``engine_hours`` goes into the tank it was bought in,
      placed by date (see :func:`economy_sequence`).
    - A zero-liters tank (P3 backlog fix) yields ``l_per_hr = None`` while
      ``cost_per_hr`` is still computed; see :func:`calculate_hours_economy`.
    """
    results: list[HoursEconomyPeriod] = []
    prev_endpoint: FuelRecord | None = None
    liters_since = Decimal(0)  # fuel added strictly after prev_endpoint
    cost_since = Decimal(0)  # net cost added strictly after prev_endpoint
    towing_since = False  # any fill-up since prev_endpoint marked towing
    missed_since = False  # any fill-up since prev_endpoint marked missed

    for record in economy_sequence(records, "engine_hours"):
        if record.liters is not None:
            liters_since += record.liters
        if record.cost is not None:
            cost_since += record.cost
        towing_since = towing_since or bool(record.is_hauling)
        missed_since = missed_since or bool(record.missed_fillup)

        if record.engine_hours is None or not record.is_full_tank:
            continue

        # `record` is an endpoint; its own liters/cost are already accumulated.
        figure = (
            None
            if missed_since
            else calculate_hours_economy(record, prev_endpoint, liters_since, cost_since)
        )
        if (
            figure is not None
            and prev_endpoint is not None
            and prev_endpoint.engine_hours is not None
        ):
            results.append(
                HoursEconomyPeriod(
                    record=record,
                    liters=liters_since,
                    cost=cost_since,
                    hours=record.engine_hours - prev_endpoint.engine_hours,
                    l_per_hr=figure[0],
                    cost_per_hr=figure[1],
                    towing=towing_since,
                )
            )

        prev_endpoint = record
        liters_since = Decimal(0)
        cost_since = Decimal(0)
        towing_since = False
        missed_since = False

    return results


def compute_full_tank_hours_economy(
    records: Iterable[FuelRecord],
    exclude_hauling: bool = False,
) -> list[tuple[FuelRecord, Decimal | None, Decimal]]:
    """``(record, l_per_hr, cost_per_hr)`` for each full tank, from
    :func:`hours_economy_periods`. With ``exclude_hauling`` the towing tanks are
    left out; the others keep the figures they have either way.
    """
    return [
        (period.record, period.l_per_hr, period.cost_per_hr)
        for period in hours_economy_periods(records)
        if not (exclude_hauling and period.towing)
    ]


def average_hours_economy(
    periods: Sequence[HoursEconomyPeriod],
) -> tuple[Decimal | None, Decimal | None]:
    """Total fuel and total cost over total hours across ``periods``.

    ``l_per_hr`` counts only the tanks that have one: a zero-liters tank's hours
    would otherwise drag it toward zero (P3 backlog fix). ``cost_per_hr`` counts
    every tank, since cost/hr is never suppressed for want of liters.
    """
    fuelled = [period for period in periods if period.l_per_hr is not None]
    average_l_per_hr = (
        round(
            sum((p.liters for p in fuelled), Decimal(0))
            / sum((p.hours for p in fuelled), Decimal(0)),
            2,
        )
        if fuelled
        else None
    )
    average_cost_per_hr = (
        round(
            sum((p.cost for p in periods), Decimal(0))
            / sum((p.hours for p in periods), Decimal(0)),
            2,
        )
        if periods
        else None
    )
    return average_l_per_hr, average_cost_per_hr


async def vehicle_fill_ups(db: AsyncSession, vin: str) -> list[FuelRecord]:
    """Every fuel record for the VIN, no axis filter and no order promised.

    The accumulators order them themselves and need the ones with no reading
    too, so nothing here filters on a reading (#337).
    """
    result = await db.execute(select(FuelRecord).where(FuelRecord.vin == vin))
    return list(result.scalars().all())


async def calculate_average_l_per_100km(
    db: AsyncSession, vin: str, exclude_hauling: bool = True
) -> Decimal | None:
    """Calculate average L/100km across all full-tank fuel records.

    Args:
        db: Database session
        vin: Vehicle VIN
        exclude_hauling: If True (default), leave out towing tanks for more
            representative daily-driving economy

    Total fuel over total distance, per :func:`average_l_per_100km`.
    """
    periods = economy_periods(await vehicle_fill_ups(db, vin))
    if exclude_hauling:
        periods = [period for period in periods if not period.towing]
    return average_l_per_100km(periods)


async def calculate_average_hours_economy(
    db: AsyncSession, vin: str, exclude_hauling: bool = True
) -> tuple[Decimal | None, Decimal | None]:
    """Average L/hr and cost/hr across all full-tank fuel records.

    Mirrors :func:`calculate_average_l_per_100km` so the hours and distance
    averages stay parallel: score every fill-up once via
    :func:`hours_economy_periods` (partials contribute their liters and cost to
    the tank), then take each figure as total over total hours
    (:func:`average_hours_economy`).

    Args:
        db: Database session
        vin: Vehicle VIN
        exclude_hauling: If True (default), leave out towing tanks for more
            representative daily-use economy.

    Returns ``(average_l_per_hr, average_cost_per_hr)``. ``average_l_per_hr``
    is ``None`` when no full tank produced an ``l_per_hr`` figure (e.g. a
    pure-distance vehicle, OR every tank was zero-liters — P3 backlog fix: a
    zero-liters tank's hours are left out of it, so they can't drag it toward
    zero). ``average_cost_per_hr`` counts every tank (cost/hr is never
    suppressed for want of liters), so it can be non-``None`` even when
    ``average_l_per_hr`` is ``None``.
    """
    # Two full tanks with hours or there's nothing to score. Main loaded only
    # rows with hours, so a distance-only vehicle loaded none; the widget asks
    # every poll, so keep that (Codex R1-M2).
    hours_tanks = await db.execute(
        select(FuelRecord.id)
        .where(
            FuelRecord.vin == vin,
            FuelRecord.is_full_tank.is_(True),
            FuelRecord.engine_hours.is_not(None),
        )
        .limit(2)
    )
    if len(hours_tanks.scalars().all()) < 2:
        return None, None
    periods = hours_economy_periods(await vehicle_fill_ups(db, vin))
    if exclude_hauling:
        periods = [period for period in periods if not period.towing]
    return average_hours_economy(periods)


class FuelRecordService:
    """Service for managing fuel record business logic with L/100km calculations."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def _ensure_driver_exists(self, driver_user_id: int | None) -> None:
        """Refuse a driver id that names no user here, active or not (B3-1).

        Without it the FK caught it as a 409 that reads like a duplicate. SQLite
        installs from before 054 have no FK, and there the dead id just got stored.
        """
        if driver_user_id is None:
            return
        if await self.db.get(User, driver_user_id) is None:
            raise HTTPException(status_code=422, detail="driver_user_id: no such user")

    async def _vehicle_under_lock(self, vin: str) -> Vehicle:
        """The vehicle as committed, read again once the driverless lock is held (R3).

        `lock_vehicle_for_write` refreshes nothing, so the copy read before the
        wait could say e85 or diesel when the row no longer does. The flex and
        DEF gates judge this one.
        """
        vehicle = await self.db.get(Vehicle, vin, populate_existing=True)
        if vehicle is None:
            raise HTTPException(status_code=404, detail="Vehicle not found")
        return vehicle

    @staticmethod
    def _settle_line_update(
        record: FuelRecord,
        record_data: FuelRecordUpdate,
        update_data: dict[str, Any],
        vehicle: Vehicle,
    ) -> LineUpdate:
        """Which of R9's cases an edit is, with the fill-up's own fields made to match.

        Every line check runs here, before anything is written, so a refused edit
        leaves the record and its lines as they were. Set and Keep put the lines'
        totals in `update_data`; Collapse takes them from the request.
        """
        stored = stored_line_values(record.lines)
        try:
            line_update = resolve_line_update(
                stored, record_data.lines, "lines" in record_data.model_fields_set
            )
            rebate = update_data.get("rebate", record.rebate)
            if line_update.kind == "set":
                require_flex(vehicle.fuel_type, vehicle.fuel_type_secondary)
                # All nine from the lines, over whatever was sent. A form total in
                # gallons can't be compared (F3-1).
                update_data.update(derive_parent(line_update.lines, rebate).as_columns())
            elif line_update.kind == "keep":
                derived = derive_parent(stored, rebate)
                conflicts = derived_conflicts(update_data, derived)
                if conflicts:
                    raise conflict_error(conflicts[0])
                # Worked out again, so a rebate edit moves the cost.
                update_data.update(derived.as_columns())
            elif line_update.kind == "collapse":
                # The stored e85 only labelled the blend. Kept, it would price the
                # fuel that's left into the station's E85 average (F4-2).
                update_data.setdefault("fuel_type_used", None)
            if line_update.kind in ("set", "keep"):
                check_compatible(
                    {
                        name: update_data.get(name, getattr(record, name))
                        for name in INCOMPATIBLE_FIELDS
                    }
                )
        except FuelLinesError as e:
            raise HTTPException(status_code=422, detail=str(e))
        return line_update

    async def _reload_with_lines(self, record_id: int) -> FuelRecord:
        """The record as committed with its lines loaded, on the instance the session holds."""
        result = await self.db.execute(
            select(FuelRecord)
            .where(FuelRecord.id == record_id)
            .options(selectinload(FuelRecord.lines))
            .execution_options(populate_existing=True)
        )
        return result.scalar_one()

    async def _economy_for(self, vin: str, record: FuelRecord) -> Decimal | None:
        """L/100km for a single just-written/read full-tank record.

        Scored through the same accumulator the list and average paths use, so
        the per-record figure can't drift from them, and a fill-up with no
        odometer counts here too (#337). None for partial fill-ups and
        un-anchorable records.
        """
        if record.odometer_km is None or not record.is_full_tank:
            return None
        for period in economy_periods(await vehicle_fill_ups(self.db, vin)):
            if period.record.id == record.id:
                return period.l_per_100km
        return None

    async def _hours_economy_for(self, vin: str, record: FuelRecord) -> Decimal | None:
        """L/hr for a single just-written/read full-tank record.

        The hours mirror of :meth:`_economy_for`. Only ``l_per_hr`` surfaces per
        record (cost/hr is an aggregate-only figure). None for partial
        fill-ups, records with no ``engine_hours``, and un-anchorable records.
        """
        if record.engine_hours is None or not record.is_full_tank:
            return None
        for period in hours_economy_periods(await vehicle_fill_ups(self.db, vin)):
            if period.record.id == record.id:
                return period.l_per_hr
        return None

    async def list_fuel_records(
        self,
        vin: str,
        current_user: User | None,
        skip: int = 0,
        limit: int = 100,
        include_hauling: bool = False,
    ) -> tuple[list[FuelRecordResponse], int, Decimal | None, Decimal | None, Decimal | None]:
        """List fuel records with per-record economy + vehicle-wide averages.

        Returns ``(responses, total, average_l_per_100km, average_l_per_hr,
        average_cost_per_hr)``. The hours averages are ``None`` for a
        pure-distance vehicle, mirroring how the distance average is ``None``
        for a pure-hours one.
        """
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()

        try:
            _ = await get_vehicle_or_403(vin, current_user, self.db)

            result = await self.db.execute(
                select(FuelRecord)
                .where(FuelRecord.vin == vin)
                .order_by(FuelRecord.date.desc())
                .offset(skip)
                .limit(limit)
                .options(selectinload(FuelRecord.lines))
            )
            records = result.scalars().all()

            # Per-record economy for every full tank, computed once over every
            # fill-up so partials fold into the next full tank (issue #113),
            # odometer or not (#337). Towing tanks keep their figures here: the
            # per-record display shows one for each full fill-up. The averages
            # come from the same periods, so the list loads the history once.
            fill_ups = await vehicle_fill_ups(self.db, vin)
            periods = economy_periods(fill_ups)
            hours_periods = hours_economy_periods(fill_ups)
            economy_by_id = {period.record.id: period.l_per_100km for period in periods}
            hours_economy_by_id = {period.record.id: period.l_per_hr for period in hours_periods}

            station_names = await resolve_station_names(self.db, list(records))
            counts = await attachment_counts(self.db, "fuel", [record.id for record in records])
            responses = [
                _fuel_response(
                    record,
                    economy_by_id.get(record.id),
                    hours_economy_by_id.get(record.id),
                    station_names.get(record.id),
                    counts.get(record.id, 0),
                )
                for record in records
            ]

            count_result = await self.db.execute(
                select(func.count()).select_from(FuelRecord).where(FuelRecord.vin == vin)
            )
            total = count_result.scalar_one()

            avg_value = average_l_per_100km(
                [period for period in periods if include_hauling or not period.towing]
            )
            avg_l_per_hr, avg_cost_per_hr = average_hours_economy(
                [period for period in hours_periods if include_hauling or not period.towing]
            )

            return responses, total, avg_value, avg_l_per_hr, avg_cost_per_hr

        except HTTPException:
            raise
        except OperationalError as e:
            logger.error(
                "Database connection error listing fuel records for %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def get_fuel_record(
        self, vin: str, record_id: int, current_user: User | None
    ) -> tuple[FuelRecord, Decimal | None, Decimal | None]:
        """Get a specific fuel record with L/100km and L/hr."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()
        await get_vehicle_or_403(vin, current_user, self.db)

        result = await self.db.execute(
            select(FuelRecord)
            .where(FuelRecord.id == record_id)
            .where(FuelRecord.vin == vin)
            .options(selectinload(FuelRecord.lines))
        )
        record = result.scalar_one_or_none()

        if not record:
            raise HTTPException(status_code=404, detail=f"Fuel record {record_id} not found")

        value = await self._economy_for(vin, record)
        hours_value = await self._hours_economy_for(vin, record)

        return record, value, hours_value

    async def create_fuel_record(
        self, vin: str, record_data: FuelRecordCreate, current_user: User | None
    ) -> tuple[FuelRecord, Decimal | None, Decimal | None]:
        """Create a new fuel record with L/100km calc.

        Uses a single outer transaction (since v2.27.0) so station create,
        usage_count bump, fuel-record insert, odometer sync, and DEF sync
        either all succeed or all roll back together.
        """
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()

        try:
            driver_user_id = record_data.driver_user_id
            vehicle = await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
            if driver_user_id is None:
                # The odometer sync's claim reads the day first, so no other write
                # to this vehicle may land in between.
                await lock_vehicle_for_write(self.db, vin)
                vehicle = await self._vehicle_under_lock(vin)
            else:
                # A driver is a key share on a user at the commit, and an account
                # delete holds that user and then wants V, so the users go first.
                # Then the gate again, on the actor and V as they are after the wait.
                vehicle = await lock_vehicle_after_users(
                    self.db, vehicle, current_user, [driver_user_id]
                )
                vehicle = await get_vehicle_or_403(vin, current_user, self.db, require_write=True)

            record_dict = record_data.model_dump()
            # The lines go in as rows of their own, from the validated models below.
            record_dict.pop("lines", None)
            record_dict["vin"] = vin
            # Before the station resolve, which can add an address book row.
            await self._ensure_driver_exists(record_dict.get("driver_user_id"))

            # Pop DEF fill level before creating FuelRecord (not a fuel table column)
            def_fill_level = record_dict.pop("def_fill_level", None)
            # Gate BEFORE any DB insert/mutation so a rejected request leaves
            # no fuel record row behind (the bypass surface this closes).
            if def_fill_level is not None:
                ensure_def_capable(vehicle)
            # Lines likewise, before the station resolve can add an address book
            # row. The fill-up's own amounts come from them, whatever was sent.
            settled: tuple[LineValues, ...] = ()
            if record_data.lines:
                try:
                    require_flex(vehicle.fuel_type, vehicle.fuel_type_secondary)
                    settled = settle_lines(record_data.lines)
                    check_compatible(record_dict)
                    parent = derive_parent(settled, record_dict.get("rebate"))
                except FuelLinesError as e:
                    raise HTTPException(status_code=422, detail=str(e))
                record_dict.update(parent.as_columns())
            # Pop the one_time_visit form-only flag — not a column on fuel_records
            one_time_visit = bool(record_dict.pop("one_time_visit", False))
            station_id_in = record_dict.pop("station_address_book_id", None)
            station_name_in = record_dict.pop("station_name_freetext", None)

            # Mirror filled_at into date when only filled_at was provided.
            if record_dict.get("filled_at") is not None and record_dict.get("date") is None:
                record_dict["date"] = record_dict["filled_at"].date()

            # Auto-calculate propane_liters if tank-by-weight data provided
            if (
                record_dict.get("tank_size_kg") is not None
                and record_dict.get("tank_quantity") is not None
                and record_dict.get("propane_liters") is None
            ):
                tank_kg = Decimal(str(record_dict["tank_size_kg"]))
                qty = Decimal(str(record_dict["tank_quantity"]))
                calculated = tank_kg * PROPANE_LITERS_PER_KG * qty
                record_dict["propane_liters"] = calculated.quantize(Decimal("0.001"))

            # ---- Single outer transaction begins ----
            # 1. Resolve station inputs (may create an address_book row).
            station_id, station_freetext = await resolve_fuel_station(
                self.db,
                station_address_book_id=station_id_in,
                station_name_freetext=station_name_in,
                one_time_visit=one_time_visit,
            )
            record_dict["station_address_book_id"] = station_id
            record_dict["station_name_freetext"] = station_freetext

            # 2. Insert fuel record, and its lines with it.
            record = FuelRecord(**record_dict, lines=build_lines(settled))
            self.db.add(record)
            await self.db.flush()  # populate record.id without committing

            # 3. Odometer sync (no internal commit).
            if record.date and record.odometer_km:
                try:
                    await sync_odometer_from_record(
                        db=self.db,
                        vin=vin,
                        date=record.date,
                        odometer_km=record.odometer_km,
                        source_type="fuel",
                        source_id=record.id,
                        commit=False,
                    )
                except Exception as e:
                    # Log but do NOT swallow — let the outer transaction roll
                    # back so we don't end up with a stranded fuel record
                    # that's missing its odometer entry.
                    logger.warning(
                        "Failed to auto-sync odometer for fuel record (rolling back): %s",
                        sanitize_for_log(e),
                    )
                    raise

            # 3b. Engine-hours sync (no internal commit). Located by source
            # identity; engine_hours=None is a no-op on create (nothing to
            # delete). Composed into the same outer transaction.
            if record.date:
                try:
                    await sync_hours_from_record(
                        db=self.db,
                        vin=vin,
                        date=record.date,
                        engine_hours=record.engine_hours,
                        source_type="fuel",
                        source_id=record.id,
                        commit=False,
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to auto-sync engine hours for fuel record (rolling back): %s",
                        sanitize_for_log(e),
                    )
                    raise

            # 4. DEF sync (no internal commit).
            if def_fill_level is not None:
                try:
                    await sync_def_from_fuel_record(
                        db=self.db,
                        vin=vin,
                        date=record.date,
                        odometer_km=record.odometer_km,
                        fill_level=def_fill_level,
                        fuel_record_id=record.id,
                        commit=False,
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to auto-sync DEF for fuel record (rolling back): %s",
                        sanitize_for_log(e),
                    )
                    raise

            # 5. Single commit closes the outer transaction.
            await self.db.commit()
            record = await self._reload_with_lines(record.id)

            value = await self._economy_for(vin, record)
            hours_value = await self._hours_economy_for(vin, record)

            logger.info(
                "Created fuel record %s for %s (L/100km: %s)",
                record.id,
                sanitize_for_log(vin),
                value,
            )

            return record, value, hours_value

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation creating fuel record for %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=409, detail="Duplicate or invalid fuel record")
        except OperationalError as e:
            await self.db.rollback()
            logger.error(
                "Database connection error creating fuel record for %s: %s",
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def update_fuel_record(
        self,
        vin: str,
        record_id: int,
        record_data: FuelRecordUpdate,
        current_user: User | None,
    ) -> tuple[FuelRecord, Decimal | None, Decimal | None]:
        """Update a fuel record; recompute L/100km."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()

        try:
            driver_user_id = record_data.driver_user_id
            vehicle = await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
            if driver_user_id is None:
                # A moved or lowered reading hands its day back, which reads the day.
                await lock_vehicle_for_write(self.db, vin)
                vehicle = await self._vehicle_under_lock(vin)
            else:
                # As on create: the users, V, then the gate again.
                vehicle = await lock_vehicle_after_users(
                    self.db, vehicle, current_user, [driver_user_id]
                )
                vehicle = await get_vehicle_or_403(vin, current_user, self.db, require_write=True)

            result = await self.db.execute(
                select(FuelRecord)
                .where(FuelRecord.id == record_id)
                .where(FuelRecord.vin == vin)
                .options(selectinload(FuelRecord.lines))
            )
            record = result.scalar_one_or_none()

            if not record:
                raise HTTPException(status_code=404, detail=f"Fuel record {record_id} not found")
            old_reading = (record.date, record.odometer_km)
            old_hours = (record.date, record.engine_hours)

            update_data = record_data.model_dump(exclude_unset=True)
            # The lines are rows of their own, written after the field loop. Left
            # in, the loop would set dicts on the relationship (F4-3).
            update_data.pop("lines", None)
            # Only a changed driver is checked, so a fill-up keeps its driver
            # through an unrelated edit (S13).
            if (
                "driver_user_id" in update_data
                and update_data["driver_user_id"] != record.driver_user_id
            ):
                await self._ensure_driver_exists(update_data["driver_user_id"])
            line_update = self._settle_line_update(record, record_data, update_data, vehicle)
            # An edit can't leave a fill-up create would refuse, e.g. an emptied
            # propane refill that no list shows any more. Only an edit that
            # CHANGES one of the rule's fields is held to it: the forms send them
            # all on every save, and a webhook or pre-rule fill-up that already
            # falls short must still take a station or notes edit. New lines or
            # none at all make it a new fill-up as far as the rule goes (R9).
            changes_the_rule = line_update.kind in ("set", "collapse") or any(
                update_data[field] != getattr(record, field)
                for field in READING_AND_AMOUNT_FIELDS & record_data.model_fields_set
            )
            if changes_the_rule:
                merged = {
                    field: update_data.get(field, getattr(record, field))
                    for field in READING_AND_AMOUNT_FIELDS
                }
                try:
                    check_reading_and_amount(**merged)
                except ValueError as e:
                    raise HTTPException(status_code=422, detail=str(e))
            def_fill_level = update_data.pop("def_fill_level", None)
            def_fill_level_was_sent = "def_fill_level" in record_data.model_fields_set
            # Gate BEFORE any field mutation so a rejected request leaves the
            # existing fuel record untouched.
            if def_fill_level_was_sent and def_fill_level is not None:
                ensure_def_capable(vehicle)

            # Mirror filled_at into date when only filled_at was sent.
            if (
                "filled_at" in record_data.model_fields_set
                and update_data.get("filled_at") is not None
                and "date" not in record_data.model_fields_set
            ):
                update_data["date"] = update_data["filled_at"].date()

            # Auto-calculate propane_liters if tank-by-weight data provided/updated
            if (
                update_data.get("tank_size_kg") is not None
                and update_data.get("tank_quantity") is not None
                and update_data.get("propane_liters") is None
            ):
                tank_size = update_data.get("tank_size_kg", record.tank_size_kg)
                tank_qty = update_data.get("tank_quantity", record.tank_quantity)
                if tank_size is not None and tank_qty is not None:
                    calculated = (
                        Decimal(str(tank_size)) * PROPANE_LITERS_PER_KG * Decimal(str(tank_qty))
                    )
                    update_data["propane_liters"] = calculated.quantize(Decimal("0.001"))

            # Station inputs go through the same resolver as create, so an edit
            # can re-point or promote a station instead of raw-writing the
            # columns (issue #108).
            one_time_visit = update_data.pop("one_time_visit", None)
            if {"station_address_book_id", "station_name_freetext"} & record_data.model_fields_set:
                # Default each omitted field from the record: under
                # exclude_unset an absent key carries no intent, and reading it
                # as None would let a caller that sends one station field wipe
                # the other. Same pattern as the propane block above.
                new_id = update_data.get("station_address_book_id", record.station_address_book_id)
                new_text = (
                    update_data.get("station_name_freetext", record.station_name_freetext) or None
                )
                # Resolve only on a real change: the form posts these fields on
                # every save and the resolver bumps usage_count, which counts
                # fill-ups, not saves.
                if (new_id, new_text) != (
                    record.station_address_book_id,
                    record.station_name_freetext,
                ):
                    station_id, station_freetext = await resolve_fuel_station(
                        self.db,
                        station_address_book_id=new_id,
                        station_name_freetext=new_text,
                        # A record with freetext and no FK IS a one-time visit;
                        # default to preserving that so editing such a station
                        # doesn't promote a stop the user kept out of the book.
                        one_time_visit=(
                            bool(one_time_visit)
                            if one_time_visit is not None
                            else record.station_address_book_id is None
                            and record.station_name_freetext is not None
                        ),
                    )
                    update_data["station_address_book_id"] = station_id
                    update_data["station_name_freetext"] = station_freetext

            for field, value in update_data.items():
                setattr(record, field, value)
            # The schema only sees the request; a scale sent to a record with
            # no stored octane has nothing to qualify either.
            if record.octane is None:
                record.octane_scale = None

            # ---- Single outer transaction begins ----
            # The old lines go in a flush of their own first, or the new ones'
            # positions meet the unique index (R10).
            if line_update.kind == "set":
                record.lines.clear()
                await self.db.flush()
                record.lines.extend(build_lines(line_update.lines))
            elif line_update.kind == "collapse":
                record.lines.clear()
            await self.db.flush()  # apply field changes inside the same tx

            # Only an edit that moves a reading touches the reading rows. A note or the
            # chip's tank figure re-synced a fill whose row a same-day sibling had taken,
            # and that wrote it a second row.
            moved_odometer = (record.date, record.odometer_km) != old_reading
            moved_hours = (record.date, record.engine_hours) != old_hours

            if moved_odometer and record.date and record.odometer_km:
                try:
                    await sync_odometer_from_record(
                        db=self.db,
                        vin=vin,
                        date=record.date,
                        odometer_km=record.odometer_km,
                        source_type="fuel",
                        source_id=record.id,
                        commit=False,
                        operation="update",
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to auto-sync odometer for fuel record %s (rolling back): %s",
                        sanitize_for_log(record_id),
                        sanitize_for_log(e),
                    )
                    raise
            elif "odometer_km" in record_data.model_fields_set and not record.odometer_km:
                # Cleared on edit (or set to 0, which a create never syncs): take
                # the reading it synced with it, the way the hours sync below
                # deletes its row.
                await remove_synced_odometer(self.db, vin, "fuel", record.id)

            # Engine-hours sync. Not gated on a non-null reading, so clearing
            # engine_hours to null deletes the synced row; located by source
            # identity, composed into the same transaction.
            if moved_hours and record.date:
                try:
                    await sync_hours_from_record(
                        db=self.db,
                        vin=vin,
                        date=record.date,
                        engine_hours=record.engine_hours,
                        source_type="fuel",
                        source_id=record.id,
                        commit=False,
                    )
                except Exception as e:
                    logger.warning(
                        "Failed to auto-sync engine hours for fuel record %s (rolling back): %s",
                        sanitize_for_log(record_id),
                        sanitize_for_log(e),
                    )
                    raise

            if def_fill_level_was_sent:
                try:
                    if def_fill_level is not None:
                        await sync_def_from_fuel_record(
                            db=self.db,
                            vin=vin,
                            date=record.date,
                            odometer_km=record.odometer_km,
                            fill_level=def_fill_level,
                            fuel_record_id=record.id,
                            commit=False,
                        )
                    else:
                        await delete_def_for_fuel_record(self.db, vin, record_id)
                except Exception as e:
                    logger.warning(
                        "Failed to auto-sync DEF for fuel record %s (rolling back): %s",
                        sanitize_for_log(record_id),
                        sanitize_for_log(e),
                    )
                    raise
            elif moved_odometer:
                # The form doesn't send a DEF level, but the fill-up's DEF record
                # still has to move with it.
                await follow_fuel_edit(self.db, vin, record.id, record.date, record.odometer_km)

            await self.db.commit()
            record = await self._reload_with_lines(record.id)

            value = await self._economy_for(vin, record)
            hours_value = await self._hours_economy_for(vin, record)

            logger.info(
                "Updated fuel record %s for %s", sanitize_for_log(record_id), sanitize_for_log(vin)
            )

            return record, value, hours_value

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation updating fuel record %s for %s: %s",
                sanitize_for_log(record_id),
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=409, detail="Database constraint violation")
        except OperationalError as e:
            await self.db.rollback()
            logger.error(
                "Database connection error updating fuel record %s for %s: %s",
                sanitize_for_log(record_id),
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")

    async def delete_fuel_record(self, vin: str, record_id: int, current_user: User | None) -> None:
        """Delete a fuel record and any linked DEF auto-synced record."""
        from app.services.auth import get_vehicle_or_403

        vin = vin.upper().strip()

        try:
            await get_vehicle_or_403(vin, current_user, self.db, require_write=True)
            # The freed day gets its reading back, which reads the day.
            await lock_vehicle_for_write(self.db, vin)

            result = await self.db.execute(
                select(FuelRecord).where(FuelRecord.id == record_id).where(FuelRecord.vin == vin)
            )
            record = result.scalar_one_or_none()

            if not record:
                raise HTTPException(status_code=404, detail=f"Fuel record {record_id} not found")

            # This order matters. The DEF records go first, and the fill-up's own
            # rows after, so a row the DEF step hands the fill-up goes too. Those
            # go by hand, not by cascade: a freed day may owe another record its reading.
            await delete_def_for_fuel_record(self.db, vin, record_id)
            await remove_synced_odometer(self.db, vin, "fuel", record_id)
            await remove_synced_hours(self.db, "fuel", record_id, commit=False)
            # Attachments have no FK to the fill-up, so nothing cascades to them.
            attachment_paths = await purge_record_attachments(self.db, "fuel", record_id)
            await self.db.execute(
                delete(FuelRecord).where(FuelRecord.id == record_id).where(FuelRecord.vin == vin)
            )
            await self.db.commit()
            # Files only after the commit, so a rollback never strands a live row.
            remove_attachment_files(attachment_paths)

            logger.info(
                "Deleted fuel record %s for %s", sanitize_for_log(record_id), sanitize_for_log(vin)
            )

        except HTTPException:
            raise
        except IntegrityError as e:
            await self.db.rollback()
            logger.error(
                "Database constraint violation deleting fuel record %s for %s: %s",
                sanitize_for_log(record_id),
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=409, detail="Cannot delete record with dependent data")
        except OperationalError as e:
            await self.db.rollback()
            logger.error(
                "Database connection error deleting fuel record %s for %s: %s",
                sanitize_for_log(record_id),
                sanitize_for_log(vin),
                sanitize_for_log(e),
            )
            raise HTTPException(status_code=503, detail="Database temporarily unavailable")


# Back-compat aliases for v1 widget endpoints (kept until v3.2.0).
calculate_mpg = calculate_l_per_100km
calculate_average_mpg = calculate_average_l_per_100km

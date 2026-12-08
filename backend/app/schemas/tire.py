"""Pydantic schemas for tire position / tread tracking."""

from __future__ import annotations

from datetime import date as date_type
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.constants.wheel_layouts import TirePosition, WheelLayoutId
from app.schemas._figures import to_stored_tenth
from app.schemas._nullability import reject_null
from app.utils.household_time import household_today
from app.utils.lenient_vocab import LenientVocab, lenient_reader

#: Which reading a tire's figures run on (#217). Same values as `usage_axis.UsageKind`.
UsageAxisName = Literal["distance", "hours"]
# For TireResponse: `tires.position` has no CHECK, so a corner we don't know
# reads as null (like a stored tire) instead of 500ing the tire list.
LenientTirePosition = Annotated[
    TirePosition | None, BeforeValidator(lenient_reader(TirePosition)), LenientVocab(None)
]

#: The `hours_records.engine_hours` bounds, so a tire takes any figure the hours log does.
_HOURS_MAX = Decimal("999999999.9")


#: An hour meter figure on a tire write. Rounded as it's parsed: unrounded,
#: 100.15 then 100.10 passed the history check and stored as 100.2 then 100.1.
HoursFigure = Annotated[Decimal, Field(ge=0, le=_HOURS_MAX), AfterValidator(to_stored_tenth)]

#: A reading's measurements, bounded the same in a single reading and a tire check.
#: The bound sits on the whole `| None`, as in `_money.py`: inside it, the field's
#: metadata comes back empty and the JSON import's bounds check refuses the schema.
TreadReading = Annotated[Decimal | None, Field(ge=0, le=30)]
PressureReading = Annotated[Decimal | None, Field(ge=0, le=1000)]


def _measures_something(tread_depth_mm: Decimal | None, pressure_kpa: Decimal | None) -> None:
    """Refuse a reading with neither a tread depth nor a pressure.

    :raises ValueError: when both are absent.
    """
    if tread_depth_mm is None and pressure_kpa is None:
        raise ValueError("A reading needs a tread depth, a pressure, or both")


class TireBase(BaseModel):
    """Shared tire fields.

    **`position` is not here, and neither is `installed_date`.**

    `position` left because a tire is no longer identified by a corner:
    it is a thing you own, which is sometimes mounted somewhere. Mounting is a
    separate operation with its own conflict semantics, so `POST /api/tires`
    no longer upserts by position.

    `installed_date` left because it is now DERIVED from the earliest mount
    period. Keeping it writable would need synchronisation on every
    period create, edit and delete, and would give the same fact two sources.

    `extra="forbid"` is deliberate and is what makes the break loud. A
    stale v3.2 browser tab POSTing a payload with `position` gets a 422 naming
    the field. Pydantic's default is to IGNORE unknown fields, which here would
    mean silently creating a second, unmounted tire instead of updating the one
    at that corner -- a duplicate the user did not ask for and cannot see the
    cause of.
    """

    model_config = ConfigDict(extra="forbid")

    brand: str | None = Field(default=None, max_length=80)
    model_name: str | None = Field(default=None, max_length=80)
    size: str | None = Field(default=None, max_length=40)
    dot_code: str | None = Field(default=None, max_length=20)
    tread_depth_mm: Decimal | None = Field(default=None, ge=0, le=30)
    pressure_kpa: Decimal | None = Field(default=None, ge=0, le=1000)
    min_tread_mm: Decimal | None = Field(
        default=Decimal("2.0"),
        ge=0,
        le=10,
        description="Wear-out threshold in mm; drives reminder hooks",
    )
    notes: str | None = None
    storage_location: str | None = Field(
        default=None, max_length=120
    )  #: Where the tire is kept while it is off the vehicle. Free text (migration 100).


class TireCreate(TireBase):
    """Create / upsert a tire at a position."""

    vin: str = Field(..., max_length=17)


class TireUpdate(BaseModel):
    """Partial tire update.

    Neither `position` nor `installed_date` is writable here: position changes
    through mount/dismount, and `installed_date` is derived.
    """

    model_config = ConfigDict(extra="forbid")

    brand: str | None = Field(default=None, max_length=80)
    model_name: str | None = Field(default=None, max_length=80)
    size: str | None = Field(default=None, max_length=40)
    dot_code: str | None = Field(default=None, max_length=20)
    tread_depth_mm: Decimal | None = Field(default=None, ge=0, le=30)
    pressure_kpa: Decimal | None = Field(default=None, ge=0, le=1000)
    min_tread_mm: Decimal | None = Field(default=None, ge=0, le=10)
    notes: str | None = None
    #: The set this tire belongs to, or null for ungrouped. Writable HERE and
    #: nowhere else: `TireCreate` deliberately does not take one, because a set
    #: is a label applied to a tire you already own rather than part of its
    #: identity. `update_tire` uses `exclude_unset`, so omitting the key leaves
    #: membership alone and sending null clears it -- two different intents that
    #: a plain optional field would collapse into one.
    set_id: int | None = None
    storage_location: str | None = Field(
        default=None, max_length=120
    )  #: Where the tire is kept while it is off the vehicle. Free text (migration 100).


class TireMountRequest(BaseModel):
    """Mount a tire at a position."""

    model_config = ConfigDict(extra="forbid")

    position: TirePosition
    mounted_on: date_type | None = None
    mounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    mounted_hours: HoursFigure | None = None
    notes: str | None = None


class TireDismountRequest(BaseModel):
    """Take a tire off the vehicle."""

    model_config = ConfigDict(extra="forbid")

    dismounted_on: date_type | None = None
    dismounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    dismounted_hours: HoursFigure | None = None
    notes: str | None = None
    storage_location: str | None = Field(
        default=None, max_length=120
    )  #: Where the tire is kept while it is off the vehicle. Free text (migration 100).


class TireCreateAndMountRequest(TireCreate):
    """Create a tire and mount it in one atomic operation.

    Offered because create-then-mount is two calls for the common case, and
    the conflict semantics are the MOUNT's: if that corner is occupied the
    whole operation fails and no tire is created. A caller that did the two
    steps itself and got a conflict on the second would be left with an
    orphan tire it did not ask for.
    """

    position: TirePosition
    mounted_on: date_type | None = None
    mounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    mounted_hours: HoursFigure | None = None


class TireRotationMove(BaseModel):
    """One tire's destination in a rotation."""

    model_config = ConfigDict(extra="forbid")

    tire_id: int
    position: TirePosition


class TireRotationRequest(BaseModel):
    """Move several tires at once.

    All or nothing. A partial rotation would leave the vehicle in an
    arrangement the user did not ask for and cannot easily read back, which
    for something done four tires at a time is worse than a refusal.
    """

    model_config = ConfigDict(extra="forbid")

    moves: list[TireRotationMove] = Field(..., min_length=1)
    odometer_km: Decimal | None = Field(default=None, ge=0)
    engine_hours: HoursFigure | None = None
    rotated_on: date_type | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _no_duplicate_targets(self) -> TireRotationRequest:
        """Two tires cannot be sent to one corner.

        Caught here rather than by the unique index, because the index fires
        mid-write and the resulting IntegrityError cannot say which pair of
        moves conflicted.
        """
        positions = [m.position for m in self.moves]
        if len(set(positions)) != len(positions):
            raise ValueError("Two tires cannot be rotated to the same position")
        tire_ids = [m.tire_id for m in self.moves]
        if len(set(tire_ids)) != len(tire_ids):
            raise ValueError("A tire cannot be rotated to two positions")
        return self


class TireReadingCreate(BaseModel):
    """Record a tread/pressure reading (updates the parent tire's latest depth).

    Tread is OPTIONAL (#152): the reporter tracks a slow pressure leak and owns
    no tread gauge, and a required tread beside an optional odometer meant they
    could not record a pressure at all. What is required is that a reading carry
    at least one measurement (see ``_at_least_one_measurement``).

    Forbids extras like every other tire write schema, so a misspelt field is
    a 422 and not a silent drop.
    """

    model_config = ConfigDict(extra="forbid")

    recorded_at: date_type
    odometer_km: Decimal | None = Field(default=None, ge=0)
    engine_hours: HoursFigure | None = None
    tread_depth_mm: TreadReading = None
    pressure_kpa: PressureReading = None
    notes: str | None = None

    @model_validator(mode="after")
    def _at_least_one_measurement(self) -> TireReadingCreate:
        """Reject a reading that measures nothing.

        ``odometer_km`` and ``engine_hours`` deliberately do not count. They are
        context for the wear projection, not an observation of the tire, so a
        date-plus-odometer row would add a history entry that says nothing
        about the tire and would still be picked up by ``_project_wear`` as
        the newest reading.

        :raises ValueError: when both tread and pressure are absent.
        """
        _measures_something(self.tread_depth_mm, self.pressure_kpa)
        return self


class TireReadingBatchEntry(BaseModel):
    """One tire in a tire check: the corner the check showed it at, and what was measured.

    Its measurements take a single reading's bounds and rule, so a refusal
    lands on this entry's own loc and the check can say which corner it is.
    """

    model_config = ConfigDict(extra="forbid")

    tire_id: int
    # Required: a check is of mounted tires, and a tire that moved since the
    # check opened must refuse rather than log against the wrong corner.
    position: TirePosition
    tread_depth_mm: TreadReading = None
    pressure_kpa: PressureReading = None
    notes: str | None = None

    @model_validator(mode="after")
    def _at_least_one_measurement(self) -> TireReadingBatchEntry:
        """Reject an entry that measures nothing, as a single reading would.

        :raises ValueError: when both tread and pressure are absent.
        """
        _measures_something(self.tread_depth_mm, self.pressure_kpa)
        return self


class TireReadingBatchCreate(BaseModel):
    """A tire check: a reading for each listed tire, on one day at one odometer.

    Each entry carries a single reading's bounds and rule itself, so
    `reading_for` builds a reading that passes.
    """

    model_config = ConfigDict(extra="forbid")

    recorded_at: date_type
    odometer_km: Decimal | None = Field(default=None, ge=0)
    engine_hours: HoursFigure | None = None
    readings: list[TireReadingBatchEntry] = Field(
        min_length=1, max_length=len(get_args(TirePosition))
    )

    def reading_for(self, entry: TireReadingBatchEntry) -> TireReadingCreate:
        """The single reading this entry stands for."""
        return TireReadingCreate(
            recorded_at=self.recorded_at,
            odometer_km=self.odometer_km,
            engine_hours=self.engine_hours,
            tread_depth_mm=entry.tread_depth_mm,
            pressure_kpa=entry.pressure_kpa,
            notes=entry.notes,
        )

    @model_validator(mode="after")
    def _each_tire_once(self) -> TireReadingBatchCreate:
        """One entry per tire.

        :raises ValueError: on a repeated tire.
        """
        tire_ids = [entry.tire_id for entry in self.readings]
        if len(set(tire_ids)) != len(tire_ids):
            raise ValueError("Each tire can appear once")
        return self


class TireReadingUpdate(BaseModel):
    """Correct one reading's date, measurements, odometer, hour meter or notes (#225).

    `exclude_unset`, like `MountPeriodUpdate`: an absent key is untouched, null
    clears it. The date can't be cleared, and the result must still measure
    tread or pressure, which `TireService.update_reading` judges on the merged values.
    """

    model_config = ConfigDict(extra="forbid")

    recorded_at: date_type | None = None
    odometer_km: Decimal | None = Field(default=None, ge=0)
    engine_hours: HoursFigure | None = None
    tread_depth_mm: Decimal | None = Field(default=None, ge=0, le=30)
    pressure_kpa: Decimal | None = Field(default=None, ge=0, le=1000)
    notes: str | None = None

    # NOT NULL column: omitted keeps the stored date, null is a 422.
    _no_null = reject_null("recorded_at")


class TireReadingResponse(BaseModel):
    """Tire reading response."""

    id: int
    tire_id: int
    vin: str
    # Nullable since 097: a reading can be taken on a stored tire.
    position: str | None = None
    recorded_at: date_type
    odometer_km: Decimal | None
    engine_hours: Decimal | None = None
    tread_depth_mm: Decimal | None
    pressure_kpa: Decimal | None
    notes: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class MountPeriodResponse(BaseModel):
    """One interval a tire spent mounted at one position."""

    id: int
    position: str
    mounted_on: date_type | None
    dismounted_on: date_type | None
    mounted_odometer_km: Decimal | None
    dismounted_odometer_km: Decimal | None
    mounted_hours: Decimal | None = None
    dismounted_hours: Decimal | None = None
    is_assumed: bool
    observed_active_on: date_type | None
    notes: str | None

    model_config = {"from_attributes": True}


class MountPeriodUpdate(BaseModel):
    """Correct one mount period's bounds or notes.

    Every field optional, `exclude_unset` semantics: a key absent from the
    body is untouched, a key sent as null is cleared to unknown. `position`
    is deliberately not here (only mount, dismount and rotate write it),
    and forbid-extra makes sending it a 422 rather than a silent ignore.
    """

    model_config = ConfigDict(extra="forbid")

    mounted_on: date_type | None = None
    mounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    mounted_hours: HoursFigure | None = None
    dismounted_on: date_type | None = None
    dismounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    dismounted_hours: HoursFigure | None = None
    notes: str | None = None


class MountPeriodCreate(BaseModel):
    """A closed period the tire spent on a corner, recorded after the fact.

    Closed only: an open period is what Mount creates, and it is the one whose
    corner `tires.position` holds. Odometers optional, dates required, the
    dismount no later than tomorrow (a day of slack for a user whose calendar
    is ahead of the server's).
    """

    model_config = ConfigDict(extra="forbid")

    position: TirePosition
    mounted_on: date_type
    mounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    mounted_hours: HoursFigure | None = None
    dismounted_on: date_type
    dismounted_odometer_km: Decimal | None = Field(default=None, ge=0)
    dismounted_hours: HoursFigure | None = None
    notes: str | None = None

    @model_validator(mode="after")
    def _a_closed_period_in_the_past(self) -> MountPeriodCreate:
        if self.dismounted_on < self.mounted_on:
            raise ValueError("The dismount date can't be before the mount date")
        if self.dismounted_on > household_today() + timedelta(days=1):
            raise ValueError("The dismount date can't be in the future")
        return self


class HistoryFaultResponse(BaseModel):
    """One contradiction in a tire's mount history.

    The same validator that refuses a contradictory write, run over the
    stored history, so a contradiction that blocks writes always has a period
    to badge even when no distance or projection figure is blocked by it.
    `message` is in the requesting user's distance unit.
    """

    period_id: int
    code: str
    counterpart_id: int | None = None
    message: str


class TireResponse(TireBase):
    """A tire, with where it is now and what is known about its wear.

    `position` is RE-DECLARED here as nullable rather than inherited: it left
    the write schema but is still part of every read. Declaring it only
    on the base would have made it required on writes; omitting it entirely
    would have dropped it from responses. Neither is what a reader wants.

    `installed_date` is DERIVED, not stored: the `mounted_on` of the
    earliest period **that has one**. When the earliest period is the migrated
    assumed one with a null start, this is null -- NOT the next known remount
    date. A plain MIN(mounted_on) would skip the unknown and report a later
    date as the installation date, which is worse than reporting nothing.
    """

    # Numbers without the input bounds, so a stored reading past today's rules
    # still reads instead of 500ing (test_response_contract).
    tread_depth_mm: Decimal | None = None
    pressure_kpa: Decimal | None = None
    min_tread_mm: Decimal | None = Field(
        default=Decimal("2.0"), description="Wear-out threshold in mm; drives reminder hooks"
    )
    # Text without the input rules, so a stored string past today's limits
    # still reads instead of 500ing (test_response_contract).
    brand: str | None = None
    model_name: str | None = None
    size: str | None = None
    dot_code: str | None = None
    storage_location: str | None = None
    id: int
    vin: str
    # None means in storage, not mounted, or a stored corner we don't know.
    position: LenientTirePosition = None
    set_id: int | None = None
    retired_on: date_type | None = None
    installed_date: date_type | None = None
    created_at: datetime
    updated_at: datetime | None = None
    # Estimated km remaining until min_tread_mm based on the last two readings.
    projected_km_remaining: Decimal | None = None
    # Estimated calendar date of wear-out. Null even on a successful projection
    # when the two readings are same-day, so it is not a proxy for "projected".
    projected_wear_date: date_type | None = None
    # Why a projection is or is not available. See WearStatus, plus
    # `usage_not_tracked` on a vehicle with no meter, like a trailer.
    wear_status: str | None = None
    # Distance driven ON THIS TIRE, summed over its mount periods.
    distance_km: Decimal | None = None
    # The measurable part when the full history is not known, and the date it
    # runs from. Non-null for `incomplete`.
    known_distance_km: Decimal | None = None
    known_distance_since: date_type | None = None
    # Why the distance is or is not available. See DistanceStatus, plus
    # `usage_not_tracked` on a vehicle with no meter, like a trailer.
    distance_status: str | None = None
    #: Which reading the figures run on: the hour meter on an hours-only vehicle (#217).
    usage_axis: UsageAxisName = "distance"
    #: The figures on `usage_axis`, km or hours. The km fields above are null on the hours axis.
    usage_on_tire: Decimal | None = None
    known_usage: Decimal | None = None
    known_usage_since: date_type | None = None
    projected_usage_remaining: Decimal | None = None
    # The periods a user must supply a number for, so the UI can link to the
    # exact one instead of saying "record a mount".
    blocking_period_ids: list[int] = Field(default_factory=list)
    # Every contradiction the history validator finds, including ones no
    # figure is blocked by, so the history drawer can badge and explain them.
    history_faults: list[HistoryFaultResponse] = Field(default_factory=list)
    below_threshold: bool = False
    mount_periods: list[MountPeriodResponse] = Field(default_factory=list)
    readings: list[TireReadingResponse] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class TireListResponse(BaseModel):
    """All tires for a vehicle."""

    tires: list[TireResponse]
    total: int
    usage_axis: UsageAxisName = "distance"
    #: Which readings this vehicle takes, so the dialogs show the right fields.
    tracks_distance: bool = True
    tracks_hours: bool = False
    #: The vehicle's wheel layout (#272): the corners a tire can go on now, in
    #: display order. A stored tire off these still lists, it just can't be placed.
    wheel_layout: WheelLayoutId
    positions: list[TirePosition]
    #: Whether the rotation patterns apply. Only `four` rotates.
    rotates: bool


class TireSetCreate(BaseModel):
    """Name a group of tires.

    No `tire_ids` here. Membership is set from the TIRE side
    (`PUT /tires/{id}` with a `set_id`), so there is exactly one writer for it
    and no way for the two ends to disagree about who is in what.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=60)
    notes: str | None = None


class TireSetUpdate(BaseModel):
    """Rename a set, or change its notes."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=60)
    notes: str | None = None

    # NOT NULL column: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("name")


class TireSetResponse(BaseModel):
    """A set, with enough about its members to render it without a second call."""

    id: int
    vin: str
    name: str
    notes: str | None = None
    created_at: datetime
    #: Members, retired tires excluded: a retired tire is history rather than
    #: inventory, and a set that still counted it would offer to fit a tire the
    #: user has thrown away.
    tire_ids: list[int] = Field(default_factory=list)
    #: How many members are on the vehicle right now. 0 means the whole set is
    #: in storage, which is what makes "currently fitted" renderable without
    #: the caller joining the tire list itself.
    mounted_count: int = 0

    model_config = {"from_attributes": True}


class TireSetListResponse(BaseModel):
    """All sets for a vehicle."""

    sets: list[TireSetResponse]
    total: int


class TireSetMountRequest(BaseModel):
    """Fit every tire in a set, each at the corner it was last on.

    The odometer is a reading of the VEHICLE and applies to the whole swap: it
    closes the periods of everything coming off and opens the periods of
    everything going on. One number, because that is what the user reads off
    the dash once.
    """

    model_config = ConfigDict(extra="forbid")

    odometer_km: Decimal | None = Field(default=None, ge=0)
    engine_hours: HoursFigure | None = None
    mounted_on: date_type | None = None
    notes: str | None = None

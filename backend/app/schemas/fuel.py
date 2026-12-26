"""Pydantic schemas for Fuel Record operations.

Canonical units (since v2.26.2): SI metric.
- odometer_km, liters, propane_liters, tank_size_kg
- price_per_unit denominator depends on price_basis (per_volume = per liter,
  per_weight = per kilogram, per_kwh = per kWh, per_tank = per tank)
- l_per_100km is computed on the fly from liters + odometer_km deltas

Issue #69 extended fuel tracking adds (all optional):
- filled_at: optional fill-up timestamp; required for OBC auto-suggest
- station: address_book FK + freetext fallback ("one-time visit")
- driver: user FK + freetext fallback
- payment_method, trip_type: validated against the constants/fuel.py enums
- outside_temp_c: canonical Celsius
- obc_l_per_100km / obc_avg_speed_kmh / obc_trip_duration_s
- fuel_type_used: actual fuel dispensed (multi-fuel vehicles only)

The legacy free-text `fuel_type` alias was retired by migration 089;
`fuel_type_used` is the only fuel-type field on a record, and it is
validated against `FuelTypeEnum`.
"""

from datetime import date as date_type
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.constants.fuel import (
    FUEL_GRADE_VALUES,
    FUEL_TYPE_VALUES,
    PAYMENT_METHOD_VALUES,
    TRIP_TYPE_VALUES,
    UNKNOWN_FUEL_TYPE,
    UNKNOWN_PAYMENT_METHOD,
    UNKNOWN_TRIP_TYPE,
)
from app.schemas._figures import to_stored_tenth
from app.schemas._money import OptionalMoney, OptionalUnitPrice
from app.schemas._nullability import reject_null

PRICE_BASIS_VALUES = ("per_volume", "per_weight", "per_tank", "per_kwh")
CHARGE_LEVEL_VALUES = ("L1", "L2", "DCFC")
CHARGE_LOCATION_VALUES = ("home", "public")


def _validate_payment_method(v: str | None) -> str | None:
    if v is not None and v not in PAYMENT_METHOD_VALUES:
        raise ValueError(UNKNOWN_PAYMENT_METHOD)
    return v


def _validate_trip_type(v: str | None) -> str | None:
    if v is not None and v not in TRIP_TYPE_VALUES:
        raise ValueError(UNKNOWN_TRIP_TYPE)
    return v


def _validate_fuel_type_enum(v: str | None) -> str | None:
    if v is not None and v not in FUEL_TYPE_VALUES:
        raise ValueError(UNKNOWN_FUEL_TYPE)
    return v


def _validate_price_basis(v: str | None) -> str | None:
    if v is not None and v not in PRICE_BASIS_VALUES:
        raise ValueError("That way of pricing a fill isn't one the app knows")
    return v


def _validate_charge_level(v: str | None) -> str | None:
    if v is not None and v not in CHARGE_LEVEL_VALUES:
        raise ValueError("The charging level has to be L1, L2 or DCFC")
    return v


def _validate_charge_location(v: str | None) -> str | None:
    if v is not None and v not in CHARGE_LOCATION_VALUES:
        raise ValueError("That charging location isn't one the app knows")
    return v


DIESEL_GRADE_VALUES = ("onroad", "offroad")
#: The two octane scales: Research Octane Number, printed on European
#: pumps, and the (R+M)/2 Anti-Knock Index of North American ones.
OCTANE_SCALE_VALUES = ("RON", "AKI")


def _validate_octane(v: int | None) -> int | None:
    """50-150 covers AKI and RON ranges plus race fuel; rejects fat-fingers.

    Module-level (not inline on a schema) because the CSV/JSON importers
    construct ORM rows directly and must run the same check per-row.
    """
    if v is not None and not (50 <= v <= 150):
        raise ValueError("The octane rating has to be between 50 and 150")
    return v


def _reject_bool(v: object) -> object:
    """Refuse true and false, which Pydantic's lax int parsing reads as 1 and 0.

    A before-validator, so "42" and 42.0 still reach Pydantic's own parsing.
    """
    if isinstance(v, bool):
        raise ValueError("That has to be a number, not true or false")
    return v


# What each ethanol guard says. Tables, not an f-string off a label: the body
# validator sweep can't read a filled-in message, but it reads every entry here.
_NOT_A_WHOLE_PERCENT = {
    "tank": "The tank ethanol % has to be a whole number",
    "pump": "The pump ethanol % has to be a whole number",
}
_PERCENT_OUT_OF_RANGE = {
    "tank": "The tank ethanol % has to be between 0 and 100",
    "pump": "The pump ethanol % has to be between 0 and 100",
}


def _whole_percent(v: object, which: Literal["tank", "pump"]) -> int | None:
    """An ethanol share, a whole number from 0 to 100, refused in `which` field's words.

    A full guard on its own: the CSV/JSON importers hand it whatever they
    parsed, so it refuses true, false and fractions itself. A whole float like
    42.0 reads as 42, the way the API takes it.
    """
    if v is None:
        return None
    _reject_bool(v)
    # % 1 is non-zero for a fraction and nan for inf or nan, so both stop here.
    if not isinstance(v, int | float) or v % 1 != 0:
        raise ValueError(_NOT_A_WHOLE_PERCENT[which])
    # Can't fail past that check; the try keeps int()'s own words out of a 422.
    try:
        whole = int(v)
    except ValueError, OverflowError:
        raise ValueError(_NOT_A_WHOLE_PERCENT[which]) from None
    if not (0 <= whole <= 100):
        raise ValueError(_PERCENT_OUT_OF_RANGE[which])
    return whole


def _validate_tank_ethanol_pct(v: object) -> int | None:
    """The tank's ethanol share after the fill (module-level like ``_validate_octane``)."""
    return _whole_percent(v, "tank")


def _validate_pump_ethanol_pct(v: object) -> int | None:
    """A fuel line's pump blend (#344). A full guard like the tank's, so an importer can use it."""
    return _whole_percent(v, "pump")


def _validate_octane_scale(v: str | None) -> str | None:
    """'RON' | 'AKI', case-insensitive; blank clears.

    Module-level like its siblings: the CSV/JSON importers construct rows
    outside Pydantic and run the same check per row.
    """
    if v is None:
        return None
    cleaned = v.strip().upper()
    if not cleaned:
        return None
    if cleaned not in OCTANE_SCALE_VALUES:
        raise ValueError("The octane scale has to be RON or AKI")
    return cleaned


def _validate_diesel_grade(v: str | None) -> str | None:
    """'onroad' | 'offroad': the US clear-vs-dyed (farm) distinction."""
    if v is not None and v not in DIESEL_GRADE_VALUES:
        raise ValueError("The diesel grade has to be onroad or offroad")
    return v


def _validate_fuel_grade(v: str | None) -> str | None:
    """An EN 16942 label (E10, B7, XTL…), case-insensitive; blank clears (#211).

    Module-level like its two siblings: the CSV/JSON importers and the ingest
    payload construct rows outside Pydantic and run the same check per row.
    """
    if v is None:
        return None
    cleaned = v.strip().upper()
    if not cleaned:
        return None
    if cleaned not in FUEL_GRADE_VALUES:
        raise ValueError("That fuel grade isn't one the app knows")
    return cleaned


#: 10,000 hours, past any trip timer an OBC shows and well inside the int4 column
#: (2,147,483,647), which PostgreSQL's driver answered with a 500 past its top.
OBC_TRIP_DURATION_MAX_S = 36_000_000

#: What a trip duration the parser can't read gets told.
OBC_DURATION_FORMAT = "Enter the trip duration as seconds, HH:MM or HH:MM:SS"


def _parse_obc_trip_duration(v: object) -> int | None:
    """Accept OBC trip duration as ``int`` seconds OR an ``HH:MM`` /
    ``HH:MM:SS`` string and store canonical seconds.

    Surfaced by issue #69: many onboard computers display trip
    duration as ``HH:MM`` (e.g. the reporter's reads ``02:15``).
    Forcing users to convert to seconds before submitting was
    friction; accepting the raw OBC string and converting
    server-side keeps canonical-seconds storage while improving UX.
    The frontend can keep sending integer seconds for the
    auto-suggest path. Create and update both run it: the edit form
    sends the same raw text.
    """
    if v is None or v == "":
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        parts = s.split(":")
        if len(parts) not in (1, 2, 3) or not all(p.isdigit() for p in parts):
            raise ValueError(OBC_DURATION_FORMAT)
        try:
            numbers = [int(p) for p in parts]
        except ValueError:
            # A superscript passes isdigit() but int() refuses it, in its own words.
            raise ValueError(OBC_DURATION_FORMAT) from None
        if len(numbers) == 1:
            return numbers[0]
        # Indexed, not unpacked: the body sweep can't prove an unpacking's length.
        hours = numbers[0]
        minutes = numbers[1]
        seconds = numbers[2] if len(numbers) == 3 else 0
        if minutes >= 60 or seconds >= 60:
            raise ValueError("The trip duration's minutes and seconds have to be under 60")
        return hours * 3600 + minutes * 60 + seconds
    raise ValueError(OBC_DURATION_FORMAT)


# The fields `check_reading_and_amount` reads, which an update must hold to
# the rule when it sends any of them.
READING_AND_AMOUNT_FIELDS = frozenset(
    {
        "odometer_km",
        "engine_hours",
        "liters",
        "propane_liters",
        "kwh",
        "tank_size_kg",
        "tank_quantity",
        "missed_fillup",
        "is_full_tank",
    }
)


# The fill-up rule's words. The form's banner shows them as is, so plain words
# only; an update's merged record gets the same ones from fuel_service.
FILL_UP_NEEDS_READING = (
    "A full tank needs an odometer reading, or engine hours on a vehicle tracked by hours"
)
FILL_UP_NEEDS_AMOUNT = "A fill-up needs an amount, unless it's marked as missed"


def check_reading_and_amount(
    *,
    odometer_km: object,
    engine_hours: object,
    liters: object,
    propane_liters: object,
    kwh: object,
    tank_size_kg: object,
    tank_quantity: object,
    missed_fillup: bool,
    is_full_tank: bool,
) -> None:
    """Raise ValueError for a full tank with no reading or a fill-up with no amount.

    Create's rule, shared so an update can hold the merged record to it
    (see `FuelRecordCreate._require_odometer_and_fuel_amount` for the why).
    """
    has_propane_amount = propane_liters is not None or (
        tank_size_kg is not None and tank_quantity is not None
    )
    is_tank_refill = has_propane_amount and liters is None and kwh is None and not missed_fillup

    has_reading = odometer_km is not None or engine_hours is not None
    # A partial can go without one: economy folds it into the next full tank by date (#337).
    if not has_reading and not is_tank_refill and is_full_tank:
        raise ValueError(FILL_UP_NEEDS_READING)

    if missed_fillup:
        return

    has_amount = liters is not None or kwh is not None or has_propane_amount
    if not has_amount:
        raise ValueError(FILL_UP_NEEDS_AMOUNT)


class FuelLineIn(BaseModel):
    """One fuel pumped at a fill-up, metric like the top fields (#344).

    The fill-up's own volume, price and total are worked out from its lines
    (services/fuel_lines), so a line only needs its price or its total.
    """

    fuel_type: Literal["gasoline", "e85"] = Field(description="The fuel this pump gave")
    ethanol_pct: int | None = Field(
        default=None,
        description="The pump's ethanol share, 0 to 100, as its label reads (E10 is 10); null when unknown",
    )
    liters: Decimal = Field(
        gt=0, le=9999.999, decimal_places=3, description="Litres from this pump"
    )
    price_per_unit: OptionalUnitPrice = Field(
        default=None,
        description="Price per litre at this pump; worked out from the total when left out",
    )
    cost: OptionalMoney = Field(
        default=None,
        description="This pump's total before any rebate; worked out from the price when left out",
    )

    @field_validator("ethanol_pct", mode="before")
    @classmethod
    def _no_bool_pump_ethanol(cls, v: object) -> object:
        return _reject_bool(v)

    @field_validator("ethanol_pct")
    @classmethod
    def _check_pump_ethanol(cls, v: int | None) -> int | None:
        return _validate_pump_ethanol_pct(v)


class FuelLineOut(BaseModel):
    """One stored fuel line. No bounds or rules, so whatever a row holds still reads."""

    fuel_type: str = Field(description="The fuel this pump gave: gasoline or e85")
    ethanol_pct: int | None = Field(
        description="The pump's ethanol share, 0 to 100; null when unknown"
    )
    liters: Decimal = Field(description="Litres from this pump")
    price_per_unit: Decimal = Field(description="Price per litre at this pump")
    cost: Decimal = Field(description="This pump's total before any rebate")

    model_config = {"from_attributes": True}


class FuelRecordBase(BaseModel):
    """Base fuel record schema with common fields (metric canonical)."""

    date: date_type = Field(..., description="Fill-up date")
    filled_at: datetime | None = Field(
        default=None,
        description=(
            "Optional fill-up timestamp (naive local). Required for OBC "
            "auto-suggest from a matching DriveSession."
        ),
    )
    odometer_km: Decimal | None = Field(
        default=None, description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    engine_hours: Annotated[Decimal | None, AfterValidator(to_stored_tenth)] = Field(
        default=None,
        description=(
            "Engine-hours reading at this fill-up (hour-metered vehicles). "
            "Dimensionless, no unit conversion. Auto-syncs to hours history."
        ),
        ge=0,
        le=9999999.9,
    )
    liters: Decimal | None = Field(
        default=None, description="Fuel amount in liters", ge=0, le=9999.999, decimal_places=3
    )
    propane_liters: Decimal | None = Field(
        default=None,
        description="Propane amount in liters",
        ge=0,
        le=9999.999,
        decimal_places=3,
    )
    tank_size_kg: Decimal | None = Field(
        default=None, description="Propane tank size in kilograms", ge=0, le=Decimal("9999.999")
    )
    tank_quantity: int | None = Field(default=None, description="Number of propane tanks", ge=1)
    kwh: Decimal | None = Field(
        default=None,
        description="Energy amount in kilowatt-hours",
        ge=0,
        le=99999.999,
        decimal_places=3,
    )
    soc_start_pct: Decimal | None = Field(
        default=None, description="Battery SOC at session start (%)", ge=0, le=100
    )
    soc_end_pct: Decimal | None = Field(
        default=None, description="Battery SOC at session end (%)", ge=0, le=100
    )
    charge_level: str | None = Field(
        default=None, description="Charger level: L1 / L2 / DCFC", max_length=10
    )
    charge_location: str | None = Field(
        default=None, description="Charge location: home / public", max_length=20
    )
    battery_soh_pct: Decimal | None = Field(
        default=None, description="Optional battery state-of-health (%)", ge=0, le=100
    )
    cost: OptionalMoney = Field(default=None, description="Total cost, net of any rebate")
    rebate: OptionalMoney = Field(
        default=None, description="Rebate/discount/points redeemed; already deducted from cost"
    )
    price_per_unit: OptionalUnitPrice = Field(
        default=None,
        description=(
            "Price per unit; denominator depends on price_basis "
            "(per_volume=per liter, per_weight=per kg, per_kwh=per kWh, per_tank=per tank)"
        ),
    )
    price_basis: str | None = Field(
        default=None,
        description="Price denominator: per_volume / per_weight / per_tank / per_kwh",
        max_length=12,
    )
    fuel_type_used: str | None = Field(
        default=None,
        description=(
            "Actual fuel dispensed for this fill-up (canonical enum). Only "
            "surfaced in UI when the vehicle has a secondary fuel capability."
        ),
        max_length=20,
    )
    # #164: no rules here, per the note at the bottom of this class. The
    # response inherits these and must read whatever the DB holds, so the inputs
    # wire _validate_octane/_validate_diesel_grade, like price_basis,
    # charge_level and charge_location above.
    octane: int | None = Field(
        default=None, description="Octane rating for gasoline/E85 fill-ups (AKI or RON)"
    )
    octane_scale: str | None = Field(
        default=None,
        description="The scale `octane` was read on: 'RON' or 'AKI'; null when unknown",
        max_length=3,
    )
    tank_ethanol_pct: int | None = Field(
        default=None,
        description="The tank's ethanol share AFTER this fill-up, 0 to 100; accepted on any vehicle",
    )
    diesel_grade: str | None = Field(
        default=None,
        description="Diesel grade: 'onroad' (clear) or 'offroad' (dyed/farm)",
        max_length=10,
    )
    fuel_grade: str | None = Field(
        default=None,
        description="EN 16942 pump label of the fuel dispensed (E5, E10, E85, B7, B10, XTL, LPG, CNG…)",
        max_length=10,
    )
    is_full_tank: bool = Field(default=True, description="Full tank fill-up")
    missed_fillup: bool = Field(default=False, description="Skipped recording a fill-up")
    is_hauling: bool = Field(
        default=False, description="Vehicle was towing/hauling during this fuel cycle"
    )
    notes: str | None = Field(default=None, description="Additional notes")

    # Issue #69: extended fuel tracking
    station_address_book_id: int | None = Field(
        default=None,
        description=(
            "FK to a gas station address_book entry "
            "(poi_category 'gas_station' or category 'Gas Station')"
        ),
        ge=1,
    )
    station_name_freetext: str | None = Field(
        default=None,
        description="Freetext station name (one-time visit, no address-book entry created)",
        max_length=150,
    )
    driver_user_id: int | None = Field(
        default=None,
        description="FK to users.id when driver is a known household user",
        ge=1,
    )
    driver_name_freetext: str | None = Field(
        default=None,
        description="Freetext driver name (non-account household member)",
        max_length=100,
    )
    payment_method: str | None = Field(
        default=None,
        description=f"Payment method, one of {PAYMENT_METHOD_VALUES}",
        max_length=20,
    )
    trip_type: str | None = Field(
        default=None,
        description=f"Trip type for this fuel cycle, one of {TRIP_TYPE_VALUES}",
        max_length=20,
    )
    outside_temp_c: Decimal | None = Field(
        default=None,
        description="Outside temperature in Celsius (canonical)",
        ge=Decimal("-60.0"),
        le=Decimal("70.0"),
    )
    obc_l_per_100km: Decimal | None = Field(
        default=None,
        description="OBC reported fuel consumption (L/100 km)",
        ge=0,
        le=Decimal("999.9999"),
    )
    obc_avg_speed_kmh: Decimal | None = Field(
        default=None,
        description="OBC reported average speed (km/h)",
        ge=0,
        le=9999.9,
    )
    obc_trip_duration_s: int | None = Field(
        default=None,
        description="OBC reported trip duration in seconds",
        ge=0,
        le=OBC_TRIP_DURATION_MAX_S,
    )

    @field_validator("obc_trip_duration_s", mode="before")
    @classmethod
    def _parse_obc_trip_duration_create(cls, v: object) -> int | None:
        return _parse_obc_trip_duration(v)

    # Note: the enum validators (fuel_type_used, payment_method, trip_type,
    # price_basis, charge_level, charge_location) live on FuelRecordCreate and
    # FuelRecordUpdate only. FuelRecordResponse inherits this base and has to
    # read whatever the DB holds: legacy rows carry pre-migration fuel types,
    # and imports and the webhook used to store some of the others unchecked.


class FuelRecordCreate(FuelRecordBase):
    """Schema for creating a new fuel record."""

    vin: str = Field(..., description="Vehicle VIN", min_length=17, max_length=17)
    def_fill_level: Decimal | None = Field(
        default=None,
        description="DEF tank level (0.00=empty, 1.00=full); auto-creates a DEF observation",
        ge=Decimal("0.00"),
        le=Decimal("1.00"),
    )
    one_time_visit: bool = Field(
        default=False,
        description=(
            "When True, station_name_freetext is stored as-is and no "
            "address_book entry is created. Ignored if station_address_book_id is set."
        ),
    )
    lines: list[FuelLineIn] | None = Field(
        default=None,
        description=(
            "Two or three fuels pumped at this stop, in pump order. The fill-up's "
            "volume, price and total are worked out from them."
        ),
    )

    @field_validator("fuel_type_used")
    @classmethod
    def _check_fuel_type_used_create(cls, v: str | None) -> str | None:
        return _validate_fuel_type_enum(v)

    @field_validator("charge_level")
    @classmethod
    def _check_charge_level_create(cls, v: str | None) -> str | None:
        return _validate_charge_level(v)

    @field_validator("charge_location")
    @classmethod
    def _check_charge_location_create(cls, v: str | None) -> str | None:
        return _validate_charge_location(v)

    @field_validator("price_basis")
    @classmethod
    def _check_price_basis_create(cls, v: str | None) -> str | None:
        return _validate_price_basis(v)

    @field_validator("octane")
    @classmethod
    def _check_octane_create(cls, v: int | None) -> int | None:
        return _validate_octane(v)

    @field_validator("octane_scale")
    @classmethod
    def _check_octane_scale_create(cls, v: str | None) -> str | None:
        return _validate_octane_scale(v)

    @field_validator("tank_ethanol_pct", mode="before")
    @classmethod
    def _no_bool_tank_ethanol_create(cls, v: object) -> object:
        return _reject_bool(v)

    @field_validator("tank_ethanol_pct")
    @classmethod
    def _check_tank_ethanol_create(cls, v: int | None) -> int | None:
        return _validate_tank_ethanol_pct(v)

    @field_validator("diesel_grade")
    @classmethod
    def _check_diesel_grade_create(cls, v: str | None) -> str | None:
        return _validate_diesel_grade(v)

    @field_validator("fuel_grade")
    @classmethod
    def _check_fuel_grade_create(cls, v: str | None) -> str | None:
        return _validate_fuel_grade(v)

    @field_validator("payment_method")
    @classmethod
    def _check_payment_method_create(cls, v: str | None) -> str | None:
        return _validate_payment_method(v)

    @field_validator("trip_type")
    @classmethod
    def _check_trip_type_create(cls, v: str | None) -> str | None:
        return _validate_trip_type(v)

    @field_validator("tank_quantity")
    @classmethod
    def validate_tank_data_complete(cls, v: int | None, info: ValidationInfo) -> int | None:
        """Ensure both tank_size_kg and tank_quantity are provided together."""
        tank_size = info.data.get("tank_size_kg")
        has_size = tank_size is not None
        has_qty = v is not None

        if has_size != has_qty:
            raise ValueError("Give both the tank size and the number of tanks, or neither")

        return v

    @model_validator(mode="after")
    def _no_scale_without_an_octane(self) -> FuelRecordCreate:
        """A scale only means something next to the number it qualifies."""
        if self.octane is None:
            self.octane_scale = None
        return self

    @model_validator(mode="after")
    def _require_odometer_and_fuel_amount(self) -> FuelRecordCreate:
        """Reject fill-ups with no odometer or no fuel-amount data.

        Surfaced by issue #69: rc1 accepted records with neither odometer
        nor any fuel-amount field. The form's "you need to fill these in"
        rule lived only in frontend code, so any non-browser client
        (curl, mobile app, importer) could write empty records.

        Rule:
          - A full tank needs a reading: ``odometer_km``, or ``engine_hours``
            for a vehicle tracked by hours (the fuel form hides Mileage for
            one, so every save it made was a 422). EXCEPT on a propane tank
            refill (see ``is_tank_refill`` below). A partial can go without
            one (#337): economy counts it toward the next full tank by date,
            and a CSV of receipts often has no odometer for a top-up.
          - At least one of ``liters``, ``propane_liters``, ``kwh``, or
            the propane ``tank_size_kg`` + ``tank_quantity`` pair is
            required, EXCEPT when ``missed_fillup=True``; that's the
            explicit "I noticed the odometer but I don't have the
            fuel amount" escape hatch.

        The propane exemption: the propane tab writes bottled-tank refills
        for RVs and trailers into this same table, and there is no odometer
        reading to give for one. A travel trailer has no odometer at all,
        and a motorhome's says nothing about the bottle that was filled, so
        the form posts ``odometer_km`` unset by design and the blanket
        requirement 422'd every record it could produce. Such a record
        yields no distance figure either (economy math needs ``liters``).
        Propane alongside ``liters`` or ``kwh`` is a propane-powered
        vehicle's fill-up, not a tank refill, and still needs the reading.
        """
        check_reading_and_amount(
            odometer_km=self.odometer_km,
            engine_hours=self.engine_hours,
            # Lines are the amount, so a full tank with them still needs a reading.
            liters=sum(line.liters for line in self.lines) if self.lines else self.liters,
            propane_liters=self.propane_liters,
            kwh=self.kwh,
            tank_size_kg=self.tank_size_kg,
            tank_quantity=self.tank_quantity,
            missed_fillup=self.missed_fillup,
            is_full_tank=self.is_full_tank,
        )
        return self

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "vin": "ML32A5HJ9KH009478",
                    "date": "2025-01-15",
                    "odometer_km": 72420.33,
                    "liters": 39.747,
                    "cost": 35.70,
                    "price_per_unit": 0.898,
                    "price_basis": "per_volume",
                    "is_full_tank": True,
                    "missed_fillup": False,
                }
            ]
        }
    }


class FuelRecordUpdate(BaseModel):
    """Schema for updating an existing fuel record (metric canonical)."""

    date: date_type | None = Field(default=None, description="Fill-up date")
    filled_at: datetime | None = Field(default=None, description="Optional fill-up timestamp")
    odometer_km: Decimal | None = Field(
        default=None, description="Odometer reading in kilometers", ge=0, le=99999999.99
    )
    engine_hours: Annotated[Decimal | None, AfterValidator(to_stored_tenth)] = Field(
        default=None,
        description="Engine-hours reading at this fill-up (hour-metered vehicles)",
        ge=0,
        le=9999999.9,
    )
    liters: Decimal | None = Field(
        default=None, description="Fuel amount in liters", ge=0, le=9999.999, decimal_places=3
    )
    propane_liters: Decimal | None = Field(
        default=None,
        description="Propane amount in liters",
        ge=0,
        le=9999.999,
        decimal_places=3,
    )
    tank_size_kg: Decimal | None = Field(
        default=None, description="Propane tank size in kilograms", ge=0, le=Decimal("9999.999")
    )
    tank_quantity: int | None = Field(default=None, description="Number of propane tanks", ge=1)
    kwh: Decimal | None = Field(
        default=None,
        description="Energy amount in kilowatt-hours",
        ge=0,
        le=99999.999,
        decimal_places=3,
    )
    soc_start_pct: Decimal | None = Field(default=None, ge=0, le=100)
    soc_end_pct: Decimal | None = Field(default=None, ge=0, le=100)
    charge_level: str | None = Field(default=None, max_length=10)
    charge_location: str | None = Field(default=None, max_length=20)
    battery_soh_pct: Decimal | None = Field(default=None, ge=0, le=100)
    cost: OptionalMoney = Field(default=None, description="Total cost, net of any rebate")
    rebate: OptionalMoney = Field(
        default=None, description="Rebate/discount/points redeemed; already deducted from cost"
    )
    price_per_unit: OptionalUnitPrice = Field(
        default=None, description="Price per unit (see price_basis for denominator)"
    )
    price_basis: str | None = Field(default=None, max_length=12)
    fuel_type_used: str | None = Field(
        default=None,
        description="Actual fuel dispensed (canonical enum)",
        max_length=20,
    )
    # #164: same shape as on FuelRecordBase; validators wired below.
    octane: int | None = Field(
        default=None, description="Octane rating for gasoline/E85 fill-ups (AKI or RON)"
    )
    octane_scale: str | None = Field(
        default=None,
        description="The scale `octane` was read on: 'RON' or 'AKI'; null when unknown",
        max_length=3,
    )
    # Nullable, so an explicit null clears it like the octane.
    tank_ethanol_pct: int | None = Field(
        default=None,
        description="The tank's ethanol share AFTER this fill-up, 0 to 100; accepted on any vehicle",
    )
    diesel_grade: str | None = Field(
        default=None,
        description="Diesel grade: 'onroad' (clear) or 'offroad' (dyed/farm)",
        max_length=10,
    )
    fuel_grade: str | None = Field(
        default=None,
        description="EN 16942 pump label of the fuel dispensed (E5, E10, E85, B7, B10, XTL, LPG, CNG…)",
        max_length=10,
    )
    is_full_tank: bool | None = Field(default=None, description="Full tank fill-up")
    missed_fillup: bool | None = Field(default=None, description="Skipped recording a fill-up")
    is_hauling: bool | None = Field(
        default=None, description="Vehicle was towing/hauling during this fuel cycle"
    )
    notes: str | None = Field(default=None, description="Additional notes")
    def_fill_level: Decimal | None = Field(
        default=None,
        description="DEF tank level (0.00=empty, 1.00=full); auto-creates a DEF observation",
        ge=Decimal("0.00"),
        le=Decimal("1.00"),
    )

    # Issue #69: extended fuel tracking
    station_address_book_id: int | None = Field(default=None, ge=1)
    station_name_freetext: str | None = Field(default=None, max_length=150)
    one_time_visit: bool | None = Field(
        default=None,
        description=(
            "Form-only flag, same meaning as on create: when True the typed "
            "station stays freetext instead of being promoted to the address book."
        ),
    )
    driver_user_id: int | None = Field(default=None, ge=1)
    driver_name_freetext: str | None = Field(default=None, max_length=100)
    payment_method: str | None = Field(default=None, max_length=20)
    trip_type: str | None = Field(default=None, max_length=20)
    outside_temp_c: Decimal | None = Field(default=None, ge=Decimal("-60.0"), le=Decimal("70.0"))
    obc_l_per_100km: Decimal | None = Field(default=None, ge=0, le=Decimal("999.9999"))
    obc_avg_speed_kmh: Decimal | None = Field(default=None, ge=0, le=9999.9)
    obc_trip_duration_s: int | None = Field(default=None, ge=0, le=OBC_TRIP_DURATION_MAX_S)
    lines: list[FuelLineIn] | None = Field(
        default=None,
        description=(
            "Replace the fuels: a different list replaces them, the same list or none "
            "keeps them, [] or null turns the fill-up back into a single fuel."
        ),
    )

    # NOT NULL columns: omitted keeps the stored value, null is a 422.
    _no_null = reject_null("date", "is_full_tank", "is_hauling", "missed_fillup")

    @field_validator("obc_trip_duration_s", mode="before")
    @classmethod
    def _parse_obc_trip_duration_update(cls, v: object) -> int | None:
        return _parse_obc_trip_duration(v)

    @field_validator("charge_level")
    @classmethod
    def _check_charge_level_update(cls, v: str | None) -> str | None:
        return _validate_charge_level(v)

    @field_validator("charge_location")
    @classmethod
    def _check_charge_location_update(cls, v: str | None) -> str | None:
        return _validate_charge_location(v)

    @field_validator("price_basis")
    @classmethod
    def _check_price_basis(cls, v: str | None) -> str | None:
        return _validate_price_basis(v)

    @field_validator("fuel_type_used")
    @classmethod
    def _check_fuel_type_used(cls, v: str | None) -> str | None:
        return _validate_fuel_type_enum(v)

    @field_validator("octane")
    @classmethod
    def _check_octane_update(cls, v: int | None) -> int | None:
        return _validate_octane(v)

    @field_validator("octane_scale")
    @classmethod
    def _check_octane_scale_update(cls, v: str | None) -> str | None:
        return _validate_octane_scale(v)

    @field_validator("tank_ethanol_pct", mode="before")
    @classmethod
    def _no_bool_tank_ethanol_update(cls, v: object) -> object:
        return _reject_bool(v)

    @field_validator("tank_ethanol_pct")
    @classmethod
    def _check_tank_ethanol_update(cls, v: int | None) -> int | None:
        return _validate_tank_ethanol_pct(v)

    @field_validator("diesel_grade")
    @classmethod
    def _check_diesel_grade_update(cls, v: str | None) -> str | None:
        return _validate_diesel_grade(v)

    @field_validator("fuel_grade")
    @classmethod
    def _check_fuel_grade_update(cls, v: str | None) -> str | None:
        return _validate_fuel_grade(v)

    @field_validator("payment_method")
    @classmethod
    def _check_payment_method(cls, v: str | None) -> str | None:
        return _validate_payment_method(v)

    @field_validator("trip_type")
    @classmethod
    def _check_trip_type(cls, v: str | None) -> str | None:
        return _validate_trip_type(v)

    @field_validator("tank_quantity")
    @classmethod
    def validate_tank_data_complete(cls, v: int | None, info: ValidationInfo) -> int | None:
        """Ensure both tank_size_kg and tank_quantity are provided together."""
        tank_size = info.data.get("tank_size_kg")
        has_size = tank_size is not None
        has_qty = v is not None

        if has_size != has_qty:
            raise ValueError("Give both the tank size and the number of tanks, or neither")

        return v

    @model_validator(mode="after")
    def _clearing_the_octane_clears_its_scale(self) -> FuelRecordUpdate:
        """An explicit ``octane: null`` takes its scale with it; an update
        that leaves the octane alone leaves the stored pair alone."""
        if "octane" in self.model_fields_set and self.octane is None:
            self.octane_scale = None
        return self

    model_config = {"json_schema_extra": {"examples": [{"cost": 38.50, "notes": "Premium fuel"}]}}


class FuelRecordResponse(FuelRecordBase):
    """Schema for fuel record response (metric canonical)."""

    # Numbers without the input bounds, so a stored value past today's rules
    # still reads instead of 500ing (test_response_contract).
    odometer_km: Decimal | None = Field(default=None, description="Odometer reading in kilometers")
    engine_hours: Decimal | None = Field(
        default=None,
        description=(
            "Engine-hours reading at this fill-up (hour-metered vehicles). "
            "Dimensionless, no unit conversion. Auto-syncs to hours history."
        ),
    )
    liters: Decimal | None = Field(default=None, description="Fuel amount in liters")
    propane_liters: Decimal | None = Field(default=None, description="Propane amount in liters")
    tank_size_kg: Decimal | None = Field(default=None, description="Propane tank size in kilograms")
    tank_quantity: int | None = Field(default=None, description="Number of propane tanks")
    kwh: Decimal | None = Field(default=None, description="Energy amount in kilowatt-hours")
    soc_start_pct: Decimal | None = Field(
        default=None, description="Battery SOC at session start (%)"
    )
    soc_end_pct: Decimal | None = Field(default=None, description="Battery SOC at session end (%)")
    battery_soh_pct: Decimal | None = Field(
        default=None, description="Optional battery state-of-health (%)"
    )
    cost: Decimal | None = Field(default=None, description="Total cost, net of any rebate")
    rebate: Decimal | None = Field(
        default=None, description="Rebate/discount/points redeemed; already deducted from cost"
    )
    price_per_unit: Decimal | None = Field(
        default=None,
        description=(
            "Price per unit; denominator depends on price_basis "
            "(per_volume=per liter, per_weight=per kg, per_kwh=per kWh, per_tank=per tank)"
        ),
    )
    station_address_book_id: int | None = Field(
        default=None,
        description=(
            "FK to a gas station address_book entry "
            "(poi_category 'gas_station' or category 'Gas Station')"
        ),
    )
    driver_user_id: int | None = Field(
        default=None, description="FK to users.id when driver is a known household user"
    )
    outside_temp_c: Decimal | None = Field(
        default=None, description="Outside temperature in Celsius (canonical)"
    )
    obc_l_per_100km: Decimal | None = Field(
        default=None, description="OBC reported fuel consumption (L/100 km)"
    )
    obc_avg_speed_kmh: Decimal | None = Field(
        default=None, description="OBC reported average speed (km/h)"
    )
    obc_trip_duration_s: int | None = Field(
        default=None, description="OBC reported trip duration in seconds"
    )
    # Text without the input rules, so a stored string past today's limits
    # still reads instead of 500ing (test_response_contract).
    charge_level: str | None = Field(default=None, description="Charger level: L1 / L2 / DCFC")
    charge_location: str | None = Field(default=None, description="Charge location: home / public")
    price_basis: str | None = Field(
        default=None, description="Price denominator: per_volume / per_weight / per_tank / per_kwh"
    )
    fuel_type_used: str | None = Field(
        default=None,
        description=(
            "Actual fuel dispensed for this fill-up (canonical enum). Only "
            "surfaced in UI when the vehicle has a secondary fuel capability."
        ),
    )
    octane_scale: str | None = Field(
        default=None,
        description="The scale `octane` was read on: 'RON' or 'AKI'; null when unknown",
    )
    diesel_grade: str | None = Field(
        default=None, description="Diesel grade: 'onroad' (clear) or 'offroad' (dyed/farm)"
    )
    fuel_grade: str | None = Field(
        default=None,
        description="EN 16942 pump label of the fuel dispensed (E5, E10, E85, B7, B10, XTL, LPG, CNG…)",
    )
    station_name_freetext: str | None = Field(
        default=None,
        description="Freetext station name (one-time visit, no address-book entry created)",
    )
    driver_name_freetext: str | None = Field(
        default=None, description="Freetext driver name (non-account household member)"
    )
    payment_method: str | None = Field(
        default=None, description=f"Payment method, one of {PAYMENT_METHOD_VALUES}"
    )
    trip_type: str | None = Field(
        default=None, description=f"Trip type for this fuel cycle, one of {TRIP_TYPE_VALUES}"
    )
    id: int
    vin: str
    created_at: datetime
    l_per_100km: Decimal | None = Field(
        default=None, description="Calculated fuel economy (L/100 km)"
    )
    l_per_hr: Decimal | None = Field(
        default=None,
        description=(
            "Calculated fuel rate (L/hr) over the full-tank interval's engine-hours "
            "delta; null for pure-distance vehicles or un-anchorable records"
        ),
    )
    station_name: str | None = Field(
        default=None,
        description=(
            "Resolved station name for display: the linked address-book entry's "
            "business_name, else station_name_freetext. Read-only; write via "
            "station_address_book_id / station_name_freetext (issue #108)."
        ),
    )
    attachment_count: int = Field(
        default=0, description="How many receipts or other files are attached to this fill-up"
    )
    lines: list[FuelLineOut] = Field(
        description="The fill-up's fuels in pump order; empty for a single fuel"
    )

    model_config = {
        "from_attributes": True,
        "json_schema_extra": {
            "examples": [
                {
                    "id": 1,
                    "vin": "ML32A5HJ9KH009478",
                    "date": "2025-01-15",
                    "odometer_km": 72420.33,
                    "liters": "39.747",
                    "cost": "35.70",
                    "price_per_unit": "0.898",
                    "price_basis": "per_volume",
                    "is_full_tank": True,
                    "missed_fillup": False,
                    "is_hauling": False,
                    "notes": None,
                    "created_at": "2025-01-15T14:30:00",
                    "l_per_100km": "7.24",
                    "lines": [],
                }
            ]
        },
    }


class FuelRecordListResponse(BaseModel):
    """Schema for fuel record list response."""

    records: list[FuelRecordResponse]
    total: int
    average_l_per_100km: Decimal | None = Field(
        default=None, description="Average fuel consumption (L/100 km) across all records"
    )
    average_l_per_hr: Decimal | None = Field(
        default=None,
        description="Average fuel rate (L/hr) across all records; null for pure-distance",
    )
    average_cost_per_hr: Decimal | None = Field(
        default=None,
        description="Average fuel cost per engine-hour across all records; null for pure-distance",
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "records": [
                        {
                            "id": 1,
                            "vin": "ML32A5HJ9KH009478",
                            "date": "2025-01-15",
                            "odometer_km": 72420.33,
                            "liters": "39.747",
                            "cost": "35.70",
                            "is_full_tank": True,
                            "l_per_100km": "7.24",
                            "created_at": "2025-01-15T14:30:00",
                        }
                    ],
                    "total": 1,
                    "average_l_per_100km": "7.24",
                }
            ]
        }
    }


class ObcSuggestionResponse(BaseModel):
    """OBC auto-suggest payload, returned for `GET /api/vehicles/{vin}/fuel/obc-suggestion`."""

    session_id: int = Field(..., description="DriveSession.id used for the suggestion")
    ended_at: datetime = Field(..., description="When the matched DriveSession ended")
    distance_km: Decimal | None = Field(
        default=None, description="Distance covered during the session"
    )
    obc_l_per_100km: Decimal | None = Field(
        default=None, description="Suggested consumption (L/100 km)"
    )
    obc_avg_speed_kmh: Decimal | None = Field(
        default=None, description="Suggested average speed (km/h)"
    )
    obc_trip_duration_s: int | None = Field(
        default=None, description="Suggested trip duration (seconds)"
    )


class TankEthanolReading(BaseModel):
    """The tank's ethanol share LiveLink read after a fill-up (OBD PID 0x52).

    Only ever offered: nothing is saved until the user takes it.
    """

    ethanol_pct: int = Field(
        description="Median of up to five readings past the re-learn, whole percent, half up"
    )
    first_read_at: datetime = Field(description="The first reading used, naive UTC")
    minutes_after_fill: int | None = Field(
        description="Whole minutes from the fill-up to first_read_at; null for a fill with no time"
    )
    reading_count: int = Field(description="How many readings the median took, 1 to 5")
    param_key: str = Field(description="Telemetry key of the first reading used")
    same_day_as_fill: bool = Field(
        description="Whether first_read_at falls on the fill-up's date, household time"
    )


class TankEthanolSuggestionResponse(BaseModel):
    """`GET /api/vehicles/{vin}/fuel/tank-ethanol-suggestion`: null when there's nothing to offer."""

    suggestion: TankEthanolReading | None


class TankEthanolSuggestionItem(BaseModel):
    """One stored fill-up's suggestion in the batch answer."""

    record_id: int
    suggestion: TankEthanolReading


class TankEthanolSuggestionBatchResponse(BaseModel):
    """`GET /api/vehicles/{vin}/fuel/tank-ethanol-suggestions`.

    Only the fill-ups that have a suggestion, by id; the rest are left out.
    """

    suggestions: list[TankEthanolSuggestionItem]


class FuelReceiptDraft(BaseModel):
    """Draft fuel fields extracted from a receipt (never persisted automatically)."""

    date: str | None = None
    odometer_km: float | None = None
    liters: float | None = None
    kwh: float | None = None
    cost: float | None = None
    price_per_unit: float | None = None
    price_basis: str | None = Field(
        default=None,
        description=(
            "What price_per_unit is per: per_kwh on a charge receipt (kWh, no litres), "
            "else per_volume"
        ),
    )
    fuel_type_used: str | None = None
    octane: int | None = None
    notes: str | None = None
    station_name: str | None = None


class FuelReceiptParseResponse(BaseModel):
    """Response for opt-in LLM receipt parse (a draft only)."""

    draft: FuelReceiptDraft
    source: str = "llm"
    attachable: bool = Field(
        default=False,
        description="Whether the file sent would pass the attachment upload's checks, so the form only offers what it takes",
    )

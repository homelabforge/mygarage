"""Unit tests for FuelRecordCreate's cross-field validators.

Phase 2.1 of v2.27.0-rc2 fixes:

  rc1 accepted fuel records with no odometer reading and no fuel-amount
  data. The "required" rule lived only in the frontend form, so any
  non-browser client (curl, mobile app, the importer) could write
  empty records. The new model_validator on FuelRecordCreate enforces
  the rule at the schema level.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.schemas.fuel import (
    FILL_UP_NEEDS_AMOUNT,
    FILL_UP_NEEDS_READING,
    OBC_DURATION_FORMAT,
    FuelRecordCreate,
    FuelRecordUpdate,
    _validate_tank_ethanol_pct,
)

VIN = "1HGBH41JXMN109186"
TODAY = date(2026, 5, 5)


def _base_kwargs() -> dict[str, object]:
    return {"vin": VIN, "date": TODAY}


def test_create_with_odometer_and_liters_succeeds():
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "liters": 40.0}
    )
    assert record.liters == 40.0


def test_create_with_odometer_and_kwh_succeeds():
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "kwh": 55.5}
    )
    assert record.kwh == 55.5


def test_create_with_odometer_and_propane_succeeds():
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "propane_liters": 20.0}
    )
    assert record.propane_liters == 20.0


def test_create_with_odometer_and_propane_tank_pair_succeeds():
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "tank_size_kg": 18.0, "tank_quantity": 2}
    )
    assert record.tank_size_kg == 18.0


def test_propane_tank_refill_without_odometer_succeeds():
    """A bottled/tank propane refill has no odometer to record.

    The propane tab writes to fuel_records but tracks tank refills for
    RVs and trailers (PropaneRecordForm posts ``odometer_km: undefined``
    deliberately, because a travel trailer has no odometer at all and a
    motorhome's reading is meaningless for a grill bottle). Requiring one
    422'd every propane record the UI could produce.
    """
    record = FuelRecordCreate.model_validate({**_base_kwargs(), "propane_liters": 8.5})
    assert record.propane_liters == 8.5
    assert record.odometer_km is None


def test_propane_tank_pair_without_odometer_succeeds():
    """The tank-size form of the same refill (service derives the liters)."""
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "tank_size_kg": 14.97, "tank_quantity": 1}
    )
    assert record.tank_quantity == 1
    assert record.odometer_km is None


def test_propane_with_liters_still_requires_odometer():
    """Propane alongside liquid fuel is a vehicle fill-up, not a tank refill."""
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "propane_liters": 8.5, "liters": 40.0})
    assert FILL_UP_NEEDS_READING in str(excinfo.value)


def test_propane_with_missed_fillup_still_requires_odometer():
    """missed_fillup means "I have the odometer but not the amount"."""
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate(
            {**_base_kwargs(), "propane_liters": 8.5, "missed_fillup": True}
        )
    assert FILL_UP_NEEDS_READING in str(excinfo.value)


def test_kwh_without_odometer_fails():
    """The propane exemption must not leak to charge sessions."""
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "kwh": 55.5})
    assert FILL_UP_NEEDS_READING in str(excinfo.value)


def test_create_without_odometer_fails():
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "liters": 40.0})
    assert FILL_UP_NEEDS_READING in str(excinfo.value)


def test_hours_only_fill_up_without_odometer_succeeds():
    """A vehicle tracked by engine hours (a boat, a tractor) has no odometer to
    give: the fuel form hides Mileage for it, so its hours reading stands in."""
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "engine_hours": 120.5, "liters": 40.0}
    )
    assert record.odometer_km is None
    assert record.engine_hours == 120.5


def test_hours_only_missed_fillup_succeeds():
    """The missed-fill-up escape hatch works on the hours reading too."""
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "engine_hours": 120.5, "missed_fillup": True}
    )
    assert record.missed_fillup is True


def test_create_without_any_fuel_amount_fails():
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "odometer_km": 12345.6})
    assert FILL_UP_NEEDS_AMOUNT in str(excinfo.value)


def test_create_with_only_tank_size_no_quantity_fails():
    """tank_size_kg without tank_quantity is also "no fuel amount"."""
    with pytest.raises(ValidationError):
        FuelRecordCreate.model_validate(
            {**_base_kwargs(), "odometer_km": 12345.6, "tank_size_kg": 18.0}
        )


def test_missed_fillup_only_needs_odometer():
    """The explicit escape hatch for partial historical entries."""
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "missed_fillup": True}
    )
    assert record.missed_fillup is True
    assert record.liters is None


def test_missed_fillup_still_requires_odometer():
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "missed_fillup": True})
    assert FILL_UP_NEEDS_READING in str(excinfo.value)


def test_partial_fill_up_without_reading_succeeds():
    """#337: only a full tank needs a reading. A partial's fuel counts toward
    the next full tank by date."""
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "liters": 26.23, "is_full_tank": False}
    )
    assert record.odometer_km is None
    assert record.engine_hours is None


def test_missed_partial_needs_only_a_date():
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "is_full_tank": False, "missed_fillup": True}
    )
    assert record.missed_fillup is True


def test_partial_without_reading_still_needs_an_amount():
    with pytest.raises(ValidationError) as excinfo:
        FuelRecordCreate.model_validate({**_base_kwargs(), "is_full_tank": False})
    assert FILL_UP_NEEDS_AMOUNT in str(excinfo.value)


# ---------------------------------------------------------------------------
# obc_trip_duration_s — accept seconds OR HH:MM[:SS] (Phase 2.2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        (120, 120),
        (0, 0),
        ("120", 120),
        ("02:15", 2 * 3600 + 15 * 60),  # 8100
        ("00:45", 45 * 60),  # 2700
        ("1:05", 1 * 3600 + 5 * 60),  # 3900
        ("02:15:30", 2 * 3600 + 15 * 60 + 30),  # 8130
        ("", None),
        (None, None),
    ],
)
def test_obc_trip_duration_accepts_int_and_hhmm(raw, expected):
    record = FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "liters": 40.0, "obc_trip_duration_s": raw}
    )
    assert record.obc_trip_duration_s == expected


@pytest.mark.parametrize(
    "raw",
    [
        "bad",
        "02:60",  # minute component >= 60
        "02:15:60",  # second component >= 60
        "02:15:30:01",  # too many parts
        "::",
    ],
)
def test_obc_trip_duration_rejects_malformed(raw):
    with pytest.raises(ValidationError):
        FuelRecordCreate.model_validate(
            {**_base_kwargs(), "odometer_km": 12345.6, "liters": 40.0, "obc_trip_duration_s": raw}
        )


@pytest.mark.parametrize(
    "raw,expected",
    [
        (120, 120),
        ("120", 120),
        ("02:15", 2 * 3600 + 15 * 60),
        ("02:15:30", 2 * 3600 + 15 * 60 + 30),
        ("", None),
        (None, None),
    ],
)
def test_obc_trip_duration_update_accepts_int_and_hhmm(raw, expected):
    """The edit form sends the same raw text as create, so update parses it the same way."""
    assert FuelRecordUpdate(obc_trip_duration_s=raw).obc_trip_duration_s == expected


@pytest.mark.parametrize("raw", ["\u00b2", "1\u00b2:30", "02:3\u00b9"])
def test_a_digit_int_cant_read_is_refused_in_plain_words(raw):
    """A superscript passes isdigit() but not int(), whose own "invalid literal for
    int()" would reach the form's banner as is."""
    with pytest.raises(ValidationError) as raised:
        FuelRecordUpdate(obc_trip_duration_s=raw)
    assert [e["msg"] for e in raised.value.errors()] == [f"Value error, {OBC_DURATION_FORMAT}"]


@pytest.mark.parametrize("raw", ["bad", "02:60", "02:15:30:01"])
def test_obc_trip_duration_update_rejects_malformed(raw):
    with pytest.raises(ValidationError):
        FuelRecordUpdate(obc_trip_duration_s=raw)


# ---------------------------------------------------------------------------
# Vocabularies the response doesn't share
# ---------------------------------------------------------------------------


def _create(**fields: object) -> FuelRecordCreate:
    return FuelRecordCreate.model_validate(
        {**_base_kwargs(), "odometer_km": 12345.6, "kwh": 40.0, **fields}
    )


@pytest.mark.parametrize("build", [_create, FuelRecordUpdate])
@pytest.mark.parametrize(
    "field,value",
    [("charge_level", "Level 2"), ("charge_location", "work"), ("price_basis", "per_gal")],
)
def test_input_refuses_a_word_outside_the_vocabulary(build, field, value):
    """A guard: true today. These left the shared base so a stored one can't 500
    a read, which means the inputs carry them on their own.

    Mutants: delete the base's three validators without adding them to the
    create, or have the update's three return the value unchecked.
    """
    with pytest.raises(ValidationError, match=field):
        build(**{field: value})


# ---------------------------------------------------------------------------
# Tank ethanol %: the shared guard the imports call directly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [True, False])
def test_tank_ethanol_guard_refuses_true_and_false(raw: bool) -> None:
    """The JSON import's coerce reads true as 1, so the guard can't lean on the before-validator."""
    with pytest.raises(ValueError, match="not true or false"):
        _validate_tank_ethanol_pct(raw)


@pytest.mark.parametrize("raw", [42.5, float("inf"), float("nan"), "42"])
def test_tank_ethanol_guard_refuses_what_isnt_a_whole_number(raw: object) -> None:
    with pytest.raises(ValueError, match="whole number"):
        _validate_tank_ethanol_pct(raw)


def test_tank_ethanol_guard_reads_a_whole_float_as_its_int() -> None:
    """42.0 lands as 42, as it does through the API."""
    result = _validate_tank_ethanol_pct(42.0)
    assert result == 42 and type(result) is int


@pytest.mark.parametrize("raw", [0, 42, 100, None])
def test_tank_ethanol_guard_passes_the_range_and_none(raw: int | None) -> None:
    assert _validate_tank_ethanol_pct(raw) == raw


@pytest.mark.parametrize("raw", [-1, 101, 101.0])
def test_tank_ethanol_guard_refuses_past_the_range(raw: float) -> None:
    with pytest.raises(ValueError, match="between 0 and 100"):
        _validate_tank_ethanol_pct(raw)

"""Issue #337: a fill-up with no odometer still counts toward its tank.

The tank-to-tank method only needs odometers on the full tanks. A partial (or
even a full) fill-up with no reading goes into the tank it was bought in,
placed by date, instead of dropping out of the figure. These pin the placement
rule in `economy_sequence`, the missed-fill-up rule, and which fill-ups aren't
liquid fuel at all (bottle refills, charging sessions).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.models.fuel import FuelRecord
from app.services.fuel_service import (
    economy_periods,
    economy_sequence,
    is_non_liquid_fill,
)

pytestmark = pytest.mark.unit


def _fr(
    id: int,
    day: date,
    odo: str | None,
    liters: str | None,
    *,
    full: bool,
    **fields: Any,
) -> FuelRecord:
    """A fill-up. Ids are only there to tell records apart in the asserts."""
    return FuelRecord(
        id=id,
        vin="READINGLESS000337",
        date=day,
        odometer_km=Decimal(odo) if odo is not None else None,
        liters=Decimal(liters) if liters is not None else None,
        is_full_tank=full,
        **fields,
    )


def _figures(records: list[FuelRecord]) -> list[Decimal]:
    return [period.l_per_100km for period in economy_periods(records)]


def _reporter_case() -> tuple[FuelRecord, FuelRecord, FuelRecord]:
    e1 = _fr(1, date(2026, 1, 1), "10000", "40", full=True)
    partial = _fr(2, date(2026, 1, 10), None, "26.23", full=False)
    e2 = _fr(3, date(2026, 1, 20), "10739", "31.81", full=True)
    return e1, partial, e2


def test_reporter_case_counts_the_partial_with_no_odometer() -> None:
    """The issue's numbers: 58.04 L over 739 km, not the last fill's 31.81 L."""
    e1, partial, e2 = _reporter_case()

    periods = economy_periods([e2, partial, e1])  # any order in

    assert [(p.record.id, p.liters, p.l_per_100km) for p in periods] == [
        (3, Decimal("58.04"), Decimal("7.8539"))
    ]


def test_an_off_axis_full_tank_folds_as_fuel() -> None:
    """Full at E1, N and E2: everything after E1 up to E2 burned over E1..E2."""
    records = [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 1, 10), None, "20", full=True),
        _fr(3, date(2026, 1, 20), "10739", "30", full=True),
    ]

    assert _figures(records) == [Decimal("6.7659")]


def _same_day(
    n_id: int,
    n_time: datetime | None = None,
    e2_time: datetime | None = None,
) -> list[FuelRecord]:
    return [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 1, 20), "10739", "31.81", full=True, filled_at=e2_time),
        _fr(n_id, date(2026, 1, 20), None, "10", full=False, filled_at=n_time),
        _fr(4, date(2026, 2, 10), "11400", "40", full=True),
    ]


@pytest.mark.parametrize("n_id", [0, 9], ids=["lower-id", "higher-id"])
def test_same_day_goes_before_the_full_tank(n_id: int) -> None:
    """No times on the day: the fill-up goes before the full tank, whatever
    the ids say (an export/import renumbers them)."""
    assert _figures(_same_day(n_id)) == [Decimal("5.6576"), Decimal("6.0514")]


def test_same_day_later_time_goes_after_the_full_tank() -> None:
    records = _same_day(
        9,
        n_time=datetime(2026, 1, 20, 18, 0),
        e2_time=datetime(2026, 1, 20, 8, 0),
    )

    assert _figures(records) == [Decimal("4.3045"), Decimal("7.5643")]


def test_same_day_same_time_goes_after_the_full_tank() -> None:
    """A tie on the clock goes after the tank, like a later time."""
    records = _same_day(
        9,
        n_time=datetime(2026, 1, 20, 8, 0),
        e2_time=datetime(2026, 1, 20, 8, 0),
    )

    assert _figures(records) == [Decimal("4.3045"), Decimal("7.5643")]


def test_a_stale_filled_at_follows_the_date() -> None:
    """A PUT of the date alone leaves filled_at on the old day. The date is
    what the user sees, so it wins and the time only orders the day."""
    records = _same_day(
        9,
        n_time=datetime(2026, 1, 19, 18, 0),
        e2_time=datetime(2026, 1, 20, 8, 0),
    )

    assert _figures(records) == [Decimal("4.3045"), Decimal("7.5643")]


def test_an_aware_filled_at_is_compared_as_wall_time() -> None:
    """The API takes an aware time; it must not blow up against a naive one."""
    records = _same_day(
        9,
        n_time=datetime(2026, 1, 20, 8, 0, tzinfo=UTC),
        e2_time=datetime(2026, 1, 20, 18, 0),
    )

    assert _figures(records) == [Decimal("5.6576"), Decimal("6.0514")]


def test_a_fill_up_before_the_first_full_tank_counts_toward_nothing() -> None:
    e1, _, e2 = _reporter_case()
    early = _fr(9, date(2025, 12, 25), None, "50", full=False)

    assert _figures([e1, early, e2]) == [Decimal("4.3045")]


@pytest.mark.parametrize(
    "typo", [date(2033, 3, 1), date(2020, 3, 1)], ids=["future-typo", "past-typo"]
)
def test_a_typo_dated_tank_does_not_capture_later_fill_ups(typo: date) -> None:
    """One full tank with a wrong date drops out of the date anchors instead of
    pulling every fill-up up to (or back to) its date into its own tank."""
    e1 = _fr(1, date(2026, 1, 1), "10000", "40", full=True)
    e2 = _fr(2, date(2026, 2, 1), "10500", "40", full=True)
    e3 = _fr(3, typo, "11000", "40", full=True)
    e4 = _fr(4, date(2026, 4, 1), "11500", "40", full=True)
    e5 = _fr(5, date(2026, 5, 1), "12000", "40", full=True)
    a = _fr(11, date(2026, 1, 15), None, "5", full=False)
    b = _fr(12, date(2026, 3, 15), None, "5", full=False)
    c = _fr(13, date(2026, 4, 15), None, "5", full=False)
    d = _fr(14, date(2026, 6, 1), None, "5", full=False)

    walk = economy_sequence([d, c, b, a, e5, e4, e3, e2, e1], "odometer_km")

    assert [r.id for r in walk] == [1, 11, 2, 3, 12, 4, 13, 5]


def _two_on_one_day(n: FuelRecord) -> list[FuelRecord]:
    # Six tanks, so a bisect on the unsorted same-day keys lands on the untimed
    # one and goes wrong. With four it gets lucky.
    return [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 1, 20), "10700", "30", full=True),
        _fr(3, date(2026, 1, 20), "11300", "40", full=True, filled_at=datetime(2026, 1, 20, 18)),
        _fr(4, date(2026, 2, 10), "11900", "40", full=True),
        _fr(5, date(2026, 3, 1), "12500", "40", full=True),
        _fr(6, date(2026, 3, 20), "13100", "40", full=True),
        n,
    ]


def test_two_true_full_tanks_on_one_day_both_anchor() -> None:
    """Only the later one has a time; that's not a typo, both stay anchors."""
    records = _two_on_one_day(_fr(9, date(2026, 1, 10), None, "10", full=False))

    assert _figures(records) == [
        Decimal("5.7143"),
        Decimal("6.6667"),
        Decimal("6.6667"),
        Decimal("6.6667"),
        Decimal("6.6667"),
    ]


def test_a_fill_up_after_a_timed_same_day_tank_goes_after_it() -> None:
    """19:00 is after the 18:00 full tank, though the earlier one that day
    has no time."""
    records = _two_on_one_day(
        _fr(9, date(2026, 1, 20), None, "10", full=False, filled_at=datetime(2026, 1, 20, 19))
    )

    assert _figures(records) == [
        Decimal("4.2857"),
        Decimal("6.6667"),
        Decimal("8.3333"),
        Decimal("6.6667"),
        Decimal("6.6667"),
    ]


def test_fuel_before_the_first_trusted_tank_counts_toward_nothing() -> None:
    """The walk's first full tank has a wrong date, so the first one we can
    trust is the second. Fuel dated before it can't be charged to it."""
    records = [
        _fr(1, date(2033, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 2, 1), "10500", "40", full=True),
        _fr(3, date(2026, 3, 1), "11000", "40", full=True),
        _fr(9, date(2025, 12, 15), None, "30", full=False),
    ]

    assert _figures(records) == [Decimal("8.00"), Decimal("8.00")]


def test_a_partial_at_the_same_reading_and_date_walks_before_the_full_tank() -> None:
    """You can't top up a tank you just filled at the same odometer, and the
    order has to survive an export/import renumbering."""
    records = [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(4, date(2026, 1, 20), "10739", "31.81", full=True),
        _fr(5, date(2026, 1, 20), "10739", "10", full=False),
        _fr(6, date(2026, 2, 10), "11400", "40", full=True),
    ]

    assert _figures(records) == [Decimal("5.6576"), Decimal("6.0514")]


@pytest.mark.parametrize("reading", ["10300", None], ids=["on-axis", "no-reading"])
def test_a_missed_partial_voids_its_tank(reading: str | None) -> None:
    """A fill-up before it went unrecorded, so that tank's fuel is unknown. The
    next full tank still re-anchors."""
    records = [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 1, 10), reading, None, full=False, missed_fillup=True),
        _fr(3, date(2026, 1, 20), "10739", "31.81", full=True),
        _fr(4, date(2026, 2, 10), "11400", "40", full=True),
    ]

    periods = economy_periods(records)

    assert [(p.record.id, p.distance_km, p.l_per_100km) for p in periods] == [
        (4, Decimal("661"), Decimal("6.0514"))
    ]


_NON_LIQUID = {
    "volume-bottle": {"propane_liters": Decimal("20")},
    "weight-bottle": {"tank_size_kg": Decimal("9.072"), "tank_quantity": 1},
    "charging-session": {"kwh": Decimal("12")},
    "charge-with-no-kwh": {"soc_end_pct": Decimal("90"), "cost": Decimal("3")},
    "charge-priced-per-kwh": {"price_basis": "per_kwh", "cost": Decimal("3")},
}


@pytest.mark.parametrize("shape", list(_NON_LIQUID))
@pytest.mark.parametrize("reading", [None, "10300"], ids=["no-reading", "on-axis"])
def test_non_liquid_fills_neither_tag_void_nor_anchor(shape: str, reading: str | None) -> None:
    e1, _, e2 = _reporter_case()
    other = _fr(
        9,
        date(2026, 1, 10),
        reading,
        None,
        full=True,
        is_hauling=True,
        missed_fillup=True,
        **_NON_LIQUID[shape],
    )

    periods = economy_periods([e1, other, e2])

    assert [(p.record.id, p.distance_km, p.towing) for p in periods] == [(3, Decimal("739"), False)]


def test_a_charging_session_does_not_split_the_petrol_tank() -> None:
    """A plug-in hybrid's charge says nothing about the petrol tank. Main read
    it as a full tank: 30 L over the 300 km since the charge, 10.00."""
    records = [
        _fr(1, date(2026, 1, 1), "10000", "40", full=True),
        _fr(2, date(2026, 1, 10), "10200", None, full=True, kwh=Decimal("12")),
        _fr(3, date(2026, 1, 20), "10500", "30", full=True),
    ]

    assert _figures(records) == [Decimal("6.00")]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"propane_liters": Decimal("20")}, True),
        ({"tank_size_kg": Decimal("9.072"), "tank_quantity": 1}, True),
        ({"tank_size_kg": Decimal("0"), "tank_quantity": 1}, True),
        ({"kwh": Decimal("12")}, True),
        ({"kwh": Decimal("0")}, True),
        ({"liters": Decimal("0"), "kwh": Decimal("12")}, True),
        ({"soc_end_pct": Decimal("90")}, True),
        ({"charge_location": "home"}, True),
        ({"fuel_type_used": "electric", "missed_fillup": True}, True),
        ({"liters": Decimal("40")}, False),
        ({"liters": Decimal("40"), "kwh": Decimal("12")}, False),
        ({"liters": Decimal("40"), "fuel_type_used": "electric"}, False),
        ({"missed_fillup": True}, False),
        ({"fuel_type_used": "gasoline", "missed_fillup": True}, False),
        ({"propane_liters": Decimal("0")}, False),
        ({"liters": Decimal("0")}, False),
        ({"price_basis": "per_kwh", "cost": Decimal("3")}, True),
        ({"liters": Decimal("40"), "price_basis": "per_kwh"}, False),
        ({"price_basis": "per_volume", "missed_fillup": True}, False),
    ],
    ids=[
        "volume-bottle",
        "weight-bottle",
        "zero-weight-bottle",
        "kwh-only",
        "zero-kwh",
        "zero-liters-and-kwh",
        "charge-with-no-kwh",
        "charge-location-only",
        "missed-charge",
        "liters",
        "liters-and-kwh",
        "liters-marked-electric",
        "no-amount-missed",
        "missed-petrol",
        "zero-propane",
        "zero-liters",
        "priced-per-kwh",
        "liters-priced-per-kwh",
        "missed-priced-per-volume",
    ],
)
def test_is_non_liquid_fill(fields: dict[str, Any], expected: bool) -> None:
    record = FuelRecord(vin="READINGLESS000337", date=date(2026, 1, 1), **fields)

    assert is_non_liquid_fill(record) is expected

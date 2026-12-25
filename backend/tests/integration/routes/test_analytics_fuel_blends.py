"""`GET /api/analytics/vehicles/{vin}/fuel-blends`: economy by ethanol blend.

The tagging and the band sums are unit tested in
`tests/unit/services/test_fuel_blend.py`. What's tested here is the wiring:
when the section shows, all four bands on the wire, the rounding the API adds
(the mean to 0.1, cost per km left alone), and the read gate.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.fuel import FuelRecord
from app.models.vehicle import Vehicle
from app.schemas.vehicle import NON_MOTORIZED_VEHICLE_TYPES

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

ENDPOINT = "/api/analytics/vehicles/{vin}/fuel-blends"

_DECIMALS = (
    "distance_km",
    "liters",
    "mean_ethanol_pct",
    "l_per_100km",
    "energy_adjusted_l_per_100km",
    "cost_per_km",
)


def _fill(
    vin: str,
    day: int,
    odo: str,
    liters: str,
    *,
    pct: int | None = None,
    cost: str | None = None,
    full: bool = True,
    hauling: bool = False,
) -> FuelRecord:
    """A fill-up on day ``day`` of 2026. ``pct`` is the tank's ethanol after it."""
    return FuelRecord(
        vin=vin,
        date=date(2026, 1, 1) + timedelta(days=day - 1),
        odometer_km=Decimal(odo),
        liters=Decimal(liters),
        cost=Decimal(cost) if cost is not None else None,
        is_full_tank=full,
        is_hauling=hauling,
        tank_ethanol_pct=pct,
    )


async def _seed(db: AsyncSession, *fills: FuelRecord) -> list[FuelRecord]:
    db.add_all(fills)
    await db.commit()
    return list(fills)


async def _blends(client: AsyncClient, headers: dict[str, str], vin: str) -> dict[str, Any]:
    r = await client.get(ENDPOINT.format(vin=vin), headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _read(band: dict[str, Any]) -> dict[str, Any]:
    """A band with its figures as Decimal, so the scale a dialect hands back doesn't matter."""
    return {
        key: Decimal(value) if key in _DECIMALS and value is not None else value
        for key, value in band.items()
    }


def _empty(lo: int, hi: int) -> dict[str, Any]:
    return {
        "min_pct": lo,
        "max_pct": hi,
        "period_count": 0,
        "distance_km": Decimal(0),
        "liters": Decimal(0),
        "mean_ethanol_pct": None,
        "l_per_100km": None,
        "energy_adjusted_l_per_100km": None,
        "priced_period_count": 0,
        "cost_per_km": None,
    }


# --- 1. A flex car with no readings yet ---


def _fuels(primary: str, secondary: str | None) -> Any:
    """A case whose own_vehicle has these two fuel slots."""
    return pytest.param(
        primary,
        secondary,
        marks=pytest.mark.own_vehicle(fuel_type=primary, fuel_type_secondary=secondary),
        id=f"{primary}+{secondary}",
    )


# E85 in either slot makes it flex.
@pytest.mark.parametrize(
    ("fuel_type", "fuel_type_secondary"), [_fuels("e85", None), _fuels("gasoline", "e85")]
)
async def test_a_flex_car_with_no_readings_shows_four_empty_bands_and_its_counts(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
    fuel_type: str,
    fuel_type_secondary: str | None,
) -> None:
    """Two tanks with no reading and a towing one: the empty state's counts."""
    assert (own_vehicle.fuel_type, own_vehicle.fuel_type_secondary) == (
        fuel_type,
        fuel_type_secondary,
    )
    vin = own_vehicle.vin
    await _seed(
        db_session,
        _fill(vin, 1, "10000", "40"),
        _fill(vin, 10, "10500", "40"),
        _fill(vin, 20, "11000", "40"),
        _fill(vin, 30, "11500", "40", hauling=True),
    )

    body = await _blends(client, auth_headers, vin)

    assert (body["show"], body["is_flex"], body["reading_count"]) == (True, True, 0)
    assert [_read(band) for band in body["bands"]] == [
        _empty(0, 15),
        _empty(16, 35),
        _empty(36, 50),
        _empty(51, 100),
    ]
    assert (body["untagged_no_reading"], body["untagged_mixed"], body["excluded"]) == (2, 0, 1)


# --- 2. A petrol car shows once it has a reading ---


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
async def test_a_petrol_car_shows_once_it_has_a_reading(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
) -> None:
    vin = own_vehicle.vin
    first, _ = await _seed(db_session, _fill(vin, 1, "10000", "40"), _fill(vin, 10, "10500", "40"))

    body = await _blends(client, auth_headers, vin)
    assert (body["show"], body["is_flex"], body["reading_count"]) == (False, False, 0)

    # A stored figure past 100 got in around the API; readers don't count it.
    first.tank_ethanol_pct = 101
    await db_session.commit()
    body = await _blends(client, auth_headers, vin)
    assert (body["show"], body["reading_count"]) == (False, 0)

    first.tank_ethanol_pct = 10
    await db_session.commit()
    body = await _blends(client, auth_headers, vin)
    assert (body["show"], body["is_flex"], body["reading_count"]) == (True, False, 1)


# --- 3. The Task 4 hand values, through the API ---


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")
async def test_a_seeded_history_matches_the_hand_values(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
) -> None:
    """Five tanks: E70 and E80 into the top band, E10 into the bottom, one with no
    reading and one mixed.

    Top band: 40 L over 500 km at E70 and 30 L over 400 km at E80, so 70 L over
    900 km is 7.7778, the mean is 5200 / 70 = E74.2857 (74.3 on the wire) and
    the energy figure from the unrounded mean is 5.8216. Priced from the start
    stops, 40 L of 50.00 / 50 L plus 30 L of 48.00 / 40 L is 76.00, so cost per
    km is 76 / 900, left unrounded.

    Bottom band: 40 L over 500 km at E10 is 8.0000, and 40 x 111493 / 115400
    over 500 km is 7.7292 energy-adjusted. Its start was 30 L for 30.00, so
    the tank cost 40.00 and 0.08 per km; the refill rule would say 0.12.

    The last tank started at E10 and took an E80 partial on the way, so it's mixed.
    """
    vin = own_vehicle.vin
    await _seed(
        db_session,
        _fill(vin, 1, "10000", "50", pct=70, cost="50.00"),
        _fill(vin, 10, "10500", "40", pct=80, cost="48.00"),
        _fill(vin, 20, "10900", "30", pct=10, cost="30.00"),
        _fill(vin, 30, "11400", "40", cost="60.00"),
        _fill(vin, 40, "11900", "40", pct=10, cost="50.00"),
        _fill(vin, 45, "12100", "10", pct=80, cost="12.00", full=False),
        _fill(vin, 50, "12400", "30", cost="36.00"),
    )

    body = await _blends(client, auth_headers, vin)

    assert (body["show"], body["is_flex"], body["reading_count"]) == (True, True, 5)
    assert [_read(band) for band in body["bands"]] == [
        {
            "min_pct": 0,
            "max_pct": 15,
            "period_count": 1,
            "distance_km": Decimal(500),
            "liters": Decimal(40),
            "mean_ethanol_pct": Decimal("10.0"),
            "l_per_100km": Decimal("8.0000"),
            "energy_adjusted_l_per_100km": Decimal("7.7292"),
            "priced_period_count": 1,
            "cost_per_km": Decimal("0.08"),
        },
        _empty(16, 35),
        _empty(36, 50),
        {
            "min_pct": 51,
            "max_pct": 100,
            "period_count": 2,
            "distance_km": Decimal(900),
            "liters": Decimal(70),
            "mean_ethanol_pct": Decimal("74.3"),
            "l_per_100km": Decimal("7.7778"),
            "energy_adjusted_l_per_100km": Decimal("5.8216"),
            "priced_period_count": 2,
            "cost_per_km": Decimal(76) / Decimal(900),
        },
    ]
    assert (body["untagged_no_reading"], body["untagged_mixed"], body["excluded"]) == (1, 1, 0)


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")
async def test_the_mean_rounds_half_up_to_a_tenth(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
) -> None:
    """10 L at E72 and 30 L at E75 is E74.25 exactly: 74.3 half up, 74.2 half even."""
    vin = own_vehicle.vin
    await _seed(
        db_session,
        _fill(vin, 1, "10000", "40", pct=72),
        _fill(vin, 10, "10125", "10", pct=75),
        _fill(vin, 20, "10500", "30"),
    )

    body = await _blends(client, auth_headers, vin)

    assert body["bands"][3]["period_count"] == 2
    assert Decimal(body["bands"][3]["mean_ethanol_pct"]) == Decimal("74.3")


# --- 4. Trailers never show, and the read gate ---


@pytest.mark.parametrize("vehicle_type", sorted(NON_MOTORIZED_VEHICLE_TYPES))
async def test_a_trailer_never_shows_even_flex_with_an_imported_reading(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    new_vehicle: Callable[..., Awaitable[str]],
    vehicle_type: str,
) -> None:
    vin = await new_vehicle(
        vehicle_type=vehicle_type, fuel_type="gasoline", fuel_type_secondary="e85"
    )
    # Written through the ORM, the way an import lands it.
    await _seed(db_session, _fill(vin, 1, "10000", "40", pct=10))

    body = await _blends(client, auth_headers, vin)

    assert (body["show"], body["is_flex"], body["reading_count"]) == (False, True, 1)


async def test_a_read_share_reads_it_and_a_stranger_gets_the_gates_refusal(
    client: AsyncClient,
    owned_vehicle: Vehicle,
    reader_headers: dict[str, str],
    unrelated_headers: dict[str, str],
) -> None:
    # Read now: the 403 rolls the shared session back, which expires the fixture's row.
    vin = owned_vehicle.vin

    body = await _blends(client, reader_headers, vin)
    assert [(band["min_pct"], band["max_pct"]) for band in body["bands"]] == [
        (0, 15),
        (16, 35),
        (36, 50),
        (51, 100),
    ]

    r = await client.get(ENDPOINT.format(vin=vin), headers=unrelated_headers)
    assert r.status_code == 403, r.text
    assert r.json()["detail"] == "Not authorized to access this vehicle"


async def test_an_unknown_vin_is_the_gates_404(
    client: AsyncClient, auth_headers: dict[str, str]
) -> None:
    r = await client.get(ENDPOINT.format(vin="NOSUCHVIN00000000"), headers=auth_headers)
    assert r.status_code == 404, r.text
    # The gate's own 404, not a route that isn't there.
    assert r.json()["detail"] == "Vehicle not found"


# --- 5. The big analytics payload gained nothing (a guard, not red first) ---


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")
async def test_vehicle_analytics_reads_the_same_with_or_without_readings(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
) -> None:
    """Same fill-ups, readings null and then set: the analytics page payload doesn't move."""
    vin = own_vehicle.vin
    fills = await _seed(
        db_session,
        _fill(vin, 1, "10000", "50", cost="50.00"),
        _fill(vin, 10, "10500", "40", cost="48.00"),
        _fill(vin, 15, "10700", "15", cost="18.00", full=False),
        _fill(vin, 20, "10900", "15", cost="15.00"),
        _fill(vin, 30, "11400", "40", cost="60.00"),
    )

    without = await client.get(f"/api/analytics/vehicles/{vin}", headers=auth_headers)
    assert without.status_code == 200, without.text

    for fill, pct in zip(fills, (70, 80, 75, 10, 12), strict=True):
        fill.tank_ethanol_pct = pct
    await db_session.commit()
    # Proves the readings landed, so the equality below means something.
    assert (await _blends(client, auth_headers, vin))["reading_count"] == 5

    with_readings = await client.get(f"/api/analytics/vehicles/{vin}", headers=auth_headers)
    assert with_readings.status_code == 200, with_readings.text
    assert with_readings.json() == without.json()

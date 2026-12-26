"""A fill-up's fuels in the fuel CSV (#344, R16).

The export writes three Fuel groups after `Tank Ethanol (%)`, each volume and
price in the file's own unit, and the import reads them back through the same
helper the API uses: the lines decide the fill-up's volume, price, total and
label, a bad group fails its row and names the file's group, and a file with
any Fuel column tells two fill-ups apart by their fuels as well as their
totals. An import never asks whether the car takes E85 (R4).

The test client shares `db_session`, so every export and import here expires
it first, and the export's and the matcher's own loaders read the lines.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.units import IMPERIAL_PRESET, UnitSet
from app.models import FuelRecord
from app.models.user import User
from app.services.fuel_lines import COUNT_ERROR, INCOMPATIBLE_ERROR
from tests._fuel_lines import (
    TWO_FUEL_LINES,
    Sessions,
    fill_summary,
    lined_columns,
    row_lines,
    row_parent,
    seed_round_trip,
    two_fuel_lines,
    vin_fills,
)
from tests._users import TEST_PASSWORD_HASH
from tests.auth_helpers import session_headers

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The round trip's fill-up days (round_trip_fills), oldest first.
SINGLE_DAY, TWO_DAY, THREE_DAY = date(2026, 10, 1), date(2026, 10, 8), date(2026, 10, 15)
#: What a row whose Volume or Total Cost disagrees with its fuels says.
TOTALS_FROM_FUELS = (
    "This fill-up's volume and total came from its fuels, not from the file's Volume and Total Cost"
)
#: A Fuel group left blank.
BLANK = ["", "", "", "", ""]
#: Every fill-up row starts with these.
BASE = ["Date", "Odometer (km)", "Full Tank"]

# Imperial with UK gallons, the set a UK account reads in.
UK_IMPERIAL = UnitSet.model_validate(
    IMPERIAL_PRESET.model_dump()
    | {"volume": "gal_uk", "consumption": "mpg_uk", "secondary_gallon": "uk"}
)


@pytest_asyncio.fixture
async def flex_car(new_vehicle: Callable[..., Awaitable[str]]) -> Callable[[], Awaitable[str]]:
    """A gasoline car with E85 as its second fuel, deleted after the test."""

    async def make() -> str:
        return await new_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")

    return make


@pytest_asyncio.fixture
async def uk_headers(db_session: AsyncSession) -> AsyncIterator[dict[str, str]]:
    """An admin reading in miles and UK gallons, so an export with no `?units` says gal_uk."""
    username = f"fuelcsv_{uuid.uuid4().hex[:8]}"
    user = User(
        username=username,
        email=f"{username}@example.com",
        hashed_password=TEST_PASSWORD_HASH,
        is_active=True,
        is_admin=True,
        unit_preference="custom",
        show_both_units=False,
        unit_distance=UK_IMPERIAL.distance,
        unit_speed=UK_IMPERIAL.speed,
        unit_length=UK_IMPERIAL.length,
        unit_volume=UK_IMPERIAL.volume,
        unit_consumption=UK_IMPERIAL.consumption,
        unit_pressure=UK_IMPERIAL.pressure,
        unit_temperature=UK_IMPERIAL.temperature,
        unit_mass=UK_IMPERIAL.mass,
        unit_torque=UK_IMPERIAL.torque,
        unit_tread=UK_IMPERIAL.tread,
        secondary_gallon=UK_IMPERIAL.secondary_gallon,
    )
    db_session.add(user)
    await db_session.commit()
    user_id = user.id
    yield await session_headers(db_session, user)
    await db_session.rollback()
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()


async def _export(
    client: AsyncClient,
    headers: dict[str, str],
    db_session: AsyncSession,
    vin: str,
    units: str | None = None,
) -> str:
    """The fuel CSV, with nothing left in the shared session to stand in for its loader."""
    db_session.expire_all()
    query = f"?units={units}" if units else ""
    response = await client.get(f"/api/export/vehicles/{vin}/fuel/csv{query}", headers=headers)
    assert response.status_code == 200, response.text
    return response.text


async def _import(
    client: AsyncClient,
    headers: dict[str, str],
    db_session: AsyncSession,
    vin: str,
    body: str,
) -> dict[str, Any]:
    """Import `body`, with nothing left in the shared session to stand in for the matcher's loader."""
    db_session.expire_all()
    response = await client.post(
        f"/api/import/vehicles/{vin}/fuel/csv",
        headers=headers,
        files={"file": ("fuel.csv", io.BytesIO(body.encode()), "text/csv")},
        data={"skip_duplicates": "true"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _counts(result: dict[str, Any]) -> tuple[int, int, int]:
    """(imported, skipped, failed)."""
    return result["success_count"], result["skipped_count"], result["error_count"]


def _csv(
    header: Sequence[str], *rows: Sequence[object], marker: str = "metric", version: str = "10"
) -> str:
    """A fuel CSV: the two marker columns, then `header`, one line per row."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["units_version", "unit_system", *header])
    writer.writerows([version, marker, *row] for row in rows)
    return out.getvalue()


def _groups(*numbers: int) -> list[str]:
    """The metric headers of the given Fuel groups."""
    return [
        header
        for n in numbers
        for header in (
            f"Fuel {n} Type",
            f"Fuel {n} Ethanol (%)",
            f"Fuel {n} Volume (L)",
            f"Fuel {n} Price Per Unit (L)",
            f"Fuel {n} Cost",
        )
    ]


#: two_fuel_lines() as two CSV groups: 50.000 L for 60.00, labelled e85.
TWO_FUEL_GROUPS = ["e85", "70", "20.000", "", "30.00", "gasoline", "10", "30.000", "", "30.00"]


def _rows_by_date(text: str) -> tuple[list[str], dict[str, list[str]]]:
    """The header, and each data row by its Date cell."""
    header, *rows = list(csv.reader(io.StringIO(text)))
    return header, {row[header.index("Date")]: row for row in rows}


async def _seed_lined(sessions: Sessions, vin: str, day: date, odometer_km: int) -> None:
    """A two_fuel_lines fill-up on `vin`, written from another session."""
    async with sessions() as other:
        other.add(
            FuelRecord(
                vin=vin,
                date=day,
                odometer_km=Decimal(odometer_km),
                is_full_tank=True,
                **lined_columns(two_fuel_lines()),
            )
        )
        await other.commit()


# --------------------------------------------------------------------------
# The export: three groups after Tank Ethanol (%), in the file's own units.
# --------------------------------------------------------------------------


async def test_the_export_writes_three_fuel_groups_after_tank_ethanol(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    vin = await flex_car()
    await seed_round_trip(test_sessionmaker, vin)

    header, rows = _rows_by_date(await _export(client, auth_headers, db_session, vin, "metric"))

    at = header.index("Tank Ethanol (%)")
    assert header[at + 1 : at + 17] == [
        "Fuel 1 Type",
        "Fuel 1 Ethanol (%)",
        "Fuel 1 Volume (L)",
        "Fuel 1 Price Per Unit (L)",
        "Fuel 1 Cost",
        "Fuel 2 Type",
        "Fuel 2 Ethanol (%)",
        "Fuel 2 Volume (L)",
        "Fuel 2 Price Per Unit (L)",
        "Fuel 2 Cost",
        "Fuel 3 Type",
        "Fuel 3 Ethanol (%)",
        "Fuel 3 Volume (L)",
        "Fuel 3 Price Per Unit (L)",
        "Fuel 3 Cost",
        "Station ID",
    ]

    def groups(day: date) -> list[str]:
        return rows[day.isoformat()][at + 1 : at + 16]

    # A single fuel leaves all three blank.
    assert groups(SINGLE_DAY) == [""] * 15
    assert groups(TWO_DAY) == [
        *("e85", "70", "20.000", "1.5000", "30.00"),
        *("gasoline", "10", "30.000", "1.0000", "30.00"),
        *BLANK,
    ]
    # Pump order, not alphabetical; E0 is written 0, an unknown share blank.
    assert groups(THREE_DAY) == [
        *("e85", "70", "15.000", "1.2000", "18.00"),
        *("gasoline", "0", "10.000", "1.5000", "15.01"),
        *("gasoline", "", "5.000", "1.4000", "7.00"),
    ]
    # The fill-up's own columns are its lines' totals, net of the 2.00 rebate.
    three = rows[THREE_DAY.isoformat()]
    assert [
        three[header.index(name)]
        for name in ("Volume (L)", "Price Per Unit (L)", "Rebate", "Total Cost")
    ] == ["30.000", "1.3337", "2.00", "38.01"]


async def test_a_gallon_export_writes_each_line_in_gallons(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A line's price per gallon is its price per litre times the litres in a gallon.

    15.000 L is 3.9626 US gallons, and 1.2000 a litre is 4.5425 a gallon.
    Scaled like a volume (divided) the price would read 0.3170.
    """
    vin = await flex_car()
    await seed_round_trip(test_sessionmaker, vin)

    header, rows = _rows_by_date(await _export(client, auth_headers, db_session, vin, "imperial"))

    three = rows[THREE_DAY.isoformat()]
    cells = {
        name: three[header.index(name)]
        for name in header
        if name.startswith(("Fuel 1 ", "Fuel 2 ", "Fuel 3 "))
        and ("Volume" in name or "Price" in name)
    }
    assert cells == {
        "Fuel 1 Volume (gal_us)": "3.9626",
        "Fuel 1 Price Per Unit (gal_us)": "4.5425",
        "Fuel 2 Volume (gal_us)": "2.6417",
        "Fuel 2 Price Per Unit (gal_us)": "5.6781",
        "Fuel 3 Volume (gal_us)": "1.3209",
        "Fuel 3 Price Per Unit (gal_us)": "5.2996",
    }


# --------------------------------------------------------------------------
# Round trips: metric, US gallons and UK gallons.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("units", ["metric", "imperial", "uk"])
async def test_a_round_trip_brings_each_fill_ups_fuels_back(
    client: AsyncClient,
    auth_headers: dict[str, str],
    uk_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
    units: str,
):
    """Task 5's round trip vehicle through the CSV: the same lines in the same order, the same parent.

    The gallon files carry each line in four places, which lands back on the
    stored thousandth of a litre and ten-thousandth of a price.
    """
    source, target = await flex_car(), await flex_car()
    await seed_round_trip(test_sessionmaker, source)
    if units == "uk":
        exported = await _export(client, uk_headers, db_session, source)
        assert "Fuel 1 Volume (gal_uk)" in exported.splitlines()[0]
    else:
        exported = await _export(client, auth_headers, db_session, source, units)

    result = await _import(client, auth_headers, db_session, target, exported)

    assert _counts(result) == (3, 0, 0), result["errors"]
    # Every file total agrees with its lines, so nothing warns.
    assert result["warnings"] == []
    restored = await vin_fills(test_sessionmaker, target)
    assert [fill_summary(row) for row in restored] == [
        fill_summary(row) for row in await vin_fills(test_sessionmaker, source)
    ]
    assert row_lines(restored[1]) == TWO_FUEL_LINES


async def test_the_same_file_twice_skips_every_row(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    source, target = await flex_car(), await flex_car()
    await seed_round_trip(test_sessionmaker, source)
    exported = await _export(client, auth_headers, db_session, source, "imperial")

    first = await _import(client, auth_headers, db_session, target, exported)
    second = await _import(client, auth_headers, db_session, target, exported)

    assert _counts(first) == (3, 0, 0), first["errors"]
    assert _counts(second) == (0, 3, 0), second["errors"]


# --------------------------------------------------------------------------
# Import rules.
# --------------------------------------------------------------------------


async def test_the_import_reads_each_group_and_lets_the_lines_decide(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    new_vehicle: Callable[..., Awaitable[str]],
):
    """Lines on a gasoline-only car import too: an import is history (R4)."""
    vin = await new_vehicle(fuel_type="gasoline")
    no_label = ("", "", "")
    body = _csv(
        [
            *BASE,
            *("Volume (L)", "Total Cost", "Rebate", "Fuel Type Used", "Octane", "Octane Scale"),
            *_groups(1, 2, 3),
        ],
        # Capitalised fuels; 17.0345 L lands at the line's thousandth, as the fill-up's
        # own does. The lines decide the label and leave no octane.
        [
            *("2026-11-01", "20000", "Yes", "", "", "", "gasoline", "91", "RON"),
            *("E85", "70", "17.0345", "", "25.00"),
            *("Gasoline", "0", "20.000", "1.0000", ""),
            *BLANK,
        ],
        # Groups 1 and 3 with 2 blank are two lines. The rebate comes off their 60.00
        # once, and the file's own totals agree at their columns' places, so nothing warns.
        [
            *("2026-11-08", "20500", "Yes", "50.0004", "58.004", "2.00", *no_label),
            *("e85", "", "20.000", "", "30.00"),
            *BLANK,
            *("gasoline", "10", "30.000", "", "30.00"),
        ],
        # The file's Volume and Total Cost disagree with the fuels: the fuels win, with a warning.
        [
            *("2026-11-15", "21000", "Yes", "45.000", "99.99", "", *no_label),
            *TWO_FUEL_GROUPS,
            *BLANK,
        ],
        # No group filled is a single fuel, read as it always was.
        [
            *("2026-11-22", "21500", "Yes", "17.0345", "25.00", "", *no_label),
            *BLANK,
            *BLANK,
            *BLANK,
        ],
        # Either total disagreeing on its own warns too.
        [
            *("2026-11-29", "22000", "Yes", "49.000", "60.00", "", *no_label),
            *TWO_FUEL_GROUPS,
            *BLANK,
        ],
        [
            *("2026-12-06", "22500", "Yes", "50.000", "61.00", "", *no_label),
            *TWO_FUEL_GROUPS,
            *BLANK,
        ],
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (6, 0, 0), result["errors"]
    assert result["warnings"] == [
        f"Row 4: {TOTALS_FROM_FUELS}",
        f"Row 6: {TOTALS_FROM_FUELS}",
        f"Row 7: {TOTALS_FROM_FUELS}",
    ]
    first, second, third, single, sixth, seventh = await vin_fills(test_sessionmaker, vin)
    assert row_lines(first) == [
        ("e85", 70, Decimal("17.035"), Decimal("1.4676"), Decimal("25.00")),
        ("gasoline", 0, Decimal("20.000"), Decimal("1.0000"), Decimal("20.00")),
    ]
    assert row_parent(first) == {
        "liters": Decimal("37.035"),
        "price_per_unit": Decimal("1.2151"),
        "cost": Decimal("45.00"),
        "price_basis": "per_volume",
        "fuel_type_used": "e85",
        "fuel_grade": None,
        "octane": None,
        "octane_scale": None,
        "diesel_grade": None,
    }
    assert row_lines(second) == [
        ("e85", None, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
        ("gasoline", 10, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
    ]
    assert (second.liters, second.price_per_unit, second.rebate, second.cost) == (
        Decimal("50.000"),
        Decimal("1.2000"),
        Decimal("2.00"),
        Decimal("58.00"),
    )
    assert row_lines(third) == TWO_FUEL_LINES
    assert (third.liters, third.cost) == (Decimal("50.000"), Decimal("60.00"))
    assert row_lines(single) == []
    assert (single.liters, single.cost) == (Decimal("17.035"), Decimal("25.00"))
    for fill in (sixth, seventh):
        assert row_lines(fill) == TWO_FUEL_LINES
        assert (fill.liters, fill.cost) == (Decimal("50.000"), Decimal("60.00"))


async def test_a_bad_group_fails_its_row_and_names_the_files_group(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    vin = await flex_car()
    good = ["e85", "70", "20.000", "", "30.00"]
    second = ["gasoline", "10", "30.000", "", "30.00"]

    def row(day: int, kwh: str, *groups: list[str]) -> list[str]:
        filled = [cell for group in groups for cell in group]
        return [f"2026-11-{day:02d}", str(20000 + day), "Yes", kwh, *filled]

    body = _csv(
        [*BASE, "kWh", *_groups(1, 2, 3)],
        row(1, "", ["", "", "20.000", "", "30.00"], second, BLANK),
        row(2, "", ["Diesel", "", "20.000", "", "30.00"], second, BLANK),
        row(3, "", good, BLANK, BLANK),
        row(4, "", good, ["gasoline", "", "", "", ""], BLANK),
        row(5, "", good, BLANK, ["gasoline", "", "10.000", "", ""]),
        row(6, "5", good, second, BLANK),
        row(7, "", ["e85", "42.5", "20.000", "", "30.00"], second, BLANK),
        row(8, "", ["e85", "101", "20.000", "", "30.00"], second, BLANK),
        row(9, "", ["e85", "", "lots", "", "30.00"], second, BLANK),
        row(10, "", ["e85", "", "20.000", "", "lots"], second, BLANK),
        row(11, "", good, second, BLANK),
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (1, 0, 10), result["errors"]
    assert result["errors"] == [
        "Row 2: Fuel 1 needs a fuel type",
        "Row 3: Fuel 1 has to be gasoline or E85",
        f"Row 4: {COUNT_ERROR}",
        # A group with only its type is a line with no volume.
        "Row 5: Fuel 2: liters: Field required",
        # Group 3 is Fuel 3 even with group 2 blank.
        "Row 6: Fuel 3 needs a price or a total",
        f"Row 7: {INCOMPATIBLE_ERROR}",
        "Row 8: Fuel 1: ethanol_pct: The pump ethanol % has to be a whole number",
        "Row 9: Fuel 1: ethanol_pct: The pump ethanol % has to be between 0 and 100",
        "Row 10: Fuel 1 Volume is not a number",
        "Row 11: Fuel 1 Cost is not a number",
    ]
    [stored] = await vin_fills(test_sessionmaker, vin)
    assert stored.date == date(2026, 11, 11)
    assert row_lines(stored) == TWO_FUEL_LINES


async def test_a_lined_row_with_no_number_for_its_total_fails_by_name(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A total that's no number fails its row, as a Volume does, even though the fuels decide it.

    NaN and Infinity would import with the warning, and sNaN can't even be
    compared. A line's own cost says so too.
    """
    vin = await flex_car()
    body = _csv(
        [*BASE, "Total Cost", *_groups(1, 2)],
        ["2026-11-01", "20000", "Yes", "NaN", *TWO_FUEL_GROUPS],
        ["2026-11-08", "20500", "Yes", "Infinity", *TWO_FUEL_GROUPS],
        ["2026-11-15", "21000", "Yes", "sNaN", *TWO_FUEL_GROUPS],
        [
            *("2026-11-22", "21500", "Yes", "60.00"),
            *("e85", "70", "20.000", "", "NaN"),
            *("gasoline", "10", "30.000", "", "30.00"),
        ],
        ["2026-11-29", "22000", "Yes", "60.00", *TWO_FUEL_GROUPS],
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (1, 0, 4), result["errors"]
    assert result["errors"] == [
        "Row 2: Total Cost must be a number",
        "Row 3: Total Cost must be a number",
        "Row 4: Total Cost must be a number",
        "Row 5: Fuel 1 Cost must be a number",
    ]
    assert result["warnings"] == []
    [stored] = await vin_fills(test_sessionmaker, vin)
    assert (stored.date, row_lines(stored)) == (date(2026, 11, 29), TWO_FUEL_LINES)


async def test_a_line_that_works_out_too_dear_fails_its_row_only(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """Task 2's overflow lines: 0.001 L for 1000000.00 is a price no line column holds (R6)."""
    vin = await flex_car()
    body = _csv(
        [*BASE, *_groups(1, 2)],
        [
            *("2026-11-01", "20000", "Yes"),
            *("e85", "", "0.001", "", "1000000.00"),
            *("gasoline", "", "10.000", "", "10.00"),
        ],
        ["2026-11-08", "20500", "Yes", *TWO_FUEL_GROUPS],
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (1, 0, 1), result["errors"]
    assert result["errors"] == ["Row 2: Fuel 1 works out to a price or total too large to store"]
    [stored] = await vin_fills(test_sessionmaker, vin)
    assert row_lines(stored) == TWO_FUEL_LINES


async def test_each_line_column_reads_through_its_own_unit(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """Six columns, three units: each cell is read in the unit its own header names.

    10 US gallons is 37.854 L, 6.8191 a UK gallon is 1.5000 a litre, 5 UK
    gallons is 22.730 L and 7.5708 a US gallon is 2.0000 a litre. A cell read
    through its neighbour's token lands elsewhere (10 UK gallons is 45.461 L).
    """
    vin = await flex_car()
    body = _csv(
        [
            *BASE,
            *("Fuel 1 Type", "Fuel 1 Volume (gal_us)", "Fuel 1 Price Per Unit (L)"),
            *("Fuel 2 Type", "Fuel 2 Volume (L)", "Fuel 2 Price Per Unit (gal_uk)"),
            *("Fuel 3 Type", "Fuel 3 Volume (gal_uk)", "Fuel 3 Price Per Unit (gal_us)"),
        ],
        [
            *("2026-11-01", "20000", "Yes"),
            *("e85", "10", "1.2000"),
            *("gasoline", "20.000", "6.8191"),
            *("gasoline", "5", "7.5708"),
        ],
        marker="custom",
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (1, 0, 0), result["errors"]
    [stored] = await vin_fills(test_sessionmaker, vin)
    assert [(line[2], line[3]) for line in row_lines(stored)] == [
        (Decimal("37.854"), Decimal("1.2000")),
        (Decimal("20.000"), Decimal("1.5000")),
        (Decimal("22.730"), Decimal("2.0000")),
    ]


async def test_a_line_figure_out_of_bounds_is_refused_in_the_files_unit(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    flex_car: Callable[[], Awaitable[str]],
):
    """The limit is said per the file's gallon: a price's is the litre's times the gallon.

    999999999.9999 a litre is 3785411783.9996 a US gallon; 9999.999 L is
    2199.6922 UK gallons. A price limit scaled like a volume would read 264172052.3581.
    """
    vin = await flex_car()
    body = _csv(
        [
            *BASE,
            *("Fuel 1 Type", "Fuel 1 Volume (gal_uk)", "Fuel 1 Price Per Unit (gal_us)"),
            *("Fuel 2 Type", "Fuel 2 Volume (gal_uk)", "Fuel 2 Price Per Unit (gal_us)"),
        ],
        [*("2026-11-01", "20000", "Yes"), *("e85", "1", "4000000000"), *("gasoline", "1", "1")],
        [*("2026-11-08", "20500", "Yes"), *("e85", "1", "1"), *("gasoline", "3000", "1")],
        marker="custom",
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (0, 0, 2), result["errors"]
    assert result["errors"] == [
        "Row 2: Fuel 1 Price Per Unit (gal_us) must be at most 3785411783.9996, not 4000000000",
        "Row 3: Fuel 2 Volume (gal_uk) must be at most 2199.6922, not 3000",
    ]


# --------------------------------------------------------------------------
# Duplicates: told apart by their fuels as well as their totals.
# --------------------------------------------------------------------------


async def test_a_different_mix_with_the_same_totals_imports(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """30 L of E85 and 20 of gasoline is 50.000 L for 60.00, like the stored fill-up, but not it."""
    vin = await flex_car()
    await _seed_lined(test_sessionmaker, vin, TWO_DAY, 12400)
    body = _csv(
        [*BASE, "Volume (L)", "Total Cost", *_groups(1, 2)],
        [
            *(TWO_DAY.isoformat(), "12400", "Yes", "50.000", "60.00"),
            *("e85", "70", "30.000", "", "30.00"),
            *("gasoline", "10", "20.000", "", "30.00"),
        ],
    )

    first = await _import(client, auth_headers, db_session, vin, body)
    second = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(first) == (1, 0, 0), first["errors"]
    assert _counts(second) == (0, 1, 0), second["errors"]
    seeded, swapped = await vin_fills(test_sessionmaker, vin)
    assert row_lines(seeded) == TWO_FUEL_LINES
    assert row_lines(swapped) == [
        ("e85", 70, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
        ("gasoline", 10, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
    ]


async def test_a_disagreeing_file_twice_skips_the_second_time(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """The key is the fuels' totals, not the file's own 45.000 L and 99.99 (F1-5)."""
    vin = await flex_car()
    body = _csv(
        [*BASE, "Volume (L)", "Total Cost", *_groups(1, 2)],
        [*(TWO_DAY.isoformat(), "12400", "Yes", "45.000", "99.99"), *TWO_FUEL_GROUPS],
    )

    first = await _import(client, auth_headers, db_session, vin, body)
    second = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(first) == (1, 0, 0), first["errors"]
    assert first["warnings"] == [f"Row 2: {TOTALS_FROM_FUELS}"]
    assert _counts(second) == (0, 1, 0), second["errors"]
    [stored] = await vin_fills(test_sessionmaker, vin)
    assert row_lines(stored) == TWO_FUEL_LINES


async def test_a_header_with_only_groups_2_and_3_still_matches_by_the_fuels(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """Any Fuel column makes the file one with fuels (R16, Codex 1 R1-H4).

    Both rows have the stored lined fill-up's totals. The lined one is another
    mix and the single one has no fuels at all, so neither is it, and both
    import; a second import finds each of them.
    """
    vin = await flex_car()
    await _seed_lined(test_sessionmaker, vin, TWO_DAY, 12400)
    body = _csv(
        [*BASE, "Volume (L)", "Total Cost", *_groups(2, 3)],
        [
            *(TWO_DAY.isoformat(), "12400", "Yes", "50.000", "60.00"),
            *("gasoline", "", "25.000", "", "30.00"),
            *("e85", "", "25.000", "", "30.00"),
        ],
        [*(TWO_DAY.isoformat(), "12400", "Yes", "50.000", "60.00"), *BLANK, *BLANK],
    )

    first = await _import(client, auth_headers, db_session, vin, body)
    second = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(first) == (2, 0, 0), first["errors"]
    assert _counts(second) == (0, 2, 0), second["errors"]
    seeded, lined, single = await vin_fills(test_sessionmaker, vin)
    assert row_lines(seeded) == TWO_FUEL_LINES
    assert row_lines(lined) == [
        ("gasoline", None, Decimal("25.000"), Decimal("1.2000"), Decimal("30.00")),
        ("e85", None, Decimal("25.000"), Decimal("1.2000"), Decimal("30.00")),
    ]
    assert row_lines(single) == []
    assert (single.liters, single.cost) == (Decimal("50.000"), Decimal("60.00"))


async def test_a_header_with_only_a_fuel_cost_column_is_one_with_fuels(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A unitless Fuel column counts as much as a volume or price one (R16).

    So a single fuel with the stored lined fill-up's totals isn't it.
    """
    vin = await flex_car()
    await _seed_lined(test_sessionmaker, vin, TWO_DAY, 12400)
    body = _csv(
        [*BASE, "Volume (L)", "Total Cost", "Fuel 3 Cost"],
        [TWO_DAY.isoformat(), "12400", "Yes", "50.000", "60.00", ""],
    )

    first = await _import(client, auth_headers, db_session, vin, body)
    second = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(first) == (1, 0, 0), first["errors"]
    assert _counts(second) == (0, 1, 0), second["errors"]
    seeded, single = await vin_fills(test_sessionmaker, vin)
    assert (row_lines(seeded), row_lines(single)) == (TWO_FUEL_LINES, [])


async def test_the_same_fuels_with_another_rebate_are_another_fill_up(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A lined row is keyed on its net total even when the file has no Total Cost column.

    The same two fuels less a 5.00 rebate come to 55.00, not the stored 60.00.
    """
    vin = await flex_car()
    await _seed_lined(test_sessionmaker, vin, TWO_DAY, 12400)
    body = _csv(
        [*BASE, "Rebate", *_groups(1, 2)],
        [TWO_DAY.isoformat(), "12400", "Yes", "5.00", *TWO_FUEL_GROUPS],
    )

    first = await _import(client, auth_headers, db_session, vin, body)
    second = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(first) == (1, 0, 0), first["errors"]
    assert _counts(second) == (0, 1, 0), second["errors"]
    seeded, rebated = await vin_fills(test_sessionmaker, vin)
    assert (seeded.rebate, seeded.cost) == (None, Decimal("60.00"))
    assert row_lines(rebated) == TWO_FUEL_LINES
    assert (rebated.rebate, rebated.cost) == (Decimal("5.00"), Decimal("55.00"))


async def test_a_file_from_before_fuel_lines_matches_as_it_always_did(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A CSV "9" has no Fuel columns, so its single fuel still matches a lined fill-up by totals.

    Regression guard, and the half of R1-H4 that keeps old files matching: a
    reader that asked every file's rows for their fuels would import the
    first row again beside the stored fill-up.
    """
    vin = await flex_car()
    await _seed_lined(test_sessionmaker, vin, TWO_DAY, 12400)
    body = _csv(
        [*BASE, "Volume (L)", "Price Per Unit (L)", "Total Cost"],
        [TWO_DAY.isoformat(), "12400", "Yes", "50.000", "1.2000", "60.00"],
        [THREE_DAY.isoformat(), "12800", "Yes", "40.000", "1.4500", "58.00"],
        version="9",
    )

    result = await _import(client, auth_headers, db_session, vin, body)

    assert _counts(result) == (1, 1, 0), result["errors"]
    lined, single = await vin_fills(test_sessionmaker, vin)
    assert row_lines(lined) == TWO_FUEL_LINES
    assert row_lines(single) == []
    assert (single.date, single.liters, single.price_per_unit, single.cost) == (
        THREE_DAY,
        Decimal("40.000"),
        Decimal("1.4500"),
        Decimal("58.00"),
    )

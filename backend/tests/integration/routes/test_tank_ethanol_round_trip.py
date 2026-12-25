"""A fill-up's tank ethanol % survives the CSV and JSON round trips (CSV "10", JSON "11").

0 is a reading, so it goes out as 0, never a blank. An older file has no such
column or key and imports as NULL, and a bad cell fails its own row only. The
field is in neither duplicate key, so a re-import never adds a fill-up again
over its reading, nor overwrites the stored one.
"""

import csv
import io
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import AddressBookEntry, FuelRecord, Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_COLUMN = "Tank Ethanol (%)"
_FIRST_DAY = date(2026, 10, 1)
_READINGS = (0, 42, 100, None)
_LITRES = (Decimal("40.000"), Decimal("30.000"), Decimal("45.000"), Decimal("35.000"))
# Each fill's litres in US gallons at the export's 4 places (L / 3.785411784).
_GALLONS = ["10.5669", "7.9252", "11.8877", "9.2460"]
# 235.2145833... / 8.00 L/100km = 29.401823 mpg (US), at 5 places.
_OBC_L_100KM = Decimal("8.00")
_OBC_MPG_US = "29.40182"
_NOTES = ["fill 0", "fill 1", "fill 2", "fill 3"]


async def _row_counts(sessions: async_sessionmaker[AsyncSession]) -> tuple[int, int]:
    async with sessions() as fresh:
        vehicles = await fresh.scalar(select(func.count()).select_from(Vehicle))
        entries = await fresh.scalar(select(func.count()).select_from(AddressBookEntry))
    return vehicles or 0, entries or 0


@pytest_asyncio.fixture(autouse=True)
async def _leaves_no_rows(
    db_session: AsyncSession, test_sessionmaker: async_sessionmaker[AsyncSession]
) -> AsyncIterator[None]:
    """The suite shares one database, so every car and station a test makes here goes again.

    It takes db_session so the tables exist first, and checks after the cars and stations go.
    """
    before = await _row_counts(test_sessionmaker)
    yield
    assert await _row_counts(test_sessionmaker) == before


@pytest_asyncio.fixture
async def flex_car(new_vehicle: Callable[..., Awaitable[str]]) -> Callable[[], Awaitable[str]]:
    """A gasoline car with E85 as its second fuel, deleted after the test."""

    async def make() -> str:
        return await new_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")

    return make


@pytest_asyncio.fixture
async def stations(db_session: AsyncSession) -> AsyncIterator[list[int]]:
    """The stations a test seeds, deleted after it."""
    made: list[int] = []
    yield made
    await db_session.rollback()
    if made:
        await db_session.execute(delete(AddressBookEntry).where(AddressBookEntry.id.in_(made)))
        await db_session.commit()


async def _seed(db: AsyncSession, vin: str, station: str, stations: list[int]) -> int:
    """Four fills reading 0, 42, 100 and nothing; returns the station's id."""
    entry = AddressBookEntry(business_name=station)
    db.add(entry)
    await db.flush()
    stations.append(entry.id)
    for n, (reading, litres) in enumerate(zip(_READINGS, _LITRES, strict=True)):
        db.add(
            FuelRecord(
                vin=vin,
                date=_FIRST_DAY + timedelta(days=7 * n),
                odometer_km=Decimal(f"{10000 + 500 * n}.00"),
                liters=litres,
                cost=Decimal("50.00"),
                is_full_tank=True,
                fuel_grade="E10",
                tank_ethanol_pct=reading,
                station_address_book_id=entry.id,
                obc_l_per_100km=_OBC_L_100KM,
                notes=_NOTES[n],
            )
        )
    await db.commit()
    return entry.id


async def _stored(sessions: async_sessionmaker[AsyncSession], vin: str) -> list[FuelRecord]:
    """The vehicle's fill-ups by date, read on a fresh session."""
    async with sessions() as fresh:
        rows = await fresh.execute(
            select(FuelRecord).where(FuelRecord.vin == vin).order_by(FuelRecord.date)
        )
        return list(rows.scalars())


def _table(text: str) -> tuple[list[str], list[list[str]]]:
    """The header row and the data rows, by date."""
    header, *rows = list(csv.reader(io.StringIO(text)))
    return header, sorted(rows, key=lambda row: row[header.index("Date")])


def _write(header: list[str], rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue().encode()


async def _export_csv(client: AsyncClient, headers: dict, vin: str, units: str) -> str:
    r = await client.get(f"/api/export/vehicles/{vin}/fuel/csv?units={units}", headers=headers)
    assert r.status_code == 200, r.text
    return r.text


async def _import_csv(client: AsyncClient, headers: dict, vin: str, body: bytes) -> dict:
    r = await client.post(
        f"/api/import/vehicles/{vin}/fuel/csv",
        headers=headers,
        files={"file": ("fuel.csv", io.BytesIO(body), "text/csv")},
        data={"skip_duplicates": "true"},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def _export_json(client: AsyncClient, headers: dict, vin: str) -> dict:
    r = await client.get(f"/api/export/vehicles/{vin}/json", headers=headers)
    assert r.status_code == 200, r.text
    exported = r.json()
    assert exported["export_version"] == "11"
    return exported


async def _import_json(client: AsyncClient, headers: dict, vin: str, payload: dict) -> dict:
    r = await client.post(
        f"/api/import/vehicles/{vin}/json",
        headers=headers,
        files={"file": ("vehicle.json", json.dumps(payload).encode(), "application/json")},
        data={"skip_duplicates": "true"},
    )
    assert r.status_code == 200, r.text
    return r.json()


def _counts(result: dict) -> tuple[int, int, int]:
    return result["success_count"], result["skipped_count"], result["error_count"]


async def test_a_us_gallon_csv_round_trip_keeps_every_reading_and_its_neighbours(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    station_id = await _seed(db_session, source, "Ethanol CSV Pump", stations)
    target = await flex_car()

    text = await _export_csv(client, auth_headers, source, "imperial")
    header, rows = _table(text)
    assert header[header.index("Fuel Grade") + 1] == _COLUMN
    # Every row as wide as the header, so no cell slid into its neighbour's column.
    assert [len(row) for row in rows] == [len(header)] * 4

    def cells(name: str) -> list[str]:
        return [row[header.index(name)] for row in rows]

    assert cells("units_version") == ["10"] * 4
    assert cells(_COLUMN) == ["0", "42", "100", ""]
    assert cells("Volume (gal_us)") == _GALLONS
    # The cells either side of the new one, and the far end of the row.
    assert cells("Fuel Grade") == ["E10"] * 4
    assert cells("Station ID") == [str(station_id)] * 4
    assert cells("Station") == ["Ethanol CSV Pump"] * 4
    assert cells("OBC Economy (mpg_us)") == [_OBC_MPG_US] * 4
    assert cells("Notes") == _NOTES

    result = await _import_csv(client, auth_headers, target, text.encode())
    assert _counts(result) == (4, 0, 0), result

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == list(_READINGS)
    assert [r.liters for r in back] == list(_LITRES)
    assert [r.fuel_grade for r in back] == ["E10"] * 4
    assert [r.station_address_book_id for r in back] == [station_id] * 4
    assert [r.obc_l_per_100km for r in back] == [_OBC_L_100KM] * 4
    assert [r.notes for r in back] == _NOTES


async def test_a_json_round_trip_keeps_every_reading(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    await _seed(db_session, source, "Ethanol JSON Pump", stations)
    target = await flex_car()

    exported = await _export_json(client, auth_headers, source)
    fills = sorted(exported["fuel_records"], key=lambda row: row["date"])
    assert [row["tank_ethanol_pct"] for row in fills] == list(_READINGS)

    payload = {key: exported[key] for key in ("export_version", "units", "fuel_records")}
    result = await _import_json(client, auth_headers, target, payload)
    assert _counts(result["fuel_records"]) == (4, 0, 0), result
    assert result["errors"] == [], result

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == list(_READINGS)
    assert [r.liters for r in back] == list(_LITRES)


async def test_a_csv_9_with_no_column_imports_null(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    await _seed(db_session, source, "Ethanol CSV9 Pump", stations)
    target = await flex_car()

    # What a CSV "9" export of these fills looks like: no column, version 9.
    header, rows = _table(await _export_csv(client, auth_headers, source, "metric"))
    at = header.index(_COLUMN)
    old = _write(
        [name for i, name in enumerate(header) if i != at],
        [["9", *(cell for i, cell in enumerate(row) if i not in (0, at))] for row in rows],
    )

    result = await _import_csv(client, auth_headers, target, old)
    assert _counts(result) == (4, 0, 0), result

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == [None] * 4
    assert [r.liters for r in back] == list(_LITRES)
    assert [r.notes for r in back] == _NOTES


async def test_a_json_10_with_no_key_imports_null(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    await _seed(db_session, source, "Ethanol JSON10 Pump", stations)
    target = await flex_car()

    exported = await _export_json(client, auth_headers, source)
    old = {
        "export_version": "10",
        "units": exported["units"],
        "fuel_records": [
            {key: value for key, value in row.items() if key != "tank_ethanol_pct"}
            for row in exported["fuel_records"]
        ],
    }

    result = await _import_json(client, auth_headers, target, old)
    assert _counts(result["fuel_records"]) == (4, 0, 0), result

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == [None] * 4
    assert [r.liters for r in back] == list(_LITRES)


async def test_a_bad_csv_cell_fails_its_row_only(
    client: AsyncClient, auth_headers, flex_car, db_session: AsyncSession, test_sessionmaker
):
    vin = await flex_car()
    body = (
        f"units_version,unit_system,Date,Odometer (km),Volume (L),Full Tank,{_COLUMN}\n"
        "10,metric,2026-11-01,20000,40.000,Yes,42\n"
        "10,metric,2026-11-08,20500,40.000,Yes,42.5\n"
        "10,metric,2026-11-15,21000,40.000,Yes,101\n"
        "10,metric,2026-11-22,21500,40.000,Yes,True\n"
        "10,metric,2026-11-29,22000,40.000,Yes,\n"
    )

    result = await _import_csv(client, auth_headers, vin, body.encode())
    assert _counts(result) == (2, 0, 3), result
    assert [error.split(":")[0] for error in result["errors"]] == ["Row 3", "Row 4", "Row 5"]

    back = await _stored(test_sessionmaker, vin)
    assert [(r.date, r.tank_ethanol_pct) for r in back] == [
        (date(2026, 11, 1), 42),
        (date(2026, 11, 29), None),
    ]


async def test_a_bad_json_value_fails_its_row_only(
    client: AsyncClient, auth_headers, flex_car, db_session: AsyncSession, test_sessionmaker
):
    vin = await flex_car()
    values: list[Any] = [42, 42.5, 101, "42", True]
    fills: list[dict[str, Any]] = [
        {
            "date": f"2026-11-{n + 1:02d}",
            "odometer_km": 20000 + 500 * n,
            "liters": 40.0,
            "is_full_tank": True,
            "tank_ethanol_pct": value,
        }
        for n, value in enumerate(values)
    ]
    # And one with no key at all.
    fills.append({"date": "2026-11-30", "odometer_km": 23000, "liters": 40.0})
    payload = {"export_version": "11", "units": "metric", "fuel_records": fills}

    result = await _import_json(client, auth_headers, vin, payload)
    assert _counts(result["fuel_records"]) == (2, 0, 4), result
    assert [error.split(":")[0] for error in result["errors"]] == [
        "Fuel record 1",
        "Fuel record 2",
        "Fuel record 3",
        "Fuel record 4",
    ]

    back = await _stored(test_sessionmaker, vin)
    assert [(r.date, r.tank_ethanol_pct) for r in back] == [
        (date(2026, 11, 1), 42),
        (date(2026, 11, 30), None),
    ]


async def test_a_csv_reimport_skips_every_fill_even_with_a_changed_reading(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    await _seed(db_session, source, "Ethanol CSV Dup Pump", stations)
    target = await flex_car()

    text = await _export_csv(client, auth_headers, source, "metric")
    assert _counts(await _import_csv(client, auth_headers, target, text.encode())) == (4, 0, 0)
    assert _counts(await _import_csv(client, auth_headers, target, text.encode())) == (0, 4, 0)

    header, rows = _table(text)
    at = header.index(_COLUMN)
    assert [row[at] for row in rows] == ["0", "42", "100", ""]
    rows[1][at] = "60"
    changed = _write(header, rows)
    assert _counts(await _import_csv(client, auth_headers, target, changed)) == (0, 4, 0)

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == list(_READINGS)


async def test_a_json_reimport_skips_every_fill_even_with_a_changed_reading(
    client: AsyncClient,
    auth_headers,
    flex_car,
    stations,
    db_session: AsyncSession,
    test_sessionmaker,
):
    source = await flex_car()
    await _seed(db_session, source, "Ethanol JSON Dup Pump", stations)
    target = await flex_car()

    exported = await _export_json(client, auth_headers, source)
    payload = {key: exported[key] for key in ("export_version", "units", "fuel_records")}
    first = await _import_json(client, auth_headers, target, payload)
    assert _counts(first["fuel_records"]) == (4, 0, 0), first
    again = await _import_json(client, auth_headers, target, payload)
    assert _counts(again["fuel_records"]) == (0, 4, 0), again

    changed = json.loads(json.dumps(payload))
    (fill,) = [row for row in changed["fuel_records"] if row["tank_ethanol_pct"] == 42]
    fill["tank_ethanol_pct"] = 60
    third = await _import_json(client, auth_headers, target, changed)
    assert _counts(third["fuel_records"]) == (0, 4, 0), third

    back = await _stored(test_sessionmaker, target)
    assert [r.tank_ethanol_pct for r in back] == list(_READINGS)


# --- A same-day stop keeps its order through a round trip ---

#: (day, odometer, litres, cost, reading). The two fills on the 5th are one stop:
#: the first closes the tank, the top-off after it starts the next one.
_STOP_FILLS = (
    (date(2026, 9, 1), "10000", "40", "40.00", 10),
    (date(2026, 9, 5), "10500", "35", "52.50", 70),
    (date(2026, 9, 5), "10500", "20", "22.00", 12),
    (date(2026, 9, 10), "11000", "30", "36.00", 70),
)


async def _blends(client: AsyncClient, headers: dict, vin: str) -> dict:
    r = await client.get(f"/api/analytics/vehicles/{vin}/fuel-blends", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


async def _economy(client: AsyncClient, headers: dict, vin: str) -> list[tuple[str, str, Any]]:
    """Each fill-up's own figure, by date and litres, as the list shows it."""
    r = await client.get(f"/api/vehicles/{vin}/fuel?limit=500", headers=headers)
    assert r.status_code == 200, r.text
    return sorted(
        (row["date"], f"{Decimal(row['liters']):.3f}", row["l_per_100km"])
        for row in r.json()["records"]
    )


async def test_a_same_day_stop_tags_the_next_tank_the_same_after_a_round_trip(
    client: AsyncClient, auth_headers, db_session: AsyncSession, flex_car
):
    source = await flex_car()
    for day, odometer, litres, cost, reading in _STOP_FILLS:
        db_session.add(
            FuelRecord(
                vin=source,
                date=day,
                odometer_km=Decimal(odometer),
                liters=Decimal(litres),
                cost=Decimal(cost),
                is_full_tank=True,
                tank_ethanol_pct=reading,
            )
        )
        # One at a time, so the stop's ids run in the order above.
        await db_session.flush()
    await db_session.commit()

    blends = await _blends(client, auth_headers, source)
    economy = await _economy(client, auth_headers, source)
    # The top-off's E12 tags the next tank, so both tanks sit in E0-15.
    assert [band["period_count"] for band in blends["bands"]] == [2, 0, 0, 0], blends
    assert ("2026-09-05", "35.000", "7.0000") in economy, economy

    csv_target = await flex_car()
    text = await _export_csv(client, auth_headers, source, "metric")
    assert _counts(await _import_csv(client, auth_headers, csv_target, text.encode())) == (4, 0, 0)

    json_target = await flex_car()
    exported = await _export_json(client, auth_headers, source)
    payload = {key: exported[key] for key in ("export_version", "units", "fuel_records")}
    result = await _import_json(client, auth_headers, json_target, payload)
    assert _counts(result["fuel_records"]) == (4, 0, 0), result

    for target in (csv_target, json_target):
        assert await _blends(client, auth_headers, target) == blends, target
        assert await _economy(client, auth_headers, target) == economy, target

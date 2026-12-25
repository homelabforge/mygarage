"""An old export's plug-in fill-ups import the way migration 171 left the stored ones.

Up to CSV v8 / JSON v9 the form put the car's own fuel on a new fill-up, so a
range-extender's petrol read electric. A file from then is relabelled on
import; a newer file restores exactly as written, a deliberate pick included.
"""

import json
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FuelRecord, Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _car(
    db_session: AsyncSession, owner_id: Any, vin: str, fuel_type: str, secondary: str | None
) -> str:
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=owner_id,
            nickname=vin,
            vehicle_type="Car",
            year=2019,
            make="Test",
            model="Plug",
            fuel_type=fuel_type,
            fuel_type_secondary=secondary,
        )
    )
    await db_session.commit()
    return vin


async def _rex(db_session: AsyncSession, owner_id: Any, vin: str) -> str:
    return await _car(db_session, owner_id, vin, "electric", "gasoline")


async def _charge(db_session: AsyncSession, vin: str, label: str) -> None:
    db_session.add(
        FuelRecord(
            vin=vin,
            date=date(2026, 9, 2),
            odometer_km=Decimal("5100"),
            kwh=Decimal("20.000"),
            cost=Decimal("6.00"),
            is_full_tank=False,
            fuel_type_used=label,
        )
    )
    await db_session.commit()


async def _petrol_tagged_electric(db_session: AsyncSession, vin: str) -> None:
    db_session.add(
        FuelRecord(
            vin=vin,
            date=date(2026, 9, 1),
            odometer_km=Decimal("5000"),
            liters=Decimal("30.000"),
            cost=Decimal("51.00"),
            is_full_tank=True,
            fuel_type_used="electric",
        )
    )
    await db_session.commit()


async def _labels(db_session: AsyncSession, vin: str) -> list[str | None]:
    db_session.expire_all()
    rows = await db_session.execute(select(FuelRecord.fuel_type_used).where(FuelRecord.vin == vin))
    return list(rows.scalars())


async def _post_json(
    client: AsyncClient, headers: dict, vin: str, payload: dict
) -> tuple[int, int]:
    r = await client.post(
        f"/api/import/vehicles/{vin}/json",
        headers=headers,
        files={"file": ("vehicle.json", json.dumps(payload).encode(), "application/json")},
        data={"skip_duplicates": "true"},
    )
    assert r.status_code == 200, r.text
    fuel = r.json()["fuel_records"]
    return fuel["success_count"], fuel["skipped_count"]


async def _post_csv(client: AsyncClient, headers: dict, vin: str, body: str) -> tuple[int, int]:
    r = await client.post(
        f"/api/import/vehicles/{vin}/fuel/csv",
        headers=headers,
        files={"file": ("fuel.csv", BytesIO(body.encode()), "text/csv")},
        data={"skip_duplicates": "true"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    return data["success_count"], data["skipped_count"]


async def _json_export(client: AsyncClient, headers: dict, vin: str, version: str) -> dict:
    r = await client.get(f"/api/export/vehicles/{vin}/json", headers=headers)
    assert r.status_code == 200, r.text
    exported = r.json()
    assert exported["export_version"] == "11"
    return {
        "export_version": version,
        "units": exported["units"],
        "vehicle": exported["vehicle"],
        "fuel_records": exported["fuel_records"],
    }


# What a JSON v8 fuel row carried: no kWh, no vehicle fuels.
_V8_FUEL_KEYS = frozenset(
    {
        "date",
        "odometer_km",
        "liters",
        "price_per_unit",
        "price_basis",
        "rebate",
        "cost",
        "is_full_tank",
        "missed_fillup",
        "is_hauling",
        "fuel_type_used",
        "octane",
        "diesel_grade",
        "notes",
    }
)


async def _csv_export(client: AsyncClient, headers: dict, vin: str, version: str) -> str:
    r = await client.get(f"/api/export/vehicles/{vin}/fuel/csv?units=metric", headers=headers)
    assert r.status_code == 200, r.text
    header, *rows = r.text.splitlines()
    assert all(row.startswith("10,") for row in rows)
    return "\n".join([header, *(f"{version},{row.split(',', 1)[1]}" for row in rows)]) + "\n"


async def test_an_old_json_export_brings_the_petrol_in_as_petrol(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], "PLUGLBLJSONOLD001")
    await _petrol_tagged_electric(db_session, source)
    old = await _json_export(client, auth_headers, source, "9")
    target = await _rex(db_session, test_user["id"], "PLUGLBLJSONOLD002")

    assert await _post_json(client, auth_headers, target, old) == (1, 0)
    assert await _labels(db_session, target) == ["gasoline"]


async def test_an_old_json_export_over_the_repaired_row_is_a_duplicate(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    vin = await _rex(db_session, test_user["id"], "PLUGLBLJSONDUP001")
    await _petrol_tagged_electric(db_session, vin)
    old = await _json_export(client, auth_headers, vin, "9")
    # What migration 171 does to the stored row.
    await db_session.execute(
        update(FuelRecord).where(FuelRecord.vin == vin).values(fuel_type_used="gasoline")
    )
    await db_session.commit()

    assert await _post_json(client, auth_headers, vin, old) == (0, 1)
    assert await _labels(db_session, vin) == ["gasoline"]


# "10" is the first version that restores as written, so it catches `<` turning
# into `<=`; "11" is today's, the one a string compare gets wrong.
@pytest.mark.parametrize("version", ["10", "11"], ids=["threshold", "current"])
async def test_a_v10_or_later_json_export_keeps_a_deliberate_electric(
    version: str, client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], f"PLUGLBLJSN{version:0>2}SRC01")
    await _petrol_tagged_electric(db_session, source)
    current = await _json_export(client, auth_headers, source, version)
    target = await _rex(db_session, test_user["id"], f"PLUGLBLJSN{version:0>2}DST01")

    assert await _post_json(client, auth_headers, target, current) == (1, 0)
    assert await _labels(db_session, target) == ["electric"]
    assert await _post_json(client, auth_headers, target, current) == (0, 1)


async def test_an_old_csv_export_brings_the_petrol_in_as_petrol(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], "PLUGLBLCSVOLD0001")
    await _petrol_tagged_electric(db_session, source)
    old = await _csv_export(client, auth_headers, source, "8")
    target = await _rex(db_session, test_user["id"], "PLUGLBLCSVOLD0002")

    assert await _post_csv(client, auth_headers, target, old) == (1, 0)
    assert await _labels(db_session, target) == ["gasoline"]


# Same pair for the CSV: "9" is the threshold, "10" today's ("10" < "9" as text).
@pytest.mark.parametrize("version", ["9", "10"], ids=["threshold", "current"])
async def test_a_v9_or_later_csv_export_keeps_a_deliberate_electric(
    version: str, client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], f"PLUGLBLCSV{version:0>2}SRC01")
    await _petrol_tagged_electric(db_session, source)
    current = await _csv_export(client, auth_headers, source, version)
    target = await _rex(db_session, test_user["id"], f"PLUGLBLCSV{version:0>2}DST01")

    assert await _post_csv(client, auth_headers, target, current) == (1, 0)
    assert await _labels(db_session, target) == ["electric"]


async def test_an_old_json_charge_with_no_kwh_is_still_a_duplicate(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    vin = await _car(db_session, test_user["id"], "PLUGLBLJSONV8CHG1", "gasoline", "electric")
    await _charge(db_session, vin, "gasoline")
    exported = await _json_export(client, auth_headers, vin, "8")
    v8 = {
        "export_version": "8",
        "units": exported["units"],
        "vehicle": {"vin": vin},
        "fuel_records": [
            {key: value for key, value in row.items() if key in _V8_FUEL_KEYS}
            for row in exported["fuel_records"]
        ],
    }
    # What migration 171 does to the stored charge.
    await db_session.execute(
        update(FuelRecord).where(FuelRecord.vin == vin).values(fuel_type_used="electric")
    )
    await db_session.commit()

    assert await _post_json(client, auth_headers, vin, v8) == (0, 1)
    assert await _labels(db_session, vin) == ["electric"]


async def test_a_car_made_a_plug_in_later_still_matches_its_old_backup(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    vin = await _car(db_session, test_user["id"], "PLUGLBLJSONHYB001", "hybrid", "electric")
    await _charge(db_session, vin, "hybrid")
    old = await _json_export(client, auth_headers, vin, "9")
    # Migration 171 passed it by as a plain hybrid; the owner fixes the car afterwards.
    await db_session.execute(
        update(Vehicle)
        .where(Vehicle.vin == vin)
        .values(fuel_type="plugin_hybrid", fuel_type_secondary=None)
    )
    await db_session.commit()

    assert await _post_json(client, auth_headers, vin, old) == (0, 1)
    assert await _labels(db_session, vin) == ["hybrid"]


async def test_an_old_backup_settles_by_its_own_car_on_one_set_up_without_a_second_fuel(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], "PLUGLBLJSONSRC001")
    await _petrol_tagged_electric(db_session, source)
    old = await _json_export(client, auth_headers, source, "9")
    target = await _car(db_session, test_user["id"], "PLUGLBLJSONEV0001", "electric", None)

    assert await _post_json(client, auth_headers, target, old) == (1, 0)
    assert await _labels(db_session, target) == ["gasoline"]


async def test_an_old_backups_missed_fill_up_isnt_taken_for_a_missed_charge(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    vin = await _car(db_session, test_user["id"], "PLUGLBLJSONMISS01", "gasoline", "electric")
    db_session.add(
        FuelRecord(
            vin=vin,
            date=date(2026, 9, 3),
            odometer_km=Decimal("5200"),
            is_full_tank=False,
            missed_fillup=True,
            fuel_type_used="gasoline",
        )
    )
    await db_session.commit()
    old = await _json_export(client, auth_headers, vin, "9")
    # The car now holds a missed charge on that day and reading instead.
    await db_session.execute(
        update(FuelRecord).where(FuelRecord.vin == vin).values(fuel_type_used="electric")
    )
    await db_session.commit()

    assert await _post_json(client, auth_headers, vin, old) == (1, 0)
    assert set(await _labels(db_session, vin)) == {"electric", "gasoline"}


async def test_a_csv_with_no_version_keeps_its_labels(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    vin = await _rex(db_session, test_user["id"], "PLUGLBLCSVNOVER01")
    body = (
        "Date,Odometer (km),Liters,Price Per Liter,Total Cost,Full Tank,Fuel Type Used\n"
        "2026-09-01,5000,30.0,1.70,51.00,True,electric\n"
    )

    assert await _post_csv(client, auth_headers, vin, body) == (1, 0)
    assert await _labels(db_session, vin) == ["electric"]

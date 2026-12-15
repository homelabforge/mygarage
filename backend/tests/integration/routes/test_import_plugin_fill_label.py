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


async def _rex(db_session: AsyncSession, owner_id: Any, vin: str) -> str:
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=owner_id,
            nickname=vin,
            vehicle_type="Car",
            year=2019,
            make="Test",
            model="REx",
            fuel_type="electric",
            fuel_type_secondary="gasoline",
        )
    )
    await db_session.commit()
    return vin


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
    assert exported["export_version"] == "10"
    return {
        "export_version": version,
        "units": exported["units"],
        "fuel_records": exported["fuel_records"],
    }


async def _csv_export(client: AsyncClient, headers: dict, vin: str, version: str) -> str:
    r = await client.get(f"/api/export/vehicles/{vin}/fuel/csv?units=metric", headers=headers)
    assert r.status_code == 200, r.text
    header, *rows = r.text.splitlines()
    assert all(row.startswith("9,") for row in rows)
    return "\n".join([header, *(f"{version}{row[1:]}" for row in rows)]) + "\n"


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


async def test_a_current_json_export_keeps_a_deliberate_electric(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], "PLUGLBLJSONNEW001")
    await _petrol_tagged_electric(db_session, source)
    current = await _json_export(client, auth_headers, source, "10")
    target = await _rex(db_session, test_user["id"], "PLUGLBLJSONNEW002")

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


async def test_a_current_csv_export_keeps_a_deliberate_electric(
    client: AsyncClient, auth_headers, test_user, db_session: AsyncSession
):
    source = await _rex(db_session, test_user["id"], "PLUGLBLCSVNEW0001")
    await _petrol_tagged_electric(db_session, source)
    current = await _csv_export(client, auth_headers, source, "9")
    target = await _rex(db_session, test_user["id"], "PLUGLBLCSVNEW0002")

    assert await _post_csv(client, auth_headers, target, current) == (1, 0)
    assert await _labels(db_session, target) == ["electric"]

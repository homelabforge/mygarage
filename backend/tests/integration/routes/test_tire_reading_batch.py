"""A tire check: one reading per mounted tire, saved whole or not at all.

`POST /api/vehicles/{vin}/tires/readings` is what Quick Entry's tire check and
the Tires tab's "Check tires" send. Each entry names the corner the client
showed the tire at, so a tire that moved, went to storage or was retired since
the check opened refuses the whole check instead of logging against the wrong
corner.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, event, func, select
from sqlalchemy.exc import OperationalError

import app.services.tire_service as tire_service_module
from app.models.odometer import OdometerRecord
from app.models.reminder import Reminder
from app.models.tire import Tire, TireReading
from app.models.vehicle import Vehicle
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils.household_time import household_today

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

CORNERS = ("FL", "FR", "RL", "RR")


async def _mount_four(
    client: AsyncClient, headers: dict[str, str], vin: str, **fl_fields: Any
) -> dict[str, int]:
    """Mount a tire on each corner a month ago; extra fields go to FL."""
    mounted_on = (household_today() - timedelta(days=30)).isoformat()
    ids: dict[str, int] = {}
    for corner in CORNERS:
        extra = fl_fields if corner == "FL" else {}
        r = await client.post(
            f"/api/vehicles/{vin}/tires/create-and-mount",
            headers=headers,
            json={
                "vin": vin,
                "position": corner,
                "brand": "Test",
                "mounted_on": mounted_on,
                **extra,
            },
        )
        assert r.status_code == 201, r.text
        ids[corner] = r.json()["id"]
    return ids


def _check(ids: dict[str, int], *, recorded_at: str | None = None, **fields: Any) -> dict[str, Any]:
    """A check of every corner at 241.32 kPa (35 psi)."""
    return {
        "recorded_at": recorded_at or household_today().isoformat(),
        "readings": [
            {"tire_id": tire_id, "position": corner, "pressure_kpa": "241.32"}
            for corner, tire_id in ids.items()
        ],
        **fields,
    }


async def _readings(db_session, vin: str) -> int:
    await db_session.rollback()
    return (
        await db_session.execute(
            select(func.count()).select_from(TireReading).where(TireReading.vin == vin)
        )
    ).scalar_one()


async def _odometer_rows(db_session, vin: str) -> list[OdometerRecord]:
    await db_session.rollback()
    return list(
        (
            await db_session.execute(
                select(OdometerRecord).where(
                    OdometerRecord.vin == vin, OdometerRecord.date == household_today()
                )
            )
        )
        .scalars()
        .all()
    )


def _url(vin: str) -> str:
    return f"/api/vehicles/{vin}/tires/readings"


async def test_batch_writes_a_reading_per_tire(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids, odometer_km="50000"))

    assert r.status_code == 201, r.text
    assert {t["id"] for t in r.json()["tires"]} == set(ids.values())
    await db_session.rollback()
    tires = (await db_session.execute(select(Tire).where(Tire.vin == vin))).scalars().all()
    assert {t.position: t.pressure_kpa for t in tires} == dict.fromkeys(CORNERS, Decimal("241.32"))
    readings = (
        (await db_session.execute(select(TireReading).where(TireReading.vin == vin)))
        .scalars()
        .all()
    )
    assert sorted((r.tire_id, r.recorded_at, r.position) for r in readings) == sorted(
        (tire_id, household_today(), corner) for corner, tire_id in ids.items()
    )


async def test_batch_publishes_the_odometer_once(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    assert await _odometer_rows(db_session, vin) == []

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids, odometer_km="50000"))

    assert r.status_code == 201, r.text
    rows = await _odometer_rows(db_session, vin)
    assert [row.odometer_km for row in rows] == [Decimal("50000")]


async def test_batch_refuses_whole_when_one_tire_is_retired(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    """Retired today: a single reading still takes the retire day, a check doesn't."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    today = household_today().isoformat()
    r = await client.post(
        f"/api/vehicles/{vin}/tires/{ids['RR']}/retire",
        headers=auth_headers,
        json={"dismounted_on": today},
    )
    assert r.status_code == 200, r.text

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids, odometer_km="50000"))

    assert r.status_code == 409, r.text
    assert r.json()["detail"].startswith("RR: ")
    assert await _readings(db_session, vin) == 0
    assert await _odometer_rows(db_session, vin) == []


async def test_batch_refuses_a_retired_tire_that_kept_its_position(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    """A legacy row: retired but still holding its corner. Only `retired_on` catches it."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    tire = await db_session.get(Tire, ids["RR"])
    assert tire is not None
    tire.retired_on = household_today()
    await db_session.commit()

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids))

    assert r.status_code == 409, r.text
    assert r.json()["detail"].startswith("RR: ")
    assert await _readings(db_session, vin) == 0


async def test_batch_refuses_a_tire_that_moved(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    """Rotated on another device after the check opened: the old corners are stale."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    r = await client.post(
        f"/api/vehicles/{vin}/tires/rotate",
        headers=auth_headers,
        json={
            "moves": [
                {"tire_id": ids["FL"], "position": "RR"},
                {"tire_id": ids["RR"], "position": "FL"},
            ]
        },
    )
    assert r.status_code == 200, r.text

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids))

    assert r.status_code == 409, r.text
    assert r.json()["detail"].startswith("FL: ")
    assert await _readings(db_session, vin) == 0


async def test_batch_refuses_a_tire_now_in_storage(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    r = await client.post(
        f"/api/vehicles/{vin}/tires/{ids['FR']}/dismount", headers=auth_headers, json={}
    )
    assert r.status_code == 200, r.text

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids))

    assert r.status_code == 409, r.text
    assert r.json()["detail"].startswith("FR: ")
    assert await _readings(db_session, vin) == 0


async def test_batch_refuses_a_tire_of_another_vehicle(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    # A second vehicle of the same owner's, so nothing lands on the shared one.
    other = Vehicle(
        vin="OTH" + uuid.uuid4().hex[:14].upper(),
        user_id=own_vehicle.user_id,
        nickname="Elsewhere",
        vehicle_type="Car",
    )
    db_session.add(other)
    await db_session.commit()
    other_vin = other.vin
    try:
        r = await client.post(
            f"/api/vehicles/{other_vin}/tires",
            headers=auth_headers,
            json={"vin": other_vin, "brand": "Elsewhere"},
        )
        assert r.status_code == 201, r.text
        body = _check(ids)
        body["readings"][0]["tire_id"] = r.json()["id"]

        r = await client.post(_url(vin), headers=auth_headers, json=body)

        assert r.status_code == 404, r.text
        assert r.json()["detail"] == "A tire in this check is no longer on this vehicle"
        assert await _readings(db_session, vin) == 0
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Vehicle).where(Vehicle.vin == other_vin))
        await db_session.commit()


async def test_batch_rolls_back_after_writing_started(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    db_session,
    test_sessionmaker,
    monkeypatch,
):
    """A failure after the first tire's writes takes every write with it."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    real = tire_service_module.sync_low_tread_reminder
    calls = 0

    async def fails_second_time(db, tire):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OperationalError("UPDATE reminders", {}, Exception("disk I/O error"))
        return await real(db, tire)

    monkeypatch.setattr(tire_service_module, "sync_low_tread_reminder", fails_second_time)

    r = await client.post(
        _url(vin),
        headers=auth_headers,
        json=_check(ids, odometer_km="50000")
        | {
            "readings": [
                {
                    "tire_id": tire_id,
                    "position": corner,
                    "tread_depth_mm": "1",
                    "pressure_kpa": "241.32",
                }
                for corner, tire_id in ids.items()
            ]
        },
    )

    assert r.status_code == 503, r.text
    assert calls == 2
    async with test_sessionmaker() as fresh:
        assert (
            await fresh.execute(
                select(func.count()).select_from(TireReading).where(TireReading.vin == vin)
            )
        ).scalar_one() == 0
        pressures = (
            (await fresh.execute(select(Tire.pressure_kpa).where(Tire.vin == vin))).scalars().all()
        )
        assert pressures == [None] * 4
        assert (
            await fresh.execute(
                select(func.count())
                .select_from(OdometerRecord)
                .where(OdometerRecord.vin == vin, OdometerRecord.date == household_today())
            )
        ).scalar_one() == 0
        assert (
            await fresh.execute(
                select(func.count()).select_from(Reminder).where(Reminder.vin == vin)
            )
        ).scalar_one() == 0


async def test_batch_writes_nothing_when_its_answer_fails(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker,
    monkeypatch,
):
    """A failed read of the answer is a failed check, so a retry can't log it twice."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)

    async def fails(*_args, **_kwargs):
        raise OperationalError("SELECT tires", {}, Exception("disk I/O error"))

    monkeypatch.setattr(tire_service_module.TireService, "list_tires", fails)

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids))

    assert r.status_code == 503, r.text
    async with test_sessionmaker() as fresh:
        assert (
            await fresh.execute(
                select(func.count()).select_from(TireReading).where(TireReading.vin == vin)
            )
        ).scalar_one() == 0


async def test_batch_takes_the_lock_once_before_reading(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_engine, monkeypatch
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    order: list[str] = []

    async def recording(db, locked_vin):
        order.append("lock")
        await lock_vehicle_for_write(db, locked_vin)

    def statements(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("SELECT") and "FROM tires" in statement:
            order.append("select tires")

    monkeypatch.setattr(tire_service_module, "lock_vehicle_for_write", recording)
    event.listen(test_engine.sync_engine, "before_cursor_execute", statements)
    try:
        r = await client.post(_url(vin), headers=auth_headers, json=_check(ids))
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", statements)

    assert r.status_code == 201, r.text
    assert order.count("lock") == 1
    assert order.index("lock") < order.index("select tires")


async def test_batch_rejects_an_entry_measuring_nothing(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    body = _check(ids)
    body["readings"][1] = {"tire_id": ids["FR"], "position": "FR"}

    r = await client.post(_url(vin), headers=auth_headers, json=body)

    assert r.status_code == 422, r.text
    (problem,) = r.json()["details"]
    assert problem["loc"] == ["body", "readings", "1"]
    assert problem["msg"] == "Value error, A reading needs a tread depth, a pressure, or both"
    assert await _readings(db_session, vin) == 0


async def test_batch_names_the_entry_of_an_out_of_range_figure(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    """The bound lands on the entry's own field, with its number, so the check can name the corner."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    body = _check(ids)
    body["readings"][2]["pressure_kpa"] = "2482"

    r = await client.post(_url(vin), headers=auth_headers, json=body)

    assert r.status_code == 422, r.text
    (problem,) = r.json()["details"]
    assert problem["loc"] == ["body", "readings", "2", "pressure_kpa"]
    assert problem["type"] == "less_than_equal"
    assert problem["ctx"] == {"le": 1000}
    assert await _readings(db_session, vin) == 0


async def test_batch_rejects_duplicate_tires(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    body = _check(ids)
    body["readings"][1]["tire_id"] = ids["FL"]

    r = await client.post(_url(vin), headers=auth_headers, json=body)

    assert r.status_code == 422, r.text
    assert await _readings(db_session, vin) == 0


async def test_batch_raises_low_tread_reminder(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin, min_tread_mm="3")
    body = _check(ids)
    body["readings"][0]["tread_depth_mm"] = "2"

    r = await client.post(_url(vin), headers=auth_headers, json=body)

    assert r.status_code == 201, r.text
    await db_session.rollback()
    live = (
        (
            await db_session.execute(
                select(Reminder.tire_id).where(
                    Reminder.vin == vin,
                    Reminder.source == "low_tread",
                    Reminder.status == "pending",
                )
            )
        )
        .scalars()
        .all()
    )
    assert live == [ids["FL"]]


async def test_batch_refuses_hours_on_a_distance_vehicle(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session
):
    """The same refusal the single reading gives."""
    vin = own_vehicle.vin
    ids = await _mount_four(client, auth_headers, vin)
    single = await client.post(
        f"/api/vehicles/{vin}/tires/{ids['FL']}/readings",
        headers=auth_headers,
        json={
            "recorded_at": household_today().isoformat(),
            "pressure_kpa": "241.32",
            "engine_hours": "10",
        },
    )

    r = await client.post(_url(vin), headers=auth_headers, json=_check(ids, engine_hours="10"))

    assert single.status_code == 422
    assert (r.status_code, r.json()["detail"]) == (single.status_code, single.json()["detail"])
    assert await _readings(db_session, vin) == 0


async def test_batch_needs_write_access(client: AsyncClient, owned_vehicle, reader_headers):
    r = await client.post(
        _url(owned_vehicle.vin),
        headers=reader_headers,
        json={
            "recorded_at": household_today().isoformat(),
            "readings": [{"tire_id": 1, "position": "FL", "pressure_kpa": "241.32"}],
        },
    )

    assert r.status_code == 403

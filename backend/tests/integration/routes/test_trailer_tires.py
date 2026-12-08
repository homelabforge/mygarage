"""Trailer tires and brakes take no odometer and no hour meter.

A trailer has neither, so whatever its usage settings say, every tire and
brake write refuses both figures. Each vehicle gets a unique VIN and is
deleted in `finally`, since the suite shares one database.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.brake import BrakeMeasurement
from app.models.hours import HoursRecord
from app.models.odometer import OdometerRecord
from app.models.reminder import Reminder
from app.models.tire import TireReading
from app.models.vehicle import Vehicle
from app.services import brake_service
from app.services.brake_service import BrakeService
from app.services.usage_axis import NO_USAGE_ON_TRAILER
from app.utils.household_time import household_today

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

Headers = dict[str, str]
DAY = "2026-06-21"


def _vin() -> str:
    return ("TRT" + uuid.uuid4().hex.upper())[:17]


async def _vehicle(client: AsyncClient, headers: Headers, vehicle_type: str, **extra: Any) -> str:
    vin = _vin()
    body = {"vin": vin, "nickname": f"TRT {vin[-4:]}", "vehicle_type": vehicle_type} | extra
    response = await client.post("/api/vehicles", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return vin


async def _drop(db: AsyncSession, vin: str) -> None:
    await db.rollback()
    await db.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db.commit()


async def _mounted(
    client: AsyncClient, headers: Headers, vin: str, position: str, **extra: str
) -> dict:
    response = await client.post(
        f"/api/vehicles/{vin}/tires/create-and-mount",
        headers=headers,
        json={"vin": vin, "position": position, "tread_depth_mm": "8.0"} | extra,
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _count(db: AsyncSession, model: Any, vin: str) -> int:
    db.expire_all()
    return (
        await db.execute(select(func.count()).select_from(model).where(model.vin == vin))
    ).scalar_one()


async def _log_brakes(client: AsyncClient, headers: Headers, vin: str, **figure: str) -> Response:
    return await client.post(
        f"/api/vehicles/{vin}/brakes/measurements",
        headers=headers,
        json={
            "recorded_at": DAY,
            "corners": [{"position": "FL", "inner_pad_mm": "6"}],
            **figure,
        },
    )


async def test_a_trailer_tire_list_tracks_nothing(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        listed = await client.get(f"/api/vehicles/{vin}/tires", headers=auth_headers)
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert (body["tracks_distance"], body["tracks_hours"]) == (False, False)
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_tire_reading_refuses_an_odometer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        tire = await _mounted(client, auth_headers, vin, "FL")
        readings = await _count(db_session, TireReading, vin)
        refused = await client.post(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings",
            headers=auth_headers,
            json={"recorded_at": DAY, "tread_depth_mm": "7.0", "odometer_km": "1200"},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER
        assert await _count(db_session, TireReading, vin) == readings
        assert await _count(db_session, OdometerRecord, vin) == 0
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_tire_reading_refuses_hours(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # The secondary switch would give a motor vehicle an hour meter. Not a trailer.
    vin = await _vehicle(client, auth_headers, "Trailer", secondary_usage_enabled=True)
    try:
        tire = await _mounted(client, auth_headers, vin, "SL")
        readings = await _count(db_session, TireReading, vin)
        refused = await client.post(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings",
            headers=auth_headers,
            json={"recorded_at": DAY, "tread_depth_mm": "7.0", "engine_hours": "120.0"},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER
        assert await _count(db_session, TireReading, vin) == readings
        assert await _count(db_session, HoursRecord, vin) == 0
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_brake_measurement_refuses_an_odometer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # A fifth wheel with no trailer details reads as a tandem: front and rear axles.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        refused = await _log_brakes(client, auth_headers, vin, odometer_km="1200")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER
        assert await _count(db_session, BrakeMeasurement, vin) == 0
        assert await _count(db_session, OdometerRecord, vin) == 0
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_brake_measurement_refuses_hours(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel", secondary_usage_enabled=True)
    try:
        refused = await _log_brakes(client, auth_headers, vin, engine_hours="120.0")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER
        assert await _count(db_session, BrakeMeasurement, vin) == 0
        assert await _count(db_session, HoursRecord, vin) == 0
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize(
    ("vehicle_type", "usage_unit", "figure", "detail"),
    [
        ("ATV", "hours", {"odometer_km": "1200"}, brake_service.UNTRACKED_DISTANCE),
        ("Car", "distance", {"engine_hours": "120.0"}, brake_service.UNTRACKED_HOURS),
    ],
    ids=["odometer_on_hours", "hours_on_distance"],
)
async def test_a_motor_vehicle_keeps_its_brake_messages(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    vehicle_type: str,
    usage_unit: str,
    figure: dict[str, str],
    detail: str,
) -> None:
    # Only a trailer gets the "leave both blank" copy. test_tire_hours pins the tire side.
    vin = await _vehicle(client, auth_headers, vehicle_type, usage_unit=usage_unit)
    try:
        refused = await _log_brakes(client, auth_headers, vin, **figure)
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == detail
        assert await _count(db_session, BrakeMeasurement, vin) == 0
    finally:
        await _drop(db_session, vin)


async def _old_hours_wear(db: AsyncSession, vin: str, today: dt.date) -> None:
    """FL from 10 to 8 mm over 100 days and 100 hours, stored before trailers lost the hour meter."""
    for day, hours, pad in ((today - dt.timedelta(days=100), "100", "10"), (today, "200", "8")):
        db.add(
            BrakeMeasurement(
                vin=vin,
                position="FL",
                recorded_at=day,
                engine_hours=Decimal(hours),
                inner_pad_mm=Decimal(pad),
            )
        )
    await db.commit()


async def _front_reminders(db: AsyncSession, vin: str) -> list[str]:
    db.expire_all()
    rows = await db.execute(
        select(Reminder.title).where(
            Reminder.vin == vin,
            Reminder.source == "low_brakes_front",
            Reminder.status == "pending",
        )
    )
    return list(rows.scalars().all())


async def test_the_daily_brake_pass_projects_nothing_on_a_trailer(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same old hour meter figures on both. The car still wears on them; the
    # trailer has no meter now, so the 08:00 pass can't raise off them.
    trailer = await _vehicle(client, auth_headers, "FifthWheel", usage_unit="hours")
    car = await _vehicle(client, auth_headers, "Car", usage_unit="hours")
    try:
        # Hydraulic keeps the trailer's axles on disc, so its pad figures still count.
        details = await client.post(
            f"/api/vehicles/{trailer}/trailer",
            headers=auth_headers,
            json={"vin": trailer, "axle_count": 2, "brake_type": "Hydraulic"},
        )
        assert details.status_code == 201, details.text
        today = household_today()
        for vin in (trailer, car):
            await _old_hours_wear(db_session, vin, today)

        # Worn out 250 days on, so due soon by day 200.
        monkeypatch.setattr(
            brake_service, "household_today", lambda: today + dt.timedelta(days=200)
        )
        for vin in (trailer, car):
            await BrakeService(db_session).raise_reminders_for(vin)
            await db_session.commit()

        assert await _front_reminders(db_session, car) == ["Front brake pads low"]
        assert await _front_reminders(db_session, trailer) == []
    finally:
        await _drop(db_session, trailer)
        await _drop(db_session, car)


# -- Wear and distance: no odometer, so no estimate ----------------------------------

#: Every figure an odometer feeds. None of them means anything on a trailer.
_USAGE_FIGURES = (
    "projected_km_remaining",
    "projected_usage_remaining",
    "projected_wear_date",
    "distance_km",
    "usage_on_tire",
    "known_distance_km",
    "known_usage",
    "known_distance_since",
    "known_usage_since",
)


async def _read(
    client: AsyncClient,
    headers: Headers,
    vin: str,
    tire_id: int,
    day: str,
    tread: str,
    **figure: str,
) -> None:
    response = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings",
        headers=headers,
        json={"recorded_at": day, "tread_depth_mm": tread, **figure},
    )
    assert response.status_code == 201, response.text


async def _card(client: AsyncClient, headers: Headers, vin: str, tire_id: int) -> dict[str, Any]:
    listed = await client.get(f"/api/vehicles/{vin}/tires", headers=headers)
    assert listed.status_code == 200, listed.text
    return next(tire for tire in listed.json()["tires"] if tire["id"] == tire_id)


async def test_a_trailer_tire_with_two_readings_says_no_odometer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        tire = await _mounted(client, auth_headers, vin, "FL", mounted_on="2026-01-01")
        await _read(client, auth_headers, vin, tire["id"], "2026-01-01", "8.0")
        await _read(client, auth_headers, vin, tire["id"], "2026-06-01", "7.0")

        card = await _card(client, auth_headers, vin, tire["id"])
        assert (card["wear_status"], card["distance_status"]) == (
            "usage_not_tracked",
            "usage_not_tracked",
        )
        # Its mount has no odometer and never will, so there's no period to go fix.
        assert card["blocking_period_ids"] == []
        assert card["projected_km_remaining"] is None
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_tire_keeps_its_thickness_statuses(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Neither needs an odometer: no minimum to wear to, and worn out already.
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        unset = await _mounted(client, auth_headers, vin, "SL")
        cleared = await client.put(
            f"/api/vehicles/{vin}/tires/{unset['id']}",
            headers=auth_headers,
            json={"min_tread_mm": None},
        )
        assert cleared.status_code == 200, cleared.text
        worn = await _mounted(
            client, auth_headers, vin, "SR", tread_depth_mm="2.0", min_tread_mm="2.0"
        )

        unset_card = await _card(client, auth_headers, vin, unset["id"])
        assert (unset_card["wear_status"], unset_card["distance_status"]) == (
            "no_minimum_set",
            "usage_not_tracked",
        )
        worn_card = await _card(client, auth_headers, vin, worn["id"])
        assert (worn_card["wear_status"], worn_card["below_threshold"]) == (
            "at_or_below_minimum",
            True,
        )
        # Replace now, but "0 km left" would still be an odometer figure.
        assert worn_card["projected_km_remaining"] is None
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_spare_reads_spare_only(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "TravelTrailer")
    try:
        spare = await _mounted(client, auth_headers, vin, "SPARE")
        card = await _card(client, auth_headers, vin, spare["id"])
        assert (card["wear_status"], card["distance_status"]) == ("usage_not_tracked", "spare_only")
    finally:
        await _drop(db_session, vin)


async def test_a_car_turned_trailer_stops_projecting_off_its_old_odometers(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # The odometer figures stay stored from its car days, they just stop counting.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        tire = await _mounted(
            client, auth_headers, vin, "FL", mounted_on="2026-01-01", mounted_odometer_km="1000"
        )
        await _read(client, auth_headers, vin, tire["id"], "2026-01-01", "8.0", odometer_km="1000")
        await _read(client, auth_headers, vin, tire["id"], "2026-02-01", "7.0", odometer_km="6000")
        as_car = await _card(client, auth_headers, vin, tire["id"])
        assert (as_car["wear_status"], as_car["distance_status"]) == ("projected", "complete")
        assert [name for name in _USAGE_FIGURES if as_car[name] is None] == []

        retyped = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"vehicle_type": "FifthWheel"}
        )
        assert retyped.status_code == 200, retyped.text

        as_trailer = await _card(client, auth_headers, vin, tire["id"])
        assert (as_trailer["wear_status"], as_trailer["distance_status"]) == (
            "usage_not_tracked",
            "usage_not_tracked",
        )
        assert {name: as_trailer[name] for name in _USAGE_FIGURES} == dict.fromkeys(_USAGE_FIGURES)
        assert as_trailer["blocking_period_ids"] == []
    finally:
        await _drop(db_session, vin)

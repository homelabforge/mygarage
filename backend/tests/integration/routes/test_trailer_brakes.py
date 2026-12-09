"""Trailer brakes follow the trailer: its axles, its brake type, and axles with no brakes.

The axles come from the layout (single, tandem, triple), each starts as the
trailer's Brake Type says until someone saves Axle setup, and an axle can be
set to no brakes. Motor vehicles keep their disc default and never get no
brakes. Each vehicle gets a unique VIN and is deleted in `finally`, since the
suite shares one database.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

import app.routes.vehicles as vehicles_route
import app.services.brake_service as brake_service_module
import app.services.vehicle_service as vehicle_service_module
from app.constants.wheel_layouts import VehicleWheels
from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark
from app.models.reminder import Reminder
from app.models.vehicle import Vehicle
from app.services import maintenance_service
from app.services.brake_service import BrakeService
from app.services.usage_axis import NO_USAGE_ON_TRAILER, VehicleAxes
from app.services.vehicle_lock import LOCK_BUSY_DETAIL, lock_vehicle_for_write
from tests._logged import CaplogOnly, problems

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

Headers = dict[str, str]
NO_BRAKES = "This axle has no brakes"
NO_BRAKES_ON_TRAILER = "This trailer has no brakes. Set its Brake Type first."
#: Drum shoes, on the usual 1.50 / 5.00 limits: OK above 2.38, due soon at or under it.
OK_SHOE = {"shoe_mm": "4.0"}
LOW_SHOE = {"shoe_mm": "2.0"}


def _vin() -> str:
    return ("TRB" + uuid.uuid4().hex.upper())[:17]


async def _vehicle(client: AsyncClient, headers: Headers, vehicle_type: str) -> str:
    vin = _vin()
    body = {"vin": vin, "nickname": f"TRB {vin[-4:]}", "vehicle_type": vehicle_type}
    response = await client.post("/api/vehicles", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return vin


async def _drop(db: AsyncSession, vin: str) -> None:
    await db.rollback()
    await db.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db.commit()


async def _trailer(client: AsyncClient, headers: Headers, vin: str, **details: Any) -> None:
    """The trailer's first save of its details."""
    response = await client.post(
        f"/api/vehicles/{vin}/trailer", headers=headers, json={"vin": vin, **details}
    )
    assert response.status_code == 201, response.text


async def _retrailer(client: AsyncClient, headers: Headers, vin: str, **details: Any) -> None:
    response = await client.put(f"/api/vehicles/{vin}/trailer", headers=headers, json=details)
    assert response.status_code == 200, response.text


async def _retype(client: AsyncClient, headers: Headers, vin: str, **fields: Any) -> None:
    response = await client.put(f"/api/vehicles/{vin}", headers=headers, json=fields)
    assert response.status_code == 200, response.text


async def _overview(client: AsyncClient, headers: Headers, vin: str) -> dict[str, Any]:
    response = await client.get(f"/api/vehicles/{vin}/brakes", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _axles(body: dict[str, Any]) -> list[tuple[str, str, bool]]:
    return [(a["axle"], a["brake_type"], a["configured"]) for a in body["axles"]]


def _positions(body: dict[str, Any]) -> list[str]:
    return [c["position"] for c in body["corners"]]


def _corner(body: dict[str, Any], position: str) -> dict[str, Any]:
    return next(c for c in body["corners"] if c["position"] == position)


async def _log(
    client: AsyncClient,
    headers: Headers,
    vin: str,
    day: str = "2026-06-01",
    /,
    **corners: dict[str, str],
) -> Response:
    return await client.post(
        f"/api/vehicles/{vin}/brakes/measurements",
        headers=headers,
        json={
            "recorded_at": day,
            "corners": [{"position": p, **figures} for p, figures in corners.items()],
        },
    )


async def _job(client: AsyncClient, headers: Headers, vin: str, *positions: str) -> Response:
    return await client.post(
        f"/api/vehicles/{vin}/brakes/jobs",
        headers=headers,
        json={
            "performed_on": "2026-06-10",
            "friction_replaced": True,
            "corners": [{"position": p} for p in positions],
        },
    )


async def _set_axle(
    client: AsyncClient, headers: Headers, vin: str, axle: str, brake_type: str, **limits: str
) -> Response:
    figures = {"min_thickness_mm": "1.5", "new_thickness_mm": "5"} | limits
    return await client.put(
        f"/api/vehicles/{vin}/brakes/axles/{axle}",
        headers=headers,
        json={"brake_type": brake_type, **figures},
    )


def _measurement_id(body: dict[str, Any], position: str) -> int:
    return _corner(body, position)["measurements"][0]["id"]


async def _reminders(db: AsyncSession, vin: str) -> list[tuple[str, str, str]]:
    """Every brake reminder on the vehicle: (source, status, title), oldest first."""
    db.expire_all()
    rows = await db.execute(
        select(Reminder.source, Reminder.status, Reminder.title)
        .where(Reminder.vin == vin, Reminder.source.like("low_brakes_%"))
        .order_by(Reminder.id)
    )
    return [(source or "", status, title) for source, status, title in rows.all()]


async def _marks(db: AsyncSession, vin: str) -> list[str]:
    db.expire_all()
    rows = await db.execute(
        select(BrakeReminderMark.position)
        .where(BrakeReminderMark.vin == vin)
        .order_by(BrakeReminderMark.position)
    )
    return list(rows.scalars().all())


async def _count(db: AsyncSession, model: Any, vin: str) -> int:
    db.expire_all()
    return (
        await db.execute(select(func.count()).select_from(model).where(model.vin == vin))
    ).scalar_one()


# -- The axles a trailer has, and what they start as -----------------------------


async def test_a_tandem_fifth_wheel_starts_with_drums(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # No trailer details at all: a fifth wheel reads as a tandem with brakes.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        body = await _overview(client, auth_headers, vin)
        assert body["wheel_layout"] == "trailer_tandem"
        assert _axles(body) == [("front", "drum", False), ("rear", "drum", False)]
        assert _positions(body) == ["FL", "FR", "RL", "RR"]
        assert Decimal(body["axles"][0]["min_thickness_mm"]) == Decimal("1.50")
    finally:
        await _drop(db_session, vin)


async def test_a_hydraulic_trailer_starts_with_discs(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "TravelTrailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Hydraulic", axle_count=2)
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("front", "disc", False), ("rear", "disc", False)]
    finally:
        await _drop(db_session, vin)


async def test_a_triple_lists_three_axles_in_order(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, axle_count=3)
        body = await _overview(client, auth_headers, vin)
        assert body["wheel_layout"] == "trailer_triple"
        assert [a["axle"] for a in body["axles"]] == ["front", "middle", "rear"]
        assert _positions(body) == ["FL", "FR", "ML", "MR", "RL", "RR"]

        six = {p: OK_SHOE for p in ("FL", "FR", "ML", "MR", "RL", "RR")}
        logged = await _log(client, auth_headers, vin, **six)
        assert logged.status_code == 201, logged.text
        assert {c["condition"] for c in logged.json()["corners"]} == {"ok"}
        assert _corner(logged.json(), "MR")["axle"] == "middle"
        made = await _job(client, auth_headers, vin, *six)
        assert made.status_code == 201, made.text
        assert all(len(c["jobs"]) == 1 for c in made.json()["corners"])
    finally:
        await _drop(db_session, vin)


async def test_a_single_axle_trailer_has_one_axle(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=1)
        body = await _overview(client, auth_headers, vin)
        assert body["wheel_layout"] == "trailer_single"
        assert _axles(body) == [("single", "drum", False)]
        assert _positions(body) == ["SL", "SR"]
        assert {c["axle"] for c in body["corners"]} == {"single"}
    finally:
        await _drop(db_session, vin)


async def test_a_plain_trailer_without_details_has_no_brakes(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No trailer details, so no Brake Type: a plain Trailer reads as unbraked.
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("single", "none", False)]
        assert body["corners"] == []

        refused = await _log(client, auth_headers, vin, SL=OK_SHOE)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"] == NO_BRAKES
        assert await _count(db_session, BrakeMeasurement, vin) == 0

        # Shoes worn out, stored from before (an import would do the same).
        # Its own history says drum, but the trailer still has no brakes.
        db_session.add(
            BrakeMeasurement(
                vin=vin, position="SL", recorded_at=dt.date(2026, 6, 1), shoe_mm=Decimal("1.0")
            )
        )
        await db_session.commit()
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("single", "none", False)]
        assert (_corner(body, "SL")["wear_status"], _corner(body, "SL")["condition"]) == (
            "no_brakes",
            "unknown",
        )

        # The daily pass logs a vehicle it fails on and carries on, so read the log.
        caplog.set_level(logging.ERROR)
        caplog.clear()
        await BrakeService(db_session).refresh_reminders()
        assert vin not in caplog.text
        assert await _reminders(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_unsaved_shoe_history_keeps_an_axle_drum(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        logged = await _log(client, auth_headers, vin, RL=OK_SHOE)
        assert logged.status_code == 201, logged.text
        # Hydraulic says discs, but nobody set the rear up and its shoes say drums.
        await _trailer(client, auth_headers, vin, brake_type="Hydraulic", axle_count=2)
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("front", "disc", False), ("rear", "drum", False)]
        rl = _corner(body, "RL")
        assert (rl["brake_type"], rl["condition"], Decimal(rl["shoe_mm"])) == (
            "drum",
            "ok",
            Decimal("4.00"),
        )
        # The writes read the same: shoes still go on the rear, pads on the front.
        again = await _log(client, auth_headers, vin, "2026-06-15", RL={"shoe_mm": "3.9"})
        assert again.status_code == 201, again.text
        front = await _log(client, auth_headers, vin, "2026-06-15", FR={"inner_pad_mm": "8"})
        assert front.status_code == 201, front.text
    finally:
        await _drop(db_session, vin)


async def test_a_car_keeps_disc_whatever_its_history(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Guard: only a trailer's unset axle goes by its history. A car starts on disc as ever.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        db_session.add(
            BrakeMeasurement(
                vin=vin, position="RL", recorded_at=dt.date(2026, 6, 1), shoe_mm=Decimal("4.0")
            )
        )
        await db_session.commit()
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("front", "disc", False), ("rear", "disc", False)]
        assert _corner(body, "RL")["wear_status"] == "no_measurements"
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_corner_reads_no_odometer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _log(client, auth_headers, vin, "2026-03-01", RL={"shoe_mm": "4.5"})
        logged = await _log(client, auth_headers, vin, "2026-06-01", RL=OK_SHOE)
        assert logged.status_code == 201, logged.text
        rl = _corner(logged.json(), "RL")
        assert rl["wear_status"] == "usage_not_tracked"
        assert rl["condition"] == "ok"
        assert (
            rl["reading_needed_on"],
            rl["worn_by"],
            rl["projected_wear_date"],
            rl["projected_usage_remaining"],
        ) == (None, None, None, None)
    finally:
        await _drop(db_session, vin)


async def test_old_odometers_do_not_project_on_a_trailer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        for day, km, pad in (("2026-01-01", "10000", "10"), ("2026-04-11", "20000", "9")):
            logged = await client.post(
                f"/api/vehicles/{vin}/brakes/measurements",
                headers=auth_headers,
                json={
                    "recorded_at": day,
                    "odometer_km": km,
                    "corners": [{"position": "FL", "inner_pad_mm": pad}],
                },
            )
            assert logged.status_code == 201, logged.text
        fl = _corner(logged.json(), "FL")
        assert (fl["wear_status"], fl["worn_by"]) == ("projected", "2027-12-02")

        # Those odometers were the car's. A trailer has none, so they say nothing now.
        await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        fl = _corner(await _overview(client, auth_headers, vin), "FL")
        assert fl["wear_status"] == "usage_not_tracked"
        assert (
            fl["projected_wear_date"],
            fl["worn_by"],
            fl["projected_usage_remaining"],
            fl["reading_needed_on"],
        ) == (None, None, None, None)
        # Still read on its pads: the front's own history keeps it disc.
        assert (fl["brake_type"], Decimal(fl["thinnest_mm"])) == ("disc", Decimal("9.00"))
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_brake_edit_refuses_an_odometer(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        logged = await _log(client, auth_headers, vin, FL=OK_SHOE)
        assert logged.status_code == 201, logged.text
        mid = _measurement_id(logged.json(), "FL")
        refused = await client.put(
            f"/api/vehicles/{vin}/brakes/measurements/{mid}",
            headers=auth_headers,
            json={"odometer_km": "1200"},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER

        made = await _job(client, auth_headers, vin, "FR")
        assert made.status_code == 201, made.text
        job_id = _corner(made.json(), "FR")["jobs"][0]["id"]
        refused = await client.put(
            f"/api/vehicles/{vin}/brakes/jobs/{job_id}",
            headers=auth_headers,
            json={"engine_hours": "12.0"},
        )
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == NO_USAGE_ON_TRAILER
    finally:
        await _drop(db_session, vin)


# -- Axles with no brakes ----------------------------------------------------------


async def test_a_none_axle_refuses_new_rows(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        assert (await _set_axle(client, auth_headers, vin, "rear", "none")).status_code == 200
        # A shoe or a pad, a check or a job: no brakes is no brakes, never a 422 or a 500.
        for figures in (OK_SHOE, {"inner_pad_mm": "8"}):
            refused = await _log(client, auth_headers, vin, RL=figures)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"] == NO_BRAKES
        for positions in (("RR",), ("FL", "RR")):
            refused = await _job(client, auth_headers, vin, *positions)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"] == NO_BRAKES
        assert await _count(db_session, BrakeMeasurement, vin) == 0
        assert await _count(db_session, BrakeJob, vin) == 0

        # The front axle still has its brakes.
        assert (await _log(client, auth_headers, vin, FL=OK_SHOE)).status_code == 201
        assert (await _job(client, auth_headers, vin, "FL")).status_code == 201
    finally:
        await _drop(db_session, vin)


async def test_a_none_axle_keeps_its_history(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        mid = _measurement_id((await _log(client, auth_headers, vin, RL=OK_SHOE)).json(), "RL")
        # RR has a job and nothing measured: a job is history too.
        assert (await _job(client, auth_headers, vin, "RR")).status_code == 201
        body = (await _set_axle(client, auth_headers, vin, "rear", "none")).json()
        assert _positions(body) == ["FL", "FR", "RL", "RR"]
        assert len(_corner(body, "RR")["jobs"]) == 1
        rl = _corner(body, "RL")
        assert (rl["brake_type"], rl["wear_status"], rl["condition"]) == (
            "none",
            "no_brakes",
            "unknown",
        )
        assert Decimal(rl["measurements"][0]["shoe_mm"]) == Decimal("4.00")

        url = f"/api/vehicles/{vin}/brakes/measurements/{mid}"
        noted = await client.put(
            url,
            headers=auth_headers,
            json={"notes": "before the axle swap", "recorded_at": "2026-05-30"},
        )
        assert noted.status_code == 200, noted.text
        for figure in ({"shoe_mm": "3.5"}, {"inner_pad_mm": "8"}):
            refused = await client.put(url, headers=auth_headers, json=figure)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"] == NO_BRAKES

        assert (await client.delete(url, headers=auth_headers)).status_code == 204
        # Nothing left, and no brakes, so the corner goes.
        assert _positions(await _overview(client, auth_headers, vin)) == ["FL", "FR", "RR"]
    finally:
        await _drop(db_session, vin)


async def test_a_none_axle_without_history_lists_no_corners(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        body = (await _set_axle(client, auth_headers, vin, "rear", "none")).json()
        assert _positions(body) == ["FL", "FR"]
        # The axle itself stays listed, so it can get its brakes back.
        assert _axles(body) == [("front", "drum", False), ("rear", "none", True)]
    finally:
        await _drop(db_session, vin)


async def test_a_none_setup_takes_no_rotor_or_drum_limit(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        for limit in ({"rotor_min_mm": "20"}, {"drum_max_mm": "230"}):
            refused = await _set_axle(client, auth_headers, vin, "rear", "none", **limit)
            assert refused.status_code == 422, refused.text
            assert "An axle with no brakes has no rotor or drum limit" in refused.text
        assert await _count(db_session, BrakeAxle, vin) == 0
    finally:
        await _drop(db_session, vin)


async def test_no_brakes_is_trailer_only(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    car = await _vehicle(client, auth_headers, "Car")
    trailer = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        refused = await _set_axle(client, auth_headers, car, "front", "none")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == "Only a trailer axle can be set to no brakes"
        assert await _count(db_session, BrakeAxle, car) == 0
        assert (await _overview(client, auth_headers, car))["no_brakes_allowed"] is False
        assert (await _overview(client, auth_headers, trailer))["no_brakes_allowed"] is True
    finally:
        await _drop(db_session, car)
        await _drop(db_session, trailer)


async def test_a_car_reads_a_stored_none_row_as_unset(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        assert (await _set_axle(client, auth_headers, vin, "rear", "none")).status_code == 200
        await _retype(client, auth_headers, vin, vehicle_type="Car")
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("front", "disc", False), ("rear", "disc", False)]
        assert _positions(body) == ["FL", "FR", "RL", "RR"]
        # Kept, in case it goes back to being a trailer.
        db_session.expire_all()
        stored = await db_session.execute(
            select(BrakeAxle.axle, BrakeAxle.brake_type).where(BrakeAxle.vin == vin)
        )
        assert stored.all() == [("rear", "none")]
    finally:
        await _drop(db_session, vin)


async def test_brake_type_none_turns_every_axle_off(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, axle_count=2)
        saved = await _set_axle(
            client, auth_headers, vin, "front", "disc", min_thickness_mm="3", new_thickness_mm="10"
        )
        assert saved.status_code == 200, saved.text
        low = await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        assert _corner(low.json(), "FL")["condition"] == "due_soon"

        await _retrailer(client, auth_headers, vin, brake_type="None")
        body = await _overview(client, auth_headers, vin)
        assert [(a["axle"], a["brake_type"]) for a in body["axles"]] == [
            ("front", "none"),
            ("rear", "none"),
        ]
        # The history stays listed, with nothing to wear.
        assert _positions(body) == ["FL"]
        fl = _corner(body, "FL")
        assert (fl["wear_status"], fl["condition"]) == ("no_brakes", "unknown")
        # The saved disc row is kept, never written over.
        db_session.expire_all()
        types = await db_session.execute(select(BrakeAxle.brake_type).where(BrakeAxle.vin == vin))
        assert types.scalars().all() == ["disc"]
    finally:
        await _drop(db_session, vin)


# -- Axle setup on the axles a vehicle has -----------------------------------------


async def test_axle_setup_refuses_an_axle_the_vehicle_lacks(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    car = await _vehicle(client, auth_headers, "Car")
    trailer = await _vehicle(client, auth_headers, "Trailer")
    try:
        refused = await _set_axle(client, auth_headers, car, "middle", "disc")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == "This vehicle has no middle axle"

        await _trailer(client, auth_headers, trailer, brake_type="Electric", axle_count=1)
        refused = await _set_axle(client, auth_headers, trailer, "front", "drum")
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == "This vehicle has no front axle"
        assert await _count(db_session, BrakeAxle, trailer) == 0
        assert (await _set_axle(client, auth_headers, trailer, "single", "drum")).status_code == 200
    finally:
        await _drop(db_session, car)
        await _drop(db_session, trailer)


@pytest.mark.parametrize("axle", ["front", "rear"])
async def test_a_motor_vehicle_on_none_still_takes_front_and_rear_setup(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession, axle: str
) -> None:
    # Main saved these whatever the layout, so a boat still does. Its overview
    # lists no axles all the same, the ruled exception for a motor vehicle on none.
    vin = await _vehicle(client, auth_headers, "Boat")
    try:
        assert (await _overview(client, auth_headers, vin))["axles"] == []
        saved = await _set_axle(
            client, auth_headers, vin, axle, "disc", min_thickness_mm="3", new_thickness_mm="10"
        )
        assert saved.status_code == 200, saved.text
        db_session.expire_all()
        stored = await db_session.execute(
            select(BrakeAxle.axle, BrakeAxle.brake_type).where(BrakeAxle.vin == vin)
        )
        assert stored.all() == [(axle, "disc")]

        # Middle and single were never a motor vehicle's.
        for other in ("middle", "single"):
            refused = await _set_axle(client, auth_headers, vin, other, "disc")
            assert refused.status_code == 422, refused.text
            assert refused.json()["detail"] == f"This vehicle has no {other} axle"
    finally:
        await _drop(db_session, vin)


async def test_a_car_on_none_keeps_its_front_axle_while_it_has_history(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "8"})
        await _retype(client, auth_headers, vin, wheel_layout="none")
        body = await _overview(client, auth_headers, vin)
        assert _axles(body) == [("front", "disc", False)]
        assert [(c["position"], c["on_layout"]) for c in body["corners"]] == [("FL", False)]
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_on_none_takes_no_front_setup(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Guard: only a motor vehicle keeps main's front and rear. Four axles is none.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=4)
        for axle in ("front", "rear"):
            refused = await _set_axle(client, auth_headers, vin, axle, "drum")
            assert refused.status_code == 422, refused.text
            assert refused.json()["detail"] == f"This vehicle has no {axle} axle"
        assert await _count(db_session, BrakeAxle, vin) == 0
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize(
    ("vehicle_type", "details", "axle"),
    [
        ("Trailer", None, "single"),
        ("FifthWheel", {"brake_type": "None", "axle_count": 2}, "front"),
    ],
    ids=["plain-trailer-no-details", "brake-type-none"],
)
async def test_an_unbraked_trailer_takes_no_axle_setup(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    vehicle_type: str,
    details: dict[str, Any] | None,
    axle: str,
) -> None:
    # Every read says none here, so a saved disc or drum would never show up.
    vin = await _vehicle(client, auth_headers, vehicle_type)
    try:
        if details is not None:
            await _trailer(client, auth_headers, vin, **details)
        for brake_type in ("disc", "drum"):
            refused = await _set_axle(client, auth_headers, vin, axle, brake_type)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"] == NO_BRAKES_ON_TRAILER
        assert await _count(db_session, BrakeAxle, vin) == 0
        assert _axles(await _overview(client, auth_headers, vin))[0] == (axle, "none", False)

        # No brakes still saves, as it always has. It reads the same until the
        # trailer gets a Brake Type, then the saved row wins.
        saved = await _set_axle(client, auth_headers, vin, axle, "none")
        assert saved.status_code == 200, saved.text
        assert _axles(saved.json())[0] == (axle, "none", False)
        db_session.expire_all()
        stored = await db_session.execute(
            select(BrakeAxle.axle, BrakeAxle.brake_type).where(BrakeAxle.vin == vin)
        )
        assert stored.all() == [(axle, "none")]
        if details is None:
            await _trailer(client, auth_headers, vin, brake_type="Electric")
        else:
            await _retrailer(client, auth_headers, vin, brake_type="Electric")
        assert _axles(await _overview(client, auth_headers, vin))[0] == (axle, "none", True)
    finally:
        await _drop(db_session, vin)


async def test_saving_an_untouched_guess_is_no_evidence(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _log(client, auth_headers, vin, "2026-05-01", RL=OK_SHOE)
        low = await _log(client, auth_headers, vin, "2026-06-01", RL=LOW_SHOE)
        assert await _reminders(db_session, vin) == [
            ("low_brakes_rear", "pending", "Rear brake shoes low")
        ]
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{_measurement_id(low.json(), 'RL')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204
        # A delete is no news, so the reminder stays with the OK check left.
        assert [r[1] for r in await _reminders(db_session, vin)] == ["pending"]

        # Saved just as shown: drum, 1.50, 5.00. Nothing about the shoes changed.
        saved = await _set_axle(client, auth_headers, vin, "rear", "drum")
        assert saved.status_code == 200, saved.text
        assert [r[1] for r in await _reminders(db_session, vin)] == ["pending"]
    finally:
        await _drop(db_session, vin)


# -- Reminders on a trailer's axles ------------------------------------------------


async def test_setting_an_axle_to_none_closes_its_reminder(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _log(client, auth_headers, vin, RL=LOW_SHOE)
        assert await _reminders(db_session, vin) == [
            ("low_brakes_rear", "pending", "Rear brake shoes low")
        ]
        assert await _marks(db_session, vin) == ["RL"]

        assert (await _set_axle(client, auth_headers, vin, "rear", "none")).status_code == 200
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_a_middle_axle_raises_its_own_reminder(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, axle_count=3)
        logged = await _log(client, auth_headers, vin, ML=LOW_SHOE)
        assert logged.status_code == 201, logged.text
        assert await _reminders(db_session, vin) == [
            ("low_brakes_middle", "pending", "Middle brake shoes low")
        ]
    finally:
        await _drop(db_session, vin)


async def test_a_single_axle_reminder_has_no_axle_word(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=1)
        logged = await _log(client, auth_headers, vin, SL=LOW_SHOE)
        assert logged.status_code == 201, logged.text
        assert await _reminders(db_session, vin) == [
            ("low_brakes_single", "pending", "Brake shoes low")
        ]
    finally:
        await _drop(db_session, vin)


async def test_the_daily_pass_reads_the_axle_count_and_brake_type(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    triple = await _vehicle(client, auth_headers, "FifthWheel")
    unbraked = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, triple, axle_count=3)
        await _trailer(client, auth_headers, unbraked, axle_count=2, brake_type="None")
        # Worn shoes stored straight in, so only the 08:00 pass can raise off them.
        for vin, position in ((triple, "ML"), (unbraked, "FL")):
            db_session.add(
                BrakeMeasurement(
                    vin=vin,
                    position=position,
                    recorded_at=dt.date(2026, 6, 1),
                    shoe_mm=Decimal("2.0"),
                )
            )
        await db_session.commit()

        seen: list[tuple[str, VehicleWheels]] = []
        corners = BrakeService._corners

        async def spy(self: BrakeService, vin: str, axes: VehicleAxes, wheels: VehicleWheels):
            seen.append((vin, wheels))
            return await corners(self, vin, axes, wheels)

        monkeypatch.setattr(BrakeService, "_corners", spy)
        for vin in (triple, unbraked):
            await BrakeService(db_session).raise_reminders_for(vin)
            await db_session.commit()

        # The pass sees the trailer's own axles and brakes, like the overview does.
        assert [(vin, w.layout.id, w.default_brake_type, w.is_trailer) for vin, w in seen] == [
            (triple, "trailer_triple", "drum", True),
            (unbraked, "trailer_tandem", "none", True),
        ]
        assert await _reminders(db_session, triple) == [
            ("low_brakes_middle", "pending", "Middle brake shoes low")
        ]
        assert await _reminders(db_session, unbraked) == []
    finally:
        await _drop(db_session, triple)
        await _drop(db_session, unbraked)


async def test_a_trailer_cut_to_one_axle_keeps_its_front_history(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        mid = _measurement_id((await _log(client, auth_headers, vin, FL=LOW_SHOE)).json(), "FL")
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]

        await _retrailer(client, auth_headers, vin, axle_count=1)
        body = await _overview(client, auth_headers, vin)
        # The layout's axle first, then the one that still has history.
        assert [a["axle"] for a in body["axles"]] == ["single", "front"]
        assert [(c["position"], c["on_layout"]) for c in body["corners"]] == [
            ("SL", True),
            ("SR", True),
            ("FL", False),
        ]
        assert _corner(body, "FL")["condition"] == "due_soon"

        noted = await client.put(
            f"/api/vehicles/{vin}/brakes/measurements/{mid}",
            headers=auth_headers,
            json={"notes": "from when it had two axles"},
        )
        assert noted.status_code == 200, noted.text
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]
        # Its axle can still be set up, since it's listed.
        assert (await _set_axle(client, auth_headers, vin, "front", "drum")).status_code == 200
    finally:
        await _drop(db_session, vin)


async def test_a_reminder_on_a_vanished_axle_still_closes(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        mid = _measurement_id((await _log(client, auth_headers, vin, RL=LOW_SHOE)).json(), "RL")
        assert await _reminders(db_session, vin) == [
            ("low_brakes_rear", "pending", "Rear brake shoes low")
        ]

        await _retrailer(client, auth_headers, vin, axle_count=1)
        body = await _overview(client, auth_headers, vin)
        assert [(c["position"], c["on_layout"]) for c in body["corners"]][-1] == ("RL", False)
        assert [r[1] for r in await _reminders(db_session, vin)] == ["pending"]

        # The last of the rear's history goes. No brake write can reach that
        # axle now, so this is the one chance to close its reminder.
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{mid}", headers=auth_headers
        )
        assert gone.status_code == 204
        body = await _overview(client, auth_headers, vin)
        assert [a["axle"] for a in body["axles"]] == ["single"]
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
        assert await _marks(db_session, vin) == []

        await BrakeService(db_session).raise_reminders_for(vin)
        await db_session.commit()
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize("left", ["reminder", "marks"])
async def test_a_vanished_axle_is_found_by_its_reminder_or_its_marks(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession, left: str
) -> None:
    # Either one alone is enough for the sync to visit the axle and clear it.
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        mid = _measurement_id((await _log(client, auth_headers, vin, RL=LOW_SHOE)).json(), "RL")
        # Cut to one axle first: that save syncs the rear and would put back what's taken away below.
        await _retrailer(client, auth_headers, vin, axle_count=1)
        if left == "reminder":
            await db_session.execute(delete(BrakeReminderMark).where(BrakeReminderMark.vin == vin))
            await db_session.commit()
        else:
            [reminder_id] = (
                await db_session.execute(select(Reminder.id).where(Reminder.vin == vin))
            ).scalars()
            done = await client.post(
                f"/api/vehicles/{vin}/reminders/{reminder_id}/done", headers=auth_headers
            )
            assert done.status_code == 200, done.text

        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{mid}", headers=auth_headers
        )
        assert gone.status_code == 204
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_the_daily_pass_leaves_a_vanished_axles_reminder(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Only a write closes it. A day passing is no news (the delete rule).
    vin = await _vehicle(client, auth_headers, "Trailer")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        await _log(client, auth_headers, vin, RL=LOW_SHOE)
        await _retrailer(client, auth_headers, vin, axle_count=1)
        # Gone without a write, the way a restore could leave it.
        await db_session.execute(delete(BrakeMeasurement).where(BrakeMeasurement.vin == vin))
        await db_session.commit()

        await BrakeService(db_session).raise_reminders_for(vin)
        await db_session.commit()
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_rear", "pending")
        ]
        assert await _marks(db_session, vin) == ["RL"]
    finally:
        await _drop(db_session, vin)


async def test_a_car_keeps_its_reminder_when_the_check_goes(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Guard: the vanished-axle rule is a trailer's. A car's reminder waits for news.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        logged = await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]
        await _retype(client, auth_headers, vin, wheel_layout="none")
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{_measurement_id(logged.json(), 'FL')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]
        assert await _marks(db_session, vin) == ["FL"]
    finally:
        await _drop(db_session, vin)


# -- Saving the trailer panel ------------------------------------------------------


def _record_syncs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    run: bool = False,
    method: str = "sync_trailer_brakes",
) -> list[str]:
    """Swap in a recorder for a brake sync method: the vins it ran for, in order.

    With `run` it still does the real sync after noting the call.
    """
    real = getattr(BrakeService, method)
    calls: list[str] = []

    async def recorder(self: BrakeService, vin: str, *args: Any) -> None:
        calls.append(vin)
        if run:
            await real(self, vin, *args)

    monkeypatch.setattr(BrakeService, method, recorder)
    return calls


async def test_trailer_brake_type_none_closes_pending_brake_reminders(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        await _log(client, auth_headers, vin, RL=LOW_SHOE)
        assert await _reminders(db_session, vin) == [
            ("low_brakes_rear", "pending", "Rear brake shoes low")
        ]
        assert await _marks(db_session, vin) == ["RL"]

        # Held by the session like a request's own load, so its copies go stale.
        held = await db_session.get(Vehicle, vin)
        assert held is not None and held.trailer_brake_type == "Electric"
        await _retrailer(client, auth_headers, vin, brake_type="None")
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
        assert await _marks(db_session, vin) == []

        # And the 08:00 pass doesn't bring it back, since no axle has brakes now.
        await BrakeService(db_session).refresh_reminders()
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_save_that_leaves_axles_and_brakes_alone_runs_no_sync(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        synced = _record_syncs(monkeypatch)
        await _trailer(client, auth_headers, vin, hitch_type="Ball")
        await _retrailer(client, auth_headers, vin, hitch_type="Pintle")
        assert synced == []

        await _retrailer(client, auth_headers, vin, axle_count=3)
        assert synced == [vin]
        # Sending the same count again is no change.
        await _retrailer(client, auth_headers, vin, axle_count=3)
        assert synced == [vin]
    finally:
        await _drop(db_session, vin)


async def test_first_trailer_save_with_brakes_runs_the_sync(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        synced = _record_syncs(monkeypatch)
        await _trailer(client, auth_headers, vin, brake_type="Electric")
        assert synced == [vin]
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize("first_save", [True, False], ids=["post", "put"])
async def test_a_failed_sync_leaves_the_trailer_as_it_was(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
    first_save: bool,
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    url = f"/api/vehicles/{vin}/trailer"
    try:
        if not first_save:
            await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        await _log(client, auth_headers, vin, RL=LOW_SHOE)
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_rear", "pending")
        ]
        real = BrakeService.sync_trailer_brakes
        failure = SQLAlchemyError("the brake sync fell over")

        async def fails(self: BrakeService, vin: str) -> None:
            # Gets as far as closing the reminder, then gives way.
            await real(self, vin)
            raise failure

        async def save() -> Response:
            if first_save:
                return await client.post(
                    url, headers=auth_headers, json={"vin": vin, "brake_type": "None"}
                )
            return await client.put(url, headers=auth_headers, json={"brake_type": "None"})

        with caplog_only("app.utils.error_handlers"), pytest.MonkeyPatch.context() as mp:
            mp.setattr(BrakeService, "sync_trailer_brakes", fails)
            response = await save()
        assert response.status_code == 500, response.text
        (logged,) = problems(caplog, "app.utils.error_handlers")
        assert logged.exc_info is not None and logged.exc_info[1] is failure

        shown = await client.get(url, headers=auth_headers)
        if first_save:
            assert shown.status_code == 404, shown.text
        else:
            assert shown.status_code == 200, shown.text
            assert shown.json()["brake_type"] == "Electric"
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_rear", "pending")
        ]

        # Nothing stuck, so the retry still sees the change and syncs.
        synced = _record_syncs(monkeypatch, run=True)
        retried = await save()
        assert retried.status_code == (201 if first_save else 200), retried.text
        assert synced == [vin]
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_rear", "done")]
    finally:
        await _drop(db_session, vin)


async def test_the_trailer_save_takes_the_vehicle_lock_first(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    order: list[str] = []

    async def recording(db: AsyncSession, locked_vin: str) -> None:
        order.append("lock")
        await lock_vehicle_for_write(db, locked_vin)

    def statements(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        # The row itself, not the copies that ride in every vehicle SELECT.
        if statement.lstrip().startswith("SELECT trailer_details."):
            order.append("read trailer")

    monkeypatch.setattr(vehicles_route, "lock_vehicle_for_write", recording)
    event.listen(test_engine.sync_engine, "before_cursor_execute", statements)
    try:
        await _trailer(client, auth_headers, vin, axle_count=2)
        first = order.copy()
        order.clear()
        await _retrailer(client, auth_headers, vin, axle_count=3)
        second = order.copy()
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", statements)
        await _drop(db_session, vin)

    for seen in (first, second):
        assert seen.count("lock") == 1, seen
        assert seen.index("lock") < seen.index("read trailer"), seen


async def test_a_trailer_save_is_no_news_about_the_pads(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only a brake write can say the shoes are fine, so a pending reminder on an OK axle stays.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        await _log(client, auth_headers, vin, "2026-05-01", RL=OK_SHOE)
        low = await _log(client, auth_headers, vin, "2026-06-01", RL=LOW_SHOE)
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{_measurement_id(low.json(), 'RL')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204
        assert [r[1] for r in await _reminders(db_session, vin)] == ["pending"]

        synced = _record_syncs(monkeypatch, run=True)
        await _retrailer(client, auth_headers, vin, axle_count=3)
        assert synced == [vin]
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_rear", "pending")
        ]
    finally:
        await _drop(db_session, vin)


async def test_a_cars_trailer_save_leaves_its_reminders_alone(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Guard: a motor vehicle's brakes never read trailer details, so saving them changes nothing.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        # A worn pad stored straight in, so only the 08:00 pass would raise off it.
        db_session.add(
            BrakeMeasurement(
                vin=vin,
                position="FL",
                recorded_at=dt.date(2026, 6, 1),
                inner_pad_mm=Decimal("4"),
            )
        )
        await db_session.commit()

        synced = _record_syncs(monkeypatch, run=True)
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        assert synced == [vin]
        assert await _reminders(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_a_trailer_save_retitles_a_pending_reminder_to_the_new_brake_type(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # An unsaved axle reads its own pad history first, so the worn shoes go before the
    # Brake Type can say anything about it.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        await _trailer(client, auth_headers, vin, brake_type="Electric", axle_count=2)
        low = await _log(client, auth_headers, vin, RL=LOW_SHOE)
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{_measurement_id(low.json(), 'RL')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204
        db_session.expire_all()
        [(title, due)] = (
            await db_session.execute(
                select(Reminder.title, Reminder.due_date).where(Reminder.vin == vin)
            )
        ).all()
        assert title == "Rear brake shoes low"

        await _retrailer(client, auth_headers, vin, brake_type="Hydraulic")
        assert await _reminders(db_session, vin) == [
            ("low_brakes_rear", "pending", "Rear brake pads low")
        ]
        # Nothing LOW is left to date it from, so the due date stays as it was.
        stored = await db_session.execute(select(Reminder.due_date).where(Reminder.vin == vin))
        assert stored.scalar_one() == due
    finally:
        await _drop(db_session, vin)


async def test_the_trailer_sync_reads_the_vehicle_fresh(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A copy the session loaded before the lock can be out of date by the time it syncs.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        held = await db_session.get(Vehicle, vin)
        assert held is not None and held.vehicle_type == "Car"
        async with test_sessionmaker() as other:
            await other.execute(
                update(Vehicle).where(Vehicle.vin == vin).values(vehicle_type="FifthWheel")
            )
            await other.commit()

        seen: list[VehicleAxes] = []
        corners = BrakeService._corners

        async def spy(self: BrakeService, vin: str, axes: VehicleAxes, wheels: VehicleWheels):
            seen.append(axes)
            return await corners(self, vin, axes, wheels)

        monkeypatch.setattr(BrakeService, "_corners", spy)
        await BrakeService(db_session).sync_trailer_brakes(vin)

        # Judged as the trailer it is now: no odometer, no hour meter.
        assert [axes.untracked for axes in seen] == [True]
        assert held.vehicle_type == "FifthWheel"
    finally:
        await _drop(db_session, vin)


async def test_a_constraint_failure_in_the_first_saves_sync_is_a_500(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    # Only the insert's own failure means the details are already there.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    url = f"/api/vehicles/{vin}/trailer"
    try:
        failure = IntegrityError("INSERT INTO vehicle_reminders", {}, Exception("constraint"))

        async def fails(self: BrakeService, vin: str) -> None:
            raise failure

        with caplog_only("app.utils.error_handlers"), pytest.MonkeyPatch.context() as mp:
            mp.setattr(BrakeService, "sync_trailer_brakes", fails)
            response = await client.post(
                url, headers=auth_headers, json={"vin": vin, "brake_type": "None"}
            )
        assert response.status_code == 500, response.text
        (logged,) = problems(caplog, "app.utils.error_handlers")
        assert logged.exc_info is not None and logged.exc_info[1] is failure
        assert (await client.get(url, headers=auth_headers)).status_code == 404
    finally:
        await _drop(db_session, vin)


async def test_a_first_save_the_database_refuses_is_still_a_409(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    try:
        synced = _record_syncs(monkeypatch)

        async def refused() -> None:
            raise IntegrityError("INSERT INTO trailer_details", {}, Exception("UNIQUE"))

        with caplog_only("app.routes.vehicles"), pytest.MonkeyPatch.context() as mp:
            mp.setattr(db_session, "flush", refused)
            response = await client.post(
                f"/api/vehicles/{vin}/trailer",
                headers=auth_headers,
                json={"vin": vin, "brake_type": "Electric"},
            )
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == f"Trailer details already exist for VIN {vin}"
        assert [r.getMessage().split(":")[0] for r in problems(caplog, "app.routes.vehicles")] == [
            f"Database constraint violation creating trailer details for {vin}"
        ]
        assert synced == []
    finally:
        await _drop(db_session, vin)


# -- A type change into or out of a trailer ----------------------------------------


async def test_a_car_turned_unbraked_trailer_closes_its_reminder(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        # Trailer details on a car are ignored, so its reminder stays.
        await _trailer(client, auth_headers, vin, brake_type="None")
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]

        await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        # Now they count, and no axle has brakes. No brake write could close it after this.
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_front", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_a_motor_type_change_leaves_brakes_alone(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        synced = _record_syncs(monkeypatch, method="sync_after_type_change")

        await _retype(client, auth_headers, vin, vehicle_type="Truck")
        assert synced == []
        assert await _reminders(db_session, vin) == [
            ("low_brakes_front", "pending", "Front brake pads low")
        ]
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize(
    ("vehicle_type", "change", "resynced"),
    [
        ("Car", {"vehicle_type": "FifthWheel"}, True),
        ("FifthWheel", {"vehicle_type": "Car"}, True),
        ("Trailer", {"vehicle_type": "FifthWheel"}, True),
        ("FifthWheel", {"vehicle_type": "FifthWheel"}, False),
        ("FifthWheel", {"nickname": "Renamed"}, False),
    ],
    ids=["into", "out-of", "trailer-to-trailer", "same-type", "no-type"],
)
async def test_a_type_change_into_or_out_of_a_trailer_resyncs_brakes(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    vehicle_type: str,
    change: dict[str, str],
    resynced: bool,
) -> None:
    vin = await _vehicle(client, auth_headers, vehicle_type)
    try:
        synced = _record_syncs(monkeypatch, method="sync_after_type_change")
        await _retype(client, auth_headers, vin, **change)
        assert synced == ([vin] if resynced else [])
    finally:
        await _drop(db_session, vin)


async def test_the_type_change_sync_takes_the_vehicle_lock_first(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One transaction: the lock, the old type read under it, the brake sync, then
    # the one commit. A sync after the commit could fail and leave the type saved.
    vin = await _vehicle(client, auth_headers, "FifthWheel")
    order: list[str] = []

    async def recording(db: AsyncSession, locked_vin: str) -> None:
        order.append("lock")
        await lock_vehicle_for_write(db, locked_vin)

    def statements(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        head = statement.lstrip()
        if "lock" not in order:
            return
        if head.startswith("SELECT vehicles."):
            order.append("read vehicle")
        elif head.startswith("UPDATE vehicles "):
            order.append("write vehicle")
        elif head.startswith("SELECT brake_measurements."):
            order.append("read brakes")

    def committed(_conn: object) -> None:
        if "lock" in order:
            order.append("commit")

    monkeypatch.setattr(vehicle_service_module, "lock_vehicle_for_write", recording)
    monkeypatch.setattr(brake_service_module, "lock_vehicle_for_write", recording)
    event.listen(test_engine.sync_engine, "before_cursor_execute", statements)
    event.listen(test_engine.sync_engine, "commit", committed)
    try:
        await _retype(client, auth_headers, vin, vehicle_type="Car")
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", statements)
        event.remove(test_engine.sync_engine, "commit", committed)
        await _drop(db_session, vin)

    assert order.count("lock") == 1, order
    # The old type is read under the lock, and the brakes as they stood.
    assert order[1] == "read vehicle", order
    assert order.index("read brakes") < order.index("write vehicle"), order
    # Synced once the type is in, before the commit that saves both.
    written, committed_at = order.index("write vehicle"), order.index("commit")
    assert "read brakes" in order[written:committed_at], order


async def test_a_failed_type_change_sync_fails_the_save_and_a_retry_lands_it(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    # A sync that times out after the type is saved used to leave the car's
    # reminder pending on a trailer with no brakes, and the same PUT again changed
    # nothing, so nothing could ever close it. Now both land or neither does.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        await _trailer(client, auth_headers, vin, brake_type="None")
        real = BrakeService._sync_axle_reminders
        calls: list[str] = []

        async def times_out(self: BrakeService, synced_vin: str, *args: Any, **kwargs: Any) -> None:
            calls.append(synced_vin)
            if len(calls) == 1:
                raise OperationalError(
                    "UPDATE vehicle_reminders", {}, Exception("canceling statement: lock timeout")
                )
            await real(self, synced_vin, *args, **kwargs)

        with caplog_only("app.services.vehicle_service"), pytest.MonkeyPatch.context() as mp:
            mp.setattr(BrakeService, "_sync_axle_reminders", times_out)
            failed = await client.put(
                f"/api/vehicles/{vin}", headers=auth_headers, json={"vehicle_type": "FifthWheel"}
            )
            assert failed.status_code == 503, failed.text
            assert [
                r.getMessage().split(":")[0]
                for r in problems(caplog, "app.services.vehicle_service")
            ] == [f"Database connection error updating vehicle {vin}"]

            # Still a car with a low front pad, so its reminder is right where it was.
            async with test_sessionmaker() as fresh:
                stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
                assert stored.scalar_one() == "Car"
            assert [r[:2] for r in await _reminders(db_session, vin)] == [
                ("low_brakes_front", "pending")
            ]
            assert await _marks(db_session, vin) == ["FL"]

            # The same PUT again goes through, sync and all.
            await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        assert calls == [vin, vin]
        async with test_sessionmaker() as fresh:
            stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
            assert stored.scalar_one() == "FifthWheel"
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_front", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


class _AsyncpgError(Exception):
    """What reaches `.orig` from asyncpg: the SQLSTATE on both `sqlstate` and `pgcode`."""

    def __init__(self, message: str, sqlstate: str) -> None:
        super().__init__(message)
        self.sqlstate = self.pgcode = sqlstate


@pytest.mark.parametrize(
    ("sqlstate", "message"),
    [("55P03", "canceling statement due to lock timeout"), ("40P01", "deadlock detected")],
    ids=["lock-timeout", "deadlock"],
)
async def test_lock_contention_in_the_type_change_sync_is_a_503_and_a_retry_lands_it(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
    sqlstate: str,
    message: str,
) -> None:
    # asyncpg hands a lock timeout or a deadlock over as a plain DBAPIError, not an
    # OperationalError, so the save answered a bare 500 instead of "try again".
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        await _trailer(client, auth_headers, vin, brake_type="None")
        real = BrakeService._sync_axle_reminders
        calls: list[str] = []

        async def contends(self: BrakeService, synced_vin: str, *args: Any, **kwargs: Any) -> None:
            calls.append(synced_vin)
            if len(calls) == 1:
                raise DBAPIError("UPDATE vehicle_reminders", {}, _AsyncpgError(message, sqlstate))
            await real(self, synced_vin, *args, **kwargs)

        with caplog_only("app.services.vehicle_service"), pytest.MonkeyPatch.context() as mp:
            mp.setattr(BrakeService, "_sync_axle_reminders", contends)
            busy = await client.put(
                f"/api/vehicles/{vin}", headers=auth_headers, json={"vehicle_type": "FifthWheel"}
            )
            assert busy.status_code == 503, busy.text
            assert busy.json()["detail"] == LOCK_BUSY_DETAIL
            assert [
                r.getMessage().split(":")[0]
                for r in problems(caplog, "app.services.vehicle_service")
            ] == [f"Lock contention updating vehicle {vin}"]

            # Nothing committed: still a car, with its reminder where it was.
            async with test_sessionmaker() as fresh:
                stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
                assert stored.scalar_one() == "Car"
            assert [r[:2] for r in await _reminders(db_session, vin)] == [
                ("low_brakes_front", "pending")
            ]

            await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        assert calls == [vin, vin]
        async with test_sessionmaker() as fresh:
            stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
            assert stored.scalar_one() == "FifthWheel"
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_front", "done")]
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize(
    "orig",
    [
        pytest.param(_AsyncpgError("connection is closed", "08006"), id="pg-08006"),
        pytest.param(Exception("the connection was lost"), id="no-code"),
    ],
)
async def test_any_other_driver_error_in_the_type_change_sync_stays_a_500(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
    orig: Exception,
) -> None:
    # Only contention gets "try again". A dropped connection would just fail the
    # same way, so it goes to the global handler like before.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        failure = DBAPIError("UPDATE vehicle_reminders", {}, orig)

        async def fails(self: BrakeService, *_args: Any, **_kwargs: Any) -> None:
            raise failure

        with (
            caplog_only("app.services.vehicle_service", "app.utils.error_handlers"),
            pytest.MonkeyPatch.context() as mp,
        ):
            mp.setattr(BrakeService, "sync_after_type_change", fails)
            response = await client.put(
                f"/api/vehicles/{vin}", headers=auth_headers, json={"vehicle_type": "FifthWheel"}
            )
        assert response.status_code == 500, response.text
        assert problems(caplog, "app.services.vehicle_service") == []
        (logged,) = problems(caplog, "app.utils.error_handlers")
        assert logged.exc_info is not None and logged.exc_info[1] is failure
        async with test_sessionmaker() as fresh:
            stored = await fresh.execute(select(Vehicle.vehicle_type).where(Vehicle.vin == vin))
            assert stored.scalar_one() == "Car"
    finally:
        await _drop(db_session, vin)


async def test_a_motor_type_change_takes_no_lock(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Guard for the anti-goal: a car turned truck saves as it does on main, with
    # no vehicle lock of its own and no brake read, whatever its brakes say.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        locked: list[str] = []
        statements: list[str] = []

        async def recording(db: AsyncSession, locked_vin: str) -> None:
            locked.append(locked_vin)
            await lock_vehicle_for_write(db, locked_vin)

        def seen(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
            statements.append(statement)

        monkeypatch.setattr(vehicle_service_module, "lock_vehicle_for_write", recording)
        event.listen(test_engine.sync_engine, "before_cursor_execute", seen)
        try:
            await _retype(client, auth_headers, vin, vehicle_type="Truck")
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", seen)
        assert locked == []
        brake_tables = re.compile(r"\bbrake_(axles|jobs|measurements|reminder_marks)\b")
        assert [s for s in statements if brake_tables.search(s)] == []
        assert await _reminders(db_session, vin) == [
            ("low_brakes_front", "pending", "Front brake pads low")
        ]
    finally:
        await _drop(db_session, vin)


async def _projected_car(client: AsyncClient, headers: Headers) -> str:
    """A car whose front left is due soon by its wear rate alone: 9 then 8 mm, 1,000 km apart."""
    vin = await _vehicle(client, headers, "Car")
    for day, km, pad in (("2026-06-01", "10000", "9"), ("2026-06-11", "11000", "8")):
        logged = await client.post(
            f"/api/vehicles/{vin}/brakes/measurements",
            headers=headers,
            json={
                "recorded_at": day,
                "odometer_km": km,
                "corners": [{"position": "FL", "inner_pad_mm": pad}],
            },
        )
        assert logged.status_code == 201, logged.text
    fl = _corner(logged.json(), "FL")
    # Out of the due soon band (4.75 mm): only the projection makes it due.
    assert (fl["condition"], fl["wear_status"], fl["worn_by"]) == (
        "due_soon",
        "projected",
        "2026-07-31",
    )
    return vin


async def _due_dates(db: AsyncSession, vin: str) -> list[tuple[str, dt.date | None]]:
    db.expire_all()
    rows = await db.execute(
        select(Reminder.status, Reminder.due_date)
        .where(Reminder.vin == vin, Reminder.source.like("low_brakes_%"))
        .order_by(Reminder.id)
    )
    return [(status, due) for status, due in rows.all()]


async def test_a_retype_that_drops_the_projection_closes_its_reminder(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    vin = await _projected_car(client, auth_headers)
    try:
        assert await _due_dates(db_session, vin) == [("pending", dt.date(2026, 7, 31))]
        assert await _marks(db_session, vin) == ["FL"]

        # A trailer has no odometer, so no projection: 8 mm is just fine pads now.
        await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        fl = _corner(await _overview(client, auth_headers, vin), "FL")
        assert (fl["condition"], fl["wear_status"]) == ("ok", "usage_not_tracked")
        assert await _due_dates(db_session, vin) == [("done", dt.date(2026, 7, 31))]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)


async def test_a_retype_keeps_a_reminder_on_a_low_measured_pad(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # 4 mm is in the band on its own, odometer or not, so the reminder stands.
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        before = await _due_dates(db_session, vin)
        assert [status for status, _ in before] == ["pending"]

        await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        fl = _corner(await _overview(client, auth_headers, vin), "FL")
        assert fl["condition"] == "due_soon"
        assert await _due_dates(db_session, vin) == before
        assert await _marks(db_session, vin) == ["FL"]
    finally:
        await _drop(db_session, vin)


async def test_a_retype_leaves_a_reminder_whose_low_figure_was_deleted(
    client: AsyncClient, auth_headers: Headers, db_session: AsyncSession
) -> None:
    # Only an axle the retype took out of LOW has news. Here a delete did that,
    # and a delete is never news that the pads are fine (the delete rule).
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        logged = await _log(
            client, auth_headers, vin, FL={"inner_pad_mm": "4"}, FR={"inner_pad_mm": "8"}
        )
        gone = await client.delete(
            f"/api/vehicles/{vin}/brakes/measurements/{_measurement_id(logged.json(), 'FL')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]

        await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")
        assert _corner(await _overview(client, auth_headers, vin), "FR")["condition"] == "ok"
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]
        assert await _marks(db_session, vin) == ["FL"]
    finally:
        await _drop(db_session, vin)


async def test_a_timed_out_inspection_lock_still_syncs_the_brakes(
    client: AsyncClient,
    auth_headers: Headers,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    caplog_only: CaplogOnly,
) -> None:
    # A lock of the inspection sync's that times out on PostgreSQL leaves the
    # transaction dead. The brakes land with the save, before it, so they're in.
    if test_engine.dialect.name == "sqlite":
        pytest.skip("Only PostgreSQL leaves a dead transaction behind a lock that timed out")
    vin = await _vehicle(client, auth_headers, "Car")
    try:
        await _log(client, auth_headers, vin, FL={"inner_pad_mm": "4"})
        await _trailer(client, auth_headers, vin, brake_type="None")
        assert [r[:2] for r in await _reminders(db_session, vin)] == [
            ("low_brakes_front", "pending")
        ]
        real_lock = maintenance_service.lock_vehicle_for_write

        async def held_elsewhere(db: AsyncSession, locked_vin: str) -> None:
            # Another writer holds the row for longer than the wait, for real.
            async with test_sessionmaker() as holder:
                await real_lock(holder, locked_vin)
                try:
                    await db.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    await real_lock(db, locked_vin)
                finally:
                    await holder.rollback()

        monkeypatch.setattr(maintenance_service, "lock_vehicle_for_write", held_elsewhere)
        with caplog_only(
            "app.services.vehicle_lock",
            "app.services.inspection_schedule_service",
            "app.services.vehicle_service",
        ):
            await _retype(client, auth_headers, vin, vehicle_type="FifthWheel")

        (deferred,) = problems(caplog, "app.services.inspection_schedule_service")
        assert deferred.getMessage().startswith(f"Inspection schedule sync deferred for {vin}")
        assert [r.getMessage() for r in problems(caplog, "app.services.vehicle_service")] == []
        # Same as a type change whose inspection sync went fine.
        assert [r[:2] for r in await _reminders(db_session, vin)] == [("low_brakes_front", "done")]
        assert await _marks(db_session, vin) == []
    finally:
        await _drop(db_session, vin)

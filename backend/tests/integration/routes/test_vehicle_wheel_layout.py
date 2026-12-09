"""Per-vehicle wheel layout (#272), end to end through the vehicle API.

NULL means "whatever the type usually has", so the response carries the stored
override and the layout it resolves to. The suite shares one database: every
row here is created with a unique VIN and deleted in `finally`.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, event, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.models.vehicle import Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _vin(prefix: str = "WL") -> str:
    return (prefix + uuid.uuid4().hex.upper())[:17]


async def _create(
    client: AsyncClient, headers: dict[str, str], vin: str, vehicle_type: str, **extra: object
) -> dict:
    body = {"vin": vin, "nickname": f"WL {vin[-4:]}", "vehicle_type": vehicle_type} | extra
    response = await client.post("/api/vehicles", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _put(client: AsyncClient, headers: dict[str, str], vin: str, body: dict) -> dict:
    response = await client.put(f"/api/vehicles/{vin}", headers=headers, json=body)
    assert response.status_code == 200, response.text
    return response.json()


async def _trailer(
    client: AsyncClient, headers: dict[str, str], vin: str, **fields: object
) -> None:
    body = {"vin": vin} | fields
    response = await client.post(f"/api/vehicles/{vin}/trailer", headers=headers, json=body)
    assert response.status_code == 201, response.text


async def _get(client: AsyncClient, headers: dict[str, str], vin: str) -> dict:
    response = await client.get(f"/api/vehicles/{vin}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _drop(db: AsyncSession, vin: str) -> None:
    await db.rollback()
    await db.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db.commit()


async def test_motorcycle_defaults_to_two(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        body = await _create(client, auth_headers, vin, "Motorcycle")
        assert body["wheel_layout"] is None
        assert body["effective_wheel_layout"] == "two"
        assert body["default_wheel_layout"] == "two"
        # The read path says the same as the create response.
        read = await client.get(f"/api/vehicles/{vin}", headers=auth_headers)
        assert read.status_code == 200, read.text
        assert read.json()["effective_wheel_layout"] == "two"
    finally:
        await _drop(db_session, vin)


async def test_create_takes_an_override(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        body = await _create(client, auth_headers, vin, "Truck", wheel_layout="dually")
        assert body["wheel_layout"] == "dually"
        assert body["effective_wheel_layout"] == "dually"
        assert body["default_wheel_layout"] == "four"
    finally:
        await _drop(db_session, vin)


async def test_override_and_reset(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Motorcycle")
        put = await _put(client, auth_headers, vin, {"wheel_layout": "trike_2f1r"})
        assert put["wheel_layout"] == "trike_2f1r"
        assert put["effective_wheel_layout"] == "trike_2f1r"
        assert put["default_wheel_layout"] == "two"
        # A partial update that omits the field leaves the override alone.
        other = await _put(client, auth_headers, vin, {"nickname": "x"})
        assert other["wheel_layout"] == "trike_2f1r"
        assert other["effective_wheel_layout"] == "trike_2f1r"
        # Explicit null goes back to automatic.
        reset = await _put(client, auth_headers, vin, {"wheel_layout": None})
        assert reset["wheel_layout"] is None
        assert reset["effective_wheel_layout"] == "two"
        stored = await db_session.scalar(select(Vehicle.wheel_layout).where(Vehicle.vin == vin))
        assert stored is None
    finally:
        await _drop(db_session, vin)


async def test_type_change_follows_when_automatic(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        created = await _create(client, auth_headers, vin, "Car")
        assert created["effective_wheel_layout"] == "four"
        moved = await _put(client, auth_headers, vin, {"vehicle_type": "Motorcycle"})
        assert moved["wheel_layout"] is None
        assert moved["effective_wheel_layout"] == "two"
        assert moved["default_wheel_layout"] == "two"
    finally:
        await _drop(db_session, vin)


async def test_type_change_keeps_an_override(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Car", wheel_layout="four")
        moved = await _put(client, auth_headers, vin, {"vehicle_type": "Boat"})
        assert moved["wheel_layout"] == "four"
        assert moved["effective_wheel_layout"] == "four"
        assert moved["default_wheel_layout"] == "none"
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize("bad", ["hovercraft", "FOUR", ""])
async def test_bad_layout_422(
    bad: str, client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin, refused_vin = _vin(), _vin()
    try:
        await _create(client, auth_headers, vin, "Car")
        put = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"wheel_layout": bad}
        )
        assert put.status_code == 422, put.text
        post = await client.post(
            "/api/vehicles",
            headers=auth_headers,
            json={
                "vin": refused_vin,
                "nickname": "Bad",
                "vehicle_type": "Car",
                "wheel_layout": bad,
            },
        )
        assert post.status_code == 422, post.text
    finally:
        await _drop(db_session, vin)
        await _drop(db_session, refused_vin)


async def test_an_unknown_stored_layout_reads_as_the_default(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    # A restore or a downgrade can leave one we don't know: it reads, it doesn't 500.
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Motorcycle")
        vehicle = await db_session.get(Vehicle, vin)
        assert vehicle is not None
        vehicle.wheel_layout = "hovercraft"
        await db_session.commit()
        read = await client.get(f"/api/vehicles/{vin}", headers=auth_headers)
        assert read.status_code == 200, read.text
        assert read.json()["wheel_layout"] is None
        assert read.json()["effective_wheel_layout"] == "two"
    finally:
        await _drop(db_session, vin)


async def test_write_share_cannot_change_layout(
    client: AsyncClient,
    owned_vehicle: Vehicle,
    writer_headers: dict[str, str],
    db_session: AsyncSession,
) -> None:
    # Layout is vehicle core metadata, so it's owner-only like the rest of the PUT.
    # A real override first, so "unchanged" can't pass by being NULL both times.
    owned_vehicle.wheel_layout = "dually"
    await db_session.commit()
    try:
        for body in ({"wheel_layout": "trike_1f2r"}, {"wheel_layout": None}):
            resp = await client.put(
                f"/api/vehicles/{owned_vehicle.vin}", json=body, headers=writer_headers
            )
            assert resp.status_code == 403, resp.text
            await db_session.refresh(owned_vehicle)
            assert owned_vehicle.wheel_layout == "dually"
    finally:
        owned_vehicle.wheel_layout = None
        await db_session.commit()


async def test_json_export_carries_wheel_layout(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Motorcycle", wheel_layout="trike_1f2r")
        response = await client.get(f"/api/export/vehicles/{vin}/json", headers=auth_headers)
        assert response.status_code == 200, response.text
        assert response.json()["vehicle"]["wheel_layout"] == "trike_1f2r"
    finally:
        await _drop(db_session, vin)


async def test_listing_vehicles_does_not_query_per_trailer(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_engine: AsyncEngine,
) -> None:
    # One to four axles and every brake type, so a row reading another
    # vehicle's trailer details can't pass.
    shapes = [
        ("Trailer", 1, "Electric", "trailer_single", True),
        ("FifthWheel", 2, "None", "trailer_tandem", False),
        ("TravelTrailer", 3, "Hydraulic", "trailer_triple", True),
        ("FifthWheel", 4, None, "none", True),
    ]
    vins = [_vin() for _ in shapes]
    statements: list[str] = []

    def count(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    try:
        for vin, (vehicle_type, axles, brakes, _, _) in zip(vins, shapes, strict=True):
            await _create(client, auth_headers, vin, vehicle_type)
            await _trailer(client, auth_headers, vin, axle_count=axles, brake_type=brakes)
        event.listen(test_engine.sync_engine, "before_cursor_execute", count)
        try:
            response = await client.get("/api/vehicles", headers=auth_headers)
        finally:
            event.remove(test_engine.sync_engine, "before_cursor_execute", count)
        assert response.status_code == 200, response.text
        # The copies ride in the page's own SELECT: nothing else reads
        # trailer_details, not per row and not in a second batch. No exact
        # count, so auth's queries and the dialect don't matter.
        trailer_reads = [s for s in statements if "trailer_details" in s]
        pages = [s for s in statements if "FROM vehicles" in s and "vehicles.wheel_layout" in s]
        assert len(pages) == 1, statements
        assert trailer_reads == pages, statements
        rows = {v["vin"]: v for v in response.json()["vehicles"]}
        assert [
            (rows[vin]["effective_wheel_layout"], rows[vin]["brakes_tracked"]) for vin in vins
        ] == [(layout, tracked) for *_, layout, tracked in shapes]
    finally:
        for vin in vins:
            await _drop(db_session, vin)


# -- Trailers: the layout and brakes come off trailer_details --------------------


async def test_a_fifth_wheel_reads_its_layout_from_its_axles(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        created = await _create(client, auth_headers, vin, "FifthWheel")
        assert created["effective_wheel_layout"] == "trailer_tandem"
        assert created["default_wheel_layout"] == "trailer_tandem"
        assert created["brakes_tracked"] is True

        await _trailer(client, auth_headers, vin, axle_count=3)
        read = await _get(client, auth_headers, vin)
        assert read["effective_wheel_layout"] == "trailer_triple"
        assert read["default_wheel_layout"] == "trailer_triple"
    finally:
        await _drop(db_session, vin)


async def test_brakes_tracked_follows_the_trailer_brake_type(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin, car = _vin(), _vin()
    try:
        # A plain Trailer with no Brake Type set reads as unbraked.
        assert (await _create(client, auth_headers, vin, "Trailer"))["brakes_tracked"] is False

        await _trailer(client, auth_headers, vin, brake_type="Electric")
        assert (await _get(client, auth_headers, vin))["brakes_tracked"] is True

        put = await client.put(
            f"/api/vehicles/{vin}/trailer", headers=auth_headers, json={"brake_type": "None"}
        )
        assert put.status_code == 200, put.text
        assert (await _get(client, auth_headers, vin))["brakes_tracked"] is False

        assert (await _create(client, auth_headers, car, "Car"))["brakes_tracked"] is True
    finally:
        await _drop(db_session, vin)
        await _drop(db_session, car)


async def test_vehicle_wheels_reads_the_trailer_details(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    from fastapi import HTTPException

    from app.services.wheel_layout_service import vehicle_wheels

    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Trailer")
        await _trailer(client, auth_headers, vin, axle_count=3, brake_type="Electric")
        wheels = await vehicle_wheels(db_session, vin)
        # Electric brakes are drums; a plain Trailer without them would read none.
        assert (wheels.layout.id, wheels.default_brake_type, wheels.is_trailer) == (
            "trailer_triple",
            "drum",
            True,
        )
        with pytest.raises(HTTPException) as missing:
            await vehicle_wheels(db_session, _vin())
        assert missing.value.status_code == 404
    finally:
        await _drop(db_session, vin)


async def test_the_response_does_not_serve_the_trailer_inputs(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    from app.main import app

    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "FifthWheel")
        await _trailer(client, auth_headers, vin, axle_count=3, brake_type="Electric")
        read = await _get(client, auth_headers, vin)
        # Read, or the layout couldn't be a triple; served, never.
        assert read["effective_wheel_layout"] == "trailer_triple"
        assert "trailer_axle_count" not in read
        assert "trailer_brake_type" not in read
        properties = app.openapi()["components"]["schemas"]["VehicleResponse"]["properties"]
        assert "trailer_axle_count" not in properties
        assert "trailer_brake_type" not in properties
        assert "brakes_tracked" in properties
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize("layout", ["trailer_single", "trailer_tandem", "trailer_triple"])
async def test_a_trailer_layout_id_is_refused_on_write(
    layout: str, client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    # The axle count picks a trailer's layout, so its ids are never stored.
    vin, refused_vin = _vin(), _vin()
    try:
        await _create(client, auth_headers, vin, "FifthWheel")
        put = await client.put(
            f"/api/vehicles/{vin}", headers=auth_headers, json={"wheel_layout": layout}
        )
        assert put.status_code == 422, put.text
        post = await client.post(
            "/api/vehicles",
            headers=auth_headers,
            json={
                "vin": refused_vin,
                "nickname": "Refused",
                "vehicle_type": "FifthWheel",
                "wheel_layout": layout,
            },
        )
        assert post.status_code == 422, post.text
        stored = await db_session.scalar(select(Vehicle.wheel_layout).where(Vehicle.vin == vin))
        assert stored is None
    finally:
        await _drop(db_session, vin)
        await _drop(db_session, refused_vin)


async def test_a_trailer_id_left_in_the_column_reads_as_automatic(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    # Only a hand edit can store one, so it reads like any id we don't know.
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Car")
        await db_session.execute(
            update(Vehicle).where(Vehicle.vin == vin).values(wheel_layout="trailer_tandem")
        )
        await db_session.commit()
        read = await _get(client, auth_headers, vin)
        assert read["wheel_layout"] is None
        assert read["effective_wheel_layout"] == "four"
    finally:
        await _drop(db_session, vin)


async def test_a_stored_layout_comes_back_when_the_trailer_becomes_a_car(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "Car")
        await _put(client, auth_headers, vin, {"wheel_layout": "dually"})

        towed = await _put(client, auth_headers, vin, {"vehicle_type": "FifthWheel"})
        assert towed["effective_wheel_layout"] == "trailer_tandem"
        assert towed["wheel_layout"] == "dually"

        back = await _put(client, auth_headers, vin, {"vehicle_type": "Car"})
        assert back["effective_wheel_layout"] == "dually"
        stored = await db_session.scalar(select(Vehicle.wheel_layout).where(Vehicle.vin == vin))
        assert stored == "dually"
    finally:
        await _drop(db_session, vin)


@pytest.mark.parametrize("axles", [4, 10])
async def test_four_axles_or_more_has_no_wheels(
    axles: int, client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "FifthWheel")
        await _trailer(client, auth_headers, vin, axle_count=axles)
        assert (await _get(client, auth_headers, vin))["effective_wheel_layout"] == "none"

        tire = await client.post(
            f"/api/vehicles/{vin}/tires/create-and-mount",
            headers=auth_headers,
            json={"vin": vin, "position": "FL", "tread_depth_mm": "8.0"},
        )
        assert tire.status_code == 422, tire.text
        assert tire.json()["detail"] == (
            "FL isn't a tire position on this vehicle's wheel layout (none)."
        )

        brake = await client.post(
            f"/api/vehicles/{vin}/brakes/measurements",
            headers=auth_headers,
            json={
                "recorded_at": "2026-09-01",
                "corners": [{"position": "FL", "inner_pad_mm": "9"}],
            },
        )
        assert brake.status_code == 422, brake.text
        assert brake.json()["detail"] == (
            "FL isn't a brake position on this vehicle's wheel layout (none)."
        )
    finally:
        await _drop(db_session, vin)


async def test_json_export_leaves_out_the_trailer_inputs(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    vin = _vin()
    try:
        await _create(client, auth_headers, vin, "FifthWheel")
        await _trailer(client, auth_headers, vin, axle_count=3, brake_type="Electric")
        response = await client.get(f"/api/export/vehicles/{vin}/json", headers=auth_headers)
        assert response.status_code == 200, response.text
        vehicle = response.json()["vehicle"]
        assert vehicle["vehicle_type"] == "FifthWheel"
        assert "trailer_axle_count" not in vehicle
        assert "trailer_brake_type" not in vehicle
    finally:
        await _drop(db_session, vin)


async def test_towed_trailers_list_still_reads(
    client: AsyncClient, auth_headers: dict[str, str], db_session: AsyncSession
) -> None:
    # The list joins trailer_details itself, so the copies must not correlate to it.
    tow, first, second = _vin(), _vin(), _vin()
    try:
        await _create(client, auth_headers, tow, "Truck")
        await _create(client, auth_headers, first, "Trailer", nickname="A flatbed")
        await _create(client, auth_headers, second, "TravelTrailer", nickname="B camper")
        await _trailer(client, auth_headers, first, tow_vehicle_vin=tow, axle_count=1)
        await _trailer(client, auth_headers, second, tow_vehicle_vin=tow, axle_count=3)

        response = await client.get(f"/api/vehicles/{tow}/towed-trailers", headers=auth_headers)
        assert response.status_code == 200, response.text
        assert [(v["vin"], v["effective_wheel_layout"]) for v in response.json()] == [
            (first, "trailer_single"),
            (second, "trailer_triple"),
        ]
    finally:
        for vin in (first, second, tow):
            await _drop(db_session, vin)

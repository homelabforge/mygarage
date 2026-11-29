"""A tire event owns only the odometer records it created.

A service visit, a fuel-up or a LiveLink device may already have recorded the
vehicle's odometer on the day a tire is mounted, read or fitted. The tire paths
used to treat any automatic record on that day as theirs: they overwrote its
value, re-marked it with the tire event's own marker, and from then on the
period editor moved it and a tire delete removed it. A service visit's reading
could end up two days later than the visit, and the vehicle's odometer history
then ran backwards.

The rule these tests pin: a tire event never touches a record it doesn't own.
It updates a record it owns; otherwise it publishes
nothing onto a day that already has a reading at or above its figure (within
the same-reading tolerance), and creates its own record when the day has no
record or only lower ones, so the vehicle's latest reading never falls behind
the tire's. Fuel, DEF and service visits update their own record first and
otherwise keep their same-day take-over, which never claims a tire's record.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import delete, select, update

from app.models.hours import HoursRecord
from app.models.odometer import OdometerRecord
from app.models.tire import Tire, TireMountPeriod
from app.models.vehicle import Vehicle
from app.services.odometer_service import latest_odometer_km_and_date
from app.services.tire_service import (
    ODOMETER_SOURCE_ROTATION,
    ODOMETER_SOURCE_SET,
    ODOMETER_SOURCE_TIRE,
    ODOMETER_SOURCE_TIRE_DISMOUNT,
    ODOMETER_SOURCE_TIRE_MOUNT,
)
from tests._readings import owner_tag, tag

DAY = date(2026, 6, 21)
EARLIER = DAY - timedelta(days=30)
TIRE_SOURCES = {
    ODOMETER_SOURCE_TIRE,
    ODOMETER_SOURCE_TIRE_MOUNT,
    ODOMETER_SOURCE_TIRE_DISMOUNT,
    ODOMETER_SOURCE_ROTATION,
    ODOMETER_SOURCE_SET,
}

Row = tuple[date, Decimal, str | None, str | None]


@pytest_asyncio.fixture
async def vehicle(db_session, test_user):
    """A vehicle for one test: these assertions list every odometer record it has."""
    vin = f"TYRESYN{uuid.uuid4().hex[:10].upper()}"
    db_session.add(
        Vehicle(
            vin=vin,
            user_id=test_user["id"],
            nickname="Odometer ownership",
            vehicle_type="Car",
            year=2018,
            make="Mazda",
            model="CX-5",
        )
    )
    await db_session.commit()
    yield vin
    await db_session.execute(delete(Vehicle).where(Vehicle.vin == vin))
    await db_session.commit()


async def _records(db_session, vin: str) -> list[OdometerRecord]:
    db_session.expire_all()
    return list(
        (
            await db_session.execute(
                select(OdometerRecord)
                .where(OdometerRecord.vin == vin)
                .order_by(OdometerRecord.date, OdometerRecord.id)
            )
        )
        .scalars()
        .all()
    )


async def _rows(db_session, vin: str) -> list[Row]:
    return [(r.date, r.odometer_km, tag(r), r.source) for r in await _records(db_session, vin)]


async def _service_visit(client: AsyncClient, headers, vin: str, day: date, km: str) -> int:
    made = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        headers=headers,
        json={
            "date": day.isoformat(),
            "odometer_km": km,
            "line_items": [{"description": "Replace tires", "cost": 640.0}],
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _fuel(client: AsyncClient, headers, vin: str, day: date, km: str) -> int:
    made = await client.post(
        f"/api/vehicles/{vin}/fuel",
        headers=headers,
        json={
            "vin": vin,
            "date": day.isoformat(),
            "odometer_km": km,
            "liters": 45.0,
            "cost": 70.0,
            "price_per_unit": 1.55,
            "is_full_tank": True,
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _create_and_mount(client: AsyncClient, headers, vin: str, position: str, **body) -> int:
    made = await client.post(
        f"/api/vehicles/{vin}/tires/create-and-mount",
        headers=headers,
        json={"vin": vin, "position": position, **body},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


def _service_row(visit_id: int, km: str) -> Row:
    return (DAY, Decimal(km), f"owned by service_visit #{visit_id}", "service_visit")


async def _mount_on_day(client: AsyncClient, headers, vin: str, km: str) -> str:
    await _create_and_mount(
        client, headers, vin, "FL", mounted_on=DAY.isoformat(), mounted_odometer_km=km
    )
    return ODOMETER_SOURCE_TIRE_MOUNT


async def _mount_existing_on_day(client: AsyncClient, headers, vin: str, km: str) -> str:
    made = await client.post(f"/api/vehicles/{vin}/tires", headers=headers, json={"vin": vin})
    assert made.status_code == 201, made.text
    mounted = await client.post(
        f"/api/vehicles/{vin}/tires/{made.json()['id']}/mount",
        headers=headers,
        json={"position": "FR", "mounted_on": DAY.isoformat(), "mounted_odometer_km": km},
    )
    assert mounted.status_code == 200, mounted.text
    return ODOMETER_SOURCE_TIRE_MOUNT


async def _dismount_on_day(client: AsyncClient, headers, vin: str, km: str) -> str:
    tire_id = await _create_and_mount(client, headers, vin, "RL", mounted_on=EARLIER.isoformat())
    off = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/dismount",
        headers=headers,
        json={"dismounted_on": DAY.isoformat(), "dismounted_odometer_km": km},
    )
    assert off.status_code == 200, off.text
    return ODOMETER_SOURCE_TIRE_DISMOUNT


async def _retire_on_day(client: AsyncClient, headers, vin: str, km: str) -> str:
    tire_id = await _create_and_mount(client, headers, vin, "RR", mounted_on=EARLIER.isoformat())
    retired = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/retire",
        headers=headers,
        json={"dismounted_on": DAY.isoformat(), "dismounted_odometer_km": km},
    )
    assert retired.status_code == 200, retired.text
    return ODOMETER_SOURCE_TIRE_DISMOUNT


async def _rotate_on_day(client: AsyncClient, headers, vin: str, km: str) -> str:
    left = await _create_and_mount(client, headers, vin, "FL", mounted_on=EARLIER.isoformat())
    right = await _create_and_mount(client, headers, vin, "FR", mounted_on=EARLIER.isoformat())
    rotated = await client.post(
        f"/api/vehicles/{vin}/tires/rotate",
        headers=headers,
        json={
            "rotated_on": DAY.isoformat(),
            "odometer_km": km,
            "moves": [
                {"tire_id": left, "position": "FR"},
                {"tire_id": right, "position": "FL"},
            ],
        },
    )
    assert rotated.status_code == 200, rotated.text
    return ODOMETER_SOURCE_ROTATION


def _own_row(rows: list[Row], km: str, source: str) -> None:
    """Assert `rows` ends with one record the tire event created for itself."""
    (day, odometer, notes, row_source) = rows[-1]
    assert (day, odometer, row_source) == (DAY, Decimal(km), source)
    assert notes is not None and notes.startswith(owner_tag(source))


async def _read_odometer(client: AsyncClient, headers, vin: str, tire_id: int, km: str) -> dict:
    logged = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings",
        headers=headers,
        json={"recorded_at": DAY.isoformat(), "odometer_km": km, "tread_depth_mm": "7.0"},
    )
    assert logged.status_code == 201, logged.text
    return logged.json()


@pytest.mark.asyncio
class TestAnotherSourcesReadingIsNeverTakenOver:
    @pytest.mark.parametrize(
        "writer",
        [
            _mount_on_day,
            _mount_existing_on_day,
            _dismount_on_day,
            _retire_on_day,
            _rotate_on_day,
        ],
        ids=["create_and_mount", "mount", "dismount", "retire", "rotate"],
    )
    async def test_a_tire_write_leaves_a_service_visits_reading_alone(
        self, client: AsyncClient, auth_headers, vehicle, db_session, writer
    ):
        """The service visit that replaced the tires recorded the odometer that
        day. Mounting them at a higher figure used to overwrite the visit's
        value and re-mark the record as the mount's own. The visit's record now
        stays as it was, and the tire event's figure, being higher, is recorded
        beside it as the event's own."""
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "50000")]

        source = await writer(client, auth_headers, vehicle, "50012")

        rows = await _rows(db_session, vehicle)
        assert rows[0] == _service_row(visit_id, "50000")
        assert len(rows) == 2
        _own_row(rows, "50012", source)

    @pytest.mark.parametrize(
        "writer",
        [
            _mount_on_day,
            _mount_existing_on_day,
            _dismount_on_day,
            _retire_on_day,
            _rotate_on_day,
        ],
        ids=["create_and_mount", "mount", "dismount", "retire", "rotate"],
    )
    async def test_a_tire_write_at_the_days_figure_publishes_nothing(
        self, client: AsyncClient, auth_headers, vehicle, db_session, writer
    ):
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")

        await writer(client, auth_headers, vehicle, "50000")

        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "50000")]

    async def test_the_period_editor_neither_takes_over_nor_moves_a_service_visits_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """A legacy period given the service visit's own date and odometer (what
        the editor's Use button fills in), then moved two days later. The
        visit's record used to become the period's, and the move carried it to
        the new date."""
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "143302.07")
        tire = Tire(vin=vehicle, position="FL", brand="Legacy")
        db_session.add(tire)
        await db_session.flush()
        tire_id = tire.id
        period = TireMountPeriod(
            tire_id=tire_id,
            position="FL",
            mounted_on=None,
            mounted_odometer_km=None,
            is_assumed=True,
            observed_active_on=date(2026, 9, 4),
        )
        db_session.add(period)
        await db_session.commit()
        period_id = period.id
        url = f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}"

        used = await client.put(
            url,
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "mounted_odometer_km": "143302.07"},
        )
        assert used.status_code == 200, used.text
        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "143302.07")]

        later = DAY + timedelta(days=2)
        moved = await client.put(
            url,
            headers=auth_headers,
            json={"mounted_on": later.isoformat(), "mounted_odometer_km": "143302.07"},
        )
        assert moved.status_code == 200, moved.text
        assert await _rows(db_session, vehicle) == [
            _service_row(visit_id, "143302.07"),
            (
                later,
                Decimal("143302.07"),
                owner_tag(ODOMETER_SOURCE_TIRE_MOUNT, period_id),
                ODOMETER_SOURCE_TIRE_MOUNT,
            ),
        ]

    async def test_a_past_period_leaves_a_fuel_ups_reading_alone(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Add past period with a mount date that matches an older fill-up. The
        mount's figure is higher, so it is recorded beside the fill-up's."""
        tire_id = await _create_and_mount(
            client, auth_headers, vehicle, "FL", mounted_on=DAY.isoformat()
        )
        fuel_day = date(2026, 1, 10)
        fuel_id = await _fuel(client, auth_headers, vehicle, fuel_day, "31000")
        (fuel_record,) = await _records(db_session, vehicle)
        fuel_row = (
            fuel_record.date,
            fuel_record.odometer_km,
            tag(fuel_record),
            fuel_record.source,
            fuel_record.fuel_record_id,
        )
        assert fuel_row == (
            fuel_day,
            Decimal("31000"),
            f"owned by fuel #{fuel_id}",
            "fuel",
            fuel_id,
        )

        added = await client.post(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods",
            headers=auth_headers,
            json={
                "position": "FR",
                "mounted_on": fuel_day.isoformat(),
                "mounted_odometer_km": "31020",
                "dismounted_on": "2026-03-01",
                "dismounted_odometer_km": "36000",
            },
        )
        assert added.status_code == 201, added.text
        new_period_id = next(
            p["id"] for p in added.json()["mount_periods"] if p["position"] == "FR"
        )

        records = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, tag(r), r.source, r.fuel_record_id) for r in records] == [
            fuel_row,
            (
                fuel_day,
                Decimal("31020"),
                owner_tag(ODOMETER_SOURCE_TIRE_MOUNT, new_period_id),
                ODOMETER_SOURCE_TIRE_MOUNT,
                None,
            ),
            (
                date(2026, 3, 1),
                Decimal("36000"),
                owner_tag(ODOMETER_SOURCE_TIRE_DISMOUNT, new_period_id),
                ODOMETER_SOURCE_TIRE_DISMOUNT,
                None,
            ),
        ]

    async def test_a_reading_leaves_a_livelink_reading_alone(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        db_session.add(
            OdometerRecord(
                vin=vehicle,
                date=DAY,
                odometer_km=Decimal("61000.40"),
                source="livelink",
                notes="Auto-recorded from LiveLink (A6-Odometer)",
            )
        )
        await db_session.commit()
        stored = await client.post(
            f"/api/vehicles/{vehicle}/tires", headers=auth_headers, json={"vin": vehicle}
        )
        assert stored.status_code == 201, stored.text

        read = await client.post(
            f"/api/vehicles/{vehicle}/tires/{stored.json()['id']}/readings",
            headers=auth_headers,
            json={"recorded_at": DAY.isoformat(), "odometer_km": "61050", "tread_depth_mm": "6.5"},
        )
        assert read.status_code == 201, read.text

        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("61000.40"), "Auto-recorded from LiveLink (A6-Odometer)", "livelink"),
            (
                DAY,
                Decimal("61050"),
                owner_tag(ODOMETER_SOURCE_TIRE, stored.json()["id"]),
                ODOMETER_SOURCE_TIRE,
            ),
        ]

    async def test_a_set_fit_leaves_a_service_visits_reading_alone(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _create_and_mount(
            client, auth_headers, vehicle, "FL", mounted_on="2025-11-01"
        )
        off = await client.post(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/dismount",
            headers=auth_headers,
            json={"dismounted_on": "2026-04-01"},
        )
        assert off.status_code == 200, off.text
        winter = await client.post(
            f"/api/vehicles/{vehicle}/tire-sets", headers=auth_headers, json={"name": "Winter"}
        )
        assert winter.status_code == 201, winter.text
        set_id = winter.json()["id"]
        assigned = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}",
            headers=auth_headers,
            json={"set_id": set_id},
        )
        assert assigned.status_code == 200, assigned.text
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")

        fitted = await client.post(
            f"/api/vehicles/{vehicle}/tire-sets/{set_id}/mount",
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "odometer_km": "50012"},
        )
        assert fitted.status_code == 200, fitted.text

        assert await _rows(db_session, vehicle) == [
            _service_row(visit_id, "50000"),
            (
                DAY,
                Decimal("50012"),
                owner_tag(ODOMETER_SOURCE_SET, set_id),
                ODOMETER_SOURCE_SET,
            ),
        ]

    async def test_a_tire_delete_leaves_the_reading_it_did_not_create(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The last step of the chain: a record a tire had taken over went with
        the tire when it was deleted."""
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )

        gone = await client.delete(f"/api/vehicles/{vehicle}/tires/{tire_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text

        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "50000")]


async def _tire_json(client: AsyncClient, headers, vin: str, tire_id: int) -> dict:
    listed = await client.get(f"/api/vehicles/{vin}/tires", headers=headers)
    assert listed.status_code == 200, listed.text
    return next(t for t in listed.json()["tires"] if t["id"] == tire_id)


@pytest.mark.asyncio
class TestTheVehiclesLatestReadingKeepsUpWithTheTire:
    """A service visit and the mount it did, on one day: the vehicle's latest
    reading must not stay below the mount odometer, or the new tire's distance
    reads as the odometer running backwards until some later reading."""

    async def test_a_mount_above_the_days_reading_is_recorded_beside_it(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (period_id,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        assert await _rows(db_session, vehicle) == [
            _service_row(visit_id, "50000"),
            (
                DAY,
                Decimal("50012"),
                owner_tag(ODOMETER_SOURCE_TIRE_MOUNT, period_id),
                ODOMETER_SOURCE_TIRE_MOUNT,
            ),
        ]
        tire = await _tire_json(client, auth_headers, vehicle, tire_id)
        assert tire["distance_status"] == "complete"
        assert Decimal(tire["distance_km"]) == Decimal("0")

    async def test_a_mount_within_the_tolerance_of_the_days_reading_publishes_nothing(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """50,000.1 km is within 3 ppm plus 0.01 km of 50,000: the same reading,
        so no near-duplicate record, and the distance is not a rollback."""
        assert Decimal("0.1") < Decimal("50000") * Decimal("3e-6") + Decimal("0.01")
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50000.1",
        )

        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "50000")]
        tire = await _tire_json(client, auth_headers, vehicle, tire_id)
        assert tire["distance_status"] == "complete"

    async def test_a_mount_below_the_days_reading_publishes_nothing(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="49990",
        )

        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "50000")]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (Decimal("50000"), DAY)

    async def test_a_moved_period_drops_its_record_on_a_day_that_already_reads_higher(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The period owns its mount record on D. Moved to D+1, where LiveLink
        already read higher, the record is deleted rather than carried there;
        the LiveLink record is untouched. Moved again to D+2, a day with no
        record, the period owns nothing any more, so a new record is created
        there."""
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (owned,) = await _records(db_session, vehicle)
        owned_id, marker = owned.id, tag(owned)
        assert marker is not None and marker.startswith(owner_tag("tire_mount"))
        next_day, day_after = DAY + timedelta(days=1), DAY + timedelta(days=2)
        livelink = (
            next_day,
            Decimal("50100"),
            "Auto-recorded from LiveLink (A6-Odometer)",
            "livelink",
        )
        db_session.add(
            OdometerRecord(
                vin=vehicle,
                date=next_day,
                odometer_km=Decimal("50100"),
                source="livelink",
                notes="Auto-recorded from LiveLink (A6-Odometer)",
            )
        )
        await db_session.commit()
        (period,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )
        url = f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period.id}"

        moved = await client.put(
            url,
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50012"},
        )
        assert moved.status_code == 200, moved.text
        assert await _rows(db_session, vehicle) == [livelink]

        again = await client.put(
            url,
            headers=auth_headers,
            json={"mounted_on": day_after.isoformat(), "mounted_odometer_km": "50012"},
        )
        assert again.status_code == 200, again.text
        records = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, tag(r), r.source) for r in records] == [
            livelink,
            (day_after, Decimal("50012"), marker, ODOMETER_SOURCE_TIRE_MOUNT),
        ]
        assert records[1].id != owned_id

    async def test_a_moved_period_is_the_latest_reading_beside_a_newer_lower_record(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The target day holds a lower record entered after the period's own.
        The period's record is created there again for the period; being the
        day's highest reading, it is the vehicle's current one, so the open
        period's distance is not a rollback. The lower record is untouched."""
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (owned,) = await _records(db_session, vehicle)
        owned_id, marker = owned.id, tag(owned)
        next_day = DAY + timedelta(days=1)
        visit_id = await _service_visit(client, auth_headers, vehicle, next_day, "50000")
        (period,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        moved = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period.id}",
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50012"},
        )
        assert moved.status_code == 200, moved.text

        records = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, tag(r), r.source) for r in records] == [
            (
                next_day,
                Decimal("50000"),
                f"owned by service_visit #{visit_id}",
                "service_visit",
            ),
            (next_day, Decimal("50012"), marker, ODOMETER_SOURCE_TIRE_MOUNT),
        ]
        assert records[1].id != owned_id
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50012"),
            next_day,
        )
        tire = await _tire_json(client, auth_headers, vehicle, tire_id)
        assert tire["distance_status"] == "complete"

    async def test_an_edited_mount_stays_the_days_latest_beside_a_newer_lower_record(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Same day, no move: a lower manual entry was added after the mount, and
        the mount odometer is then corrected upwards. The period's record is
        created again for the period, and the vehicle's current reading, the
        day's highest, follows the correction."""
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (owned,) = await _records(db_session, vehicle)
        marker = tag(owned)
        manual = await client.post(
            f"/api/vehicles/{vehicle}/odometer",
            headers=auth_headers,
            json={"vin": vehicle, "date": DAY.isoformat(), "odometer_km": "50000", "notes": "hand"},
        )
        assert manual.status_code == 201, manual.text
        (period_id,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "mounted_odometer_km": "50020"},
        )
        assert edited.status_code == 200, edited.text

        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("50000"), "hand", "manual"),
            (DAY, Decimal("50020"), marker, ODOMETER_SOURCE_TIRE_MOUNT),
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (Decimal("50020"), DAY)


@pytest.mark.asyncio
class TestATireEventStillKeepsItsOwnRecord:
    async def test_a_mount_on_a_free_day_creates_its_record_and_an_edit_updates_it_in_place(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50000",
        )
        (period_id,) = [
            p.id
            for p in (
                await db_session.execute(
                    select(TireMountPeriod).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        ]
        marker = owner_tag(ODOMETER_SOURCE_TIRE_MOUNT, period_id)
        (created,) = await _records(db_session, vehicle)
        created_id = created.id
        assert (created.date, created.odometer_km, tag(created)) == (DAY, Decimal("50000"), marker)
        # A later row on another day, so a delete and recreate of the mount's
        # record could not reuse its id (SQLite hands out the highest plus one).
        later = await client.post(
            f"/api/vehicles/{vehicle}/odometer",
            headers=auth_headers,
            json={"vin": vehicle, "date": "2026-07-01", "odometer_km": "50900", "notes": "hand"},
        )
        assert later.status_code == 201, later.text

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "mounted_odometer_km": "50040"},
        )
        assert edited.status_code == 200, edited.text

        updated, _hand = await _records(db_session, vehicle)
        assert (updated.id, updated.date, updated.odometer_km, tag(updated)) == (
            created_id,
            DAY,
            Decimal("50040"),
            marker,
        )

    async def test_a_second_reading_updates_its_own_record_beside_a_newer_one(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The tire's own record is found by its owner, not by being the day's
        newest: a manual entry added after the first reading does not stop the
        tire's own figure from being corrected."""
        stored = await client.post(
            f"/api/vehicles/{vehicle}/tires", headers=auth_headers, json={"vin": vehicle}
        )
        assert stored.status_code == 201, stored.text
        tire_id = stored.json()["id"]
        readings = f"/api/vehicles/{vehicle}/tires/{tire_id}/readings"
        first = await client.post(
            readings,
            headers=auth_headers,
            json={"recorded_at": DAY.isoformat(), "odometer_km": "50000", "tread_depth_mm": "7.0"},
        )
        assert first.status_code == 201, first.text
        manual = await client.post(
            f"/api/vehicles/{vehicle}/odometer",
            headers=auth_headers,
            json={"vin": vehicle, "date": DAY.isoformat(), "odometer_km": "50100", "notes": "hand"},
        )
        assert manual.status_code == 201, manual.text

        second = await client.post(
            readings,
            headers=auth_headers,
            json={"recorded_at": DAY.isoformat(), "odometer_km": "50060", "pressure_kpa": "230"},
        )
        assert second.status_code == 201, second.text

        assert await _rows(db_session, vehicle) == [
            (
                DAY,
                Decimal("50060"),
                owner_tag(ODOMETER_SOURCE_TIRE, tire_id),
                ODOMETER_SOURCE_TIRE,
            ),
            (DAY, Decimal("50100"), "hand", "manual"),
        ]


@pytest.mark.asyncio
class TestATiresRowKeepsTheDaysHighest:
    """Every reading of a tire publishes as the tire's, so one row stands for all of
    them that day. A lower one logged later leaves it alone (#224). A period's row holds one
    event, and the editor still corrects it down."""

    async def test_a_lower_reading_of_the_tire_that_day_leaves_its_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        stored = await client.post(
            f"/api/vehicles/{vehicle}/tires", headers=auth_headers, json={"vin": vehicle}
        )
        assert stored.status_code == 201, stored.text
        tire_id = stored.json()["id"]
        await _read_odometer(client, auth_headers, vehicle, tire_id, "50100")
        logged = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")

        assert sorted(Decimal(r["odometer_km"]) for r in logged["readings"]) == [
            Decimal("50000"),
            Decimal("50100"),
        ]
        assert await _rows(db_session, vehicle) == [
            (
                DAY,
                Decimal("50100"),
                owner_tag(ODOMETER_SOURCE_TIRE, tire_id),
                ODOMETER_SOURCE_TIRE,
            )
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (Decimal("50100"), DAY)

    async def test_the_period_editor_still_corrects_a_mount_down(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50100",
        )
        (period_id,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "mounted_odometer_km": "50000"},
        )
        assert edited.status_code == 200, edited.text

        assert await _rows(db_session, vehicle) == [
            (
                DAY,
                Decimal("50000"),
                owner_tag(ODOMETER_SOURCE_TIRE_MOUNT, period_id),
                ODOMETER_SOURCE_TIRE_MOUNT,
            )
        ]


@pytest.mark.asyncio
class TestNonTireSourcesKeepOneReadingPerDay:
    async def test_a_second_fill_up_on_a_day_takes_over_the_first_ones_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        first = await _fuel(client, auth_headers, vehicle, DAY, "70000")
        assert [(r.notes, r.fuel_record_id) for r in await _records(db_session, vehicle)] == [
            (None, first)
        ]

        second = await _fuel(client, auth_headers, vehicle, DAY, "70300")

        records = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.notes, r.source, r.fuel_record_id) for r in records] == [
            (DAY, Decimal("70300"), None, "fuel", second)
        ]
        assert not {r.source for r in records} & TIRE_SOURCES

    async def test_a_fill_up_edit_updates_its_own_row_beside_a_newer_manual_one(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """A source's own row is found by its owner column first: a manual entry added
        later that day does not stop the fill-up's corrected figure landing."""
        fuel_id = await _fuel(client, auth_headers, vehicle, DAY, "70000")
        manual = await client.post(
            f"/api/vehicles/{vehicle}/odometer",
            headers=auth_headers,
            json={"vin": vehicle, "date": DAY.isoformat(), "odometer_km": "70100", "notes": "hand"},
        )
        assert manual.status_code == 201, manual.text

        edited = await client.put(
            f"/api/vehicles/{vehicle}/fuel/{fuel_id}",
            headers=auth_headers,
            json={"odometer_km": "70050"},
        )
        assert edited.status_code == 200, edited.text

        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("70050"), f"owned by fuel #{fuel_id}", "fuel"),
            (DAY, Decimal("70100"), "hand", "manual"),
        ]


async def _owners(
    db_session, vin: str
) -> list[tuple[Decimal, str | None, str, int | None, int | None]]:
    """Each row's figure, note, source and fill-up and visit columns, oldest id first."""
    db_session.expire_all()
    found = await db_session.scalars(
        select(OdometerRecord).where(OdometerRecord.vin == vin).order_by(OdometerRecord.id)
    )
    return [
        (r.odometer_km, r.notes, r.source, r.fuel_record_id, r.service_visit_id)
        for r in found.all()
    ]


@pytest.mark.asyncio
class TestATypedNoteIsNeverClaimed:
    """A note is the user's, so a claim would carry it to another record's reading."""

    async def test_a_visit_writes_beside_a_noted_fill_up_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        fuel_id = await _fuel(client, auth_headers, vehicle, DAY, "50000")
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="trip start")

        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50010")

        # main: one row, 50010 owned by the visit, "trip start" moved onto it
        assert await _owners(db_session, vehicle) == [
            (Decimal("50000.00"), "trip start", "fuel", fuel_id, None),
            (Decimal("50010.00"), None, "service_visit", None, visit_id),
        ]
        gone = await client.delete(
            f"/api/vehicles/{vehicle}/service-visits/{visit_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert await _owners(db_session, vehicle) == [
            (Decimal("50000.00"), "trip start", "fuel", fuel_id, None)
        ]

    async def test_a_fill_up_writes_beside_a_noted_visit_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "49990")
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="oil change day")

        fuel_id = await _fuel(client, auth_headers, vehicle, DAY, "50000")

        # main: one row, 50000 owned by the fill-up, "oil change day" moved onto it
        assert await _owners(db_session, vehicle) == [
            (Decimal("49990.00"), "oil change day", "service_visit", None, visit_id),
            (Decimal("50000.00"), None, "fuel", fuel_id, None),
        ]

    async def test_a_noted_row_reading_at_or_above_gets_nothing_beside_it(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Writing beside follows the non-claiming rule: the day already reads that high."""
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="oil change day")

        await _fuel(client, auth_headers, vehicle, DAY, "50000")

        # main: one row, owned by the fill-up, "oil change day" moved onto it
        assert await _owners(db_session, vehicle) == [
            (Decimal("50000.00"), "oil change day", "service_visit", None, visit_id)
        ]

    async def test_an_un_noted_row_is_still_claimed(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        await _fuel(client, auth_headers, vehicle, DAY, "50000")
        (row,) = await _records(db_session, vehicle)
        # Blank counts as no note.
        await _put_row(client, auth_headers, vehicle, row.id, notes="   ")

        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50010")

        claimed = await _owners(db_session, vehicle)
        assert [figures[2:] for figures in claimed] == [("service_visit", None, visit_id)]
        assert claimed[0][0] == Decimal("50010.00")


@pytest.mark.asyncio
class TestNonTireSourcesNeverTakeOverATiresRow:
    """Fuel, DEF and service visits take over the day's automatic row, but not
    one a tire event wrote: that row is moved and deleted with the tire, and a
    service visit that took it over removed the tire's reading."""

    async def test_resaving_a_same_day_service_visit_keeps_the_tires_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        before = await _rows(db_session, vehicle)
        assert before[0] == _service_row(visit_id, "50000")
        _own_row(before, "50012", ODOMETER_SOURCE_TIRE_MOUNT)

        saved = await client.put(
            f"/api/vehicles/{vehicle}/service-visits/{visit_id}",
            headers=auth_headers,
            json={"notes": "invoice attached"},
        )
        assert saved.status_code == 200, saved.text

        assert await _rows(db_session, vehicle) == before
        tire = await _tire_json(client, auth_headers, vehicle, tire_id)
        assert tire["distance_status"] == "complete"

    async def test_a_new_service_visit_beside_a_tires_row_creates_its_own(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (tire_row,) = await _rows(db_session, vehicle)

        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "50000")

        assert await _rows(db_session, vehicle) == [tire_row, _service_row(visit_id, "50000")]


@pytest.mark.asyncio
class TestTheOwnedMoveOntoAnOlderHigherRecord:
    async def test_a_period_moved_onto_an_older_higher_record_drops_its_own(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The LiveLink record on D+1 is older than the mount's own record, so
        only its higher figure, not a newer id, says the day already reads at
        least as high: the owned record is deleted, the LiveLink record kept."""
        next_day = DAY + timedelta(days=1)
        livelink = (
            next_day,
            Decimal("50100"),
            "Auto-recorded from LiveLink (A6-Odometer)",
            "livelink",
        )
        db_session.add(
            OdometerRecord(
                vin=vehicle,
                date=next_day,
                odometer_km=Decimal("50100"),
                source="livelink",
                notes="Auto-recorded from LiveLink (A6-Odometer)",
            )
        )
        await db_session.commit()
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (period_id,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        moved = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50012"},
        )
        assert moved.status_code == 200, moved.text

        assert await _rows(db_session, vehicle) == [livelink]


@pytest.mark.asyncio
class TestAZeroDistanceKeepsItsScale:
    async def test_a_mount_within_the_tolerance_above_the_days_reading_reads_zero_point_zero_zero(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """89,044 mi as a service visit saved before the exact mile stored it,
        and the mount typed today: one reading, so no tire row, and the clamp
        inside the tolerance is the tire's only contribution. It serialises
        like every other distance, to the hundredth."""
        visit_id = await _service_visit(client, auth_headers, vehicle, DAY, "143302.07")
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="143302.43",
        )
        assert await _rows(db_session, vehicle) == [_service_row(visit_id, "143302.07")]

        tire = await _tire_json(client, auth_headers, vehicle, tire_id)
        assert tire["distance_status"] == "complete"
        assert tire["distance_km"] == "0.00"


async def _rotate(client: AsyncClient, headers, vin: str, km: str, *moves: tuple[int, str]) -> int:
    rotated = await client.post(
        f"/api/vehicles/{vin}/tires/rotate",
        headers=headers,
        json={
            "rotated_on": DAY.isoformat(),
            "odometer_km": km,
            "moves": [{"tire_id": tire_id, "position": to} for tire_id, to in moves],
        },
    )
    return rotated.status_code


async def _put_row(client: AsyncClient, headers, vin: str, row_id: int, **body: str) -> None:
    edited = await client.put(f"/api/vehicles/{vin}/odometer/{row_id}", headers=headers, json=body)
    assert edited.status_code == 200, edited.text


async def _stored_tire(client: AsyncClient, headers, vin: str) -> int:
    made = await client.post(f"/api/vehicles/{vin}/tires", headers=headers, json={"vin": vin})
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _def_purchase(client: AsyncClient, headers, vin: str, day: date, km: str) -> int:
    made = await client.post(
        f"/api/vehicles/{vin}/def",
        headers=headers,
        json={"vin": vin, "date": day.isoformat(), "odometer_km": km, "liters": 9.5},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


@pytest.mark.asyncio
class TestOneRotationRowADay:
    async def test_two_rotations_on_one_day_share_one_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """A rotation has no record to own its row, so the day's rotation row is
        every rotation's, and it keeps the highest, like a tire's own row."""
        fl, fr, rl, rr = [
            await _create_and_mount(
                client, auth_headers, vehicle, position, mounted_on=EARLIER.isoformat()
            )
            for position in ("FL", "FR", "RL", "RR")
        ]
        assert await _rotate(client, auth_headers, vehicle, "50000", (fl, "FR"), (fr, "FL")) == 200
        assert await _rotate(client, auth_headers, vehicle, "50100", (rl, "RR"), (rr, "RL")) == 200

        # main: two rows, one per `min(moving_ids)` marker
        one_row = [(DAY, Decimal("50100"), owner_tag(ODOMETER_SOURCE_ROTATION), "tire_rotation")]
        assert await _rows(db_session, vehicle) == one_row

        # The front pair again, lower: the row keeps the day's highest.
        assert await _rotate(client, auth_headers, vehicle, "50050", (fl, "FL"), (fr, "FR")) == 200
        assert await _rows(db_session, vehicle) == one_row


@pytest.mark.asyncio
class TestTheOneDayBacker:
    async def test_a_fill_ups_freed_day_publishes_a_tire_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        fuel_id = await _fuel(client, auth_headers, vehicle, DAY, "50100")
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        await _read_odometer(client, auth_headers, vehicle, tire_id, "50050")
        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("50100"), f"owned by fuel #{fuel_id}", "fuel")
        ]

        gone = await client.delete(f"/api/vehicles/{vehicle}/fuel/{fuel_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text

        # main: D empty
        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("50050"), owner_tag(ODOMETER_SOURCE_TIRE, tire_id), "tire")
        ]

    async def test_a_tire_readings_freed_day_publishes_a_def_purchase(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        await db_session.execute(
            update(Vehicle).where(Vehicle.vin == vehicle).values(fuel_type="Diesel")
        )
        await db_session.commit()
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50050")
        def_id = await _def_purchase(client, auth_headers, vehicle, DAY, "50005")
        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("50050"), owner_tag(ODOMETER_SOURCE_TIRE, tire_id), "tire")
        ]

        reading_id = read["readings"][0]["id"]
        gone = await client.delete(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text

        # main: D empty
        assert await _rows(db_session, vehicle) == [
            (DAY, Decimal("50005"), f"owned by def #{def_id}", "def")
        ]


@pytest.mark.asyncio
class TestDeletesByOwner:
    async def test_deleting_a_set_keeps_its_fit_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _create_and_mount(
            client, auth_headers, vehicle, "FL", mounted_on="2025-11-01"
        )
        off = await client.post(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/dismount",
            headers=auth_headers,
            json={"dismounted_on": "2026-04-01"},
        )
        assert off.status_code == 200, off.text
        winter = await client.post(
            f"/api/vehicles/{vehicle}/tire-sets", headers=auth_headers, json={"name": "Winter"}
        )
        assert winter.status_code == 201, winter.text
        set_id = winter.json()["id"]
        assigned = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}",
            headers=auth_headers,
            json={"set_id": set_id},
        )
        assert assigned.status_code == 200, assigned.text
        fitted = await client.post(
            f"/api/vehicles/{vehicle}/tire-sets/{set_id}/mount",
            headers=auth_headers,
            json={"mounted_on": DAY.isoformat(), "odometer_km": "50000"},
        )
        assert fitted.status_code == 200, fitted.text
        (fit,) = await _records(db_session, vehicle)
        assert (fit.source, fit.tire_set_id, fit.notes) == (ODOMETER_SOURCE_SET, set_id, None)

        gone = await client.delete(
            f"/api/vehicles/{vehicle}/tire-sets/{set_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text

        # The reading stays, owned by nothing now.
        (kept,) = await _records(db_session, vehicle)
        assert (kept.id, kept.date, kept.odometer_km, kept.source, kept.tire_set_id) == (
            fit.id,
            DAY,
            Decimal("50000"),
            ODOMETER_SOURCE_SET,
            None,
        )

    async def test_deleting_a_tire_removes_a_mount_row_moved_by_hand(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Found by its period wherever it sits, and the day it frees is handed
        to the figure that stood behind it there."""
        moved_to = DAY + timedelta(days=1)
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50000",
        )
        (mount_row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, mount_row.id, date=moved_to.isoformat())
        other = await _stored_tire(client, auth_headers, vehicle)
        logged = await client.post(
            f"/api/vehicles/{vehicle}/tires/{other}/readings",
            headers=auth_headers,
            json={
                "recorded_at": moved_to.isoformat(),
                "odometer_km": "49990",
                "tread_depth_mm": "7.0",
            },
        )
        assert logged.status_code == 201, logged.text
        assert [(r.date, r.source) for r in await _records(db_session, vehicle)] == [
            (moved_to, ODOMETER_SOURCE_TIRE_MOUNT)
        ]

        gone = await client.delete(f"/api/vehicles/{vehicle}/tires/{tire_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text

        assert await _rows(db_session, vehicle) == [
            (moved_to, Decimal("49990"), owner_tag(ODOMETER_SOURCE_TIRE, other), "tire")
        ]

    async def test_deleting_a_tire_with_a_long_history_removes_every_period_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """An imported history can run to hundreds of periods. Two OR branches each
        went past SQLite's expression depth, so the delete failed."""
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        periods = [
            TireMountPeriod(
                tire_id=tire_id,
                position="FL",
                mounted_on=EARLIER,
                dismounted_on=EARLIER + timedelta(days=1),
            )
            for _ in range(600)
        ]
        db_session.add_all(periods)
        await db_session.flush()
        for n, period in enumerate(periods):
            kind = ODOMETER_SOURCE_TIRE_MOUNT if n % 2 else ODOMETER_SOURCE_TIRE_DISMOUNT
            db_session.add(
                OdometerRecord(
                    vin=vehicle,
                    date=DAY - timedelta(days=n % 3),
                    odometer_km=Decimal(40000 + n),
                    source=kind,
                    tire_mount_period_id=period.id,
                )
            )
        db_session.add(
            HoursRecord(
                vin=vehicle,
                date=DAY,
                engine_hours=Decimal("120.0"),
                source=ODOMETER_SOURCE_TIRE_MOUNT,
                tire_mount_period_id=periods[-1].id,
            )
        )
        db_session.add(
            OdometerRecord(vin=vehicle, date=EARLIER, odometer_km=Decimal("39000"), source="manual")
        )
        await db_session.commit()
        assert len(await _records(db_session, vehicle)) == 601

        gone = await client.delete(f"/api/vehicles/{vehicle}/tires/{tire_id}", headers=auth_headers)
        # main on SQLite: 500, "Expression tree is too large (maximum depth 1000)"
        assert gone.status_code == 204, gone.text

        assert await _rows(db_session, vehicle) == [(EARLIER, Decimal("39000.00"), None, "manual")]
        hours = await db_session.scalars(select(HoursRecord).where(HoursRecord.vin == vehicle))
        assert hours.all() == []
        left = await db_session.scalars(
            select(TireMountPeriod).where(TireMountPeriod.tire_id == tire_id)
        )
        assert left.all() == []


@pytest.mark.asyncio
class TestADeleteAndRepublishKeepsTheNote:
    async def test_a_period_edit_that_republishes_its_row_keeps_the_note(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """A newer, lower row on the target day makes the editor delete the
        mount row and publish it afresh. The user's note comes along."""
        next_day = DAY + timedelta(days=1)
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (mount_row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, mount_row.id, notes="new tires")
        manual = await client.post(
            f"/api/vehicles/{vehicle}/odometer",
            headers=auth_headers,
            json={
                "vin": vehicle,
                "date": next_day.isoformat(),
                "odometer_km": "50000",
                "notes": "hand",
            },
        )
        assert manual.status_code == 201, manual.text
        (period_id,) = (
            (
                await db_session.execute(
                    select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
                )
            )
            .scalars()
            .all()
        )

        moved = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50012"},
        )
        assert moved.status_code == 200, moved.text

        hand, republished = await _records(db_session, vehicle)
        assert hand.id == manual.json()["id"]
        assert republished.id != mount_row.id
        # main: the marker as the note
        assert (
            republished.date,
            republished.source,
            republished.tire_mount_period_id,
            republished.notes,
        ) == (next_day, ODOMETER_SOURCE_TIRE_MOUNT, period_id, "new tires")

    async def test_a_reading_edit_keeps_its_rows_note(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The edit withdraws the row and publishes it again at the new figure,
        note and all. A delete with nothing published takes row and note away."""
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        reading_id = read["readings"][0]["id"]
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="new tires")
        reading_url = f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}"

        edited = await client.put(reading_url, headers=auth_headers, json={"odometer_km": "50100"})
        assert edited.status_code == 200, edited.text

        (republished,) = await _records(db_session, vehicle)
        # main: the marker as the note
        assert (
            republished.odometer_km,
            republished.source,
            republished.tire_id,
            republished.notes,
        ) == (Decimal("50100"), ODOMETER_SOURCE_TIRE, tire_id, "new tires")

        gone = await client.delete(reading_url, headers=auth_headers)
        assert gone.status_code == 204, gone.text
        assert await _records(db_session, vehicle) == []

    async def test_a_reading_edit_keeps_the_note_when_a_same_day_reading_backs_the_day(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Two readings of one tire on one day. The withdraw lets the backer
        publish the lower one as a bare row, and the edit's publish then raises
        that row: the note still lands on it."""
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        high = await _read_odometer(client, auth_headers, vehicle, tire_id, "50100")
        high_id = high["readings"][0]["id"]
        await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="new tires")

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{high_id}",
            headers=auth_headers,
            json={"odometer_km": "50200"},
        )
        assert edited.status_code == 200, edited.text

        (republished,) = await _records(db_session, vehicle)
        assert (republished.odometer_km, republished.tire_id, republished.notes) == (
            Decimal("50200"),
            tire_id,
            "new tires",
        )


async def _manual(client: AsyncClient, headers, vin: str, day: date, km: str) -> int:
    made = await client.post(
        f"/api/vehicles/{vin}/odometer",
        headers=headers,
        json={"vin": vin, "date": day.isoformat(), "odometer_km": km},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _period_id(db_session, tire_id: int) -> int:
    (period_id,) = (
        (
            await db_session.execute(
                select(TireMountPeriod.id).where(TireMountPeriod.tire_id == tire_id)
            )
        )
        .scalars()
        .all()
    )
    return period_id


@pytest.mark.asyncio
class TestAHeldBackFollowKeepsTheNote:
    """A follow onto a day that already reads higher publishes nothing. A row
    someone typed a note on moves there anyway, so the note survives."""

    async def test_a_noted_mount_row_moves_beside_a_higher_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        next_day = DAY + timedelta(days=1)
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (mount_row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, mount_row.id, notes="rotated at shop")
        manual_id = await _manual(client, auth_headers, vehicle, next_day, "50100")
        period_id = await _period_id(db_session, tire_id)

        moved = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50050"},
        )
        assert moved.status_code == 200, moved.text

        # 4cebfda1: only the manual row is left, the note is gone
        kept, hand = await _records(db_session, vehicle)
        assert (
            kept.id,
            kept.date,
            kept.odometer_km,
            kept.source,
            kept.tire_mount_period_id,
            kept.notes,
        ) == (
            mount_row.id,
            next_day,
            Decimal("50050.00"),
            ODOMETER_SOURCE_TIRE_MOUNT,
            period_id,
            "rotated at shop",
        )
        assert (hand.id, hand.odometer_km) == (manual_id, Decimal("50100.00"))
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50100.00"),
            next_day,
        )

    async def test_an_un_noted_mount_row_still_goes(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        next_day = DAY + timedelta(days=1)
        tire_id = await _create_and_mount(
            client,
            auth_headers,
            vehicle,
            "FL",
            mounted_on=DAY.isoformat(),
            mounted_odometer_km="50012",
        )
        (mount_row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, mount_row.id, notes="  ")
        await _manual(client, auth_headers, vehicle, next_day, "50100")
        period_id = await _period_id(db_session, tire_id)

        moved = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/mount-periods/{period_id}",
            headers=auth_headers,
            json={"mounted_on": next_day.isoformat(), "mounted_odometer_km": "50050"},
        )
        assert moved.status_code == 200, moved.text

        assert await _rows(db_session, vehicle) == [(next_day, Decimal("50100.00"), None, "manual")]

    async def test_a_noted_reading_row_goes_back_beside_a_higher_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        reading_id = read["readings"][0]["id"]
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="rotated at shop")
        manual_id = await _manual(client, auth_headers, vehicle, DAY, "50200")

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}",
            headers=auth_headers,
            json={"odometer_km": "50100"},
        )
        assert edited.status_code == 200, edited.text

        # 4cebfda1: only the manual row is left, the note is gone
        hand, kept = await _records(db_session, vehicle)
        assert (hand.id, hand.odometer_km) == (manual_id, Decimal("50200.00"))
        assert (kept.date, kept.odometer_km, kept.source, kept.tire_id, kept.notes) == (
            DAY,
            Decimal("50100.00"),
            ODOMETER_SOURCE_TIRE,
            tire_id,
            "rotated at shop",
        )
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50200.00"),
            DAY,
        )

    async def test_a_reading_moved_under_its_tires_own_row_hands_it_the_note(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """A tire keeps one row a day, so the note lands on the one already there."""
        later = DAY + timedelta(days=3)
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        reading_id = read["readings"][0]["id"]
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="rotated at shop")
        logged = await client.post(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings",
            headers=auth_headers,
            json={
                "recorded_at": later.isoformat(),
                "odometer_km": "50300",
                "tread_depth_mm": "6.5",
            },
        )
        assert logged.status_code == 201, logged.text

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}",
            headers=auth_headers,
            json={"recorded_at": later.isoformat(), "odometer_km": "50200"},
        )
        assert edited.status_code == 200, edited.text

        # 4cebfda1: the one row has no note
        (own,) = await _records(db_session, vehicle)
        assert (own.date, own.odometer_km, own.tire_id, own.notes) == (
            later,
            Decimal("50300.00"),
            tire_id,
            "rotated at shop",
        )

    async def test_an_un_noted_reading_row_still_goes(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        reading_id = read["readings"][0]["id"]
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes=" \n ")
        await _manual(client, auth_headers, vehicle, DAY, "50200")

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}",
            headers=auth_headers,
            json={"odometer_km": "50100"},
        )
        assert edited.status_code == 200, edited.text

        assert await _rows(db_session, vehicle) == [(DAY, Decimal("50200.00"), None, "manual")]

    async def test_a_reading_moved_under_its_tires_noted_row_joins_its_note_on(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The row already there has a note of its own. A tire keeps one row a
        day, so the moved note joins it on a new line."""
        later = DAY + timedelta(days=3)
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        read = await _read_odometer(client, auth_headers, vehicle, tire_id, "50000")
        reading_id = read["readings"][0]["id"]
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes="rotated at shop")
        logged = await client.post(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings",
            headers=auth_headers,
            json={
                "recorded_at": later.isoformat(),
                "odometer_km": "50300",
                "tread_depth_mm": "6.5",
            },
        )
        assert logged.status_code == 201, logged.text
        _, other = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, other.id, notes="spare check")

        edited = await client.put(
            f"/api/vehicles/{vehicle}/tires/{tire_id}/readings/{reading_id}",
            headers=auth_headers,
            json={"recorded_at": later.isoformat(), "odometer_km": "50200"},
        )
        assert edited.status_code == 200, edited.text

        # 4cebfda1: only "spare check" is left; edb6ac4e: a second row
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("50300.00"), tire_id, "spare check\nrotated at shop"),
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50300.00"),
            later,
        )


async def _log_reading(
    client: AsyncClient, headers, vin: str, tire_id: int, day: date, km: str
) -> int:
    logged = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings",
        headers=headers,
        json={"recorded_at": day.isoformat(), "odometer_km": km, "tread_depth_mm": "6.5"},
    )
    assert logged.status_code == 201, logged.text
    return max(r["id"] for r in logged.json()["readings"])


async def _edit_reading(
    client: AsyncClient, headers, vin: str, tire_id: int, reading_id: int, **body: str | None
) -> None:
    edited = await client.put(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings/{reading_id}", headers=headers, json=body
    )
    assert edited.status_code == 200, edited.text


async def _noted_reading(client: AsyncClient, headers, vin: str, db_session, day: date) -> tuple:
    """A stored tire with one reading on `day` at 50,000, its row noted "rotated at shop"."""
    tire_id = await _stored_tire(client, headers, vin)
    reading_id = await _log_reading(client, headers, vin, tire_id, day, "50000")
    (row,) = [r for r in await _records(db_session, vin) if r.tire_id == tire_id]
    await _put_row(client, headers, vin, row.id, notes="rotated at shop")
    return tire_id, reading_id


@pytest.mark.asyncio
class TestAReadingEditNeverDropsATypedNote:
    async def test_a_reading_raised_over_its_tires_noted_row_joins_its_note_on(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Not held back: the publish raises the tire's own row, which has its own note."""
        later = DAY + timedelta(days=3)
        tire_id, reading_id = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)
        await _log_reading(client, auth_headers, vehicle, tire_id, later, "50300")
        _, other = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, other.id, notes="spare check")

        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            reading_id,
            recorded_at=later.isoformat(),
            odometer_km="50400",
        )

        # 3415c3e8: "spare check" only; edb6ac4e: a second row
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("50400.00"), tire_id, "spare check\nrotated at shop"),
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50400.00"),
            later,
        )

    async def test_a_second_edit_on_a_joined_day_keeps_both_notes(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """Both notes on the tire's one row for the day, then the higher reading goes up."""
        later = DAY + timedelta(days=3)
        tire_id, reading_id = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)
        high_id = await _log_reading(client, auth_headers, vehicle, tire_id, later, "50300")
        _, other = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, other.id, notes="spare check")
        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            reading_id,
            recorded_at=later.isoformat(),
            odometer_km="50200",
        )
        await _edit_reading(client, auth_headers, vehicle, tire_id, high_id, odometer_km="50400")

        # 3415c3e8: "spare check" is gone; edb6ac4e: two rows
        rows = await _records(db_session, vehicle)
        assert [(r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (Decimal("50400.00"), tire_id, "spare check\nrotated at shop")
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50400.00"),
            later,
        )

    async def test_a_kept_row_holds_the_tires_highest_reading_of_the_day(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The kept row makes the tire a holder, so the backer skips its other
        readings that day. It has to carry the highest of them."""
        early = DAY - timedelta(days=5)
        fuel_id = await _fuel(client, auth_headers, vehicle, DAY, "50200")
        tire_id, reading_id = await _noted_reading(client, auth_headers, vehicle, db_session, early)
        # Held back under the fill-up, so it has no row.
        await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "50150")

        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            reading_id,
            recorded_at=DAY.isoformat(),
            odometer_km="50100",
        )
        kept = [r for r in await _records(db_session, vehicle) if r.tire_id == tire_id]
        # 3415c3e8: kept at 50,100
        assert [(r.date, r.odometer_km, r.notes) for r in kept] == [
            (DAY, Decimal("50150.00"), "rotated at shop")
        ]

        gone = await client.delete(f"/api/vehicles/{vehicle}/fuel/{fuel_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text
        # 3415c3e8: the day reads 50,100
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50150.00"),
            DAY,
        )

    async def test_a_blank_note_on_the_landing_row_takes_the_carried_one(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        later = DAY + timedelta(days=3)
        tire_id, reading_id = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)
        await _log_reading(client, auth_headers, vehicle, tire_id, later, "50300")
        _, other = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, other.id, notes="")

        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            reading_id,
            recorded_at=later.isoformat(),
            odometer_km="50400",
        )

        # 3415c3e8: the one row keeps ""
        rows = await _records(db_session, vehicle)
        assert [(r.id, r.odometer_km, r.notes) for r in rows] == [
            (other.id, Decimal("50400.00"), "rotated at shop")
        ]

    async def test_clearing_the_readings_figure_still_takes_the_noted_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id, reading_id = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)

        await _edit_reading(client, auth_headers, vehicle, tire_id, reading_id, odometer_km=None)

        assert await _records(db_session, vehicle) == []


async def _two_noted_readings(
    client: AsyncClient, headers, vin: str, db_session
) -> tuple[int, int, int, date]:
    """R1 on DAY at 50,000 noted "rotated at shop", R2 three days on at 50,300 noted "spare check"."""
    later = DAY + timedelta(days=3)
    tire_id, r1 = await _noted_reading(client, headers, vin, db_session, DAY)
    r2 = await _log_reading(client, headers, vin, tire_id, later, "50300")
    _, row = await _records(db_session, vin)
    await _put_row(client, headers, vin, row.id, notes="spare check")
    return tire_id, r1, r2, later


async def _delete_reading(
    client: AsyncClient, headers, vin: str, tire_id: int, reading_id: int
) -> None:
    gone = await client.delete(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings/{reading_id}", headers=headers
    )
    assert gone.status_code == 204, gone.text


@pytest.mark.asyncio
class TestATireKeepsOneRowADay:
    """Every later delete or edit leaves one row at the tire's true high for the day."""

    async def test_an_edit_under_then_the_higher_reading_deleted(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id, r1, r2, later = await _two_noted_readings(
            client, auth_headers, vehicle, db_session
        )
        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            r1,
            recorded_at=later.isoformat(),
            odometer_km="50200",
        )

        await _delete_reading(client, auth_headers, vehicle, tire_id, r2)

        # edb6ac4e: one row left at 50,300, which no reading holds
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("50200.00"), tire_id, "spare check\nrotated at shop")
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50200.00"),
            later,
        )

    async def test_an_edit_over_then_the_edited_reading_deleted(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id, r1, _, later = await _two_noted_readings(client, auth_headers, vehicle, db_session)
        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            r1,
            recorded_at=later.isoformat(),
            odometer_km="50400",
        )

        await _delete_reading(client, auth_headers, vehicle, tire_id, r1)

        # edb6ac4e: one row left at 50,400, which no reading holds
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("50300.00"), tire_id, "spare check\nrotated at shop")
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50300.00"),
            later,
        )

    async def test_an_edit_over_then_down(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id, r1, _, later = await _two_noted_readings(client, auth_headers, vehicle, db_session)
        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            r1,
            recorded_at=later.isoformat(),
            odometer_km="50400",
        )

        await _edit_reading(client, auth_headers, vehicle, tire_id, r1, odometer_km="50350")

        # edb6ac4e: rows at 50,400 and 50,350
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("50350.00"), tire_id, "spare check\nrotated at shop")
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50350.00"),
            later,
        )

    async def test_deleting_a_reading_hands_its_note_to_the_days_other_reading(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The lower reading on the day gets the row back, and the note with it."""
        tire_id, high = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)
        await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "49900")

        await _delete_reading(client, auth_headers, vehicle, tire_id, high)

        # edb6ac4e: the 49,900 row has no note
        rows = await _records(db_session, vehicle)
        assert [(r.date, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (DAY, Decimal("49900.00"), tire_id, "rotated at shop")
        ]

    async def test_deleting_a_reading_keeps_its_note_when_the_day_reads_higher(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        """The other readings are held back under a manual row, so the note gets
        the tire's one row at the highest of them."""
        tire_id, high = await _noted_reading(client, auth_headers, vehicle, db_session, DAY)
        manual_id = await _manual(client, auth_headers, vehicle, DAY, "50100")
        await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "49800")
        await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "49900")

        await _delete_reading(client, auth_headers, vehicle, tire_id, high)

        # edb6ac4e: only the manual row
        rows = await _records(db_session, vehicle)
        assert [(r.id == manual_id, r.odometer_km, r.tire_id, r.notes) for r in rows] == [
            (True, Decimal("50100.00"), None, None),
            (False, Decimal("49900.00"), tire_id, "rotated at shop"),
        ]
        assert await latest_odometer_km_and_date(db_session, vehicle) == (
            Decimal("50100.00"),
            DAY,
        )

    async def test_deleting_a_reading_with_a_blank_note_hands_over_none(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id = await _stored_tire(client, auth_headers, vehicle)
        high = await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "50000")
        (row,) = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, row.id, notes=" \n ")
        await _log_reading(client, auth_headers, vehicle, tire_id, DAY, "49900")

        await _delete_reading(client, auth_headers, vehicle, tire_id, high)

        rows = await _records(db_session, vehicle)
        assert [(r.odometer_km, r.notes) for r in rows] == [(Decimal("49900.00"), None)]

    async def test_deleting_the_days_only_reading_takes_its_noted_row(
        self, client: AsyncClient, auth_headers, vehicle, db_session
    ):
        tire_id, r1, _, _ = await _two_noted_readings(client, auth_headers, vehicle, db_session)

        await _delete_reading(client, auth_headers, vehicle, tire_id, r1)

        assert [r.notes for r in await _records(db_session, vehicle)] == ["spare check"]

    @pytest.mark.parametrize(
        ("row_note", "moved_note", "expected"),
        [
            # 419d2526: "check" is inside "spare check", so it was dropped
            ("spare check", "check", "spare check\ncheck"),
            # 419d2526: dropped, it's only part of a line
            (
                "spare check, rotated at shop",
                "rotated at shop",
                "spare check, rotated at shop\nrotated at shop",
            ),
            ("spare check", "spare check", "spare check"),
            # 419d2526: joined a second time over the spacing
            ("spare check", "  spare check ", "spare check"),
            (
                "front left\nrotated at shop\nspare check",
                "rotated at shop \n spare check",
                "front left\nrotated at shop\nspare check",
            ),
        ],
        ids=["part-of-a-line", "part-of-a-sentence", "same-note", "same-note-spaced", "block"],
    )
    async def test_a_note_joins_unless_the_row_holds_it_as_whole_lines(
        self,
        client: AsyncClient,
        auth_headers,
        vehicle,
        db_session,
        row_note: str,
        moved_note: str,
        expected: str,
    ):
        tire_id, r1, _, later = await _two_noted_readings(client, auth_headers, vehicle, db_session)
        moving, landing = await _records(db_session, vehicle)
        await _put_row(client, auth_headers, vehicle, moving.id, notes=moved_note)
        await _put_row(client, auth_headers, vehicle, landing.id, notes=row_note)

        await _edit_reading(
            client,
            auth_headers,
            vehicle,
            tire_id,
            r1,
            recorded_at=later.isoformat(),
            odometer_km="50200",
        )

        rows = await _records(db_session, vehicle)
        assert [r.notes for r in rows] == [expected]

"""The hour meter rows a tire published move and go with it (#217).

The period editor moves its own row when a mount's date or hours change, a
deleted tire takes its rows with it, and a deleted reading withdraws its row,
all by owner, exactly the way the odometer rows behave. A fill-up or visit
row leaving a day hands it back to the tire figure it held back. On an hours-only
vehicle nothing here may grow an odometer row.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.models.hours import HoursRecord
from app.models.odometer import OdometerRecord
from app.models.tire import TireMountPeriod, TireReading
from app.models.vehicle import Vehicle
from app.services.hours_service import latest_engine_hours_and_date
from tests._readings import owner_tag, tag

DAY = date(2026, 6, 21)


@pytest_asyncio.fixture
async def vin(db_session, test_user):
    made = f"HRO{uuid.uuid4().hex[:14].upper()}"
    db_session.add(
        Vehicle(
            vin=made,
            user_id=test_user["id"],
            nickname="Hours ownership",
            vehicle_type="ATV",
            year=2022,
            make="Can-Am",
            model="Outlander",
            usage_unit="hours",
        )
    )
    await db_session.commit()
    yield made
    await db_session.execute(delete(Vehicle).where(Vehicle.vin == made))
    await db_session.commit()


async def _rows(db_session, vin):
    db_session.expire_all()
    rows = (
        (
            await db_session.execute(
                select(HoursRecord)
                .where(HoursRecord.vin == vin)
                .order_by(HoursRecord.date, HoursRecord.id)
            )
        )
        .scalars()
        .all()
    )
    return [(r.date, r.engine_hours, tag(r)) for r in rows]


async def _tire(client, headers, vin, position="FL", **figures):
    made = await client.post(
        f"/api/vehicles/{vin}/tires/create-and-mount",
        headers=headers,
        json={"vin": vin, "position": position, "mounted_on": DAY.isoformat(), **figures},
    )
    assert made.status_code == 201, made.text
    return made.json()


async def _edit(client, headers, vin, tire, **fields):
    period_id = tire["mount_periods"][0]["id"]
    return await client.put(
        f"/api/vehicles/{vin}/tires/{tire['id']}/mount-periods/{period_id}",
        headers=headers,
        json=fields,
    )


async def _reading(client, headers, vin, tire_id, day, hours):
    made = await client.post(
        f"/api/vehicles/{vin}/tires/{tire_id}/readings",
        headers=headers,
        json={"recorded_at": day.isoformat(), "tread_depth_mm": "7.0", "engine_hours": hours},
    )
    assert made.status_code == 201, made.text
    return made.json()


def _reading_id(tire, hours):
    return next(r["id"] for r in tire["readings"] if Decimal(r["engine_hours"]) == Decimal(hours))


@pytest.mark.asyncio
class TestThePeriodEditor:
    async def test_new_hours_update_the_owned_row(self, client, auth_headers, db_session, vin):
        tire = await _tire(client, auth_headers, vin, mounted_hours="100.0")
        marker = owner_tag("tire_mount", tire["mount_periods"][0]["id"])
        edited = await _edit(client, auth_headers, vin, tire, mounted_hours="105.0")
        assert edited.status_code == 200, edited.text
        assert await _rows(db_session, vin) == [(DAY, Decimal("105.0"), marker)]

    async def test_lower_hours_correct_the_owned_row_down(
        self, client, auth_headers, db_session, vin
    ):
        # A period's row holds one event, so unlike a reading's it can be corrected down (#224).
        tire = await _tire(client, auth_headers, vin, mounted_hours="105.0")
        marker = owner_tag("tire_mount", tire["mount_periods"][0]["id"])
        edited = await _edit(client, auth_headers, vin, tire, mounted_hours="100.0")
        assert edited.status_code == 200, edited.text
        assert await _rows(db_session, vin) == [(DAY, Decimal("100.0"), marker)]

    async def test_a_new_date_moves_the_owned_row(self, client, auth_headers, db_session, vin):
        tire = await _tire(client, auth_headers, vin, mounted_hours="100.0")
        marker = owner_tag("tire_mount", tire["mount_periods"][0]["id"])
        earlier = DAY - timedelta(days=5)
        assert (
            await _edit(client, auth_headers, vin, tire, mounted_on=earlier.isoformat())
        ).status_code == 200
        assert await _rows(db_session, vin) == [(earlier, Decimal("100.0"), marker)]

    async def test_clearing_the_hours_withdraws_the_row(
        self, client, auth_headers, db_session, vin
    ):
        tire = await _tire(client, auth_headers, vin, mounted_hours="100.0")
        assert (await _edit(client, auth_headers, vin, tire, mounted_hours=None)).status_code == 200
        assert await _rows(db_session, vin) == []

    async def test_a_higher_row_on_the_new_day_keeps_its_place(
        self, client, auth_headers, db_session, vin
    ):
        earlier = DAY - timedelta(days=5)
        manual = await client.post(
            f"/api/vehicles/{vin}/hours",
            headers=auth_headers,
            json={"vin": vin, "date": earlier.isoformat(), "engine_hours": "120.0"},
        )
        assert manual.status_code == 201, manual.text
        tire = await _tire(client, auth_headers, vin, mounted_hours="100.0")
        assert (
            await _edit(client, auth_headers, vin, tire, mounted_on=earlier.isoformat())
        ).status_code == 200
        assert [(d, v) for d, v, _ in await _rows(db_session, vin)] == [(earlier, Decimal("120.0"))]

    async def test_editing_a_junk_period_date_publishes_no_odometer(
        self, client, auth_headers, db_session, vin
    ):
        # An hour figure typed into the odometer before the fix, with no odometer row left.
        tire = await _tire(client, auth_headers, vin)
        period = await db_session.get(TireMountPeriod, tire["mount_periods"][0]["id"])
        period.mounted_odometer_km = Decimal("170.00")
        await db_session.commit()
        moved = await _edit(
            client, auth_headers, vin, tire, mounted_on=(DAY - timedelta(days=3)).isoformat()
        )
        assert moved.status_code == 200, moved.text
        db_session.expire_all()
        odometers = (
            await db_session.execute(
                select(func.count()).select_from(OdometerRecord).where(OdometerRecord.vin == vin)
            )
        ).scalar_one()
        assert odometers == 0


@pytest.mark.asyncio
class TestDeletes:
    async def test_a_deleted_tire_takes_its_rows_and_leaves_the_manual_one(
        self, client, auth_headers, db_session, vin
    ):
        manual = await client.post(
            f"/api/vehicles/{vin}/hours",
            headers=auth_headers,
            json={
                "vin": vin,
                "date": (DAY - timedelta(days=10)).isoformat(),
                "engine_hours": "50.0",
            },
        )
        assert manual.status_code == 201, manual.text
        tire = await _tire(client, auth_headers, vin, mounted_hours="100.0")
        await _reading(client, auth_headers, vin, tire["id"], DAY, "120.0")
        off = await client.post(
            f"/api/vehicles/{vin}/tires/{tire['id']}/dismount",
            headers=auth_headers,
            json={
                "dismounted_on": (DAY + timedelta(days=1)).isoformat(),
                "dismounted_hours": "130.0",
            },
        )
        assert off.status_code == 200, off.text
        assert len(await _rows(db_session, vin)) == 4
        gone = await client.delete(f"/api/vehicles/{vin}/tires/{tire['id']}", headers=auth_headers)
        assert gone.status_code == 204, gone.text
        assert [v for _, v, _ in await _rows(db_session, vin)] == [Decimal("50.0")]

    async def test_a_deleted_reading_withdraws_its_row(self, client, auth_headers, db_session, vin):
        tire = await _tire(client, auth_headers, vin)
        logged = await _reading(client, auth_headers, vin, tire["id"], DAY, "120.0")
        assert len(await _rows(db_session, vin)) == 1
        reading_id = logged["readings"][0]["id"]
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{reading_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == []

    async def test_deleting_a_junk_reading_leaves_its_odometer_alone(
        self, client, auth_headers, db_session, vin
    ):
        # A reading and its odometer row from before the fix: an hour figure typed as kilometres.
        tire = await _tire(client, auth_headers, vin)
        logged = await _reading(client, auth_headers, vin, tire["id"], DAY, "120.0")
        reading_id = logged["readings"][0]["id"]
        marker = owner_tag("tire", tire["id"])
        reading = await db_session.get(TireReading, reading_id)
        reading.odometer_km = Decimal("170.00")
        db_session.add(
            OdometerRecord(
                vin=vin, date=DAY, odometer_km=Decimal("170.00"), source="tire", tire_id=tire["id"]
            )
        )
        await db_session.commit()
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{reading_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == []
        odometers = (
            (await db_session.execute(select(OdometerRecord).where(OdometerRecord.vin == vin)))
            .scalars()
            .all()
        )
        assert [(r.date, r.odometer_km, tag(r)) for r in odometers] == [
            (DAY, Decimal("170.00"), marker)
        ]

    async def test_a_same_day_reading_of_another_tire_backs_the_row(
        self, client, auth_headers, db_session, vin
    ):
        first = await _tire(client, auth_headers, vin, "FL")
        second = await _tire(client, auth_headers, vin, "FR")
        logged = await _reading(client, auth_headers, vin, first["id"], DAY, "120.0")
        await _reading(client, auth_headers, vin, second["id"], DAY, "120.0")
        assert [n for _, _, n in await _rows(db_session, vin)] == [owner_tag("tire", first["id"])]
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{first['id']}/readings/{logged['readings'][0]['id']}",
            headers=auth_headers,
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("120.0"), owner_tag("tire", second["id"]))
        ]

    async def test_deleting_the_lower_of_two_readings_keeps_the_higher(
        self, client, auth_headers, db_session, vin
    ):
        tire = await _tire(client, auth_headers, vin)
        marker = owner_tag("tire", tire["id"])
        await _reading(client, auth_headers, vin, tire["id"], DAY, "105.0")
        logged = await _reading(client, auth_headers, vin, tire["id"], DAY, "100.0")
        assert await _rows(db_session, vin) == [(DAY, Decimal("105.0"), marker)]
        lower = _reading_id(logged, "100.0")
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{lower}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == [(DAY, Decimal("105.0"), marker)]

    async def test_deleting_the_higher_of_two_readings_drops_the_day_to_the_lower(
        self, client, auth_headers, db_session, vin
    ):
        tire = await _tire(client, auth_headers, vin)
        marker = owner_tag("tire", tire["id"])
        await _reading(client, auth_headers, vin, tire["id"], DAY, "105.0")
        logged = await _reading(client, auth_headers, vin, tire["id"], DAY, "100.0")
        assert await _rows(db_session, vin) == [(DAY, Decimal("105.0"), marker)]
        higher = _reading_id(logged, "105.0")
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{higher}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == [(DAY, Decimal("100.0"), marker)]

    async def test_the_highest_reading_left_that_day_backs_the_row(
        self, client, auth_headers, db_session, vin
    ):
        # B and C published nothing under A's 105.0. With A's reading gone, B's 102.0 is
        # the day's highest, though C's 100.0 was logged last (#224).
        a, b, c = [await _tire(client, auth_headers, vin, corner) for corner in ("FL", "FR", "RL")]
        logged = await _reading(client, auth_headers, vin, a["id"], DAY, "105.0")
        await _reading(client, auth_headers, vin, b["id"], DAY, "102.0")
        await _reading(client, auth_headers, vin, c["id"], DAY, "100.0")
        assert await _rows(db_session, vin) == [(DAY, Decimal("105.0"), owner_tag("tire", a["id"]))]
        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{a['id']}/readings/{_reading_id(logged, '105.0')}",
            headers=auth_headers,
        )
        assert gone.status_code == 204, gone.text
        assert await _rows(db_session, vin) == [(DAY, Decimal("102.0"), owner_tag("tire", b["id"]))]
        assert await latest_engine_hours_and_date(db_session, vin) == (Decimal("102.0"), DAY)


async def _fuel(client, headers, vin, hours):
    made = await client.post(
        f"/api/vehicles/{vin}/fuel",
        headers=headers,
        json={"vin": vin, "date": DAY.isoformat(), "engine_hours": hours, "liters": 20.0},
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def _visit(client, headers, vin, hours):
    made = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        headers=headers,
        json={
            "date": DAY.isoformat(),
            "engine_hours": hours,
            "line_items": [{"description": "Oil"}],
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]


@pytest.mark.asyncio
class TestAFreedDayGetsTheTireFigureBack:
    """A tire figure publishes nothing under a fill-up's or visit's row at or above it."""

    async def test_a_fill_ups_freed_day_publishes_a_tire_hours_reading(
        self, client, auth_headers, db_session, vin
    ):
        fuel_id = await _fuel(client, auth_headers, vin, "100.0")
        tire = await _tire(client, auth_headers, vin)
        await _reading(client, auth_headers, vin, tire["id"], DAY, "95.0")
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("100.0"), f"owned by fuel #{fuel_id}")
        ]

        gone = await client.delete(f"/api/vehicles/{vin}/fuel/{fuel_id}", headers=auth_headers)
        assert gone.status_code == 204, gone.text

        # main: no hours row
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("95.0"), owner_tag("tire", tire["id"]))
        ]

    async def test_a_fill_up_moved_off_the_day_publishes_a_tire_hours_reading(
        self, client, auth_headers, db_session, vin
    ):
        fuel_id = await _fuel(client, auth_headers, vin, "100.0")
        tire = await _tire(client, auth_headers, vin)
        await _reading(client, auth_headers, vin, tire["id"], DAY, "95.0")
        next_day = DAY + timedelta(days=1)

        moved = await client.put(
            f"/api/vehicles/{vin}/fuel/{fuel_id}",
            headers=auth_headers,
            json={"date": next_day.isoformat()},
        )
        assert moved.status_code == 200, moved.text

        # main: no hours row on DAY
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("95.0"), owner_tag("tire", tire["id"])),
            (next_day, Decimal("100.0"), f"owned by fuel #{fuel_id}"),
        ]

    async def test_a_fill_up_lowered_on_the_day_publishes_a_tire_hours_reading(
        self, client, auth_headers, db_session, vin
    ):
        fuel_id = await _fuel(client, auth_headers, vin, "100.0")
        tire = await _tire(client, auth_headers, vin)
        await _reading(client, auth_headers, vin, tire["id"], DAY, "95.0")

        lowered = await client.put(
            f"/api/vehicles/{vin}/fuel/{fuel_id}",
            headers=auth_headers,
            json={"engine_hours": "90.0"},
        )
        assert lowered.status_code == 200, lowered.text

        # main: the fill-up's row alone, at 90
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("90.0"), f"owned by fuel #{fuel_id}"),
            (DAY, Decimal("95.0"), owner_tag("tire", tire["id"])),
        ]

    async def test_a_visits_cleared_hours_publish_a_tire_hours_reading(
        self, client, auth_headers, db_session, vin
    ):
        visit_id = await _visit(client, auth_headers, vin, "100.0")
        tire = await _tire(client, auth_headers, vin)
        await _reading(client, auth_headers, vin, tire["id"], DAY, "95.0")
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("100.0"), f"owned by service_visit #{visit_id}")
        ]

        cleared = await client.put(
            f"/api/vehicles/{vin}/service-visits/{visit_id}",
            headers=auth_headers,
            json={"engine_hours": None},
        )
        assert cleared.status_code == 200, cleared.text

        # main: no hours row
        assert await _rows(db_session, vin) == [
            (DAY, Decimal("95.0"), owner_tag("tire", tire["id"]))
        ]


async def _hours_records(db_session, vin) -> list[HoursRecord]:
    db_session.expire_all()
    return list(
        (
            await db_session.execute(
                select(HoursRecord)
                .where(HoursRecord.vin == vin)
                .order_by(HoursRecord.date, HoursRecord.id)
            )
        )
        .scalars()
        .all()
    )


async def _held_back_mount(client, headers, db_session, vin, note: str) -> tuple[dict, int, int]:
    """A mount row noted `note`, then its period moved under a higher manual row."""
    later = DAY + timedelta(days=5)
    tire = await _tire(client, headers, vin, mounted_hours="100.0")
    (row,) = await _hours_records(db_session, vin)
    noted = await client.put(
        f"/api/vehicles/{vin}/hours/{row.id}", headers=headers, json={"notes": note}
    )
    assert noted.status_code == 200, noted.text
    manual = await client.post(
        f"/api/vehicles/{vin}/hours",
        headers=headers,
        json={"vin": vin, "date": later.isoformat(), "engine_hours": "150.0"},
    )
    assert manual.status_code == 201, manual.text
    edited = await _edit(
        client, headers, vin, tire, mounted_on=later.isoformat(), mounted_hours="120.0"
    )
    assert edited.status_code == 200, edited.text
    return tire, row.id, manual.json()["id"]


@pytest.mark.asyncio
class TestAHeldBackFollowKeepsTheNote:
    async def test_a_noted_mount_row_moves_beside_a_higher_reading(
        self, client, auth_headers, db_session, vin
    ):
        later = DAY + timedelta(days=5)
        tire, row_id, manual_id = await _held_back_mount(
            client, auth_headers, db_session, vin, "rotated at shop"
        )
        period_id = tire["mount_periods"][0]["id"]

        # 4cebfda1: only the manual row is left, the note is gone
        kept, hand = await _hours_records(db_session, vin)
        assert (
            kept.id,
            kept.date,
            kept.engine_hours,
            kept.source,
            kept.tire_mount_period_id,
            kept.notes,
        ) == (row_id, later, Decimal("120.0"), "tire_mount", period_id, "rotated at shop")
        assert (hand.id, hand.engine_hours) == (manual_id, Decimal("150.0"))
        assert await latest_engine_hours_and_date(db_session, vin) == (Decimal("150.0"), later)

    async def test_an_un_noted_mount_row_still_goes(self, client, auth_headers, db_session, vin):
        later = DAY + timedelta(days=5)
        _, _, manual_id = await _held_back_mount(client, auth_headers, db_session, vin, " ")

        rows = await _hours_records(db_session, vin)
        assert [(r.id, r.date, r.engine_hours) for r in rows] == [
            (manual_id, later, Decimal("150.0"))
        ]

    async def test_a_noted_reading_row_goes_back_at_the_tires_highest_figure(
        self, client, auth_headers, db_session, vin
    ):
        """Moved under a higher manual row, beside the tire's own held-back 130.0."""
        first, later = DAY + timedelta(days=1), DAY + timedelta(days=5)
        tire = await _tire(client, auth_headers, vin)
        read = await _reading(client, auth_headers, vin, tire["id"], first, "100.0")
        reading_id = _reading_id(read, "100.0")
        (row,) = await _hours_records(db_session, vin)
        noted = await client.put(
            f"/api/vehicles/{vin}/hours/{row.id}",
            headers=auth_headers,
            json={"notes": "rotated at shop"},
        )
        assert noted.status_code == 200, noted.text
        manual = await client.post(
            f"/api/vehicles/{vin}/hours",
            headers=auth_headers,
            json={"vin": vin, "date": later.isoformat(), "engine_hours": "150.0"},
        )
        assert manual.status_code == 201, manual.text
        await _reading(client, auth_headers, vin, tire["id"], later, "130.0")

        edited = await client.put(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{reading_id}",
            headers=auth_headers,
            json={"recorded_at": later.isoformat(), "engine_hours": "120.0"},
        )
        assert edited.status_code == 200, edited.text

        # 3415c3e8: kept at 120.0; 4cebfda1: only the manual row
        rows = await _hours_records(db_session, vin)
        assert [(r.date, r.engine_hours, r.source, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("150.0"), "manual", None, None),
            (later, Decimal("130.0"), "tire", tire["id"], "rotated at shop"),
        ]
        assert await latest_engine_hours_and_date(db_session, vin) == (Decimal("150.0"), later)

    async def test_an_edit_under_then_the_higher_reading_deleted(
        self, client, auth_headers, db_session, vin
    ):
        """The hours twin: one row, at the reading that's left, with both notes."""
        first, later = DAY + timedelta(days=1), DAY + timedelta(days=5)
        tire = await _tire(client, auth_headers, vin)
        read = await _reading(client, auth_headers, vin, tire["id"], first, "100.0")
        low_id = _reading_id(read, "100.0")
        read = await _reading(client, auth_headers, vin, tire["id"], later, "130.0")
        high_id = _reading_id(read, "130.0")
        for row, note in zip(
            await _hours_records(db_session, vin), ("rotated at shop", "spare check")
        ):
            noted = await client.put(
                f"/api/vehicles/{vin}/hours/{row.id}", headers=auth_headers, json={"notes": note}
            )
            assert noted.status_code == 200, noted.text
        edited = await client.put(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{low_id}",
            headers=auth_headers,
            json={"recorded_at": later.isoformat(), "engine_hours": "120.0"},
        )
        assert edited.status_code == 200, edited.text

        gone = await client.delete(
            f"/api/vehicles/{vin}/tires/{tire['id']}/readings/{high_id}", headers=auth_headers
        )
        assert gone.status_code == 204, gone.text

        # edb6ac4e: one row left at 130.0, which no reading holds
        rows = await _hours_records(db_session, vin)
        assert [(r.date, r.engine_hours, r.tire_id, r.notes) for r in rows] == [
            (later, Decimal("120.0"), tire["id"], "spare check\nrotated at shop")
        ]
        assert await latest_engine_hours_and_date(db_session, vin) == (Decimal("120.0"), later)

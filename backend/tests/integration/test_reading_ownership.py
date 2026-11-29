"""Fill-up, visit and DEF readings belong to their record by FK; a freed day gets its reading back.

A fill-up or visit created on a day takes over that day's automatic row. The
record whose row it took is then rowless, so when the taker leaves the day
(deleted, cleared, moved) or drops lower on it, the day hands the reading back
to the highest record still holding one. A hand delete hands nothing back.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DEFRecord, HoursRecord, OdometerRecord, Setting
from app.services import def_service as def_service_module
from app.services import fuel_ingest as fuel_ingest_module
from app.services import fuel_service as fuel_service_module
from app.services import tire_service as tire_service_module
from app.services.vehicle_lock import lock_vehicle_for_write
from app.utils import odometer_sync

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.own_vehicle(vehicle_type="Truck", make="Ram", model="2500", fuel_type="diesel"),
]

D = "2031-05-10"
D2 = "2031-05-20"


class Row(NamedTuple):
    """One odometer or hours row, as plain values."""

    id: int
    date: str
    value: Decimal
    source: str
    fuel_record_id: int | None
    service_visit_id: int | None
    def_record_id: int | None
    notes: str | None


async def _rows(db: AsyncSession, vin: str, *, day: str | None = None) -> list[Row]:
    """Every odometer row of `vin` (on `day`), oldest first."""
    query = select(OdometerRecord).where(OdometerRecord.vin == vin).order_by(OdometerRecord.id)
    if day is not None:
        query = query.where(OdometerRecord.date == date.fromisoformat(day))
    found = (await db.execute(query.execution_options(populate_existing=True))).scalars().all()
    rows = [
        Row(
            r.id,
            r.date.isoformat(),
            r.odometer_km,
            r.source,
            r.fuel_record_id,
            r.service_visit_id,
            r.def_record_id,
            r.notes,
        )
        for r in found
    ]
    await db.rollback()
    return rows


async def _hours_rows(db: AsyncSession, vin: str) -> list[Row]:
    found = (
        (
            await db.execute(
                select(HoursRecord)
                .where(HoursRecord.vin == vin)
                .order_by(HoursRecord.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    rows = [
        Row(
            r.id,
            r.date.isoformat(),
            r.engine_hours,
            r.source,
            r.fuel_record_id,
            r.service_visit_id,
            None,
            r.notes,
        )
        for r in found
    ]
    await db.rollback()
    return rows


async def _fuel(client: AsyncClient, h: dict, vin: str, on: str, km: int, **extra: Any) -> int:
    r = await client.post(
        f"/api/vehicles/{vin}/fuel",
        json={"vin": vin, "date": on, "odometer_km": km, "liters": 40.0, **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _visit(client: AsyncClient, h: dict, vin: str, on: str, km: int) -> int:
    r = await client.post(
        f"/api/vehicles/{vin}/service-visits",
        json={"date": on, "odometer_km": km, "line_items": [{"description": "Oil"}]},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _def(client: AsyncClient, h: dict, vin: str, on: str, km: int) -> int:
    r = await client.post(
        f"/api/vehicles/{vin}/def",
        json={"vin": vin, "date": on, "odometer_km": km, "liters": 9.5},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _put(client: AsyncClient, h: dict, path: str, body: dict) -> None:
    r = await client.put(path, json=body, headers=h)
    assert r.status_code == 200, r.text


async def _delete(client: AsyncClient, h: dict, path: str) -> None:
    r = await client.delete(path, headers=h)
    assert r.status_code in (200, 204), r.text


def _owners(rows: list[Row]) -> list[tuple[str, int | None, Decimal]]:
    """Each row as (source, its owner id, figure)."""
    out: list[tuple[str, int | None, Decimal]] = []
    for row in rows:
        owner = {
            "fuel": row.fuel_record_id,
            "service_visit": row.service_visit_id,
            "def": row.def_record_id,
        }.get(row.source)
        out.append((row.source, owner, row.value))
    return out


async def _visit_over_fill_up(
    client: AsyncClient, h: dict, db: AsyncSession, vin: str
) -> tuple[int, int]:
    """A fill-up on D at 50,000 whose row a visit at 50,010 took over."""
    fuel_id = await _fuel(client, h, vin, D, 50000)
    visit_id = await _visit(client, h, vin, D, 50010)
    [row] = await _rows(db, vin, day=D)
    assert (row.source, row.service_visit_id, row.fuel_record_id, row.value) == (
        "service_visit",
        visit_id,
        None,
        Decimal("50010.00"),
    )
    return fuel_id, visit_id


class TestAFreedDayGetsItsReadingBack:
    async def test_a_visit_that_claimed_a_fill_ups_row_gives_it_back_on_delete(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id, visit_id = await _visit_over_fill_up(client, auth_headers, db_session, vin)

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/service-visits/{visit_id}")

        # main: no row on D at all
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("fuel", fuel_id, Decimal("50000.00"))
        ]

    async def test_a_visit_moved_off_a_claimed_day_gives_the_fill_up_its_reading_back(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id, visit_id = await _visit_over_fill_up(client, auth_headers, db_session, vin)

        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/service-visits/{visit_id}", {"date": D2}
        )

        # main: D empty
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("fuel", fuel_id, Decimal("50000.00"))
        ]
        assert _owners(await _rows(db_session, vin, day=D2)) == [
            ("service_visit", visit_id, Decimal("50010.00"))
        ]

    async def test_a_visit_reading_cleared_gives_the_fill_up_its_reading_back(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id, visit_id = await _visit_over_fill_up(client, auth_headers, db_session, vin)

        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/service-visits/{visit_id}",
            {"odometer_km": None},
        )

        # main: D empty
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("fuel", fuel_id, Decimal("50000.00"))
        ]

    async def test_a_deleted_fill_up_publishes_a_def_purchase_it_stood_above(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50010)
        def_id = await _def(client, auth_headers, vin, D, 50005)
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("fuel", fuel_id, Decimal("50010.00"))
        ]

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}")

        # main: D empty
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("def", def_id, Decimal("50005.00"))
        ]

    @pytest.mark.parametrize("how", ["edited_lower", "created_lower"])
    async def test_a_claim_that_lowers_the_day_gives_the_fill_up_its_reading_back(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session: AsyncSession,
        how: str,
    ):
        vin = own_vehicle.vin
        if how == "edited_lower":
            fuel_id, visit_id = await _visit_over_fill_up(client, auth_headers, db_session, vin)
            await _put(
                client,
                auth_headers,
                f"/api/vehicles/{vin}/service-visits/{visit_id}",
                {"odometer_km": 40010},
            )
        else:
            fuel_id = await _fuel(client, auth_headers, vin, D, 50000)
            visit_id = await _visit(client, auth_headers, vin, D, 40010)

        # main: D reads 40,010 only
        assert sorted(_owners(await _rows(db_session, vin, day=D))) == [
            ("fuel", fuel_id, Decimal("50000.00")),
            ("service_visit", visit_id, Decimal("40010.00")),
        ]

    async def test_same_figure_backers_go_fuel_then_visit_then_def_then_lowest_id(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        """Four rowless records on D at one figure hand the day on in tie order."""
        vin = own_vehicle.vin
        manual = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": D, "odometer_km": 60000},
            headers=auth_headers,
        )
        assert manual.status_code == 201, manual.text
        # A manual row is never taken over, so none of these gets a row.
        def_id = await _def(client, auth_headers, vin, D, 50000)
        visit_id = await _visit(client, auth_headers, vin, D, 50000)
        first_fuel = await _fuel(client, auth_headers, vin, D, 50000)
        second_fuel = await _fuel(client, auth_headers, vin, D, 50000)
        assert [r.source for r in await _rows(db_session, vin, day=D)] == ["manual"]
        # A hand delete hands nothing back; a visit then has the day to itself.
        await _delete(client, auth_headers, f"/api/vehicles/{vin}/odometer/{manual.json()['id']}")
        taker = await _visit(client, auth_headers, vin, D, 50010)
        assert _owners(await _rows(db_session, vin, day=D)) == [
            ("service_visit", taker, Decimal("50010.00"))
        ]

        handed_to = []
        for path in (
            f"service-visits/{taker}",
            f"fuel/{first_fuel}",
            f"fuel/{second_fuel}",
            f"service-visits/{visit_id}",
        ):
            await _delete(client, auth_headers, f"/api/vehicles/{vin}/{path}")
            handed_to.extend(_owners(await _rows(db_session, vin, day=D)))

        assert handed_to == [
            ("fuel", first_fuel, Decimal("50000.00")),
            ("fuel", second_fuel, Decimal("50000.00")),
            ("service_visit", visit_id, Decimal("50000.00")),
            ("def", def_id, Decimal("50000.00")),
        ]


class TestARestoreNeverOverreaches:
    async def test_a_restore_never_writes_over_a_higher_day(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        _fuel_id, visit_id = await _visit_over_fill_up(client, auth_headers, db_session, vin)
        manual = await client.post(
            f"/api/vehicles/{vin}/odometer",
            json={"vin": vin, "date": D, "odometer_km": 50100},
            headers=auth_headers,
        )
        assert manual.status_code == 201, manual.text

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/service-visits/{visit_id}")

        assert [(r.id, r.source) for r in await _rows(db_session, vin, day=D)] == [
            (manual.json()["id"], "manual")
        ]

    async def test_a_hand_deleted_synced_row_brings_nothing_back(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50010)
        await _def(client, auth_headers, vin, D, 50005)
        [row] = await _rows(db_session, vin, day=D)
        assert row.fuel_record_id == fuel_id

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/odometer/{row.id}")

        assert await _rows(db_session, vin, day=D) == []


class TestASyncedRowsNoteIsTheUsers:
    async def test_a_synced_rows_note_edit_sticks_and_the_row_still_follows_its_source(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        visit_id = await _visit(client, auth_headers, vin, D, 50000)
        [row] = await _rows(db_session, vin)
        assert row.notes is None

        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/odometer/{row.id}",
            {"notes": "oil change day"},
        )
        # main: the lock drops the note
        assert [r.notes for r in await _rows(db_session, vin)] == ["oil change day"]

        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/service-visits/{visit_id}", {"date": D2}
        )
        [moved] = await _rows(db_session, vin)
        assert (moved.id, moved.date, moved.service_visit_id, moved.notes) == (
            row.id,
            D2,
            visit_id,
            "oil change day",
        )

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/service-visits/{visit_id}")
        assert await _rows(db_session, vin) == []

    async def test_a_fill_ups_odometer_and_hours_notes_stick_and_follow_it(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50000, engine_hours=812.5)
        [odo] = await _rows(db_session, vin)
        [hours] = await _hours_rows(db_session, vin)
        assert (odo.notes, hours.notes) == (None, None)

        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/odometer/{odo.id}", {"notes": "trip start"}
        )
        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/hours/{hours.id}", {"notes": "trip start"}
        )
        # main: the lock drops both notes
        assert [r.notes for r in await _rows(db_session, vin)] == ["trip start"]
        assert [r.notes for r in await _hours_rows(db_session, vin)] == ["trip start"]

        await _put(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}", {"date": D2})
        [odo_moved] = await _rows(db_session, vin)
        [hours_moved] = await _hours_rows(db_session, vin)
        assert (odo_moved.id, odo_moved.date, odo_moved.notes) == (odo.id, D2, "trip start")
        assert (hours_moved.id, hours_moved.date, hours_moved.notes) == (
            hours.id,
            D2,
            "trip start",
        )

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}")
        assert await _rows(db_session, vin) == []
        assert await _hours_rows(db_session, vin) == []


class TestALeftoverRowWithANoteFollowsItsSource:
    async def test_a_noted_leftover_row_follows_its_fill_up_and_a_bare_one_goes(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        """Old date edits left extra rows owned by one fill-up. The next edit
        keeps the newest and drops the rest, except one with a note."""
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50000)
        [first] = await _rows(db_session, vin)
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/odometer/{first.id}",
            {"notes": "first fill"},
        )
        for km in ("49000", "49500"):
            db_session.add(
                OdometerRecord(
                    vin=vin,
                    date=date(2031, 5, 1),
                    odometer_km=Decimal(km),
                    source="fuel",
                    fuel_record_id=fuel_id,
                )
            )
        await db_session.commit()
        first_id, bare_id, newest_id = (r.id for r in await _rows(db_session, vin))

        await _put(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}", {"date": D2})

        rows = await _rows(db_session, vin)
        # 4cebfda1: only the newest is left, the note is gone
        assert [(r.id, r.date, r.value, r.fuel_record_id, r.notes) for r in rows] == [
            (first_id, D2, Decimal("50000.00"), fuel_id, "first fill"),
            (newest_id, D2, Decimal("50000.00"), fuel_id, None),
        ]
        assert bare_id not in {r.id for r in rows}


class TestAFillUpCarriesItsDEFRecord:
    @pytest.mark.parametrize("sends_def_level", [True, False], ids=["def-level", "normal-form"])
    async def test_a_fill_up_edit_drops_its_def_records_own_row(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session: AsyncSession,
        sends_def_level: bool,
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50000, def_fill_level=0.75)
        [def_record] = (await client.get(f"/api/vehicles/{vin}/def", headers=auth_headers)).json()[
            "records"
        ]
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/def/{def_record['id']}",
            {"odometer_km": 50020},
        )
        assert ("def", def_record["id"], Decimal("50020.00")) in _owners(
            await _rows(db_session, vin, day=D)
        )

        body: dict[str, Any] = {"date": D2, "odometer_km": 51000}
        if sends_def_level:
            body["def_fill_level"] = 0.75
        await _put(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}", body)

        stored = (
            await db_session.execute(
                select(DEFRecord)
                .where(DEFRecord.id == def_record["id"])
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        moved = (stored.date.isoformat(), stored.odometer_km, stored.fill_level)
        await db_session.rollback()
        # main, normal form: the DEF record stays on D
        assert moved == (D2, Decimal("51000.00"), Decimal("0.75"))
        rows = await _rows(db_session, vin)
        # main: the 50,020 row stays on D
        assert [r for r in rows if r.source == "def"] == []
        assert _owners(rows) == [("fuel", fuel_id, Decimal("51000.00"))]

    @pytest.mark.parametrize("sends_def_level", [True, False], ids=["def-level", "normal-form"])
    async def test_a_noted_def_row_moves_with_the_fill_up_instead_of_going(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session: AsyncSession,
        sends_def_level: bool,
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50000, def_fill_level=0.75)
        [def_record] = (await client.get(f"/api/vehicles/{vin}/def", headers=auth_headers)).json()[
            "records"
        ]
        def_id = def_record["id"]
        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/def/{def_id}", {"odometer_km": 50020}
        )
        [def_row] = [r for r in await _rows(db_session, vin) if r.source == "def"]
        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/odometer/{def_row.id}", {"notes": "receipt"}
        )

        body: dict[str, Any] = {"date": D2, "odometer_km": 51000}
        if sends_def_level:
            body["def_fill_level"] = 0.75
        await _put(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}", body)

        rows = await _rows(db_session, vin)
        # 4cebfda1: the DEF row is gone, note and all
        assert [
            (r.id, r.date, r.value, r.def_record_id, r.notes) for r in rows if r.source == "def"
        ] == [(def_row.id, D2, Decimal("51000.00"), def_id, "receipt")]
        assert _owners(rows) == [
            ("fuel", fuel_id, Decimal("51000.00")),
            ("def", def_id, Decimal("51000.00")),
        ]

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}")
        assert await _rows(db_session, vin) == []

    async def test_a_noted_def_row_still_goes_when_the_fill_up_loses_its_odometer(
        self, client: AsyncClient, auth_headers, own_vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        fuel_id = await _fuel(
            client, auth_headers, vin, D, 50000, def_fill_level=0.75, engine_hours=812.5
        )
        [def_record] = (await client.get(f"/api/vehicles/{vin}/def", headers=auth_headers)).json()[
            "records"
        ]
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/def/{def_record['id']}",
            {"odometer_km": 50020},
        )
        [def_row] = [r for r in await _rows(db_session, vin) if r.source == "def"]
        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/odometer/{def_row.id}", {"notes": "receipt"}
        )

        await _put(
            client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}", {"odometer_km": None}
        )

        assert await _rows(db_session, vin) == []

    async def test_a_fill_up_delete_never_hands_its_day_back_to_itself(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle,
        db_session: AsyncSession,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Its DEF record's row goes first, while the fill-up still owns its own.

        The other way round, that DEF row's freed day hands the half-deleted
        fill-up a fresh row. A cascade hides that where the FK exists, so the
        test watches the restore instead of the table.
        """
        vin = own_vehicle.vin
        fuel_id = await _fuel(client, auth_headers, vin, D, 50000, def_fill_level=0.75)
        [def_record] = (await client.get(f"/api/vehicles/{vin}/def", headers=auth_headers)).json()[
            "records"
        ]
        await _put(
            client,
            auth_headers,
            f"/api/vehicles/{vin}/def/{def_record['id']}",
            {"odometer_km": 50020},
        )
        published: list[tuple[str, int]] = []
        real_sync = odometer_sync.sync_odometer_from_record

        async def sync(*args: Any, **kwargs: Any) -> OdometerRecord | None:
            published.append((args[4], args[5]))
            return await real_sync(*args, **kwargs)

        monkeypatch.setattr(odometer_sync, "sync_odometer_from_record", sync)
        # The day backer lives in tire_service and publishes through its own import.
        monkeypatch.setattr(tire_service_module, "sync_odometer_from_record", sync)

        await _delete(client, auth_headers, f"/api/vehicles/{vin}/fuel/{fuel_id}")

        assert published == []
        assert await _rows(db_session, vin) == []


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The lock and every odometer read, in call order."""
    calls: list[str] = []
    real_lock = lock_vehicle_for_write
    real_own = odometer_sync._own_records
    real_same_day = odometer_sync.same_day_records

    async def lock(db: AsyncSession, vin: str) -> None:
        calls.append(f"lock {vin}")
        await real_lock(db, vin)

    async def own(*args: Any, **kwargs: Any) -> list[OdometerRecord]:
        calls.append("odometer")
        return await real_own(*args, **kwargs)

    async def same_day(*args: Any, **kwargs: Any) -> Any:
        calls.append("odometer")
        return await real_same_day(*args, **kwargs)

    for module in (fuel_service_module, def_service_module, fuel_ingest_module):
        monkeypatch.setattr(module, "lock_vehicle_for_write", lock)
    monkeypatch.setattr(odometer_sync, "_own_records", own)
    monkeypatch.setattr(odometer_sync, "same_day_records", same_day)
    return calls


async def _webhook_fill_up(client: AsyncClient, db: AsyncSession, vin: str) -> None:
    existing = (
        await db.execute(select(Setting).where(Setting.key == "webhook_ingest_token"))
    ).scalar_one_or_none()
    if existing is None:
        db.add(Setting(key="webhook_ingest_token", value="lock-test-token"))
    else:
        existing.value = "lock-test-token"
    await db.commit()
    try:
        r = await client.post(
            "/api/v1/webhooks/fuel",
            json={"vin": vin, "date": D, "odometer_km": "50000", "liters": "40"},
            headers={"X-Webhook-Token": "lock-test-token"},
        )
        assert r.status_code == 200, r.text
    finally:
        setting = (
            await db.execute(select(Setting).where(Setting.key == "webhook_ingest_token"))
        ).scalar_one()
        setting.value = ""
        await db.commit()


_Op = Callable[[AsyncClient, dict, AsyncSession, str, dict[str, int]], Any]


async def _fuel_create(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _fuel(c, h, vin, D2, 51000)


async def _fuel_update(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _put(c, h, f"/api/vehicles/{vin}/fuel/{ids['fuel']}", {"odometer_km": 50500})


async def _fuel_delete(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _delete(c, h, f"/api/vehicles/{vin}/fuel/{ids['fuel']}")


async def _webhook(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _webhook_fill_up(c, db, vin)


async def _def_create(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _def(c, h, vin, D2, 51000)


async def _def_update(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _put(c, h, f"/api/vehicles/{vin}/def/{ids['def']}", {"odometer_km": 50600})


async def _def_delete(c: AsyncClient, h: dict, db: AsyncSession, vin: str, ids: dict) -> None:
    await _delete(c, h, f"/api/vehicles/{vin}/def/{ids['def']}")


@pytest.mark.parametrize(
    "operation",
    [
        _fuel_create,
        _fuel_update,
        _fuel_delete,
        _webhook,
        _def_create,
        _def_update,
        _def_delete,
    ],
    ids=lambda op: op.__name__.strip("_"),
)
async def test_fuel_and_def_writes_take_the_vehicle_lock(
    client: AsyncClient,
    auth_headers,
    own_vehicle,
    db_session: AsyncSession,
    order: list[str],
    operation: _Op,
):
    vin = own_vehicle.vin
    ids = {
        "fuel": await _fuel(client, auth_headers, vin, D, 50000),
        "def": await _def(client, auth_headers, vin, "2031-04-01", 49000),
    }
    order.clear()

    await operation(client, auth_headers, db_session, vin, ids)

    assert "odometer" in order, order
    # main: no lock at all
    assert order[0] == f"lock {vin}", order
    assert order.count(f"lock {vin}") == 1, order


async def test_a_def_create_whose_sync_fails_leaves_no_record(
    client: AsyncClient,
    auth_headers,
    own_vehicle,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    vin = own_vehicle.vin

    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("sync failed")

    monkeypatch.setattr(def_service_module, "sync_odometer_from_record", boom)

    # main: the record commits first and the failure is only logged (201)
    with pytest.raises(RuntimeError, match="sync failed"):
        await client.post(
            f"/api/vehicles/{vin}/def",
            json={"vin": vin, "date": D, "odometer_km": 50000, "liters": 9.5},
            headers=auth_headers,
        )

    stored = (await db_session.execute(select(DEFRecord).where(DEFRecord.vin == vin))).all()
    await db_session.rollback()
    assert stored == []

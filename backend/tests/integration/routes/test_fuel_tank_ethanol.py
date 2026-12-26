"""Tank ethanol % on fill-ups, and the vehicle's flex flag.

`tank_ethanol_pct` is the tank's blend AFTER the fill, a whole number from 0
to 100, taken on any vehicle. Pydantic's lax int parsing reads `true` as 1, so
a before-validator refuses booleans and an after-validator does the range.
`is_flex_fuel` on the vehicle is what tells the form to offer the box.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.def_record import DEFRecord
from app.models.fuel import FuelRecord, FuelRecordLine
from app.models.hours import HoursRecord
from app.models.odometer import OdometerRecord
from app.models.vehicle import Vehicle
from app.schemas.fuel import FILL_UP_NEEDS_READING
from tests._fuel_lines import two_fuel_lines

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_FIELD = "tank_ethanol_pct"


async def _create(client: AsyncClient, headers: dict, vin: str, **fields: Any) -> Response:
    payload = {
        "vin": vin,
        "date": "2026-05-01",
        "liters": 40.0,
        "cost": 45.00,
        "is_full_tank": True,
        **fields,
    }
    return await client.post(f"/api/vehicles/{vin}/fuel", headers=headers, json=payload)


async def _put(
    client: AsyncClient, headers: dict, vin: str, record_id: int, body: dict[str, Any]
) -> Response:
    return await client.put(f"/api/vehicles/{vin}/fuel/{record_id}", headers=headers, json=body)


async def _stored(sessionmaker: async_sessionmaker[AsyncSession], record_id: int) -> FuelRecord:
    """The row as another connection reads it, past the request session's identity map."""
    async with sessionmaker() as fresh:
        row = await fresh.get(FuelRecord, record_id)
        assert row is not None
        return row


def _columns(row: Any) -> dict[str, Any]:
    return {c.key: getattr(row, c.key) for c in type(row).__table__.columns}


def _names_the_field(r: Response) -> bool:
    return any(d["loc"][-1] == _FIELD for d in r.json()["details"])


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
class TestCreate:
    async def test_whole_numbers_round_trip_on_a_gasoline_only_car(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        for odometer, pct in ((1000, 0), (1500, 42), (2000, 100)):
            r = await _create(client, auth_headers, vin, odometer_km=odometer, **{_FIELD: pct})
            assert r.status_code == 201, r.text
            assert r.json()[_FIELD] == pct
            assert (await _stored(test_sessionmaker, r.json()["id"])).tank_ethanol_pct == pct

    async def test_a_numeric_string_and_a_whole_float_store_the_integer(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        for odometer, sent in ((3000, "42"), (3500, 42.0)):
            r = await _create(client, auth_headers, vin, odometer_km=odometer, **{_FIELD: sent})
            assert r.status_code == 201, (sent, r.text)
            assert r.json()[_FIELD] == 42
            stored = (await _stored(test_sessionmaker, r.json()["id"])).tank_ethanol_pct
            assert stored == 42 and type(stored) is int

    async def test_out_of_range_fractions_words_and_booleans_are_422(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, db_session: AsyncSession
    ):
        vin = own_vehicle.vin
        for bad in (101, "101", 101.0, -1, 42.5, "abc", True, False):
            r = await _create(client, auth_headers, vin, odometer_km=4000, **{_FIELD: bad})
            assert r.status_code == 422, (bad, r.text)
            assert _names_the_field(r), (bad, r.text)
        await db_session.rollback()
        rows = (await db_session.scalars(select(FuelRecord).where(FuelRecord.vin == vin))).all()
        assert rows == []


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")
class TestUpdate:
    async def test_null_clears_it(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        record = (await _create(client, auth_headers, vin, odometer_km=5000, **{_FIELD: 42})).json()

        r = await _put(client, auth_headers, vin, record["id"], {_FIELD: None})

        assert r.status_code == 200, r.text
        assert r.json()[_FIELD] is None
        assert (await _stored(test_sessionmaker, record["id"])).tank_ethanol_pct is None

    async def test_an_update_without_it_keeps_it(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        record = (await _create(client, auth_headers, vin, odometer_km=5100, **{_FIELD: 42})).json()

        r = await _put(client, auth_headers, vin, record["id"], {"notes": "receipt found"})

        assert r.status_code == 200, r.text
        assert r.json()[_FIELD] == 42
        assert (await _stored(test_sessionmaker, record["id"])).tank_ethanol_pct == 42

    async def test_a_boolean_or_out_of_range_update_is_422_and_keeps_it(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        record = (await _create(client, auth_headers, vin, odometer_km=5200, **{_FIELD: 42})).json()

        for bad in (True, False, 101, -1, 42.5):
            r = await _put(client, auth_headers, vin, record["id"], {_FIELD: bad})
            assert r.status_code == 422, (bad, r.text)
            assert _names_the_field(r), (bad, r.text)

        assert (await _stored(test_sessionmaker, record["id"])).tank_ethanol_pct == 42

    async def test_a_missed_fill_up_takes_it(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        vin = own_vehicle.vin
        r = await client.post(
            f"/api/vehicles/{vin}/fuel",
            headers=auth_headers,
            json={"vin": vin, "date": "2026-05-02", "odometer_km": 5300, "missed_fillup": True},
        )
        assert r.status_code == 201, r.text
        record = r.json()

        r = await _put(client, auth_headers, vin, record["id"], {_FIELD: 70})

        assert r.status_code == 200, r.text
        assert r.json()[_FIELD] == 70
        assert (await _stored(test_sessionmaker, record["id"])).tank_ethanol_pct == 70

    async def test_the_list_carries_it(self, client: AsyncClient, auth_headers, own_vehicle):
        vin = own_vehicle.vin
        record = (await _create(client, auth_headers, vin, odometer_km=5400, **{_FIELD: 42})).json()

        r = await client.get(f"/api/vehicles/{vin}/fuel", headers=auth_headers)

        assert r.status_code == 200, r.text
        mine = [x for x in r.json()["records"] if x["id"] == record["id"]]
        assert len(mine) == 1 and mine[0][_FIELD] == 42


class TestVehicleFlexFlag:
    @pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="flexfuel")
    async def test_a_legacy_flexfuel_secondary_reads_as_flex(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker
    ):
        # Written through the ORM, so the schema never normalized it.
        async with test_sessionmaker() as fresh:
            stored = await fresh.get(Vehicle, own_vehicle.vin)
            assert stored is not None and stored.fuel_type_secondary == "flexfuel"

        r = await client.get(f"/api/vehicles/{own_vehicle.vin}", headers=auth_headers)

        assert r.status_code == 200, r.text
        assert r.json()["is_flex_fuel"] is True

    @pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
    async def test_a_gasoline_car_is_not_flex(
        self, client: AsyncClient, auth_headers, own_vehicle: Vehicle
    ):
        r = await client.get(f"/api/vehicles/{own_vehicle.vin}", headers=auth_headers)

        assert r.status_code == 200, r.text
        assert r.json()["is_flex_fuel"] is False


# What the chip-save test fills, so it can check none of them came back empty.
_FILLED = (
    "filled_at",
    "odometer_km",
    "engine_hours",
    "liters",
    "cost",
    "rebate",
    "price_per_unit",
    "price_basis",
    "fuel_type_used",
    "octane",
    "octane_scale",
    "diesel_grade",
    "fuel_grade",
    "is_hauling",
    "notes",
    "station_name_freetext",
    "driver_user_id",
    "payment_method",
    "trip_type",
    "outside_temp_c",
    "obc_l_per_100km",
    "obc_avg_speed_kmh",
    "obc_trip_duration_s",
)


async def _synced(sessionmaker: async_sessionmaker[AsyncSession], record_id: int) -> dict:
    """The odometer row, hours row and DEF record the fill-up wrote, as columns."""
    async with sessionmaker() as fresh:
        odometer = (
            await fresh.scalars(
                select(OdometerRecord).where(OdometerRecord.fuel_record_id == record_id)
            )
        ).all()
        hours = (
            await fresh.scalars(select(HoursRecord).where(HoursRecord.fuel_record_id == record_id))
        ).all()
        def_records = (
            await fresh.scalars(
                select(DEFRecord).where(DEFRecord.origin_fuel_record_id == record_id)
            )
        ).all()
    return {
        "odometer": [_columns(r) for r in odometer],
        "hours": [_columns(r) for r in hours],
        "def": [_columns(r) for r in def_records],
    }


@pytest.mark.own_vehicle(fuel_type="diesel", fuel_type_secondary=None)
class TestChipSave:
    """The list chip PUTs the figure alone; nothing else on the fill-up may move."""

    async def test_it_changes_only_the_tank_figure(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        test_user,
        test_sessionmaker,
    ):
        vin = own_vehicle.vin
        r = await client.post(
            f"/api/vehicles/{vin}/fuel",
            headers=auth_headers,
            json={
                "vin": vin,
                "date": "2026-04-10",
                "filled_at": "2026-04-10T08:15:00",
                "odometer_km": 81234.5,
                "engine_hours": 1234.5,
                "liters": 52.345,
                "cost": 71.20,
                "rebate": 2.10,
                "price_per_unit": 1.399,
                "price_basis": "per_volume",
                "fuel_type_used": "diesel",
                "octane": 95,
                "octane_scale": "RON",
                "diesel_grade": "onroad",
                "fuel_grade": "B7",
                "is_full_tank": True,
                "is_hauling": True,
                "notes": "towing the boat",
                "station_name_freetext": "Corner Shell",
                "one_time_visit": True,
                "driver_user_id": test_user["id"],
                "payment_method": "credit",
                "trip_type": "business",
                "outside_temp_c": 21.5,
                "obc_l_per_100km": 9.8,
                "obc_avg_speed_kmh": 64.2,
                "obc_trip_duration_s": 5400,
                "def_fill_level": 0.75,
            },
        )
        assert r.status_code == 201, r.text
        record_id = r.json()["id"]

        before = _columns(await _stored(test_sessionmaker, record_id))
        assert [name for name in _FILLED if before[name] is None] == []
        assert before[_FIELD] is None
        synced_before = await _synced(test_sessionmaker, record_id)
        assert [len(rows) for rows in synced_before.values()] == [1, 1, 1], synced_before

        r = await _put(client, auth_headers, vin, record_id, {_FIELD: 42})

        assert r.status_code == 200, r.text
        assert r.json()[_FIELD] == 42
        after = _columns(await _stored(test_sessionmaker, record_id))
        assert after.pop(_FIELD) == 42
        before.pop(_FIELD)
        assert after == before
        assert await _synced(test_sessionmaker, record_id) == synced_before

    async def test_a_fill_up_short_of_the_create_rule_takes_it(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        db_session: AsyncSession,
        test_sessionmaker,
    ):
        vin = own_vehicle.vin
        # No amount and no reading on a full tank: create refuses this shape.
        r = await client.post(
            f"/api/vehicles/{vin}/fuel",
            headers=auth_headers,
            json={"vin": vin, "date": "2026-04-11", "cost": 20.00},
        )
        assert r.status_code == 422, r.text
        assert any(
            d["loc"] == ["body"] and FILL_UP_NEEDS_READING in d["msg"] for d in r.json()["details"]
        ), r.text

        # So it only gets in around the API, the way an old import or webhook did.
        legacy = FuelRecord(vin=vin, date=date(2026, 4, 11), cost=Decimal("20.00"))
        db_session.add(legacy)
        await db_session.commit()
        record_id = legacy.id

        r = await _put(client, auth_headers, vin, record_id, {_FIELD: 42})

        assert r.status_code == 200, r.text
        assert (await _stored(test_sessionmaker, record_id)).tank_ethanol_pct == 42

    async def test_a_read_share_cannot_set_it(
        self,
        client: AsyncClient,
        owned_vehicle: Vehicle,
        reader_headers,
        writer_headers,
        db_session: AsyncSession,
        test_sessionmaker,
    ):
        # Read now: the 403 rolls the shared session back, which expires the fixture's row.
        vin = owned_vehicle.vin
        record = FuelRecord(vin=vin, date=date(2026, 4, 12), liters=Decimal("30"))
        db_session.add(record)
        await db_session.commit()
        record_id = record.id
        try:
            r = await _put(client, reader_headers, vin, record_id, {_FIELD: 42})
            assert r.status_code == 403, r.text
            assert (await _stored(test_sessionmaker, record_id)).tank_ethanol_pct is None

            # Control: the same PUT from a write share lands.
            r = await _put(client, writer_headers, vin, record_id, {_FIELD: 42})
            assert r.status_code == 200, r.text
            assert (await _stored(test_sessionmaker, record_id)).tank_ethanol_pct == 42
        finally:
            await db_session.rollback()
            await db_session.execute(delete(FuelRecord).where(FuelRecord.id == record_id))
            await db_session.commit()


async def _vin_rows(sessionmaker: async_sessionmaker[AsyncSession], vin: str) -> dict:
    """Every odometer, hours and DEF row of the vin, as columns, by id."""
    async with sessionmaker() as fresh:
        found = {}
        for name, model in (
            ("odometer", OdometerRecord),
            ("hours", HoursRecord),
            ("def", DEFRecord),
        ):
            rows = await fresh.scalars(select(model).where(model.vin == vin).order_by(model.id))
            found[name] = [_columns(r) for r in rows]
    return found


async def _lines_of(sessionmaker: async_sessionmaker[AsyncSession], record_id: int) -> list[tuple]:
    """The fill-up's fuel lines in pump order: (fuel, ethanol %, litres, price, total)."""
    async with sessionmaker() as fresh:
        rows = await fresh.scalars(
            select(FuelRecordLine)
            .where(FuelRecordLine.fuel_record_id == record_id)
            .order_by(FuelRecordLine.position)
        )
        return [
            (line.fuel_type, line.ethanol_pct, line.liters, line.price_per_unit, line.cost)
            for line in rows
        ]


#: two_fuel_lines() as stored.
_TWO_FUEL_LINES = [
    ("e85", 70, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
    ("gasoline", 10, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
]
_REPLACEMENT = [
    {"fuel_type": "gasoline", "ethanol_pct": 0, "liters": "25.000", "cost": "30.00"},
    {"fuel_type": "e85", "ethanol_pct": 85, "liters": "15.000", "price_per_unit": "1.1000"},
]
_REPLACEMENT_STORED = [
    ("gasoline", 0, Decimal("25.000"), Decimal("1.2000"), Decimal("30.00")),
    ("e85", 85, Decimal("15.000"), Decimal("1.1000"), Decimal("16.50")),
]
_COLLAPSE = {
    "lines": [],
    "liters": 30,
    "price_per_unit": 1.0,
    "cost": 30.0,
    "fuel_type_used": "e85",
}


@pytest.mark.own_vehicle(fuel_type="diesel", fuel_type_secondary="e85")
class TestAnEditThatMovesNoReading:
    """Two fills on one day: the second one's create takes the first one's odometer row.

    An edit of the first that moves no reading (the chip's figure, a note, or the
    form sending everything back unchanged) must leave every reading row alone.
    """

    async def _two_fills(
        self, client: AsyncClient, headers: dict, vin: str, **first_fields: Any
    ) -> tuple[int, int]:
        first = await _create(
            client,
            headers,
            vin,
            date="2026-04-20",
            odometer_km=50000,
            engine_hours=1000,
            def_fill_level=0.5,
            **first_fields,
        )
        assert first.status_code == 201, first.text
        second = await _create(
            client, headers, vin, date="2026-04-20", odometer_km=50100, engine_hours=1002
        )
        assert second.status_code == 201, second.text
        return first.json()["id"], second.json()["id"]

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({_FIELD: 42}, id="tank-figure"),
            pytest.param({"notes": "receipt found"}, id="notes"),
            pytest.param(
                {
                    "date": "2026-04-20",
                    "odometer_km": 50000,
                    "engine_hours": 1000,
                    "notes": "receipt found",
                },
                id="form-sends-it-all-back",
            ),
        ],
    )
    async def test_every_reading_row_stays_put(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        test_sessionmaker,
        body: dict[str, Any],
    ):
        vin = own_vehicle.vin
        first_id, second_id = await self._two_fills(client, auth_headers, vin)
        before = await _vin_rows(test_sessionmaker, vin)
        # The premise: the second fill took the first one's row; each kept its hours, and DEF.
        assert [row["fuel_record_id"] for row in before["odometer"]] == [second_id], before
        assert [row["fuel_record_id"] for row in before["hours"]] == [first_id, second_id]
        assert [row["origin_fuel_record_id"] for row in before["def"]] == [first_id], before

        r = await _put(client, auth_headers, vin, first_id, body)

        assert r.status_code == 200, r.text
        assert await _vin_rows(test_sessionmaker, vin) == before

    @pytest.mark.parametrize(
        ("body", "lines"),
        [
            pytest.param({"lines": _REPLACEMENT}, _REPLACEMENT_STORED, id="replace-the-lines"),
            pytest.param({_FIELD: 42}, _TWO_FUEL_LINES, id="tank-figure-keeps-them"),
            pytest.param(_COLLAPSE, [], id="collapse"),
        ],
    )
    async def test_a_fuel_lines_edit_moves_no_reading_row(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        test_sessionmaker,
        body: dict[str, Any],
        lines: list[tuple],
    ):
        """Lines change litres, prices and totals, which no reading row carries (R14, #344).

        The lines half is red before the update knew lines; the tank figure case guards Keep.
        """
        vin = own_vehicle.vin
        first_id, second_id = await self._two_fills(
            client, auth_headers, vin, lines=two_fuel_lines()
        )
        assert await _lines_of(test_sessionmaker, first_id) == _TWO_FUEL_LINES
        before = await _vin_rows(test_sessionmaker, vin)
        assert [row["fuel_record_id"] for row in before["odometer"]] == [second_id], before
        assert [row["fuel_record_id"] for row in before["hours"]] == [first_id, second_id]
        assert [row["origin_fuel_record_id"] for row in before["def"]] == [first_id], before

        r = await _put(client, auth_headers, vin, first_id, body)

        assert r.status_code == 200, r.text
        assert await _vin_rows(test_sessionmaker, vin) == before
        assert await _lines_of(test_sessionmaker, first_id) == lines

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param({"lines": _REPLACEMENT}, id="replace-the-lines"),
            pytest.param(_COLLAPSE, id="collapse"),
        ],
    )
    async def test_rows_changed_by_hand_stay_through_a_fuel_lines_edit(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        db_session: AsyncSession,
        test_sessionmaker,
        body: dict[str, Any],
    ):
        """Only a resync could undo these: it brings a deleted hours row back, and pulls a
        moved DEF record back onto the fill-up's odometer."""
        vin = own_vehicle.vin
        first_id, second_id = await self._two_fills(
            client, auth_headers, vin, lines=two_fuel_lines()
        )
        await db_session.execute(delete(HoursRecord).where(HoursRecord.fuel_record_id == first_id))
        await db_session.execute(
            update(DEFRecord)
            .where(DEFRecord.origin_fuel_record_id == first_id)
            .values(odometer_km=Decimal("49990"))
        )
        await db_session.commit()
        before = await _vin_rows(test_sessionmaker, vin)
        assert [row["fuel_record_id"] for row in before["hours"]] == [second_id], before
        assert [row["odometer_km"] for row in before["def"]] == [Decimal("49990")], before

        r = await _put(client, auth_headers, vin, first_id, body)

        assert r.status_code == 200, r.text
        assert await _vin_rows(test_sessionmaker, vin) == before

    @pytest.mark.parametrize(
        "first_fields", [{}, {"lines": two_fuel_lines()}], ids=["single", "lined"]
    )
    async def test_a_moved_reading_still_syncs(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        test_sessionmaker,
        first_fields: dict[str, Any],
    ):
        # Control: a new odometer on the first fill gets it a row of its own again.
        vin = own_vehicle.vin
        first_id, _ = await self._two_fills(client, auth_headers, vin, **first_fields)

        r = await _put(client, auth_headers, vin, first_id, {"odometer_km": 50050})

        assert r.status_code == 200, r.text
        rows = (await _vin_rows(test_sessionmaker, vin))["odometer"]
        assert [
            (row["fuel_record_id"], row["odometer_km"])
            for row in rows
            if row["fuel_record_id"] == first_id
        ] == [(first_id, Decimal("50050.00"))]

    async def test_a_hand_deleted_hours_row_stays_gone(
        self,
        client: AsyncClient,
        auth_headers,
        own_vehicle: Vehicle,
        db_session: AsyncSession,
        test_sessionmaker,
    ):
        # Hours rows are found by owner, so no sibling takes one; a delete is how one goes.
        vin = own_vehicle.vin
        first_id, second_id = await self._two_fills(client, auth_headers, vin)
        await db_session.execute(delete(HoursRecord).where(HoursRecord.fuel_record_id == first_id))
        await db_session.commit()
        before = await _vin_rows(test_sessionmaker, vin)
        assert [row["fuel_record_id"] for row in before["hours"]] == [second_id], before

        r = await _put(client, auth_headers, vin, first_id, {"notes": "receipt found"})

        assert r.status_code == 200, r.text
        assert await _vin_rows(test_sessionmaker, vin) == before

"""Fill-ups with two or three fuels through the fuel API: create and read (#344).

A flex fuel vehicle can log one stop at two pumps as one fill-up. The lines are
what's stored; the fill-up's own volume, price and total are worked out from
them, so economy, station stats and the reports keep reading one record. Every
write is read back from a fresh session, past the request's identity map.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete, event, func, select, update
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.models.address_book import AddressBookEntry
from app.models.def_record import DEFRecord
from app.models.fuel import FuelRecord, FuelRecordLine
from app.models.vehicle import Vehicle
from app.schemas.fuel import FILL_UP_NEEDS_READING
from app.services.fuel_lines import (
    COUNT_ERROR,
    DERIVED_FIELDS,
    GATE_ERROR,
    INCOMPATIBLE_ERROR,
    REBATE_ERROR,
)
from app.services.fuel_service import _fuel_response
from tests._fuel_lines import commit_before_the_lock, overflow_lines, two_fuel_lines

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85"),
]

DAY = "2026-11-01"
DEF_GATE = "DEF tracking applies only to diesel vehicles"

Sessions = async_sessionmaker[AsyncSession]
Line = tuple[str, int | None, Decimal, Decimal, Decimal]

#: two_fuel_lines() as stored: (fuel, ethanol %, litres, price, total).
TWO_FUEL_LINES: list[Line] = [
    ("e85", 70, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
    ("gasoline", 10, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
]
#: The fill-up two_fuel_lines() make, every field its lines decide.
TWO_FUEL_PARENT: dict[str, Any] = {
    "liters": Decimal("50.000"),
    "price_per_unit": Decimal("1.2000"),
    "cost": Decimal("60.00"),
    "price_basis": "per_volume",
    "fuel_type_used": "e85",
    "fuel_grade": None,
    "octane": None,
    "octane_scale": None,
    "diesel_grade": None,
}
_NUMBERS = {"liters", "price_per_unit", "cost"}


def _url(vin: str, record_id: int | None = None) -> str:
    base = f"/api/vehicles/{vin}/fuel"
    return base if record_id is None else f"{base}/{record_id}"


async def _post(client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any) -> Response:
    """A full tank at 10,500 km unless `fields` says otherwise."""
    body = {"vin": vin, "date": DAY, "odometer_km": 10500, "is_full_tank": True, **fields}
    return await client.post(_url(vin), headers=headers, json=body)


def _dec(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _wire_lines(body: dict[str, Any]) -> list[Line]:
    return [
        (
            line["fuel_type"],
            line["ethanol_pct"],
            Decimal(line["liters"]),
            Decimal(line["price_per_unit"]),
            Decimal(line["cost"]),
        )
        for line in body["lines"]
    ]


def _row_lines(row: FuelRecord) -> list[Line]:
    return [
        (line.fuel_type, line.ethanol_pct, line.liters, line.price_per_unit, line.cost)
        for line in row.lines
    ]


def _wire_parent(body: dict[str, Any]) -> dict[str, Any]:
    return {name: _dec(body[name]) if name in _NUMBERS else body[name] for name in DERIVED_FIELDS}


def _row_parent(row: FuelRecord) -> dict[str, Any]:
    return {name: getattr(row, name) for name in DERIVED_FIELDS}


async def _stored(sessions: Sessions, record_id: int) -> FuelRecord:
    """The row and its lines as another connection reads them."""
    async with sessions() as fresh:
        row = await fresh.scalar(
            select(FuelRecord)
            .where(FuelRecord.id == record_id)
            .options(selectinload(FuelRecord.lines))
        )
        assert row is not None
        return row


async def _fills(sessions: Sessions, vin: str) -> list[FuelRecord]:
    async with sessions() as fresh:
        rows = await fresh.scalars(
            select(FuelRecord)
            .where(FuelRecord.vin == vin)
            .order_by(FuelRecord.id)
            .options(selectinload(FuelRecord.lines))
        )
        return list(rows)


async def _count(sessions: Sessions, model: type[Any], *where: Any) -> int:
    async with sessions() as fresh:
        found = await fresh.scalar(select(func.count()).select_from(model).where(*where))
        return int(found or 0)


_WRITE = re.compile(r"\s*(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+\"?(\w+)", re.IGNORECASE)
#: What a refused fill-up must not touch, not even inside a transaction it rolls back.
_FILL_UP_TABLES = {"fuel_records", "fuel_record_lines", "address_book"}


@contextmanager
def _tables_written(engine: AsyncEngine) -> Iterator[set[str]]:
    """Every table a statement on `engine` wrote to while the block ran.

    A refusal rolls back, so only this can tell a check that runs first from
    one that runs after the station resolve has inserted its row.
    """
    written: set[str] = set()

    def record(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, many: bool
    ) -> None:
        if (match := _WRITE.match(statement)) is not None:
            written.add(match.group(1).lower())

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield written
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


# --- 1. Create ---


async def test_a_lined_fill_up_stores_its_fuels_and_works_out_the_rest(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines())

    assert r.status_code == 201, r.text
    body = r.json()
    assert _wire_lines(body) == TWO_FUEL_LINES
    assert _wire_parent(body) == TWO_FUEL_PARENT
    got = await client.get(_url(vin, body["id"]), headers=auth_headers)
    assert got.status_code == 200, got.text
    assert _wire_lines(got.json()) == TWO_FUEL_LINES
    assert _wire_parent(got.json()) == TWO_FUEL_PARENT
    row = await _stored(test_sessionmaker, body["id"])
    assert _row_lines(row) == TWO_FUEL_LINES
    assert [line.position for line in row.lines] == [0, 1]
    assert _row_parent(row) == TWO_FUEL_PARENT


# --- 2. Count ---


async def test_one_or_four_fuels_are_refused_and_three_or_none_are_fine(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    third = {"fuel_type": "e85", "ethanol_pct": 85, "liters": "5.000", "price_per_unit": "1.4000"}
    three = [*two_fuel_lines(), third]

    for lines in (two_fuel_lines()[:1], [*three, two_fuel_lines()[0]]):
        r = await _post(client, auth_headers, vin, lines=lines)
        assert r.status_code == 422, (len(lines), r.text)
        assert r.json()["detail"] == COUNT_ERROR
    assert await _fills(test_sessionmaker, vin) == []

    r = await _post(client, auth_headers, vin, lines=three)
    assert r.status_code == 201, r.text
    assert _wire_lines(r.json()) == [
        *TWO_FUEL_LINES,
        ("e85", 85, Decimal("5.000"), Decimal("1.4000"), Decimal("7.00")),
    ]
    row = await _stored(test_sessionmaker, r.json()["id"])
    assert [line.position for line in row.lines] == [0, 1, 2]
    # 67.00 over 55.000 L.
    assert (row.liters, row.cost, row.price_per_unit) == (
        Decimal("55.000"),
        Decimal("67.00"),
        Decimal("1.2182"),
    )

    r = await _post(
        client, auth_headers, vin, odometer_km=11000, liters="40.000", cost="48.00", lines=[]
    )
    assert r.status_code == 201, r.text
    assert r.json()["lines"] == []
    assert Decimal(r.json()["liters"]) == Decimal("40.000")
    row = await _stored(test_sessionmaker, r.json()["id"])
    assert row.lines == []
    assert (row.liters, row.cost, row.fuel_type_used) == (Decimal("40.000"), Decimal("48.00"), None)


# --- 3. The flex gate ---


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
async def test_lines_on_a_gasoline_only_car_are_refused_before_anything_is_written(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    test_engine: AsyncEngine,
):
    vin = own_vehicle.vin
    named = AddressBookEntry.business_name == "New Stop"
    stations = await _count(test_sessionmaker, AddressBookEntry, named)

    with _tables_written(test_engine) as written:
        r = await _post(
            client, auth_headers, vin, lines=two_fuel_lines(), station_name_freetext="New Stop"
        )

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == GATE_ERROR
    assert await _fills(test_sessionmaker, vin) == []
    assert await _count(test_sessionmaker, AddressBookEntry, named) == stations
    assert written & _FILL_UP_TABLES == set()


@pytest.mark.own_vehicle(fuel_type="e85", fuel_type_secondary=None)
async def test_an_e85_only_car_takes_a_gasoline_line(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """A French E85 registration: the car runs on either, so a gasoline line is fine."""
    r = await _post(client, auth_headers, own_vehicle.vin, lines=two_fuel_lines())

    assert r.status_code == 201, r.text
    assert _row_lines(await _stored(test_sessionmaker, r.json()["id"])) == TWO_FUEL_LINES


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="flexfuel")
async def test_a_legacy_flexfuel_spelling_counts_as_flex(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    async with test_sessionmaker() as fresh:
        stored = await fresh.get(Vehicle, vin)
        assert stored is not None
        # Through the ORM, so nothing tidied it up on the way in.
        assert stored.fuel_type_secondary == "flexfuel"

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines())

    assert r.status_code == 201, r.text
    assert _wire_lines(r.json()) == TWO_FUEL_LINES


# --- 4. The amount rule ---


async def test_a_full_tank_with_lines_still_needs_a_reading_and_a_partial_does_not(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin

    r = await _post(client, auth_headers, vin, odometer_km=None, lines=two_fuel_lines())
    assert r.status_code == 422, r.text
    assert any(
        d["loc"] == ["body"] and FILL_UP_NEEDS_READING in d["msg"] for d in r.json()["details"]
    ), r.text
    assert await _fills(test_sessionmaker, vin) == []

    # No top amounts at all: the lines are the amount.
    r = await _post(
        client, auth_headers, vin, odometer_km=None, is_full_tank=False, lines=two_fuel_lines()
    )
    assert r.status_code == 201, r.text
    row = await _stored(test_sessionmaker, r.json()["id"])
    assert (row.odometer_km, row.liters) == (None, Decimal("50.000"))


# --- 5. Fields lines can't sit beside ---


@pytest.mark.parametrize(
    "extra",
    [pytest.param({"missed_fillup": True}, id="missed"), pytest.param({"kwh": 5}, id="kwh")],
)
async def test_lines_refuse_a_missed_fill_or_a_charge(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    extra: dict[str, Any],
):
    vin = own_vehicle.vin

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines(), **extra)

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == INCOMPATIBLE_ERROR
    assert await _fills(test_sessionmaker, vin) == []


@pytest.mark.own_vehicle(fuel_type="e85", fuel_type_secondary="propane")
async def test_lines_refuse_propane_beside_them(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines(), propane_liters=10)

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == INCOMPATIBLE_ERROR
    assert await _fills(test_sessionmaker, vin) == []


async def test_a_null_kwh_beside_lines_is_no_charge(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    r = await _post(client, auth_headers, own_vehicle.vin, lines=two_fuel_lines(), kwh=None)

    assert r.status_code == 201, r.text
    row = await _stored(test_sessionmaker, r.json()["id"])
    assert (row.kwh, _row_lines(row)) == (None, TWO_FUEL_LINES)


# --- 6. Top amounts sent beside lines ---


async def test_the_fill_ups_own_amounts_come_from_its_lines_whatever_was_sent(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    r = await _post(
        client,
        auth_headers,
        own_vehicle.vin,
        lines=two_fuel_lines(),
        liters=99,
        cost=1.00,
        price_per_unit=9,
        octane=87,
        fuel_type_used="gasoline",
    )

    assert r.status_code == 201, r.text
    assert _wire_parent(r.json()) == TWO_FUEL_PARENT
    assert _row_parent(await _stored(test_sessionmaker, r.json()["id"])) == TWO_FUEL_PARENT


# --- 7. Money ---


async def test_a_typed_line_total_is_kept_and_a_worked_out_one_rounds_half_up(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    pump = {
        "fuel_type": "gasoline",
        "ethanol_pct": 10,
        "liters": "17.034",
        "price_per_unit": "0.7975",
    }
    other = {"fuel_type": "e85", "liters": "10.000", "cost": "15.00"}

    typed = await _post(client, auth_headers, vin, lines=[{**pump, "cost": "13.59"}, other])
    # 17.034 x 0.7975 is 13.584615.
    worked = await _post(client, auth_headers, vin, odometer_km=11000, lines=[pump, other])

    for r, total, parent in ((typed, "13.59", "28.59"), (worked, "13.58", "28.58")):
        assert r.status_code == 201, r.text
        assert Decimal(r.json()["lines"][0]["cost"]) == Decimal(total)
        row = await _stored(test_sessionmaker, r.json()["id"])
        assert (row.lines[0].cost, row.cost) == (Decimal(total), Decimal(parent))


async def test_the_rebate_comes_off_the_fill_ups_total_once(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines(), rebate="5.00")

    assert r.status_code == 201, r.text
    row = await _stored(test_sessionmaker, r.json()["id"])
    # The lines stay what each pump charged; the price is the gross one.
    assert (row.cost, row.rebate, row.price_per_unit) == (
        Decimal("55.00"),
        Decimal("5.00"),
        Decimal("1.2000"),
    )
    assert _row_lines(row) == TWO_FUEL_LINES
    assert Decimal(r.json()["cost"]) == Decimal("55.00")

    r = await _post(
        client, auth_headers, vin, odometer_km=11000, lines=two_fuel_lines(), rebate="61.00"
    )
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == REBATE_ERROR
    assert len(await _fills(test_sessionmaker, vin)) == 1


async def test_half_cents_on_the_lines_round_before_they_add_up(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    lines = [
        {"fuel_type": "gasoline", "liters": "5.000", "cost": "10.005"},
        {"fuel_type": "e85", "liters": "5.000", "cost": "10.005"},
    ]

    r = await _post(client, auth_headers, own_vehicle.vin, lines=lines)

    assert r.status_code == 201, r.text
    row = await _stored(test_sessionmaker, r.json()["id"])
    # 10.005 unrounded twice is 20.01.
    assert [line.cost for line in row.lines] == [Decimal("10.01"), Decimal("10.01")]
    assert (row.cost, row.price_per_unit) == (Decimal("20.02"), Decimal("2.0020"))


# --- 8. Every read carries the lines ---


async def test_every_read_carries_the_lines_and_a_notes_edit_keeps_them(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    created = await _post(client, auth_headers, vin, lines=two_fuel_lines())
    single = await _post(
        client, auth_headers, vin, odometer_km=11000, liters="40.000", cost="48.00"
    )
    assert created.status_code == single.status_code == 201, (created.text, single.text)
    lined_id, single_id = created.json()["id"], single.json()["id"]
    assert _row_lines(await _stored(test_sessionmaker, lined_id)) == TWO_FUEL_LINES

    one = (await client.get(_url(vin, lined_id), headers=auth_headers)).json()
    listed = (await client.get(_url(vin), headers=auth_headers)).json()
    put = await client.put(_url(vin, lined_id), headers=auth_headers, json={"notes": "two pumps"})

    by_id = {record["id"]: record for record in listed["records"]}
    assert put.status_code == 200, put.text
    for body in (created.json(), one, by_id[lined_id], put.json()):
        assert _wire_lines(body) == TWO_FUEL_LINES
    single_one = (await client.get(_url(vin, single_id), headers=auth_headers)).json()
    for body in (single.json(), single_one, by_id[single_id]):
        assert body["lines"] == []
    row = await _stored(test_sessionmaker, lined_id)
    assert (row.notes, _row_lines(row)) == ("two pumps", TWO_FUEL_LINES)
    assert [line.position for line in row.lines] == [0, 1]


async def test_a_write_answers_with_the_row_as_stored(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """The reload after a write reads the row back, as the refresh it replaced did. A
    regression guard: without populate_existing the session's copy answered 10.005."""
    vin = own_vehicle.vin

    created = await _post(client, auth_headers, vin, liters="40.000", cost="10.005")
    assert created.status_code == 201, created.text
    edited = await client.put(
        _url(vin, created.json()["id"]), headers=auth_headers, json={"cost": "20.005"}
    )

    assert Decimal(created.json()["cost"]) == Decimal("10.01")
    assert edited.status_code == 200, edited.text
    assert Decimal(edited.json()["cost"]) == Decimal("20.01")
    assert (await _stored(test_sessionmaker, created.json()["id"])).cost == Decimal("20.01")


# --- 9. A response reads the lines, so an unloaded one is loud ---


async def test_a_response_from_a_record_loaded_without_its_lines_raises(
    own_vehicle: Vehicle, db_session: AsyncSession, test_sessionmaker: Sessions
):
    """Never an empty list for lines nobody loaded: a missed selectinload fails a test."""
    db_session.add(FuelRecord(vin=own_vehicle.vin, date=date(2026, 11, 1), liters=Decimal("40")))
    await db_session.commit()

    async with test_sessionmaker() as fresh:
        record = await fresh.scalar(select(FuelRecord).where(FuelRecord.vin == own_vehicle.vin))
        assert record is not None
        with pytest.raises(InvalidRequestError, match="lazy='raise'"):
            _fuel_response(record, None, None, None, 0)


# --- 14. The line cap, before anything is written (R6) ---


async def test_a_line_that_works_out_too_dear_is_refused_before_anything_is_written(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    test_engine: AsyncEngine,
):
    vin = own_vehicle.vin
    named = AddressBookEntry.business_name == "Overflow Stop"
    stations = await _count(test_sessionmaker, AddressBookEntry, named)
    lines = await _count(test_sessionmaker, FuelRecordLine)

    with _tables_written(test_engine) as written:
        r = await _post(
            client,
            auth_headers,
            vin,
            lines=overflow_lines(),
            station_name_freetext="Overflow Stop",
        )

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "Fuel 1 works out to a price or total too large to store"
    assert await _fills(test_sessionmaker, vin) == []
    assert await _count(test_sessionmaker, FuelRecordLine) == lines
    assert await _count(test_sessionmaker, AddressBookEntry, named) == stations
    assert written & _FILL_UP_TABLES == set()


# --- 15. The gates read the vehicle as it is under the lock (R3) ---


async def test_lines_are_refused_on_a_car_that_stopped_being_flex_while_this_waited(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """The copy read before the lock still says e85; judged on it, this was a 201."""
    vin = own_vehicle.vin
    commit_before_the_lock(
        monkeypatch,
        test_sessionmaker,
        update(Vehicle)
        .where(Vehicle.vin == vin)
        .values(fuel_type="gasoline", fuel_type_secondary=None),
    )

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines())

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == GATE_ERROR
    assert await _fills(test_sessionmaker, vin) == []


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
async def test_lines_are_taken_on_a_car_that_became_flex_while_this_waited(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    vin = own_vehicle.vin
    commit_before_the_lock(
        monkeypatch,
        test_sessionmaker,
        update(Vehicle).where(Vehicle.vin == vin).values(fuel_type_secondary="e85"),
    )

    r = await _post(client, auth_headers, vin, lines=two_fuel_lines())

    assert r.status_code == 201, r.text
    assert _row_lines(await _stored(test_sessionmaker, r.json()["id"])) == TWO_FUEL_LINES


@pytest.mark.own_vehicle(fuel_type="diesel", fuel_type_secondary=None)
async def test_a_def_level_is_refused_on_a_car_that_stopped_being_diesel_while_this_waited(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """The DEF gate reads the same fresh row, lines or not."""
    vin = own_vehicle.vin
    commit_before_the_lock(
        monkeypatch,
        test_sessionmaker,
        update(Vehicle).where(Vehicle.vin == vin).values(fuel_type="gasoline"),
    )

    r = await _post(client, auth_headers, vin, liters="40.000", cost="50.00", def_fill_level="0.5")

    assert r.status_code == 400, r.text
    assert r.json()["detail"] == DEF_GATE
    assert await _fills(test_sessionmaker, vin) == []
    assert await _count(test_sessionmaker, DEFRecord, DEFRecord.vin == vin) == 0


@pytest.mark.own_vehicle(fuel_type="diesel", fuel_type_secondary=None)
async def test_a_def_level_edit_is_refused_on_a_car_that_stopped_being_diesel_while_this_waited(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """The update half of the refresh: no driver, so the lock refreshes nothing itself."""
    vin = own_vehicle.vin
    created = await _post(client, auth_headers, vin, liters="40.000", cost="50.00")
    assert created.status_code == 201, created.text
    commit_before_the_lock(
        monkeypatch,
        test_sessionmaker,
        update(Vehicle).where(Vehicle.vin == vin).values(fuel_type="gasoline"),
    )

    r = await client.put(
        _url(vin, created.json()["id"]), headers=auth_headers, json={"def_fill_level": "0.5"}
    )

    assert r.status_code == 400, r.text
    assert r.json()["detail"] == DEF_GATE
    assert await _count(test_sessionmaker, DEFRecord, DEFRecord.vin == vin) == 0


async def test_a_car_deleted_while_this_waited_is_a_404_not_a_409(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """Without the check the insert hit the FK and read as a duplicate."""
    vin = own_vehicle.vin
    commit_before_the_lock(
        monkeypatch, test_sessionmaker, delete(Vehicle).where(Vehicle.vin == vin)
    )

    r = await _post(client, auth_headers, vin, liters="40.000", cost="50.00")

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Vehicle not found"


async def test_a_car_deleted_while_an_edit_waited_says_so(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """Without the check the cascade took the fill-up and the 404 named it instead."""
    vin = own_vehicle.vin
    created = await _post(client, auth_headers, vin, liters="40.000", cost="50.00")
    assert created.status_code == 201, created.text
    commit_before_the_lock(
        monkeypatch, test_sessionmaker, delete(Vehicle).where(Vehicle.vin == vin)
    )

    r = await client.put(
        _url(vin, created.json()["id"]), headers=auth_headers, json={"notes": "gone"}
    )

    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "Vehicle not found"

"""Editing a fill-up with two or three fuels through the fuel API (#344, R9, R10).

An edit is one of four cases, judged by value: None (no lines before or after),
Keep (the stored lines stay), Set (new lines replace them) and Collapse (`[]` or
null turns the fill-up back into a single fuel). Every case is read back from a
fresh session, past the request's identity map, and a refused edit leaves every
column and every line row as it was, ids included.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient, Response
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.models.address_book import AddressBookEntry
from app.models.fuel import FuelRecord
from app.models.vehicle import Vehicle
from app.schemas.fuel import FILL_UP_NEEDS_AMOUNT, FILL_UP_NEEDS_READING
from app.services.fuel_lines import (
    DERIVED_FIELDS,
    GATE_ERROR,
    INCOMPATIBLE_ERROR,
    conflict_error,
)
from tests._fuel_lines import (
    commit_before_the_lock,
    decimal_or_none,
    lined_columns,
    overflow_lines,
    two_fuel_lines,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.asyncio,
    pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary="e85"),
]

DAY = "2026-11-01"

Sessions = async_sessionmaker[AsyncSession]
Line = tuple[str, int | None, Decimal, Decimal, Decimal]
#: A line row as stored, id and position first, so "unchanged" means the same rows.
LineRow = tuple[int, int, str, int | None, Decimal, Decimal, Decimal]
Snapshot = tuple[dict[str, Any], list[LineRow]]


def fifty_lines() -> list[dict[str, Any]]:
    """The 50.00 fill every case starts from: E85 20 L for 25.00, then gasoline 30 L for 25.00."""
    return [
        {"fuel_type": "e85", "liters": "20.000", "cost": "25.00"},
        {"fuel_type": "gasoline", "liters": "30.000", "cost": "25.00"},
    ]


def fifty_by_price() -> list[dict[str, Any]]:
    """The same fill typed as prices with no totals. 30 L at 0.8333 is 24.999, so 25.00."""
    return [
        {"fuel_type": "e85", "liters": "20.000", "price_per_unit": "1.2500"},
        {"fuel_type": "gasoline", "liters": "30.000", "price_per_unit": "0.8333"},
    ]


#: fifty_lines() as stored: (fuel, ethanol %, litres, price, total).
FIFTY: list[Line] = [
    ("e85", None, Decimal("20.000"), Decimal("1.2500"), Decimal("25.00")),
    ("gasoline", None, Decimal("30.000"), Decimal("0.8333"), Decimal("25.00")),
]
#: The fill-up fifty_lines() make, every field its lines decide.
FIFTY_PARENT: dict[str, Any] = {
    "liters": Decimal("50.000"),
    "price_per_unit": Decimal("1.0000"),
    "cost": Decimal("50.00"),
    "price_basis": "per_volume",
    "fuel_type_used": "e85",
    "fuel_grade": None,
    "octane": None,
    "octane_scale": None,
    "diesel_grade": None,
}
#: two_fuel_lines() as stored.
TWO_FUEL_LINES: list[Line] = [
    ("e85", 70, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
    ("gasoline", 10, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
]
_NUMBERS = {"liters", "price_per_unit", "cost"}


def gross_and_net_lines() -> list[dict[str, Any]]:
    """Task 7 test 12's lines as the form sends them: gross pump totals, metric, as numbers."""
    return [
        {
            "fuel_type": "gasoline",
            "ethanol_pct": None,
            "liters": 40,
            "price_per_unit": 1.5,
            "cost": 60,
        },
        {"fuel_type": "e85", "ethanol_pct": None, "liters": 10, "price_per_unit": 1.2, "cost": 12},
    ]


#: gross_and_net_lines() as stored.
GROSS_AND_NET: list[Line] = [
    ("gasoline", None, Decimal("40.000"), Decimal("1.5000"), Decimal("60.00")),
    ("e85", None, Decimal("10.000"), Decimal("1.2000"), Decimal("12.00")),
]


def _url(vin: str, record_id: int | None = None) -> str:
    base = f"/api/vehicles/{vin}/fuel"
    return base if record_id is None else f"{base}/{record_id}"


async def _post(client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any) -> Response:
    """A full tank at 10,500 km unless `fields` says otherwise."""
    body = {"vin": vin, "date": DAY, "odometer_km": 10500, "is_full_tank": True, **fields}
    return await client.post(_url(vin), headers=headers, json=body)


async def _created(client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any) -> int:
    r = await _post(client, headers, vin, **fields)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


async def _lined(client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any) -> int:
    """The 50.00 lined fill, through the API."""
    return await _created(client, headers, vin, **{"lines": fifty_lines(), **fields})


async def _put(
    client: AsyncClient, headers: dict[str, str], vin: str, record_id: int, body: dict[str, Any]
) -> Response:
    return await client.put(_url(vin, record_id), headers=headers, json=body)


async def _seed(sessions: Sessions, vin: str, **fields: Any) -> int:
    """A fill-up written from another session, so the request's session has never held it."""
    async with sessions() as other:
        record = FuelRecord(vin=vin, date=date(2026, 11, 1), **fields)
        other.add(record)
        await other.commit()
        return record.id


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


def _wire_parent(body: dict[str, Any]) -> dict[str, Any]:
    return {
        name: decimal_or_none(body[name]) if name in _NUMBERS else body[name]
        for name in DERIVED_FIELDS
    }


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


def _row_lines(row: FuelRecord) -> list[Line]:
    return [
        (line.fuel_type, line.ethanol_pct, line.liters, line.price_per_unit, line.cost)
        for line in row.lines
    ]


def _row_parent(row: FuelRecord) -> dict[str, Any]:
    return {name: getattr(row, name) for name in DERIVED_FIELDS}


async def _snapshot(sessions: Sessions, record_id: int) -> Snapshot:
    """Every column of the fill-up and every line row, ids included."""
    row = await _stored(sessions, record_id)
    columns = {c.key: getattr(row, c.key) for c in FuelRecord.__table__.columns}
    rows = [
        (
            line.id,
            line.position,
            line.fuel_type,
            line.ethanol_pct,
            line.liters,
            line.price_per_unit,
            line.cost,
        )
        for line in row.lines
    ]
    return columns, rows


async def _echo(
    client: AsyncClient,
    headers: dict[str, str],
    vin: str,
    record_id: int,
    db_session: AsyncSession,
) -> dict[str, Any]:
    """The fill-up's GET body, read back from the database.

    Production gives each request a session of its own; the tests share one, so
    its copies are expired first, or the GET answers what the create held.
    """
    db_session.expire_all()
    r = await client.get(_url(vin, record_id), headers=headers)
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    db_session.expire_all()
    return body


def _conflict(field: str) -> str:
    return str(conflict_error(field))


@pytest_asyncio.fixture
async def station(db_session: AsyncSession) -> AsyncGenerator[int]:
    """A gas station of this test's own, gone afterwards."""
    entry = AddressBookEntry(
        business_name=f"Two Pumps {uuid.uuid4().hex[:8]}", category="Gas Station", source="manual"
    )
    db_session.add(entry)
    await db_session.commit()
    entry_id = entry.id
    yield entry_id
    await db_session.rollback()
    await db_session.execute(delete(AddressBookEntry).where(AddressBookEntry.id == entry_id))
    await db_session.commit()


# --- 1. Keep ---


@pytest.mark.parametrize(
    ("body", "changed"),
    [
        pytest.param({"notes": "two pumps"}, {"notes": "two pumps"}, id="notes"),
        pytest.param(
            {"rebate": "5.00"},
            {"rebate": Decimal("5.00"), "cost": Decimal("45.00")},
            id="a-rebate-recomputes-the-cost",
        ),
        pytest.param(
            {"rebate": "5.00", "cost": "45.00"},
            {"rebate": Decimal("5.00"), "cost": Decimal("45.00")},
            id="a-rebate-with-the-cost-it-makes",
        ),
        pytest.param({"tank_ethanol_pct": 42}, {"tank_ethanol_pct": 42}, id="the-chip"),
    ],
)
async def test_an_edit_that_leaves_the_lines_alone_keeps_them(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    body: dict[str, Any],
    changed: dict[str, Any],
):
    """The line rows keep their ids and the cost follows the rebate. Only the bare rebate
    is red before this task; the rest guard Keep against reading a plain edit as a change."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    columns, rows = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, body)

    assert r.status_code == 200, r.text
    assert _wire_lines(r.json()) == FIFTY
    assert await _snapshot(test_sessionmaker, record_id) == ({**columns, **changed}, rows)


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        pytest.param(
            {"rebate": "5.00", "cost": "50.00"}, _conflict("cost"), id="a-rebate-with-a-stale-cost"
        ),
        pytest.param({"liters": 49}, _conflict("liters"), id="liters"),
        pytest.param({"fuel_type_used": "gasoline"}, _conflict("fuel_type_used"), id="fuel"),
        pytest.param({"kwh": 5}, INCOMPATIBLE_ERROR, id="a-charge"),
        pytest.param({"missed_fillup": True}, INCOMPATIBLE_ERROR, id="missed"),
    ],
)
async def test_an_edit_the_lines_contradict_is_refused_and_writes_nothing(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    body: dict[str, Any],
    detail: str,
):
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, body)

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == detail
    assert await _snapshot(test_sessionmaker, record_id) == before


@pytest.mark.parametrize("with_lines", [True, False], ids=["with-lines", "without-lines"])
async def test_a_whole_body_echo_keeps_the_lines_after_a_real_round_trip(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    db_session: AsyncSession,
    with_lines: bool,
):
    """The form's save sends back what the GET gave it, lines and totals included.

    Read back from the database, a price like 0.8333 has to settle to exactly
    what's stored, or the echo would read as a new list. The line rows keep their
    ids, so it was Keep and not a replace with the same values. With lines, this
    also needs `lines` popped before the field loop, or it writes dicts onto the
    relationship (F4-3); without, it passed before this task too.
    """
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    body = await _echo(client, auth_headers, vin, record_id, db_session)
    assert _wire_lines(body) == FIFTY
    columns, rows = await _snapshot(test_sessionmaker, record_id)
    body["notes"] = "echoed"
    if not with_lines:
        del body["lines"]

    r = await _put(client, auth_headers, vin, record_id, body)

    assert r.status_code == 200, r.text
    assert await _snapshot(test_sessionmaker, record_id) == ({**columns, "notes": "echoed"}, rows)


async def test_an_edit_loads_the_lines_itself(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Seeded from another session, so the update's own select has to load the lines.

    Through the API the create's reload left them loaded in the session the tests
    share, which hid a select without its loader. It passed before this task, when
    nothing read the lines ahead of the reload.
    """
    vin = own_vehicle.vin
    record_id = await _seed(
        test_sessionmaker, vin, odometer_km=Decimal("10500"), **lined_columns(fifty_lines())
    )

    r = await _put(client, auth_headers, vin, record_id, {"notes": "seeded"})

    assert r.status_code == 200, r.text
    assert _wire_lines(r.json()) == FIFTY
    row = await _stored(test_sessionmaker, record_id)
    assert (row.notes, _row_lines(row)) == ("seeded", FIFTY)


# --- 2. None ---


@pytest.mark.parametrize("lines", [[], None], ids=["empty", "null"])
async def test_a_single_fills_echo_with_no_lines_changes_nothing(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    db_session: AsyncSession,
    lines: list[Any] | None,
):
    """A regression guard until `lines` is a field; then null needs the pop too."""
    vin = own_vehicle.vin
    record_id = await _created(
        client,
        auth_headers,
        vin,
        liters="40.000",
        price_per_unit="1.2000",
        cost="48.00",
        fuel_type_used="gasoline",
    )
    body = await _echo(client, auth_headers, vin, record_id, db_session)
    assert body["lines"] == []
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {**body, "lines": lines})

    assert r.status_code == 200, r.text
    assert r.json()["lines"] == []
    assert await _snapshot(test_sessionmaker, record_id) == before


async def test_a_missed_fill_up_with_no_amount_takes_its_echo(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    db_session: AsyncSession,
):
    """A regression guard: no lines before or after, so nothing here may hold it to the line rules."""
    vin = own_vehicle.vin
    record_id = await _created(client, auth_headers, vin, missed_fillup=True)
    body = await _echo(client, auth_headers, vin, record_id, db_session)
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {**body, "lines": []})

    assert r.status_code == 200, r.text
    assert await _snapshot(test_sessionmaker, record_id) == before


# --- 3. Set ---


async def test_a_single_fill_given_lines_takes_its_totals_from_them(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """The form drops the top volume and sends the octane it held; the lines decide both."""
    vin = own_vehicle.vin
    record_id = await _created(
        client,
        auth_headers,
        vin,
        liters="40.000",
        price_per_unit="1.2500",
        cost="50.00",
        octane=87,
        octane_scale="AKI",
        fuel_type_used="gasoline",
    )

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {"lines": fifty_lines(), "liters": None, "octane": 87, "octane_scale": "AKI"},
    )

    assert r.status_code == 200, r.text
    assert _wire_lines(r.json()) == FIFTY
    assert _wire_parent(r.json()) == FIFTY_PARENT
    row = await _stored(test_sessionmaker, record_id)
    assert _row_lines(row) == FIFTY
    assert [line.position for line in row.lines] == [0, 1]
    assert _row_parent(row) == FIFTY_PARENT


async def test_replacing_the_lines_reuses_their_positions(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Old rows go before new ones land, or positions 0 and 1 meet the unique index (R10)."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    three = [
        {"fuel_type": "e85", "ethanol_pct": 85, "liters": "10.000", "price_per_unit": "1.4000"},
        {"fuel_type": "gasoline", "ethanol_pct": 10, "liters": "20.000", "cost": "20.00"},
        {"fuel_type": "e85", "ethanol_pct": 70, "liters": "5.000", "cost": "6.00"},
    ]

    r = await _put(client, auth_headers, vin, record_id, {"lines": three})

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert _row_lines(row) == [
        ("e85", 85, Decimal("10.000"), Decimal("1.4000"), Decimal("14.00")),
        ("gasoline", 10, Decimal("20.000"), Decimal("1.0000"), Decimal("20.00")),
        ("e85", 70, Decimal("5.000"), Decimal("1.2000"), Decimal("6.00")),
    ]
    assert [line.position for line in row.lines] == [0, 1, 2]
    # 40.00 over 35.000 L.
    assert (row.liters, row.cost, row.price_per_unit) == (
        Decimal("35.000"),
        Decimal("40.00"),
        Decimal("1.1429"),
    )

    r = await _put(client, auth_headers, vin, record_id, {"lines": two_fuel_lines()})

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert _row_lines(row) == TWO_FUEL_LINES
    assert [line.position for line in row.lines] == [0, 1]
    assert (row.liters, row.cost, row.price_per_unit) == (
        Decimal("50.000"),
        Decimal("60.00"),
        Decimal("1.2000"),
    )


async def test_gallon_lines_store_their_own_sum_and_not_the_forms_volume(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """1.0 US gal is 3.785 L a line, and the form's parent of 2.0 gal is 7.571 L."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    gallon = {"liters": "3.785", "price_per_unit": "1.0000"}

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {
            "lines": [{"fuel_type": "e85", **gallon}, {"fuel_type": "gasoline", **gallon}],
            "liters": "7.571",
        },
    )

    assert r.status_code == 200, r.text
    assert Decimal(r.json()["liters"]) == Decimal("7.570")
    row = await _stored(test_sessionmaker, record_id)
    assert row.liters == Decimal("7.570")
    assert [line.liters for line in row.lines] == [Decimal("3.785"), Decimal("3.785")]


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
async def test_lines_on_a_gasoline_only_cars_single_fill_are_refused(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    record_id = await _created(client, auth_headers, vin, liters="40.000", cost="50.00")
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {"lines": fifty_lines()})

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == GATE_ERROR
    assert await _snapshot(test_sessionmaker, record_id) == before


async def test_a_bad_replacement_leaves_the_old_lines_and_the_notes_sent_with_it(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    before = await _snapshot(test_sessionmaker, record_id)
    half_typed = [fifty_lines()[0], {"fuel_type": "gasoline", "liters": "30.000"}]

    r = await _put(
        client, auth_headers, vin, record_id, {"lines": half_typed, "notes": "half typed"}
    )

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "Fuel 2 needs a price or a total"
    assert await _snapshot(test_sessionmaker, record_id) == before


async def test_lines_on_a_missed_fill_up_are_refused(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Set holds the record as it would end up to the line rules, the stored flag included."""
    vin = own_vehicle.vin
    record_id = await _created(client, auth_headers, vin, missed_fillup=True)
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {"lines": fifty_lines()})

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == INCOMPATIBLE_ERROR
    assert await _snapshot(test_sessionmaker, record_id) == before


async def test_the_stored_rebate_comes_off_when_an_edit_leaves_it_out(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Keep and Set both work the cost out net of the rebate as it ends up, sent or stored."""
    vin = own_vehicle.vin
    lined_id = await _created(client, auth_headers, vin, lines=gross_and_net_lines(), rebate="2.00")
    single_id = await _created(
        client, auth_headers, vin, odometer_km=11000, liters="40.000", cost="58.00", rebate="2.00"
    )

    kept = await _put(client, auth_headers, vin, lined_id, {"notes": "rebate stays"})
    promoted = await _put(client, auth_headers, vin, single_id, {"lines": gross_and_net_lines()})

    assert kept.status_code == promoted.status_code == 200, (kept.text, promoted.text)
    for record_id in (lined_id, single_id):
        row = await _stored(test_sessionmaker, record_id)
        # 72.00 at the pumps, less the 2.00 rebate.
        assert (row.cost, row.rebate, _row_lines(row)) == (
            Decimal("70.00"),
            Decimal("2.00"),
            GROSS_AND_NET,
        )


# --- 4. Collapse ---


async def test_no_lines_with_amounts_makes_a_single_fill_of_them(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {
            "lines": [],
            "liters": 30,
            "price_per_unit": "1.0000",
            "cost": "30.00",
            "fuel_type_used": "gasoline",
        },
    )

    assert r.status_code == 200, r.text
    assert r.json()["lines"] == []
    row = await _stored(test_sessionmaker, record_id)
    assert row.lines == []
    assert (row.liters, row.price_per_unit, row.cost, row.fuel_type_used) == (
        Decimal("30.000"),
        Decimal("1.0000"),
        Decimal("30.00"),
        "gasoline",
    )


@pytest.mark.parametrize("lines", [[], None], ids=["empty", "null"])
async def test_no_lines_alone_keeps_the_totals_and_drops_the_blend_label(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    lines: list[Any] | None,
):
    """The stored e85 only labelled the blend; kept, it would price as E85 (F4-2)."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)

    r = await _put(client, auth_headers, vin, record_id, {"lines": lines})

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert row.lines == []
    assert _row_parent(row) == {**FIFTY_PARENT, "fuel_type_used": None}


async def test_a_collapse_that_clears_the_volume_is_refused_and_keeps_the_lines(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """A regression guard: the cleared volume trips the rule before the lines go (F3-2)."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {"lines": [], "liters": None})

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == FILL_UP_NEEDS_AMOUNT
    assert await _snapshot(test_sessionmaker, record_id) == before


async def test_a_collapse_can_make_it_a_missed_fill_up(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Once the lines go it's a single fuel, which the line rules don't hold to."""
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)

    r = await _put(client, auth_headers, vin, record_id, {"lines": [], "missed_fillup": True})

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert (row.lines, row.missed_fillup, row.liters) == ([], True, Decimal("50.000"))


@pytest.mark.parametrize(
    ("body", "kind", "bought"),
    [
        pytest.param(
            {"lines": []}, "liquid", (Decimal("50.000"), Decimal("50.00")), id="no-fuel-sent"
        ),
        pytest.param(
            {
                "lines": [],
                "liters": 30,
                "price_per_unit": "1.0000",
                "cost": "30.00",
                "fuel_type_used": "gasoline",
            },
            "gasoline",
            (Decimal("30.000"), Decimal("30.00")),
            id="gasoline-sent",
        ),
    ],
)
async def test_a_collapsed_fill_prices_into_its_stations_average_as_what_it_became(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    station: int,
    body: dict[str, Any],
    kind: str,
    bought: tuple[Decimal, Decimal],
):
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin, station_address_book_id=station)

    async def kinds() -> dict[str, tuple[Decimal, Decimal]]:
        r = await client.get(f"/api/address-book/{station}", headers=auth_headers)
        assert r.status_code == 200, r.text
        stats = r.json()["fuel_stats"]
        assert stats["fill_count"] == 1
        return {k["kind"]: (Decimal(k["quantity"]), Decimal(k["spent"])) for k in stats["kinds"]}

    # Lined, it's in no average (R13).
    assert await kinds() == {}

    r = await _put(client, auth_headers, vin, record_id, body)

    assert r.status_code == 200, r.text
    assert await kinds() == {kind: bought}


# --- Set and Collapse hold the record to the amount rule; Keep only when it changes one ---


@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param({"notes": "receipt found"}, 200, id="keep-takes-a-note"),
        pytest.param({"lines": []}, 422, id="collapse"),
        pytest.param({"lines": two_fuel_lines()}, 422, id="set"),
    ],
)
async def test_a_full_tank_with_no_reading_is_held_to_the_rule_when_its_lines_change(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    body: dict[str, Any],
    status: int,
):
    """An import or an old row can hold this shape. Keep goes by what the edit changes,
    as a single fuel does (a regression guard); a new or no list is a new fill-up as
    far as the rule goes (R9)."""
    vin = own_vehicle.vin
    record_id = await _seed(
        test_sessionmaker, vin, is_full_tank=True, **lined_columns(fifty_lines())
    )
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, body)

    assert r.status_code == status, r.text
    if status == 422:
        assert r.json()["detail"] == FILL_UP_NEEDS_READING
        assert await _snapshot(test_sessionmaker, record_id) == before
    else:
        assert (await _stored(test_sessionmaker, record_id)).notes == "receipt found"


# --- 5. A car that stopped being flex ---


async def test_a_car_that_stopped_being_flex_keeps_its_lined_fills(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    db_session: AsyncSession,
):
    """History stays as it was (R4): edits that keep the lines go through, new lines don't."""
    vin = own_vehicle.vin
    record_id = await _created(client, auth_headers, vin, lines=fifty_by_price())
    assert _row_lines(await _stored(test_sessionmaker, record_id)) == FIFTY
    own_vehicle.fuel_type = "gasoline"
    own_vehicle.fuel_type_secondary = None
    await db_session.commit()

    r = await _put(client, auth_headers, vin, record_id, {"notes": "still two pumps"})
    assert r.status_code == 200, r.text
    columns, rows = await _snapshot(test_sessionmaker, record_id)
    assert (columns["notes"], [row[2:] for row in rows]) == ("still two pumps", FIFTY)

    # The form's whole body: judged on the gate, a replace would be refused here.
    body = await _echo(client, auth_headers, vin, record_id, db_session)
    r = await _put(client, auth_headers, vin, record_id, {**body, "notes": "echoed"})
    assert r.status_code == 200, r.text
    assert await _snapshot(test_sessionmaker, record_id) == ({**columns, "notes": "echoed"}, rows)
    columns["notes"] = "echoed"

    # The input it was made from, prices and no totals, settles to the same lines.
    db_session.expire_all()
    r = await _put(client, auth_headers, vin, record_id, {"lines": fifty_by_price()})
    assert r.status_code == 200, r.text
    assert await _snapshot(test_sessionmaker, record_id) == (columns, rows)

    r = await _put(client, auth_headers, vin, record_id, {"lines": two_fuel_lines()})
    assert r.status_code == 422, r.text
    assert r.json()["detail"] == GATE_ERROR
    assert await _snapshot(test_sessionmaker, record_id) == (columns, rows)

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {
            "lines": [],
            "liters": 30,
            "price_per_unit": "1.0000",
            "cost": "30.00",
            "fuel_type_used": "gasoline",
        },
    )
    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert row.lines == []
    assert (row.liters, row.cost, row.fuel_type_used) == (
        Decimal("30.000"),
        Decimal("30.00"),
        "gasoline",
    )


# --- 7. Set reads the vehicle as it is under the lock (R3) ---


async def test_lines_are_refused_on_a_car_that_stopped_being_flex_while_the_edit_waited(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    monkeypatch: pytest.MonkeyPatch,
):
    """The copy read before the lock still says e85; judged on it, this was a 200."""
    vin = own_vehicle.vin
    record_id = await _created(client, auth_headers, vin, liters="40.000", cost="50.00")
    before = await _snapshot(test_sessionmaker, record_id)
    commit_before_the_lock(
        monkeypatch,
        test_sessionmaker,
        update(Vehicle)
        .where(Vehicle.vin == vin)
        .values(fuel_type="gasoline", fuel_type_secondary=None),
    )

    r = await _put(client, auth_headers, vin, record_id, {"lines": fifty_lines()})

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == GATE_ERROR
    assert await _snapshot(test_sessionmaker, record_id) == before


# --- 8. Gross lines, net fill-up (R6) ---


async def test_the_forms_gross_and_net_bodies_store_what_the_form_shows(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Task 7 test 12's three bodies, exactly as it asserts them (PF-7)."""
    vin = own_vehicle.vin

    record_id = await _created(client, auth_headers, vin, lines=gross_and_net_lines(), rebate=2)

    row = await _stored(test_sessionmaker, record_id)
    assert (row.liters, row.price_per_unit, row.cost, row.rebate) == (
        Decimal("50.000"),
        Decimal("1.4400"),
        Decimal("70.00"),
        Decimal("2.00"),
    )
    assert _row_lines(row) == GROSS_AND_NET
    columns, rows = await _snapshot(test_sessionmaker, record_id)

    r = await _put(client, auth_headers, vin, record_id, {"rebate": 5})

    assert r.status_code == 200, r.text
    assert await _snapshot(test_sessionmaker, record_id) == (
        {**columns, "rebate": Decimal("5.00"), "cost": Decimal("67.00")},
        rows,
    )

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {
            "lines": [],
            "liters": 40,
            "price_per_unit": 1.5,
            "cost": 55,
            "rebate": 5,
            "fuel_type_used": "gasoline",
        },
    )

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert row.lines == []
    assert (row.liters, row.price_per_unit, row.cost, row.rebate, row.fuel_type_used) == (
        Decimal("40.000"),
        Decimal("1.5000"),
        Decimal("55.00"),
        Decimal("5.00"),
        "gasoline",
    )


async def test_a_single_fill_with_a_rebate_promoted_to_two_fuels(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    """Not a replay: the same fill made in two steps, a single fuel and then the promote."""
    vin = own_vehicle.vin
    record_id = await _created(
        client,
        auth_headers,
        vin,
        liters="40.000",
        price_per_unit="1.5000",
        rebate="2.00",
        cost="58.00",
    )
    assert (await _stored(test_sessionmaker, record_id)).cost == Decimal("58.00")

    r = await _put(
        client, auth_headers, vin, record_id, {"lines": gross_and_net_lines(), "rebate": 2}
    )

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert (row.liters, row.price_per_unit, row.cost) == (
        Decimal("50.000"),
        Decimal("1.4400"),
        Decimal("70.00"),
    )
    assert _row_lines(row) == GROSS_AND_NET


@pytest.mark.own_vehicle(fuel_type="gasoline", fuel_type_secondary=None)
@pytest.mark.parametrize(
    ("cost", "rebate"),
    [pytest.param(70, 2, id="as-stored"), pytest.param(67, 5, id="rebate-changed-first")],
)
async def test_converting_a_lined_fill_on_a_gasoline_only_car_keeps_the_net_total(
    client: AsyncClient,
    auth_headers,
    own_vehicle: Vehicle,
    test_sessionmaker: Sessions,
    cost: int,
    rebate: int,
):
    """Task 8 test 1's convert bodies: 72.00 at the pumps, less the rebate."""
    vin = own_vehicle.vin
    record_id = await _seed(
        test_sessionmaker,
        vin,
        odometer_km=Decimal("10500"),
        is_full_tank=True,
        **lined_columns(gross_and_net_lines(), rebate=Decimal("2.00")),
    )

    r = await _put(
        client,
        auth_headers,
        vin,
        record_id,
        {
            "lines": [],
            "liters": 50,
            "price_per_unit": 1.44,
            "cost": cost,
            "rebate": rebate,
            "fuel_type_used": "gasoline",
        },
    )

    assert r.status_code == 200, r.text
    row = await _stored(test_sessionmaker, record_id)
    assert row.lines == []
    assert (row.liters, row.price_per_unit, row.cost, row.rebate, row.fuel_type_used) == (
        Decimal("50.000"),
        Decimal("1.4400"),
        Decimal(cost),
        Decimal(rebate),
        "gasoline",
    )


# --- 9. The line cap on a replacement (R6) ---


async def test_a_replacement_that_works_out_too_dear_leaves_the_old_lines_and_notes(
    client: AsyncClient, auth_headers, own_vehicle: Vehicle, test_sessionmaker: Sessions
):
    vin = own_vehicle.vin
    record_id = await _lined(client, auth_headers, vin)
    before = await _snapshot(test_sessionmaker, record_id)

    r = await _put(
        client, auth_headers, vin, record_id, {"lines": overflow_lines(), "notes": "too dear"}
    )

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "Fuel 1 works out to a price or total too large to store"
    assert await _snapshot(test_sessionmaker, record_id) == before

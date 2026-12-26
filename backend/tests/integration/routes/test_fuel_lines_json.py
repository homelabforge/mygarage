"""A fill-up's fuels in the JSON backup (#344, R15).

The export nests each fill-up's lines under it in pump order, and the import
reads them back through the same helper the API uses: the lines decide the
fill-up's volume, price, total and label, a bad row fails alone, and a
re-import tells two fill-ups apart by their fuels as well as their totals. An
import never asks whether the car takes E85 (R4).

The test client shares `db_session`, so a fill-up an import just wrote can
keep its lines in that session. Every export and import here expires it first,
so the export's and the matcher's own loaders are what read the lines.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import FuelRecord, FuelRecordLine, Vehicle
from tests._fuel_lines import (
    TWO_FUEL_LINES,
    Sessions,
    fill_summary,
    fuel_url,
    lined_columns,
    overflow_lines,
    row_lines,
    row_parent,
    seed_round_trip,
    two_fuel_lines,
    vin_fills,
)
from tests.integration.routes._json_backup import export_json, import_json

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

#: The round trip's fill-up days (round_trip_fills), oldest first.
SINGLE_DAY, TWO_DAY, THREE_DAY = date(2026, 10, 1), date(2026, 10, 8), date(2026, 10, 15)


@pytest_asyncio.fixture
async def flex_car(new_vehicle: Callable[..., Awaitable[str]]) -> Callable[[], Awaitable[str]]:
    """A gasoline car with E85 as its second fuel, deleted after the test."""

    async def make() -> str:
        return await new_vehicle(fuel_type="gasoline", fuel_type_secondary="e85")

    return make


async def _export(
    client: AsyncClient, headers: dict[str, str], db_session: AsyncSession, vin: str
) -> dict[str, Any]:
    """The JSON backup, with nothing left in the shared session to stand in for its loader."""
    db_session.expire_all()
    return await export_json(client, headers, vin)


async def _import(
    client: AsyncClient,
    headers: dict[str, str],
    db_session: AsyncSession,
    vin: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Import `payload`, with nothing left in the shared session to stand in for the matcher's loader."""
    db_session.expire_all()
    return await import_json(client, headers, vin, payload)


def _fuel_counts(result: dict[str, Any]) -> tuple[int, int, int]:
    """The fuel section's (imported, skipped, failed)."""
    bucket = result["fuel_records"]
    return bucket["success"], bucket["skipped"], bucket["errors"]


def _v11(*rows: dict[str, Any]) -> dict[str, Any]:
    """A JSON "11" file holding only these fuel rows."""
    return {"export_version": "11", "units": "metric", "fuel_records": list(rows)}


def _row(day: str, odometer_km: int, **fields: Any) -> dict[str, Any]:
    """A full-tank fuel row with only the keys a test gives it."""
    return {"date": day, "odometer_km": odometer_km, "is_full_tank": True, **fields}


def _on(payload: dict[str, Any], day: date) -> dict[str, Any]:
    """The payload's fuel row for `day`."""
    [row] = [row for row in payload["fuel_records"] if row["date"] == day.isoformat()]
    return row


async def _line_count(sessions: Sessions, vin: str) -> int:
    """How many line rows the vehicle's fill-ups hold."""
    async with sessions() as fresh:
        count = await fresh.scalar(
            select(func.count())
            .select_from(FuelRecordLine)
            .join(FuelRecord, FuelRecordLine.fuel_record_id == FuelRecord.id)
            .where(FuelRecord.vin == vin)
        )
    return count or 0


async def test_a_round_trip_brings_each_fill_ups_fuels_back_in_pump_order(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    source, target = await flex_car(), await flex_car()
    await seed_round_trip(test_sessionmaker, source)

    exported = await _export(client, auth_headers, db_session, source)
    # Newest first. Five keys a line, no position: the list's order is the pump's (R15, R18).
    assert [row["lines"] for row in exported["fuel_records"]] == [
        [
            {
                "fuel_type": "e85",
                "ethanol_pct": 70,
                "liters": 15.0,
                "price_per_unit": 1.2,
                "cost": 18.0,
            },
            {
                "fuel_type": "gasoline",
                "ethanol_pct": 0,
                "liters": 10.0,
                "price_per_unit": 1.5,
                "cost": 15.01,
            },
            {
                "fuel_type": "gasoline",
                "ethanol_pct": None,
                "liters": 5.0,
                "price_per_unit": 1.4,
                "cost": 7.0,
            },
        ],
        [
            {
                "fuel_type": "e85",
                "ethanol_pct": 70,
                "liters": 20.0,
                "price_per_unit": 1.5,
                "cost": 30.0,
            },
            {
                "fuel_type": "gasoline",
                "ethanol_pct": 10,
                "liters": 30.0,
                "price_per_unit": 1.0,
                "cost": 30.0,
            },
        ],
        [],
    ]

    result = await _import(client, auth_headers, db_session, target, exported)
    assert _fuel_counts(result) == (3, 0, 0), result["errors"]

    restored = await vin_fills(test_sessionmaker, target)
    assert [fill_summary(row) for row in restored] == [
        fill_summary(row) for row in await vin_fills(test_sessionmaker, source)
    ]
    single, two, three = restored
    assert [single.date, two.date, three.date] == [SINGLE_DAY, TWO_DAY, THREE_DAY]
    assert row_lines(single) == []
    assert row_lines(two) == TWO_FUEL_LINES
    # The typed 15.01 stays, a cent over 10.000 L at 1.5000, and E0 comes back as 0, not None.
    assert row_lines(three) == [
        ("e85", 70, Decimal("15.000"), Decimal("1.2000"), Decimal("18.00")),
        ("gasoline", 0, Decimal("10.000"), Decimal("1.5000"), Decimal("15.01")),
        ("gasoline", None, Decimal("5.000"), Decimal("1.4000"), Decimal("7.00")),
    ]
    # 40.01 at the pumps less the 2.00 rebate; the price stays the gross one.
    assert (three.rebate, row_parent(three)) == (
        Decimal("2.00"),
        {
            "liters": Decimal("30.000"),
            "price_per_unit": Decimal("1.3337"),
            "cost": Decimal("38.01"),
            "price_basis": "per_volume",
            "fuel_type_used": "e85",
            "fuel_grade": None,
            "octane": None,
            "octane_scale": None,
            "diesel_grade": None,
        },
    )


async def test_a_file_from_before_fuel_lines_reads_its_fill_ups_as_single_fuels(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A row with no `lines` key is a single fuel with its own totals, and it matches as before.

    Regression guard: all of it passes before Task 5. The match half kills a
    reader that takes a missing key for [] and so asks the stored fill-up for
    no fuels: the stored two-fuel fill-up with the same totals still matches.
    """
    vin = await flex_car()
    async with test_sessionmaker() as other:
        other.add(
            FuelRecord(
                vin=vin,
                date=TWO_DAY,
                odometer_km=Decimal("12400.00"),
                is_full_tank=True,
                **lined_columns(two_fuel_lines()),
            )
        )
        await other.commit()
    same_totals = _row(
        TWO_DAY.isoformat(),
        12400,
        liters=50.0,
        price_per_unit=1.2,
        cost=60.0,
        price_basis="per_volume",
        fuel_type_used="e85",
    )
    own = _row(
        THREE_DAY.isoformat(),
        12800,
        liters=40.0,
        price_per_unit=1.45,
        cost=58.0,
        price_basis="per_volume",
        fuel_type_used="gasoline",
    )

    result = await _import(client, auth_headers, db_session, vin, _v11(same_totals, own))

    assert _fuel_counts(result) == (1, 1, 0), result["errors"]
    lined, single = await vin_fills(test_sessionmaker, vin)
    assert row_lines(lined) == TWO_FUEL_LINES
    assert row_lines(single) == []
    assert (single.date, single.liters, single.price_per_unit, single.cost) == (
        THREE_DAY,
        Decimal("40.000"),
        Decimal("1.4500"),
        Decimal("58.00"),
    )


async def test_a_bad_fuel_line_fails_only_its_own_row(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    vin = await flex_car()
    capitalised = two_fuel_lines()
    capitalised[0]["fuel_type"], capitalised[1]["fuel_type"] = "E85", "Gasoline"
    word_litres = two_fuel_lines()
    word_litres[0]["liters"] = "abc"
    diesel = two_fuel_lines()
    diesel[1]["fuel_type"] = "diesel"
    true_ethanol = two_fuel_lines()
    true_ethanol[0]["ethanol_pct"] = True
    too_much_ethanol = two_fuel_lines()
    too_much_ethanol[0]["ethanol_pct"] = 101
    no_litres = two_fuel_lines()
    no_litres[1]["liters"] = None
    day = "2026-10-20"
    rows = [
        # The two good rows: lines spelled as a person might, and a single fuel.
        _row(day, 13000, lines=capitalised),
        _row(day, 13100, lines="e85 and gasoline"),
        _row(day, 13200, lines=word_litres),
        _row(day, 13300, lines=two_fuel_lines()[:1]),
        _row(day, 13400, lines=diesel),
        _row(day, 13500, lines=true_ethanol),
        _row(day, 13600, liters=40.0, cost=58.0, fuel_type_used="gasoline"),
        # Beyond the brief: each of these is its own refusal in the reader.
        _row(day, 13700, lines=None),
        _row(day, 13800, lines=[two_fuel_lines()[0], "gasoline"]),
        _row(day, 13900, lines=two_fuel_lines(), kwh=5),
        _row(day, 14000, lines=two_fuel_lines(), rebate=60.01),
        _row(day, 14100, lines=two_fuel_lines(), rebate="NaN"),
        _row(day, 14200, lines=too_much_ethanol),
        _row(day, 14300, lines=no_litres),
        # Each field the lines can't sit with gets its own row, so none of them can go unchecked.
        _row(day, 14400, lines=two_fuel_lines(), missed_fillup=True),
        _row(day, 14500, lines=two_fuel_lines(), charge_level="L2"),
        _row(day, 14600, lines=two_fuel_lines(), charge_location="home"),
    ]

    result = await _import(client, auth_headers, db_session, vin, _v11(*rows))

    assert _fuel_counts(result) == (2, 0, 15), result["errors"]
    errors = result["errors"]
    # Pydantic's own words for a fuel it doesn't know aren't ours to pin, only whose they are.
    assert errors[3].startswith("Fuel record 4: Fuel 2: fuel_type: ")
    assert errors[:3] + errors[4:] == [
        "Fuel record 1: lines has to be a list",
        "Fuel record 2: Fuel 1: liters is not a number",
        "Fuel record 3: A fill-up with more than one fuel takes 2 or 3 of them",
        "Fuel record 5: Fuel 1: ethanol_pct is not a whole number",
        "Fuel record 7: lines has to be a list",
        "Fuel record 8: Fuel 2: must be an object",
        "Fuel record 9: A fill-up with more than one fuel can't also be a charge, "
        "a propane fill or a missed fill-up",
        "Fuel record 10: The rebate can't be more than the fuels cost",
        "Fuel record 11: rebate must be a number",
        "Fuel record 12: Fuel 1: ethanol_pct: The pump ethanol % has to be between 0 and 100",
        # A blank volume is a missing one, not a wrong kind of number.
        "Fuel record 13: Fuel 2: liters: Field required",
        *(
            f"Fuel record {n}: A fill-up with more than one fuel can't also be a charge, "
            "a propane fill or a missed fill-up"
            for n in (14, 15, 16)
        ),
    ]
    lined, single = await vin_fills(test_sessionmaker, vin)
    assert (lined.odometer_km, row_lines(lined)) == (Decimal("13000.00"), TWO_FUEL_LINES)
    assert (single.odometer_km, row_lines(single)) == (Decimal("13600.00"), [])
    assert await _line_count(test_sessionmaker, vin) == 2


async def test_a_missed_fill_up_reads_the_same_with_fuels_or_without(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """A hand-typed 1 is stored as True, so a lined row with it is a missed fill-up and fails (R5).

    The single fuel half is a regression guard: 1 and 0 imported before the
    lines did, and still do. "yes" always failed, only now it says why.
    """
    vin = await flex_car()
    day = "2026-10-20"
    rows = [
        _row(day, 13000, liters=40.0, cost=58.0, fuel_type_used="gasoline", missed_fillup=1),
        _row(day, 13100, lines=two_fuel_lines(), missed_fillup=0),
        _row(day, 13200, lines=two_fuel_lines(), missed_fillup=1),
        _row(day, 13300, liters=40.0, cost=58.0, fuel_type_used="gasoline", missed_fillup="yes"),
    ]

    result = await _import(client, auth_headers, db_session, vin, _v11(*rows))

    assert _fuel_counts(result) == (2, 0, 2), result["errors"]
    assert result["errors"] == [
        "Fuel record 2: A fill-up with more than one fuel can't also be a charge, "
        "a propane fill or a missed fill-up",
        "Fuel record 3: missed_fillup must be true or false",
    ]
    single, lined = await vin_fills(test_sessionmaker, vin)
    assert (single.odometer_km, single.missed_fillup, row_lines(single)) == (
        Decimal("13000.00"),
        True,
        [],
    )
    assert (lined.odometer_km, lined.missed_fillup, row_lines(lined)) == (
        Decimal("13100.00"),
        False,
        TWO_FUEL_LINES,
    )
    assert await _line_count(test_sessionmaker, vin) == 2


async def test_a_re_import_skips_a_fill_up_only_when_its_fuels_match(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    source, target = await flex_car(), await flex_car()
    await seed_round_trip(test_sessionmaker, source)
    exported = await _export(client, auth_headers, db_session, source)
    assert _fuel_counts(await _import(client, auth_headers, db_session, target, exported)) == (
        3,
        0,
        0,
    )

    # The same file again: every fill-up is there already.
    again = await _import(client, auth_headers, db_session, target, exported)
    assert _fuel_counts(again) == (0, 3, 0), again["errors"]

    # Swap the two-fuel fill's litres: the same totals and the same parent, other fuels (R1-H5).
    swapped = copy.deepcopy(exported)
    lines = _on(swapped, TWO_DAY)["lines"]
    lines[0]["liters"], lines[1]["liters"] = 30.0, 20.0
    result = await _import(client, auth_headers, db_session, target, swapped)
    assert _fuel_counts(result) == (1, 2, 0), result["errors"]
    first, second = [
        row for row in await vin_fills(test_sessionmaker, target) if row.date == TWO_DAY
    ]
    assert row_lines(second) == [
        ("e85", 70, Decimal("30.000"), Decimal("1.5000"), Decimal("30.00")),
        ("gasoline", 10, Decimal("20.000"), Decimal("1.0000"), Decimal("30.00")),
    ]
    assert row_parent(second) == row_parent(first)

    # The same two fuels in the other pump order are another fill-up too: lines match in order.
    reordered = copy.deepcopy(exported)
    _on(reordered, TWO_DAY)["lines"].reverse()
    result = await _import(client, auth_headers, db_session, target, reordered)
    assert _fuel_counts(result) == (1, 2, 0), result["errors"]
    newest = [row for row in await vin_fills(test_sessionmaker, target) if row.date == TWO_DAY][-1]
    assert row_lines(newest) == TWO_FUEL_LINES[::-1]

    # An empty list names the fuels too (none), so a single fuel with the same totals is new.
    single = copy.deepcopy(exported)
    _on(single, TWO_DAY)["lines"] = []
    result = await _import(client, auth_headers, db_session, target, single)
    assert _fuel_counts(result) == (1, 2, 0), result["errors"]
    newest = [row for row in await vin_fills(test_sessionmaker, target) if row.date == TWO_DAY][-1]
    assert (row_lines(newest), newest.liters, newest.cost) == (
        [],
        Decimal("50.000"),
        Decimal("60.00"),
    )


async def test_a_lined_fill_ups_own_totals_give_way_to_its_fuels(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """F1-5: the parent a row says is replaced by its lines', in the record and in the key."""
    source, target, fresh = await flex_car(), await flex_car(), await flex_car()
    await seed_round_trip(test_sessionmaker, source)
    exported = await _export(client, auth_headers, db_session, source)
    await _import(client, auth_headers, db_session, target, exported)
    disagreeing = copy.deepcopy(exported)
    _on(disagreeing, THREE_DAY).update(liters=99.0, cost=1.0)

    # The fill-up these fuels make is there already, whatever the row's own totals say.
    result = await _import(client, auth_headers, db_session, target, disagreeing)
    assert _fuel_counts(result) == (0, 3, 0), result["errors"]

    # On a car without it, it comes in with its fuels' totals, and a second time it's there.
    result = await _import(client, auth_headers, db_session, fresh, disagreeing)
    assert _fuel_counts(result) == (3, 0, 0), result["errors"]
    result = await _import(client, auth_headers, db_session, fresh, disagreeing)
    assert _fuel_counts(result) == (0, 3, 0), result["errors"]
    [three] = [row for row in await vin_fills(test_sessionmaker, fresh) if row.date == THREE_DAY]
    assert (three.liters, three.price_per_unit, three.cost) == (
        Decimal("30.000"),
        Decimal("1.3337"),
        Decimal("38.01"),
    )


async def test_a_lined_rows_own_totals_are_replaced_before_any_bound_is_checked(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """R15: a parent too big to store and a negative total don't fail a row its lines settle."""
    vin = await flex_car()
    row = _row("2026-10-20", 13000, liters=10000.0, cost=-5.0, lines=two_fuel_lines())

    result = await _import(client, auth_headers, db_session, vin, _v11(row))

    assert _fuel_counts(result) == (1, 0, 0), result["errors"]
    [fill] = await vin_fills(test_sessionmaker, vin)
    assert (fill.liters, fill.cost, row_lines(fill)) == (
        Decimal("50.000"),
        Decimal("60.00"),
        TWO_FUEL_LINES,
    )


async def test_a_lined_fill_up_comes_back_on_a_car_that_stopped_being_flex(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
    new_vehicle: Callable[..., Awaitable[str]],
):
    """D7, R4: a backup is history, so an import never asks whether the car takes E85."""
    vin = await flex_car()
    async with test_sessionmaker() as other:
        other.add(
            FuelRecord(
                vin=vin,
                date=TWO_DAY,
                odometer_km=Decimal("12400.00"),
                is_full_tank=True,
                **lined_columns(two_fuel_lines()),
            )
        )
        await other.commit()
    exported = await _export(client, auth_headers, db_session, vin)
    [original] = await vin_fills(test_sessionmaker, vin)
    async with test_sessionmaker() as other:
        await other.execute(
            update(Vehicle).where(Vehicle.vin == vin).values(fuel_type_secondary=None)
        )
        await other.commit()
    deleted = await client.delete(fuel_url(vin, original.id), headers=auth_headers)
    assert deleted.status_code == 204, deleted.text

    result = await _import(client, auth_headers, db_session, vin, exported)

    assert _fuel_counts(result) == (1, 0, 0), result["errors"]
    assert [fill_summary(row) for row in await vin_fills(test_sessionmaker, vin)] == [
        fill_summary(original)
    ]

    # A car that never took E85 takes them too.
    gasoline_only = await new_vehicle(fuel_type="gasoline")
    result = await _import(client, auth_headers, db_session, gasoline_only, exported)
    assert _fuel_counts(result) == (1, 0, 0), result["errors"]
    assert [fill_summary(row) for row in await vin_fills(test_sessionmaker, gasoline_only)] == [
        fill_summary(original)
    ]


async def test_a_row_whose_fuel_works_out_too_dear_fails_alone(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """R6, Codex 1 R1-H3: 0.001 L for 1000000.00 is a price no line column holds."""
    vin = await flex_car()
    rows = [
        _row("2026-10-20", 13000, lines=overflow_lines()),
        _row("2026-10-21", 13100, lines=two_fuel_lines()),
        _row("2026-10-22", 13200, liters=40.0, cost=58.0, fuel_type_used="gasoline"),
    ]

    result = await _import(client, auth_headers, db_session, vin, _v11(*rows))

    assert _fuel_counts(result) == (2, 0, 1)
    assert result["errors"] == [
        "Fuel record 0: Fuel 1 works out to a price or total too large to store"
    ]
    fills = await vin_fills(test_sessionmaker, vin)
    assert [row.date for row in fills] == [date(2026, 10, 21), date(2026, 10, 22)]
    assert await _line_count(test_sessionmaker, vin) == 2


@pytest.mark.parametrize(
    ("export_version", "fuels"),
    [
        pytest.param("11", ("gasoline", "e85"), id="v11"),
        # Up to JSON "9" a plug-in's labels are settled on the stored row's amounts.
        pytest.param("9", ("e85", "electric"), id="v9-plug-in"),
    ],
)
async def test_a_hand_edited_label_on_a_lined_row_still_matches_its_fill_up(
    export_version: str,
    fuels: tuple[str, str],
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    new_vehicle: Callable[..., Awaitable[str]],
):
    """Check first (Task 5): a lined row's label is its fuels', compared as the record holds it.

    The row says gasoline over an E85 and gasoline mix, so the record says e85.
    Comparing the file's own word, settled or not, would never meet the stored
    fill-up, and a re-import would add it again.
    """
    vin = await new_vehicle(fuel_type=fuels[0], fuel_type_secondary=fuels[1])
    row = _row(
        TWO_DAY.isoformat(),
        12400,
        liters=50.0,
        price_per_unit=1.2,
        cost=60.0,
        fuel_type_used="gasoline",
        lines=two_fuel_lines(),
    )
    payload = {"export_version": export_version, "units": "metric", "fuel_records": [row]}

    first = await _import(client, auth_headers, db_session, vin, payload)
    again = await _import(client, auth_headers, db_session, vin, payload)

    assert (_fuel_counts(first), _fuel_counts(again)) == ((1, 0, 0), (0, 1, 0)), again["errors"]
    [fill] = await vin_fills(test_sessionmaker, vin)
    assert (fill.fuel_type_used, row_lines(fill)) == ("e85", TWO_FUEL_LINES)


async def test_a_lined_row_with_no_total_or_rebate_keys_is_told_apart_by_its_fuels_totals(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    flex_car: Callable[[], Awaitable[str]],
):
    """F-3: a lined row's litres and total are its fuels', so they're keyed, as on CSV.

    The stored fill-up took a 2.00 rebate, 58.00 net. A hand-edited row with the
    same fuels and no cost or rebate key is 60.00, another fill-up.
    """
    vin = await flex_car()
    rebated = _row(TWO_DAY.isoformat(), 12400, rebate=2.0, lines=two_fuel_lines())
    seeded = await _import(client, auth_headers, db_session, vin, _v11(rebated))
    assert _fuel_counts(seeded) == (1, 0, 0), seeded["errors"]

    bare = _row(TWO_DAY.isoformat(), 12400, lines=two_fuel_lines())
    result = await _import(client, auth_headers, db_session, vin, _v11(bare))
    assert _fuel_counts(result) == (1, 0, 0), result["errors"]


async def test_a_lined_row_with_no_totals_still_matches_its_fill_up(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    flex_car: Callable[[], Awaitable[str]],
):
    """F-3 regression guard: the key is the fuels' total, not the row's missing one."""
    vin = await flex_car()
    bare = _row(TWO_DAY.isoformat(), 12400, lines=two_fuel_lines())
    first = await _import(client, auth_headers, db_session, vin, _v11(bare))
    again = await _import(client, auth_headers, db_session, vin, _v11(bare))
    assert (_fuel_counts(first), _fuel_counts(again)) == ((1, 0, 0), (0, 1, 0)), again["errors"]


async def test_a_lined_row_is_keyed_on_its_fuels_litres_too(
    client: AsyncClient,
    auth_headers: dict[str, str],
    db_session: AsyncSession,
    test_sessionmaker: Sessions,
    flex_car: Callable[[], Awaitable[str]],
):
    """F-3: a stored fill-up whose litres were edited outside the app no longer matches its fuels."""
    vin = await flex_car()
    bare = _row(TWO_DAY.isoformat(), 12400, lines=two_fuel_lines())
    first = await _import(client, auth_headers, db_session, vin, _v11(bare))
    assert _fuel_counts(first) == (1, 0, 0), first["errors"]
    async with test_sessionmaker() as fresh:
        await fresh.execute(
            update(FuelRecord).where(FuelRecord.vin == vin).values(liters=Decimal("49.000"))
        )
        await fresh.commit()

    result = await _import(client, auth_headers, db_session, vin, _v11(bare))
    assert _fuel_counts(result) == (1, 0, 0), result["errors"]

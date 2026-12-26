"""Fuel line test data and helpers the fuel lines tests share (#344).

Plain dicts with the numbers as strings, so a test can post them as JSON, put
them in a JSON import row or spread them over CSV groups as they are. The API
helpers post a fill-up and read one back, as a response or from a fresh session,
and the export round trips share one seeded vehicle's fill-ups.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.expression import Executable

from app.models.fuel import FuelRecord
from app.schemas.fuel import FuelLineIn
from app.services import fuel_service
from app.services.fuel_lines import DERIVED_FIELDS, build_lines, derive_parent, settle_lines

Sessions = async_sessionmaker[AsyncSession]
#: One line as stored: (fuel, ethanol %, litres, price, total).
Line = tuple[str, int | None, Decimal, Decimal, Decimal]

#: The day post_fill files a fill-up on.
FILL_DAY = "2026-11-01"
_NUMBERS = {"liters", "price_per_unit", "cost"}


def decimal_or_none(value: object) -> Decimal | None:
    """A wire number (a string or a number) as a Decimal, so 1.2 and "1.2000" compare equal."""
    return None if value is None else Decimal(str(value))


def overflow_lines() -> list[dict[str, str]]:
    """Two lines that each fit their own caps as sent, but Fuel 1 works out too dear.

    0.001 L for 1000000.00 is 1000000000.0000 a litre, one past what a line's
    price column holds. The parent they'd make (10.001 L for 1000010.00) fits,
    so only the per-line cap stops them. Fresh dicts each call, so a test can
    change one without touching the next test's.
    """
    return [
        {"fuel_type": "e85", "liters": "0.001", "cost": "1000000.00"},
        {"fuel_type": "gasoline", "liters": "10.000", "cost": "10.00"},
    ]


def two_fuel_lines() -> list[dict[str, Any]]:
    """E70 at the E85 pump, then E10 gasoline: the usual flex fuel top-up.

    20 L for 30.00 (1.5000 a litre) and 30 L for 30.00 (1.0000), so the
    fill-up is 50.000 L for 60.00 at 1.2000, labelled e85. Fresh dicts each call.
    """
    return [
        {"fuel_type": "e85", "ethanol_pct": 70, "liters": "20.000", "cost": "30.00"},
        {"fuel_type": "gasoline", "ethanol_pct": 10, "liters": "30.000", "cost": "30.00"},
    ]


#: two_fuel_lines() as stored.
TWO_FUEL_LINES: list[Line] = [
    ("e85", 70, Decimal("20.000"), Decimal("1.5000"), Decimal("30.00")),
    ("gasoline", 10, Decimal("30.000"), Decimal("1.0000"), Decimal("30.00")),
]


def three_fuel_lines() -> list[dict[str, Any]]:
    """E70 at the E85 pump, E0, then gasoline with no ethanol figure, every total typed.

    The E0 line's 15.01 is a cent over its 10.000 L at 1.5000, so a typed total
    that comes back worked out shows. Gross 40.01 for 30.000 L, so 1.3337 a
    litre. Fresh dicts each call.
    """
    return [
        {
            "fuel_type": "e85",
            "ethanol_pct": 70,
            "liters": "15.000",
            "price_per_unit": "1.2000",
            "cost": "18.00",
        },
        {
            "fuel_type": "gasoline",
            "ethanol_pct": 0,
            "liters": "10.000",
            "price_per_unit": "1.5000",
            "cost": "15.01",
        },
        {"fuel_type": "gasoline", "liters": "5.000", "price_per_unit": "1.4000", "cost": "7.00"},
    ]


def lined_columns(lines: list[dict[str, Any]], rebate: Decimal | None = None) -> dict[str, Any]:
    """FuelRecord keywords for a lined fill-up seeded straight into the database.

    The parent's derived fields and the line rows both come from the helper, so
    the row is what the API would have stored, and nothing here builds a line
    row by hand. The rebate goes in too, or a net cost would sit beside a NULL rebate.
    """
    settled = settle_lines([FuelLineIn.model_validate(line) for line in lines])
    return {
        **derive_parent(settled, rebate).as_columns(),
        "rebate": rebate,
        "lines": build_lines(settled),
    }


def commit_before_the_lock(
    monkeypatch: pytest.MonkeyPatch,
    sessionmaker: async_sessionmaker[AsyncSession],
    statement: Executable,
) -> None:
    """Commit `statement` from another session just before fuel_service's driverless lock.

    The request read its vehicle before the lock, so by the time it holds the
    lock that copy is stale, as if another write landed while it waited (R3).
    Patches the name fuel_service imported, so only fuel writes see it.
    """
    real = fuel_service.lock_vehicle_for_write

    async def committed_then_locked(db: AsyncSession, vin: str) -> None:
        async with sessionmaker() as other:
            await other.execute(statement)
            await other.commit()
        await real(db, vin)

    monkeypatch.setattr(fuel_service, "lock_vehicle_for_write", committed_then_locked)


def fuel_url(vin: str, record_id: int | None = None) -> str:
    """The fuel API path for a vehicle, or for one of its fill-ups."""
    base = f"/api/vehicles/{vin}/fuel"
    return base if record_id is None else f"{base}/{record_id}"


async def post_fill(
    client: AsyncClient, headers: dict[str, str], vin: str, **fields: Any
) -> Response:
    """POST a fill-up: a full tank at 10,500 km on FILL_DAY unless `fields` says otherwise."""
    body = {"vin": vin, "date": FILL_DAY, "odometer_km": 10500, "is_full_tank": True, **fields}
    return await client.post(fuel_url(vin), headers=headers, json=body)


def wire_lines(body: dict[str, Any]) -> list[Line]:
    """A response's lines as stored values, so they compare with a row's."""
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


def row_lines(row: FuelRecord) -> list[Line]:
    """A row's lines in pump order. The row needs its lines loaded (see stored_fill)."""
    return [
        (line.fuel_type, line.ethanol_pct, line.liters, line.price_per_unit, line.cost)
        for line in row.lines
    ]


def wire_parent(body: dict[str, Any]) -> dict[str, Any]:
    """A response's nine fields the lines decide, the numbers as Decimal."""
    return {
        name: decimal_or_none(body[name]) if name in _NUMBERS else body[name]
        for name in DERIVED_FIELDS
    }


def row_parent(row: FuelRecord) -> dict[str, Any]:
    """A row's nine fields the lines decide."""
    return {name: getattr(row, name) for name in DERIVED_FIELDS}


async def stored_fill(sessions: Sessions, record_id: int) -> FuelRecord:
    """The row and its lines as another connection reads them."""
    async with sessions() as fresh:
        row = await fresh.scalar(
            select(FuelRecord)
            .where(FuelRecord.id == record_id)
            .options(selectinload(FuelRecord.lines))
        )
        assert row is not None
        return row


async def vin_fills(sessions: Sessions, vin: str) -> list[FuelRecord]:
    """Every fill-up on `vin` with its lines, oldest first, as another connection reads them."""
    async with sessions() as fresh:
        rows = await fresh.scalars(
            select(FuelRecord)
            .where(FuelRecord.vin == vin)
            .options(selectinload(FuelRecord.lines))
            .order_by(FuelRecord.date, FuelRecord.id)
        )
        return list(rows)


def round_trip_fills(vin: str) -> list[FuelRecord]:
    """The export round trips' fill-ups on `vin`, oldest first: one fuel, two, then three.

    The three-fuel fill carries a 2.00 rebate, so its cost is 38.01 net of the
    40.01 its lines add up to. Both lined fills list E85 first, which isn't
    alphabetical, so a file or an import that sorts the lines shows (R18).
    """
    return [
        FuelRecord(
            vin=vin,
            date=date(2026, 10, 1),
            odometer_km=Decimal("12000.00"),
            liters=Decimal("40.000"),
            price_per_unit=Decimal("1.4500"),
            cost=Decimal("58.00"),
            price_basis="per_volume",
            fuel_type_used="gasoline",
            is_full_tank=True,
        ),
        FuelRecord(
            vin=vin,
            date=date(2026, 10, 8),
            odometer_km=Decimal("12400.00"),
            is_full_tank=True,
            **lined_columns(two_fuel_lines()),
        ),
        FuelRecord(
            vin=vin,
            date=date(2026, 10, 15),
            odometer_km=Decimal("12800.00"),
            is_full_tank=True,
            **lined_columns(three_fuel_lines(), rebate=Decimal("2.00")),
        ),
    ]


async def seed_round_trip(sessions: Sessions, vin: str) -> None:
    """Write round_trip_fills on `vin` from another session, so no test session holds their lines."""
    async with sessions() as other:
        other.add_all(round_trip_fills(vin))
        await other.commit()


def fill_summary(row: FuelRecord) -> tuple[Any, ...]:
    """What a round trip has to bring back: date, odometer, rebate, the nine derived fields, the lines."""
    return (row.date, row.odometer_km, row.rebate, row_parent(row), row_lines(row))

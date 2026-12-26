"""Fuel line test data and helpers the fuel lines tests share (#344).

Plain dicts with the numbers as strings, so a test can post them as JSON, put
them in a JSON import row or spread them over CSV groups as they are. The API
helpers post a fill-up and read one back, as a response or from a fresh session.
"""

from __future__ import annotations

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

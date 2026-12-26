"""A fill-up's fuel lines go with it, and nothing loads them by accident (#344).

ORM-seeded: the API that writes lines comes later. `FuelRecord.lines` is
`lazy="raise"` with `passive_deletes=True`, so a delete leaves the lines to the
FK's ON DELETE CASCADE instead of selecting them first.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, selectinload

from app.models.fuel import FuelRecord, FuelRecordLine
from app.models.vehicle import Vehicle

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# A fixed past day keeps these rows out of every "today" and far-future guard.
_DAY = date(2024, 3, 1)


def _line(
    position: int, fuel_type: str, ethanol_pct: int, liters: str, price: str, cost: str
) -> FuelRecordLine:
    return FuelRecordLine(
        position=position,
        fuel_type=fuel_type,
        ethanol_pct=ethanol_pct,
        liters=Decimal(liters),
        price_per_unit=Decimal(price),
        cost=Decimal(cost),
    )


async def _lined_fill(db: AsyncSession, vin: str) -> int:
    """A fill-up holding two lines, committed, and the session's identity map emptied.

    The lines go in out of pump order. SQLite reads them back through the unique
    index, so in order anyway; PostgreSQL scans the table, so there only the
    relationship's order_by puts position 0 first.
    """
    record = FuelRecord(
        vin=vin,
        date=_DAY,
        liters=Decimal("50.000"),
        price_per_unit=Decimal("1.3200"),
        cost=Decimal("66.00"),
        is_full_tank=True,
        lines=[
            _line(1, "gasoline", 10, "20.000", "1.5000", "30.00"),
            _line(0, "e85", 85, "30.000", "1.2000", "36.00"),
        ],
    )
    db.add(record)
    await db.commit()
    record_id = record.id
    # A request has to meet the record cold. A record still holding its lines
    # gets them deleted by the ORM, which hides a missing passive_deletes.
    db.expunge_all()
    return record_id


async def _line_count(sessionmaker: async_sessionmaker[AsyncSession], record_id: int) -> int:
    """Lines left on the fill-up, read past the request session's identity map."""
    async with sessionmaker() as fresh:
        return (
            await fresh.execute(
                select(func.count())
                .select_from(FuelRecordLine)
                .where(FuelRecordLine.fuel_record_id == record_id)
            )
        ).scalar_one()


@contextmanager
def _statements_naming_lines(engine: AsyncEngine) -> Iterator[list[str]]:
    """Every SQL statement sent while open that names fuel_record_lines."""
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "fuel_record_lines" in statement:
            seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def test_deleting_the_vehicle_leaves_the_lines_to_the_fk(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
    test_engine: AsyncEngine,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    vin = own_vehicle.vin
    record_id = await _lined_fill(db_session, vin)
    assert await _line_count(test_sessionmaker, record_id) == 2

    with _statements_naming_lines(test_engine) as seen:
        r = await client.delete(f"/api/vehicles/{vin}", headers=auth_headers)

    assert r.status_code == 204, r.text
    # Without passive_deletes the ORM selects every fill-up's lines to delete them.
    assert seen == []
    assert await _line_count(test_sessionmaker, record_id) == 0


async def test_deleting_the_fill_takes_its_lines(
    client: AsyncClient,
    auth_headers: dict[str, str],
    own_vehicle: Vehicle,
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    vin = own_vehicle.vin
    record_id = await _lined_fill(db_session, vin)

    r = await client.delete(f"/api/vehicles/{vin}/fuel/{record_id}", headers=auth_headers)

    assert r.status_code == 204, r.text
    assert await _line_count(test_sessionmaker, record_id) == 0


async def test_reading_lines_without_a_loader_raises(
    own_vehicle: Vehicle, db_session: AsyncSession
) -> None:
    record_id = await _lined_fill(db_session, own_vehicle.vin)
    record = (
        await db_session.execute(select(FuelRecord).where(FuelRecord.id == record_id))
    ).scalar_one()

    def read(_session: Session) -> list[FuelRecordLine]:
        return list(record.lines)

    # Inside run_sync a plain lazy load would just work, so only lazy="raise" refuses.
    with pytest.raises(InvalidRequestError, match="lazy='raise'"):
        await db_session.run_sync(read)


async def test_a_loaded_fill_reads_its_lines_in_pump_order(
    own_vehicle: Vehicle, db_session: AsyncSession
) -> None:
    # Can only go red on PG: SQLite hands the rows back in unique index order anyway.
    record_id = await _lined_fill(db_session, own_vehicle.vin)
    record = (
        await db_session.execute(
            select(FuelRecord)
            .where(FuelRecord.id == record_id)
            .options(selectinload(FuelRecord.lines))
        )
    ).scalar_one()

    assert [(line.position, line.fuel_type) for line in record.lines] == [
        (0, "e85"),
        (1, "gasoline"),
    ]

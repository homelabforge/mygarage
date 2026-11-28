"""Odometer rows as the table holds them, owner columns included.

The API doesn't show who owns a row, so the sync tests read the table.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.odometer import OdometerRecord
from app.utils.reading_owner import OWNER_COLUMN, owner_columns


async def odometer_rows(db: AsyncSession, vin: str) -> list[dict[str, Any]]:
    """Every odometer row of `vin`, oldest first, as plain values.

    Rolls the session back after reading, so the next request starts clean.
    """
    found = (
        (
            await db.execute(
                select(OdometerRecord)
                .where(OdometerRecord.vin == vin)
                .order_by(OdometerRecord.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    rows = [
        {
            "id": r.id,
            "date": r.date.isoformat(),
            "odometer_km": f"{r.odometer_km:.2f}",
            "notes": r.notes,
            "source": r.source,
            **{column: getattr(r, column) for column in owner_columns(OdometerRecord)},
        }
        for r in found
    ]
    await db.rollback()
    return rows


def owned(rows: list[dict[str, Any]], kind: str, owner_id: int) -> list[dict[str, Any]]:
    """The rows record `kind` #`owner_id` owns. A source writes no note, so none has one."""
    column = OWNER_COLUMN[kind]  # pyright: ignore[reportArgumentType]  # callers pass a kind literal
    assert column is not None, f"{kind} rows have no owner column"
    found = [r for r in rows if r["source"] == kind and r[column] == owner_id]
    assert all(r["notes"] is None for r in found), found
    return found

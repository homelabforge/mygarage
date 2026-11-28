"""Odometer rows as the table holds them, owner columns included.

The API doesn't show who owns a row, so the sync tests read the table.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hours import HoursRecord
from app.models.odometer import OdometerRecord
from app.utils.reading_owner import OWNER_COLUMN, owner_columns, owner_of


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
    column = OWNER_COLUMN[kind]  # pyright: ignore[reportArgumentType]  # callers pass a kind
    assert column is not None, f"{kind} rows have no owner column"
    found = [r for r in rows if r["source"] == kind and r[column] == owner_id]
    assert all(r["notes"] is None for r in found), found
    return found


def owner_tag(kind: str, owner_id: int | None = None) -> str:
    """How `tag` names a row record `kind` #`owner_id` owns. A rotation has no id."""
    return f"owned by {kind}" if owner_id is None else f"owned by {kind} #{owner_id}"


def tag(row: OdometerRecord | HoursRecord) -> str | None:
    """An owned row as `owner_tag` names it, any other row's note.

    A source writes no note, so an owned row has none. A rotation's row has
    no owner id, so it's named by its source alone.
    """
    owner = owner_of(row)
    if owner is None and row.source != "tire_rotation":
        return row.notes
    assert row.notes is None, row.notes
    return owner_tag(row.source) if owner is None else owner_tag(owner.kind, owner.id)

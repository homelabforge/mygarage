"""Utility for auto-syncing DEF observation records from fuel records.

Since v2.27.0 the helper supports a `commit` flag so callers (e.g. the
extended fuel-tracking flow) can compose this into a single outer
transaction with other side effects.
"""

import logging
from datetime import date as date_type
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.fuel import is_diesel_vehicle
from app.models.def_record import DEFRecord
from app.models.vehicle import Vehicle
from app.utils.logging_utils import sanitize_for_log
from app.utils.odometer_sync import remove_synced_odometer

logger = logging.getLogger(__name__)


def ensure_def_capable(vehicle: Vehicle) -> None:
    """Raise 400 unless the vehicle can use DEF (diesel primary or secondary)."""
    if not is_diesel_vehicle(vehicle.fuel_type, vehicle.fuel_type_secondary):
        raise HTTPException(status_code=400, detail="DEF tracking applies only to diesel vehicles")


async def _fill_ups_def_record(db: AsyncSession, vin: str, fuel_record_id: int) -> DEFRecord | None:
    """The DEF record a fill-up wrote, if any.

    A fill-up has at most one: `sync_def_from_fuel_record` is the only writer of
    the link and updates the one it finds. No constraint backs that, so a second
    one raises here instead of being moved or updated silently.
    """
    result = await db.execute(
        select(DEFRecord).where(DEFRecord.origin_fuel_record_id == fuel_record_id)
    )
    try:
        return result.scalar_one_or_none()
    except MultipleResultsFound:
        # Only old data gets here. Say what to do, since the user just sees a 500.
        logger.error(
            "Fill-up %s on %s has more than one DEF record; delete the extra one "
            "from the DEF page, then save the fill-up again",
            fuel_record_id,
            sanitize_for_log(vin),
        )
        raise


async def sync_def_from_fuel_record(
    db: AsyncSession,
    vin: str,
    date: date_type,
    odometer_km: Decimal | None,
    fill_level: Decimal,
    fuel_record_id: int,
    *,
    commit: bool = True,
) -> DEFRecord | None:
    """Create or update a DEF observation record linked to a fuel record.

    Metric-canonical since v2.26.2: odometer_km (Decimal km). An update also
    drops the row the record synced after a DEF-page edit: the fill-up's own
    row carries its reading now. One with a typed note moves to the fill-up's
    date and figure instead (`_drop_own_row`).

    Args:
        commit: When True (default) commits the change. When False the
            caller is responsible for committing; the helper still flushes
            so the row id is available within the same transaction.
    """
    existing = await _fill_ups_def_record(db, vin, fuel_record_id)

    if existing:
        existing.fill_level = fill_level
        existing.date = date
        existing.odometer_km = odometer_km
        await db.flush()
        await _drop_own_row(db, vin, existing)
        if commit:
            await db.commit()
            await db.refresh(existing)
        else:
            await db.flush()
        logger.info(
            "Updated auto-synced DEF record %d for fuel record %d", existing.id, fuel_record_id
        )
        return existing

    def_record = DEFRecord(
        vin=vin,
        date=date,
        odometer_km=odometer_km,
        fill_level=fill_level,
        entry_type="auto_fuel_sync",
        origin_fuel_record_id=fuel_record_id,
    )
    db.add(def_record)
    if commit:
        await db.commit()
        await db.refresh(def_record)
    else:
        await db.flush()
    logger.info(
        "Created auto-synced DEF record %d for fuel record %d", def_record.id, fuel_record_id
    )
    return def_record


async def follow_fuel_edit(
    db: AsyncSession,
    vin: str,
    fuel_record_id: int,
    date: date_type,
    odometer_km: Decimal | None,
) -> None:
    """Move a fill-up's DEF record, if it has one, to the fill-up's new date and odometer.

    For an edit that didn't send a DEF level (the normal fuel form doesn't),
    so the fill level stays. The record's own row goes too, the way an update
    through `sync_def_from_fuel_record` drops it, unless it has a typed note.
    Flushes, never commits.

    Old data with two DEF records on one fill-up leaves both where they are:
    the fuel edit didn't touch DEF before, so it shouldn't fail over it now.
    """
    try:
        record = await _fill_ups_def_record(db, vin, fuel_record_id)
    except MultipleResultsFound:
        # Already logged with what to do about it.
        return
    if record is None:
        return
    record.date = date
    record.odometer_km = odometer_km
    await db.flush()
    await _drop_own_row(db, vin, record)


async def _drop_own_row(db: AsyncSession, vin: str, record: DEFRecord) -> None:
    """Drop the row a fill-up's DEF record synced, since the fill-up's row carries it.

    A row with a typed note stays and moves to the record's date and figure,
    beside the fill-up's. A record with no figure left takes it along anyway.
    """
    keep_at = (record.date, record.odometer_km) if record.odometer_km else None
    await remove_synced_odometer(db, vin, "def", record.id, keep_noted_at=keep_at)


async def delete_def_for_fuel_record(
    db: AsyncSession,
    vin: str,
    fuel_record_id: int,
) -> int:
    """Delete the DEF records a fuel record wrote, and the odometer readings they synced.

    One edited through the DEF page syncs its own reading, which goes here
    first so its freed day can get a reading back. Does NOT commit: the caller
    owns the transaction, for atomicity with the fuel record write.

    Returns:
        Number of DEF records deleted
    """
    linked = await db.execute(
        select(DEFRecord.id).where(DEFRecord.origin_fuel_record_id == fuel_record_id)
    )
    for def_id in linked.scalars().all():
        await remove_synced_odometer(db, vin, "def", def_id)
    result = await db.execute(
        delete(DEFRecord).where(DEFRecord.origin_fuel_record_id == fuel_record_id)
    )
    count: int = result.rowcount  # pyright: ignore[reportAttributeAccessIssue]  # DML execute returns CursorResult
    if count:
        logger.info(
            "Deleted %d auto-synced DEF record(s) for fuel record %d", count, fuel_record_id
        )
    return count

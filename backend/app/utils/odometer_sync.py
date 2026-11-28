"""Utility for auto-syncing odometer records from service and fuel records.

Metric-canonical since v2.26.2: `odometer_km` (Decimal kilometers).

Since v2.27.0 the helper supports a `commit` flag so callers (e.g. the
extended fuel-tracking flow) can compose this into a single outer
transaction with other side effects.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date as date_type
from decimal import Decimal
from typing import Literal

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models import DEFRecord, FuelRecord, OdometerRecord, ServiceVisit
from app.utils.odometer_tolerance import odometer_below
from app.utils.reading_owner import (
    ReadingOwner,
    SingleRowKind,
    is_claimable,
    is_own_row,
    is_single_row_kind,
    is_tire_kind,
    is_tire_row,
    owned_by,
    stamp_owner,
)

#: The start of every marker a tire event writes: `tire` (readings),
#: `tire_mount`, `tire_dismount`, `tire_retire`, `tire_lone_dismount`,
#: `tire_rotation` and `tire_set` all begin with it. Each belongs to the tire
#: event that wrote it (the period editor moves the mount and dismount ones,
#: a second retire moves the retire one, and `delete_tire` removes the tire's
#: own: its readings', retire and lone-dismount markers, plus the mount and
#: dismount markers of each of its periods), so no other source may take one over.
TIRE_MARKER_PREFIX = "[AUTO-SYNC from tire"


#: A note that is exactly one `auto_sync_marker` (the legacy service one included).
_WHOLE_MARKER = re.compile(r"\[AUTO-SYNC from [a-z_]+ #\d+\]")


def is_sync_marked(notes: str | None) -> bool:
    """Whether a note is a whole sync marker, the thing its source finds the row by.

    Every owner lookup compares the whole note (`_own_records`, the visit and tire
    deletes), so this does too. A hand-written note that only mentions a marker
    was never findable, so it stays editable.
    """
    return notes is not None and _WHOLE_MARKER.fullmatch(notes) is not None


#: A sync marker anywhere in a note, closed or not: the opening is enough. The
#: create claim and the strip both use this, so whatever the strip leaves can't
#: make a row claimable.
_ANY_MARKER = re.compile(r"\[AUTO-SYNC from[^\]]*\]?")


def holds_sync_marker(notes: str | None) -> bool:
    """Whether a note holds a sync marker anywhere, the create claim's test."""
    return notes is not None and _ANY_MARKER.search(notes) is not None


def without_sync_marker(notes: str | None) -> str | None:
    """A note with every sync marker taken out, None when nothing else is left.

    Only a source writes a marker. A copied one made a reading look owned: the
    next same-day fill-up took it over, and a delete of the marker's record
    removed it. An unclosed one goes to the end of the note. A note with no
    marker comes back untouched.
    """
    if notes is None or not holds_sync_marker(notes):
        return notes
    return _ANY_MARKER.sub("", notes).strip() or None


def is_tire_marked(record: OdometerRecord) -> bool:
    """Whether a tire event wrote this odometer record."""
    return record.notes is not None and record.notes.startswith(TIRE_MARKER_PREFIX)


def legacy_service_marker(source_id: int) -> str:
    """The pre-rename service marker, ``[AUTO-SYNC from service #N]``.

    Databases from before the ``service_visit`` marker rename still hold
    rows with this note. The delete path has always recognized it; ownership
    lookup must too, or a date edit misses the legacy row and re-creates the
    #171 duplicate for exactly the oldest data (codex PR review P1).
    """
    return f"[AUTO-SYNC from service #{source_id}]"


def auto_sync_marker(source_type: str, source_id: int) -> str:
    """The note that marks an odometer row as owned by one source record.

    Written here and matched by the cleanup paths that remove a synced row when
    its source is deleted. Those paths used to hardcode the format string, so
    the writer and the matcher were one edit apart from silently disagreeing --
    and a mismatch does not fail loudly, it just orphans the row.
    """
    return f"[AUTO-SYNC from {source_type} #{source_id}]"


async def same_day_records(db: AsyncSession, vin: str, date: date_type) -> Sequence[OdometerRecord]:
    """Every odometer record of `vin` on `date`, newest first.

    By SQL, so a caller on a session that does not autoflush must flush a
    pending move or delete before asking.
    """
    result = await db.execute(
        select(OdometerRecord)
        .where(OdometerRecord.vin == vin)
        .where(OdometerRecord.date == date)
        .order_by(OdometerRecord.id.desc())
    )
    return result.scalars().all()


def _single_row_owner(source_type: str, source_id: int | None) -> ReadingOwner | None:
    """The owner a fuel, visit or DEF sync writes for, None for any other source."""
    return ReadingOwner(source_type, source_id) if is_single_row_kind(source_type) else None


async def _own_records(db: AsyncSession, vin: str, owner: ReadingOwner) -> list[OdometerRecord]:
    """Every odometer record `owner` owns, on ANY date, newest first.

    Found by the owner's FK, never by `(vin, date)`: issue #171 was a
    date-scoped lookup missing the source's own row after a date edit.
    """
    result = await db.execute(
        select(OdometerRecord)
        .where(OdometerRecord.vin == vin)
        .where(owned_by(OdometerRecord, owner))
        .order_by(OdometerRecord.id.desc())
    )
    return list(result.scalars().all())


async def remove_synced_odometer(
    db: AsyncSession, vin: str, source_type: SingleRowKind, source_id: int
) -> None:
    """Delete the odometer reading(s) a source synced, then give each freed day its reading back.

    `sync_odometer_from_record` skips a None, so without this a cleared
    reading stayed in the log and kept feeding reminder projections. Only the
    source's own rows go, so a manual, LiveLink or tire reading on the same
    day is never touched. A same-day record whose row this one claimed gets
    it back (`restore_day_reading`). Flushes, never commits.
    """
    owner = ReadingOwner(source_type, source_id)
    own = await _own_records(db, vin, owner)
    for record in own:
        await db.delete(record)
    await db.flush()
    for day in sorted({record.date for record in own}):
        await restore_day_reading(db, vin, day, exclude=owner)


#: Who can back a day, with the column their own row carries: one entry per
#: single-row kind. Same-figure ties go to the kind listed first, then the lowest id.
_BACKERS: tuple[
    tuple[
        SingleRowKind,
        type[FuelRecord] | type[ServiceVisit] | type[DEFRecord],
        InstrumentedAttribute[int | None],
    ],
    ...,
] = (
    ("fuel", FuelRecord, OdometerRecord.fuel_record_id),
    ("service_visit", ServiceVisit, OdometerRecord.service_visit_id),
    ("def", DEFRecord, OdometerRecord.def_record_id),
)


async def rowless_record_figures(
    db: AsyncSession, vin: str, day: date_type, *, exclude: ReadingOwner | None = None
) -> list[tuple[Decimal, int, int, SingleRowKind]]:
    """The odometer figures rowless fill-ups, visits and DEF purchases hold for `day`.

    Each comes as (figure, the kind's place in the tie order, record id, kind).
    A record that owns a row somewhere is skipped, and so is a fill-up's own
    DEF record (the fill-up carries that figure) and `exclude`.
    """
    candidates: list[tuple[Decimal, int, int, SingleRowKind]] = []
    for rank, (kind, model, owner_column) in enumerate(_BACKERS):
        owns_a_row = exists().where(OdometerRecord.source == kind, owner_column == model.id)
        query = select(model.id, model.odometer_km).where(
            model.vin == vin,
            model.date == day,
            model.odometer_km.is_not(None),
            model.odometer_km != 0,
            ~owns_a_row,
        )
        if model is DEFRecord:
            query = query.where(DEFRecord.origin_fuel_record_id.is_(None))
        if exclude is not None and exclude.kind == kind:
            query = query.where(model.id != exclude.id)
        rows = (await db.execute(query)).all()
        candidates.extend((km, rank, record_id, kind) for record_id, km in rows if km is not None)
    return candidates


async def restore_day_reading(
    db: AsyncSession, vin: str, day: date_type, *, exclude: ReadingOwner
) -> None:
    """Hand `day` back to whatever still holds a reading for it, after a row left or dropped.

    The one day backer (`republish_day_backer`) picks among rowless fill-ups,
    visits, DEF purchases, tire readings and period bounds, and never writes
    over a day that already reads at or above the figure. Flushes, never commits.
    """
    # Lazy: tire_service imports this module.
    from app.services.tire_service import republish_day_backer
    from app.services.usage_axis import DISTANCE

    await republish_day_backer(db, vin, day, DISTANCE, exclude_owner=exclude)


def reads_at_or_above(records: Iterable[OdometerRecord], odometer_km: Decimal) -> bool:
    """Whether any of `records` reads at or above `odometer_km`.

    Within the same-reading tolerance (`app.utils.odometer_tolerance`): a record
    a few parts per million below counts as the same figure, so only records
    below by more than the tolerance leave the figure higher than the day's.
    """
    return any(not odometer_below(record.odometer_km, odometer_km) for record in records)


async def sync_odometer_from_record(
    db: AsyncSession,
    vin: str,
    date: date_type,
    odometer_km: Decimal | None,
    source_type: str,
    source_id: int | None,
    *,
    commit: bool = True,
    claim_other_records: bool = True,
    operation: Literal["create", "update"] = "create",
    note: str | None = None,
) -> OdometerRecord | None:
    """Create, update, or MOVE an odometer record from a fuel, visit, DEF or tire record.

    Fuel records, service visits and DEF records own one row each, found by
    its owner column on any date (`_own_records`):
        - Skips sync if odometer_km is None
        - The owned row is updated in place, INCLUDING its date, so editing
          the source's date moves the row instead of orphaning it (issue
          #171). Its note is the user's and is never written here
        - Otherwise, on `operation="create"` only, the newest record of the
          date that no tire event wrote: one a fill-up, visit or DEF record
          owns, or LiveLink's, is taken over (user-entered fuel/service data
          is more authoritative than LiveLink); a manual one is left alone and
          nothing is written. A LiveLink row's note describes the device, so
          a claim clears it; any other claimed row keeps its note
        - On `operation="update"` with no owned row (a same-day sibling's
          create claimed it, or it was hand-deleted), a fresh row is created:
          an update NEVER claims another source's row
        - Otherwise a new row is created with `note`
        - A move off a date, or a figure that drops on its date (an owned row
          edited lower, a claim that lowers the row it took), hands that day
          back to whatever record still holds a reading for it
          (`restore_day_reading`)

    A tire event's row is found on its day only: one tire owns a row per
    reading date, so the vin-wide lookup would collapse that history. A
    rotation has no id (`source_id` None), and its row is the day's rotation
    row. An existing one only has its figure updated.

    With `claim_other_records=False` the source never touches a record it did
    not create. A record it owns has its value (and date) updated. Otherwise,
    when any other record on that date (manual, LiveLink, or another source's
    automatic one) reads at or above the figure (`reads_at_or_above`),
    nothing is written: the day already has a reading at least as high.
    Otherwise, with no record on the date or only lower ones, a record of its
    own is created; being the day's highest reading, it is the vehicle's
    current reading for that day (the highest reading on the latest date).
    The tire paths and DEF records publish this way.

    Args:
        commit: When True (default) the helper commits and refreshes within
            its own unit of work. When False the caller is responsible for
            committing; the helper still flushes so the row gets an id and
            any FK side effects are visible to subsequent queries inside the
            same transaction.
        claim_other_records: When True (default) the one-reading-per-day
            policy above applies, and an automatic or LiveLink record on the
            date becomes this source's ON CREATE. When False, see above.
            Tire events never claim.
        operation: "create" for a record's first sync, "update" when the
            caller is editing an existing source record. Only an update may
            move a row across dates, and only a create may claim.
        note: The note a row gets when this creates it. One it updates keeps its own.
    """
    if odometer_km is None:
        return None

    owner = _single_row_owner(source_type, source_id)
    if owner is not None:
        return await _sync_owned_row(
            db,
            vin,
            date,
            odometer_km,
            owner,
            commit=commit,
            claim_other_records=claim_other_records,
            operation=operation,
            note=note,
        )
    if claim_other_records:
        raise ValueError(f"A {source_type} reading never takes over another row")

    if not is_tire_kind(source_type):
        raise ValueError(f"Unknown reading source {source_type!r}")
    # A tire event owns one row per reading date, so its row is found on the
    # day only: a vin-wide lookup would collapse that history into one row.
    # A rotation's row is the day's rotation row, whichever rotation wrote it.
    tire_owner = ReadingOwner(source_type, source_id)
    same_day = await same_day_records(db, vin, date)
    existing = next((row for row in same_day if is_own_row(row, tire_owner)), None)

    if existing is None and reads_at_or_above(same_day, odometer_km):
        return None

    if existing is not None:
        existing.odometer_km = odometer_km
        record = existing
    else:
        record = OdometerRecord(vin=vin, date=date, odometer_km=odometer_km, notes=note)
        stamp_owner(record, tire_owner)
        db.add(record)
    if commit:
        await db.commit()
        await db.refresh(record)
    else:
        await db.flush()
    return record


async def _sync_owned_row(
    db: AsyncSession,
    vin: str,
    date: date_type,
    odometer_km: Decimal,
    owner: ReadingOwner,
    *,
    commit: bool,
    claim_other_records: bool,
    operation: Literal["create", "update"],
    note: str | None,
) -> OdometerRecord | None:
    """`sync_odometer_from_record` for a fill-up, visit or DEF record."""
    own = await _own_records(db, vin, owner)
    existing = own[0] if own else None
    # Days a row left or dropped on, which may owe a reading back.
    freed: set[date_type] = set()
    for extra in own[1:]:
        # Self-heal: pre-fix date edits left one owned row per edit behind
        # (issue #171). Keep the newest, drop the leftovers.
        freed.add(extra.date)
        await db.delete(extra)

    record: OdometerRecord | None = existing
    if existing is not None:
        if existing.date != date:
            freed.add(existing.date)
        elif odometer_below(odometer_km, existing.odometer_km):
            freed.add(date)
        existing.date = date
        existing.odometer_km = odometer_km
    else:
        same_day = await same_day_records(db, vin, date)
        if claim_other_records:
            if operation == "create":
                # Several readings on one date are fine (a manual entry plus a
                # device one), so take the newest one no tire event wrote.
                record = next((row for row in same_day if not is_tire_row(row)), None)
                if record is not None:
                    if not is_claimable(record):
                        return None
                    if odometer_below(odometer_km, record.odometer_km):
                        freed.add(date)
                    if record.source == "livelink":
                        record.notes = None
                    stamp_owner(record, owner)
                    record.odometer_km = odometer_km
        elif reads_at_or_above(same_day, odometer_km):
            return None

    if record is None:
        record = OdometerRecord(vin=vin, date=date, odometer_km=odometer_km, notes=note)
        stamp_owner(record, owner)
        db.add(record)
    await db.flush()
    for day in sorted(freed):
        await restore_day_reading(db, vin, day, exclude=owner)
    if commit:
        await db.commit()
        await db.refresh(record)
    return record

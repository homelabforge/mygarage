"""Who owns an odometer or hours row.

A synced reading belongs to the record that wrote it: `source` says which kind
of record, and that kind's FK column says which one. A row whose column is
NULL (a manual or LiveLink reading, or one whose owner is gone) has no owner.
Rotations have no table, so a rotation row never has one either.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, Final, Literal, TypeIs, get_args

from sqlalchemy import ColumnElement, and_, inspect

if TYPE_CHECKING:
    from app.models import HoursRecord, OdometerRecord

#: Kinds whose record owns exactly one row, which follows it across dates.
SingleRowKind = Literal["fuel", "service_visit", "def"]

#: Every kind a tire event writes.
TireKind = Literal[
    "tire",
    "tire_retire",
    "tire_lone_dismount",
    "tire_mount",
    "tire_dismount",
    "tire_set",
    "tire_rotation",
]

OwnerKind = Literal[SingleRowKind, TireKind]

SINGLE_ROW_KINDS: Final[frozenset[str]] = frozenset(get_args(SingleRowKind))
TIRE_KINDS: Final[frozenset[str]] = frozenset(get_args(TireKind))

#: The FK column each kind's owner id lives in. Rotations have no table.
OWNER_COLUMN: Final[dict[OwnerKind, str | None]] = {
    "fuel": "fuel_record_id",
    "service_visit": "service_visit_id",
    "def": "def_record_id",
    "tire": "tire_id",
    "tire_retire": "tire_id",
    "tire_lone_dismount": "tire_id",
    "tire_mount": "tire_mount_period_id",
    "tire_dismount": "tire_mount_period_id",
    "tire_set": "tire_set_id",
    "tire_rotation": None,
}

_KINDS: Final[frozenset[str]] = frozenset(get_args(OwnerKind))


def _is_kind(value: str | None) -> TypeIs[OwnerKind]:
    return value in _KINDS


def is_single_row_kind(value: str | None) -> TypeIs[SingleRowKind]:
    """Whether `value` names a fill-up, visit or DEF record, the one-row owners."""
    return value in SINGLE_ROW_KINDS


def is_tire_kind(value: str | None) -> TypeIs[TireKind]:
    """Whether `value` names a tire event."""
    return value in TIRE_KINDS


@dataclass(frozen=True)
class ReadingOwner:
    """The record a reading belongs to. Only a rotation has no id."""

    kind: OwnerKind
    id: int | None

    def __post_init__(self) -> None:
        if not _is_kind(self.kind):
            raise ValueError(f"Unknown reading owner kind {self.kind!r}")
        if (self.id is None) != (OWNER_COLUMN[self.kind] is None):
            raise ValueError(f"A {self.kind} owner can't have id {self.id!r}")


@cache
def owner_columns(model: type[OdometerRecord] | type[HoursRecord]) -> tuple[str, ...]:
    """The owner columns this model has. Hours rows have no DEF column."""
    mapped = set(inspect(model).columns.keys())
    return tuple(sorted({c for c in OWNER_COLUMN.values() if c is not None and c in mapped}))


def _column(model: type[OdometerRecord] | type[HoursRecord], owner: ReadingOwner) -> str:
    """The model's column for `owner`, or ValueError when there isn't one."""
    column = OWNER_COLUMN[owner.kind]
    if column is None:
        raise ValueError(f"{owner.kind} rows have no owner record to match on")
    if column not in owner_columns(model):
        raise ValueError(f"{model.__tablename__} has no {owner.kind} owner column")
    return column


def owner_of(row: OdometerRecord | HoursRecord) -> ReadingOwner | None:
    """The record that owns `row`, or None when nothing does."""
    kind = row.source
    if not _is_kind(kind):
        return None
    column = OWNER_COLUMN[kind]
    if column is None or column not in owner_columns(type(row)):
        return None
    owner_id = getattr(row, column)
    return None if owner_id is None else ReadingOwner(kind, owner_id)


def owned_by(
    model: type[OdometerRecord] | type[HoursRecord], owner: ReadingOwner
) -> ColumnElement[bool]:
    """WHERE clause for the rows `owner` owns. A rotation has none to match."""
    column = _column(model, owner)
    return and_(model.source == owner.kind, getattr(model, column) == owner.id)


def owned_by_any(
    model: type[OdometerRecord] | type[HoursRecord],
    kinds: Collection[OwnerKind],
    ids: Collection[int],
) -> ColumnElement[bool]:
    """WHERE clause for the rows any of `kinds` owns through any of `ids`.

    The kinds have to share one column. Two IN lists, so hundreds of owners stay
    one flat predicate: an OR per owner runs past SQLite's expression depth.
    """
    columns = {_column(model, ReadingOwner(kind, 0)) for kind in kinds}
    if len(columns) != 1:
        raise ValueError(f"{sorted(kinds)} don't share one owner column")
    (column,) = columns
    return and_(model.source.in_(kinds), getattr(model, column).in_(ids))


def is_own_row(row: OdometerRecord | HoursRecord, owner: ReadingOwner) -> bool:
    """Whether `row` is `owner`'s. Ask about one day's rows.

    A rotation has no id, so its row is the day's `tire_rotation` row:
    every rotation that day shares it.
    """
    if owner.kind == "tire_rotation":
        return row.source == owner.kind
    return owner_of(row) == owner


def stamp_owner(row: OdometerRecord | HoursRecord, owner: ReadingOwner) -> None:
    """Hand `row` to `owner`, dropping whatever owned it before."""
    column = OWNER_COLUMN[owner.kind]
    if column is not None:
        _column(type(row), owner)
    row.source = owner.kind
    for name in owner_columns(type(row)):
        setattr(row, name, owner.id if name == column else None)


def is_tire_row(row: OdometerRecord | HoursRecord) -> bool:
    """Whether a tire event wrote `row`."""
    return row.source in TIRE_KINDS


def has_typed_note(row: OdometerRecord | HoursRecord) -> bool:
    """Whether someone typed a note on `row`. Whitespace doesn't count."""
    return bool((row.notes or "").strip())


def is_claimable(row: OdometerRecord | HoursRecord) -> bool:
    """Whether a new fill-up or visit may take `row` over on its day.

    Not with a note typed on it: the note would go to another record's reading.
    LiveLink's note only describes the device, so its rows still are.
    """
    if row.source == "livelink":
        return True
    owner = owner_of(row)
    return owner is not None and owner.kind in SINGLE_ROW_KINDS and not has_typed_note(row)

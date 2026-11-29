"""Who owns an odometer or hours row: its `source` plus that kind's FK column."""

from typing import Any

import pytest
from sqlalchemy import ColumnElement
from sqlalchemy.dialects import sqlite

from app.models import HoursRecord, OdometerRecord
from app.utils.reading_owner import (
    OWNER_COLUMN,
    SINGLE_ROW_KINDS,
    TIRE_KINDS,
    ReadingOwner,
    has_typed_note,
    is_claimable,
    is_tire_row,
    owned_by,
    owned_by_any,
    owner_of,
    stamp_owner,
)


def _sql(clause: ColumnElement[bool]) -> str:
    return str(clause.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))


def test_the_kind_sets_split_the_kinds() -> None:
    assert SINGLE_ROW_KINDS == {"fuel", "service_visit", "def"}
    assert TIRE_KINDS == {
        "tire",
        "tire_retire",
        "tire_lone_dismount",
        "tire_mount",
        "tire_dismount",
        "tire_set",
        "tire_rotation",
    }
    assert set(OWNER_COLUMN) == SINGLE_ROW_KINDS | TIRE_KINDS


def test_each_kind_maps_to_its_parents_column() -> None:
    assert OWNER_COLUMN == {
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


def test_only_a_rotation_has_no_id() -> None:
    assert ReadingOwner("tire_rotation", None).id is None
    with pytest.raises(ValueError):
        ReadingOwner("fuel", None)
    with pytest.raises(ValueError):
        ReadingOwner("tire_rotation", 3)
    with pytest.raises(ValueError):
        ReadingOwner("bogus", 3)  # pyright: ignore[reportArgumentType]  # the runtime check is the point


def test_owner_of_reads_the_kinds_column() -> None:
    row = OdometerRecord(source="tire_mount", tire_mount_period_id=7)
    assert owner_of(row) == ReadingOwner("tire_mount", 7)


def test_owner_of_hours_reads_its_columns_too() -> None:
    row = HoursRecord(source="tire_set", tire_set_id=4)
    assert owner_of(row) == ReadingOwner("tire_set", 4)


def test_a_kind_with_its_column_null_has_no_owner() -> None:
    assert owner_of(OdometerRecord(source="tire_mount")) is None
    assert owner_of(OdometerRecord(source="fuel")) is None


def test_another_kinds_column_does_not_make_an_owner() -> None:
    # The column has to be the source's own: a fuel id on a visit row owns nothing.
    assert owner_of(OdometerRecord(source="service_visit", fuel_record_id=5)) is None


def test_rotation_manual_and_livelink_rows_have_no_owner() -> None:
    assert owner_of(OdometerRecord(source="tire_rotation")) is None
    assert owner_of(OdometerRecord(source="manual")) is None
    assert owner_of(OdometerRecord(source="livelink")) is None
    assert owner_of(OdometerRecord(source="webhook")) is None


def test_def_on_hours_has_no_owner() -> None:
    assert owner_of(HoursRecord(source="def")) is None


def test_owned_by_matches_kind_and_id() -> None:
    clause = owned_by(OdometerRecord, ReadingOwner("def", 4))
    assert _sql(clause) == (
        "odometer_records.source = 'def' AND odometer_records.def_record_id = 4"
    )
    clause = owned_by(HoursRecord, ReadingOwner("tire_dismount", 9))
    assert _sql(clause) == (
        "hours_records.source = 'tire_dismount' AND hours_records.tire_mount_period_id = 9"
    )


def test_owned_by_refuses_a_rotation_and_def_on_hours() -> None:
    with pytest.raises(ValueError):
        owned_by(OdometerRecord, ReadingOwner("tire_rotation", None))
    with pytest.raises(ValueError):
        owned_by(HoursRecord, ReadingOwner("def", 1))


def test_owned_by_any_is_two_in_lists() -> None:
    clause = owned_by_any(OdometerRecord, ("tire_mount", "tire_dismount"), (3, 5, 8))
    assert _sql(clause) == (
        "odometer_records.source IN ('tire_mount', 'tire_dismount') "
        "AND odometer_records.tire_mount_period_id IN (3, 5, 8)"
    )


@pytest.mark.parametrize(
    "kinds", [("tire", "tire_mount"), ("tire_rotation",), ("def",), ()], ids=str
)
def test_owned_by_any_refuses_kinds_without_one_shared_column(kinds: tuple[Any, ...]) -> None:
    with pytest.raises(ValueError):
        owned_by_any(HoursRecord, kinds, (1,))


def test_stamp_owner_moves_a_row_to_its_new_owner() -> None:
    row = OdometerRecord(source="fuel", fuel_record_id=5)
    stamp_owner(row, ReadingOwner("service_visit", 3))
    assert row.fuel_record_id is None
    assert row.service_visit_id == 3
    assert row.source == "service_visit"
    assert owner_of(row) == ReadingOwner("service_visit", 3)


def test_stamp_owner_clears_every_other_owner_column() -> None:
    row = OdometerRecord(
        source="tire",
        fuel_record_id=1,
        service_visit_id=2,
        def_record_id=3,
        tire_id=4,
        tire_set_id=6,
    )
    stamp_owner(row, ReadingOwner("tire_mount", 5))
    assert (
        row.fuel_record_id,
        row.service_visit_id,
        row.def_record_id,
        row.tire_id,
        row.tire_mount_period_id,
        row.tire_set_id,
    ) == (None, None, None, None, 5, None)


def test_stamping_a_rotation_leaves_no_owner_column() -> None:
    row = HoursRecord(source="tire", tire_id=4)
    stamp_owner(row, ReadingOwner("tire_rotation", None))
    assert row.source == "tire_rotation"
    assert row.tire_id is None
    assert row.synced is False


def test_stamp_owner_refuses_def_on_hours() -> None:
    with pytest.raises(ValueError):
        stamp_owner(HoursRecord(), ReadingOwner("def", 1))


def test_is_tire_row_goes_by_source() -> None:
    assert is_tire_row(OdometerRecord(source="tire_rotation"))
    assert is_tire_row(HoursRecord(source="tire_mount", tire_mount_period_id=1))
    assert not is_tire_row(OdometerRecord(source="fuel", fuel_record_id=1))
    assert not is_tire_row(OdometerRecord(source="manual"))


def test_is_claimable() -> None:
    assert is_claimable(OdometerRecord(source="fuel", fuel_record_id=1))
    assert is_claimable(OdometerRecord(source="livelink"))
    assert not is_claimable(OdometerRecord(source="manual"))
    assert not is_claimable(OdometerRecord(source="tire", tire_id=1))
    # A fuel source with no fill-up behind it is just a reading now.
    assert not is_claimable(OdometerRecord(source="fuel"))
    # A typed note is the user's and would move with the claim; blank isn't a note.
    assert not is_claimable(OdometerRecord(source="fuel", fuel_record_id=1, notes="trip"))
    assert is_claimable(OdometerRecord(source="fuel", fuel_record_id=1, notes=" \n "))
    assert is_claimable(OdometerRecord(source="livelink", notes="Auto-recorded from LiveLink"))


def test_has_typed_note() -> None:
    assert has_typed_note(OdometerRecord(notes="trip"))
    assert has_typed_note(HoursRecord(notes=" x "))
    assert not has_typed_note(OdometerRecord(notes=None))
    assert not has_typed_note(OdometerRecord(notes=""))
    assert not has_typed_note(HoursRecord(notes=" \n\t "))


def test_synced_means_an_owner_column_is_set() -> None:
    assert OdometerRecord(source="fuel", fuel_record_id=1).synced is True
    assert OdometerRecord(source="def", def_record_id=1).synced is True
    assert OdometerRecord(source="tire_rotation").synced is False
    assert OdometerRecord(source="manual").synced is False
    assert HoursRecord(source="service_visit", service_visit_id=2).synced is True
    assert HoursRecord(source="tire_set", tire_set_id=2).synced is True
    assert HoursRecord(source="tire_set").synced is False

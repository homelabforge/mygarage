"""Migration 167: the owner columns get filled from the sync markers.

A row whose whole note is ``[AUTO-SYNC from <kind> #<id>]``, written by its
kind (``source``), gets that kind's column and loses the note. A row whose
owner is gone (an orphan) goes to a rowless fill-up, visit or DEF purchase with
the same day and figure, or becomes a manual reading. A marker a user typed,
and every row with nothing to say about owners, stays as it is.

The tables are hand-built as they stand after 166, with no foreign keys, so a
dangling owner id can be seeded on both dialects.
"""

import logging
import subprocess
import sys
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Engine, text

from app.routes.import_data._readings import _SYNC_SOURCES, _without_sync_marker
from tests.migrations._loader import MIGRATIONS_DIR, load_migration

pytestmark = pytest.mark.migrations

_NAME = "167_backfill_reading_owners"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

VIN = "VINAAAAAAAAAAAAA1"
OTHER_VIN = "VINBBBBBBBBBBBBB2"
DAY = "2026-03-14"
NEXT_DAY = "2026-03-15"
THIRD_DAY = "2026-03-16"
KM = "80467.20"

_ODO_COLUMNS = (
    "fuel_record_id",
    "service_visit_id",
    "def_record_id",
    "tire_id",
    "tire_mount_period_id",
    "tire_set_id",
)
_HOURS_COLUMNS = (
    "fuel_record_id",
    "service_visit_id",
    "tire_id",
    "tire_mount_period_id",
    "tire_set_id",
)
_OWNER_COLUMNS = {"odometer_records": _ODO_COLUMNS, "hours_records": _HOURS_COLUMNS}

_DDL = (
    "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "date DATE NOT NULL, odometer_km NUMERIC(10, 2))",
    "CREATE TABLE service_visits (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "date DATE NOT NULL, odometer_km NUMERIC(10, 2))",
    "CREATE TABLE def_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "date DATE NOT NULL, odometer_km NUMERIC(10, 2), origin_fuel_record_id INTEGER)",
    "CREATE TABLE tires (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL)",
    # No vin, as in prod: a period reaches its vehicle through its tire.
    "CREATE TABLE tire_mount_periods (id INTEGER PRIMARY KEY, tire_id INTEGER NOT NULL)",
    "CREATE TABLE tire_sets (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL)",
    "CREATE TABLE odometer_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "date DATE NOT NULL, odometer_km NUMERIC(10, 2) NOT NULL, notes TEXT, "
    "source VARCHAR(20), fuel_record_id INTEGER, service_visit_id INTEGER, "
    "def_record_id INTEGER, tire_id INTEGER, tire_mount_period_id INTEGER, "
    "tire_set_id INTEGER)",
    "CREATE TABLE hours_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
    "date DATE NOT NULL, engine_hours NUMERIC(10, 1) NOT NULL, notes TEXT, "
    "source VARCHAR(20), fuel_record_id INTEGER, service_visit_id INTEGER, "
    "tire_id INTEGER, tire_mount_period_id INTEGER, tire_set_id INTEGER)",
)


def _load() -> ModuleType:
    return load_migration(_NAME)


def _upgrade(engine: Engine) -> None:
    """Run it the way the runner does: on one connection, in one transaction."""
    with engine.begin() as conn:
        _load().upgrade(conn=conn)


def _tables(engine: Engine) -> None:
    with engine.begin() as conn:
        for ddl in _DDL:
            conn.execute(text(ddl))


def _run(engine: Engine, sql: str, **params: object) -> None:
    # Figures and dates go as text: sqlite3 has no Decimal adapter, and both
    # databases read the text into the column's type.
    with engine.begin() as conn:
        conn.execute(text(sql), params)


def _fuel(engine: Engine, fid: int, *, vin: str = VIN, day: str = DAY, km: str | None = KM) -> None:
    _run(
        engine,
        "INSERT INTO fuel_records (id, vin, date, odometer_km) VALUES (:i, :v, :d, :k)",
        i=fid,
        v=vin,
        d=day,
        k=km,
    )


def _visit(
    engine: Engine, vid: int, *, vin: str = VIN, day: str = DAY, km: str | None = KM
) -> None:
    _run(
        engine,
        "INSERT INTO service_visits (id, vin, date, odometer_km) VALUES (:i, :v, :d, :k)",
        i=vid,
        v=vin,
        d=day,
        k=km,
    )


def _def(
    engine: Engine,
    did: int,
    *,
    vin: str = VIN,
    day: str = DAY,
    km: str | None = KM,
    origin: int | None = None,
) -> None:
    _run(
        engine,
        "INSERT INTO def_records (id, vin, date, odometer_km, origin_fuel_record_id) "
        "VALUES (:i, :v, :d, :k, :o)",
        i=did,
        v=vin,
        d=day,
        k=km,
        o=origin,
    )


def _tire(engine: Engine, tid: int, *, vin: str = VIN) -> None:
    _run(engine, "INSERT INTO tires (id, vin) VALUES (:i, :v)", i=tid, v=vin)


def _period(engine: Engine, pid: int, tire_id: int) -> None:
    _run(engine, "INSERT INTO tire_mount_periods (id, tire_id) VALUES (:i, :t)", i=pid, t=tire_id)


def _set(engine: Engine, sid: int, *, vin: str = VIN) -> None:
    _run(engine, "INSERT INTO tire_sets (id, vin) VALUES (:i, :v)", i=sid, v=vin)


def _odo(
    engine: Engine,
    rid: int,
    *,
    notes: str | None,
    source: str | None,
    vin: str = VIN,
    day: str = DAY,
    km: str = KM,
    **owners: int,
) -> None:
    columns = ", ".join(owners)
    values = ", ".join(f":{c}" for c in owners)
    _run(
        engine,
        f"INSERT INTO odometer_records (id, vin, date, odometer_km, notes, source"
        f"{', ' + columns if owners else ''}) VALUES (:i, :v, :d, :k, :n, :s"
        f"{', ' + values if owners else ''})",
        i=rid,
        v=vin,
        d=day,
        k=km,
        n=notes,
        s=source,
        **owners,
    )


def _hours(
    engine: Engine,
    rid: int,
    *,
    notes: str | None,
    source: str,
    vin: str = VIN,
    day: str = DAY,
    **owners: int,
) -> None:
    columns = ", ".join(owners)
    values = ", ".join(f":{c}" for c in owners)
    _run(
        engine,
        f"INSERT INTO hours_records (id, vin, date, engine_hours, notes, source"
        f"{', ' + columns if owners else ''}) VALUES (:i, :v, :d, '1200.5', :n, :s"
        f"{', ' + values if owners else ''})",
        i=rid,
        v=vin,
        d=day,
        n=notes,
        s=source,
        **owners,
    )


def _row(engine: Engine, table: str, rid: int) -> dict[str, Any]:
    """The row's source, notes and every owner column."""
    columns = _OWNER_COLUMNS[table]
    with engine.connect() as conn:
        row = (
            conn.execute(
                text(f"SELECT source, notes, {', '.join(columns)} FROM {table} WHERE id = :i"),
                {"i": rid},
            )
            .mappings()
            .one()
        )
    return dict(row)


def _expect(
    source: str | None, notes: str | None, table: str = "odometer_records", **owners: int
) -> dict[str, Any]:
    """A row as `_row` reads it: these owners, every other column NULL."""
    return {"source": source, "notes": notes} | {c: owners.get(c) for c in _OWNER_COLUMNS[table]}


def _snapshot(engine: Engine) -> dict[str, list[tuple[Any, ...]]]:
    with engine.connect() as conn:
        return {
            table: [tuple(r) for r in conn.execute(text(f"SELECT * FROM {table} ORDER BY id"))]
            for table in _OWNER_COLUMNS
        }


def test_the_migration_is_fatal() -> None:
    assert _load().FATAL is True


# --- a marker its own kind wrote links its owner ------------------------------


@_BOTH
def test_a_fuel_marker_links_its_fill_up(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="fuel")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)


#: (marker kind, the row's source, the kind it links as, the column)
_ODO_LINKS = [
    ("fuel", "manual", "fuel", "fuel_record_id"),
    ("service_visit", "service_visit", "service_visit", "service_visit_id"),
    ("service_visit", "service", "service_visit", "service_visit_id"),
    ("service_visit", "manual", "service_visit", "service_visit_id"),
    ("service", "manual", "service_visit", "service_visit_id"),
    ("service", "service", "service_visit", "service_visit_id"),
    ("def", "def", "def", "def_record_id"),
    ("tire", "tire", "tire", "tire_id"),
    ("tire_retire", "tire_retire", "tire_retire", "tire_id"),
    ("tire_lone_dismount", "tire_lone_dismount", "tire_lone_dismount", "tire_id"),
    ("tire_mount", "tire_mount", "tire_mount", "tire_mount_period_id"),
    ("tire_dismount", "tire_dismount", "tire_dismount", "tire_mount_period_id"),
    ("tire_set", "tire_set", "tire_set", "tire_set_id"),
]


def _owner_for(engine: Engine, column: str, oid: int, *, vin: str = VIN) -> None:
    """Make owner `oid` behind `column`, on `vin`."""
    if column == "fuel_record_id":
        _fuel(engine, oid, vin=vin)
    elif column == "service_visit_id":
        _visit(engine, oid, vin=vin)
    elif column == "def_record_id":
        _def(engine, oid, vin=vin)
    elif column == "tire_id":
        _tire(engine, oid, vin=vin)
    elif column == "tire_mount_period_id":
        _tire(engine, 900 + oid, vin=vin)
        _period(engine, oid, 900 + oid)
    else:
        _set(engine, oid, vin=vin)


@_BOTH
@pytest.mark.parametrize(("kind", "source", "linked", "column"), _ODO_LINKS)
def test_a_marker_links_its_owner(
    engine_for_migration, kind: str, source: str, linked: str, column: str
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _owner_for(engine, column, 7)
    _odo(engine, 1, notes=f"[AUTO-SYNC from {kind} #7]", source=source)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect(linked, None) | {column: 7}


_HOURS_LINKS = [
    ("tire", "tire_id"),
    ("tire_retire", "tire_id"),
    ("tire_lone_dismount", "tire_id"),
    ("tire_mount", "tire_mount_period_id"),
    ("tire_dismount", "tire_mount_period_id"),
    ("tire_set", "tire_set_id"),
]


@_BOTH
@pytest.mark.parametrize(("kind", "column"), _HOURS_LINKS)
def test_a_tire_marker_on_an_hours_row_links_its_owner(
    engine_for_migration, kind: str, column: str
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _owner_for(engine, column, 7)
    _hours(engine, 1, notes=f"[AUTO-SYNC from {kind} #7]", source=kind)
    _upgrade(engine)
    assert _row(engine, "hours_records", 1) == _expect(kind, None, "hours_records") | {column: 7}


@_BOTH
def test_a_fill_up_or_visit_marker_on_an_hours_row_keeps_its_column(engine_for_migration) -> None:
    # Hours sync already set these columns; only the note goes.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 7)
    _visit(engine, 8)
    _hours(engine, 1, notes="[AUTO-SYNC from fuel #7]", source="fuel", fuel_record_id=7)
    _hours(
        engine,
        2,
        notes="[AUTO-SYNC from service_visit #8]",
        source="service_visit",
        service_visit_id=8,
    )
    _upgrade(engine)
    assert _row(engine, "hours_records", 1) == _expect(
        "fuel", None, "hours_records", fuel_record_id=7
    )
    assert _row(engine, "hours_records", 2) == _expect(
        "service_visit", None, "hours_records", service_visit_id=8
    )


@_BOTH
def test_an_hours_marker_needs_its_own_source(engine_for_migration) -> None:
    # Hours rows never took the legacy manual source, so manual means typed.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 7)
    _hours(engine, 1, notes="[AUTO-SYNC from fuel #7]", source="manual")
    _upgrade(engine)
    assert _row(engine, "hours_records", 1) == _expect(
        "manual", "[AUTO-SYNC from fuel #7]", "hours_records"
    )


@_BOTH
def test_a_period_owner_is_found_through_its_tire(engine_for_migration) -> None:
    # Period 7 belongs to another vehicle's tire, so it's no owner here.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _tire(engine, 3, vin=OTHER_VIN)
    _period(engine, 7, 3)
    _odo(engine, 1, notes="[AUTO-SYNC from tire_mount #7]", source="tire_mount")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)


@_BOTH
def test_an_owner_column_already_set_to_another_live_record_wins(
    engine_for_migration, caplog
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _fuel(engine, 6)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="fuel", fuel_record_id=6)
    # A manual row's column wins too, and says so.
    _fuel(engine, 7)
    _fuel(engine, 8)
    _odo(engine, 2, notes="[AUTO-SYNC from fuel #7]", source="manual", fuel_record_id=8)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=6)
    assert "odometer_records #1 keeps fuel_record_id 6 over its marker's 5" in caplog.text
    assert _row(engine, "odometer_records", 2) == _expect("fuel", None, fuel_record_id=8)
    assert "odometer_records #2 keeps fuel_record_id 8 over its marker's 7" in caplog.text


@_BOTH
def test_a_manual_rows_column_only_says_it_kept_over_a_different_marker(
    engine_for_migration, caplog
) -> None:
    # Pin: both rows link either way. Only a marker naming another owner of the
    # same column gets the "keeps" line.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _fuel(engine, 6)
    _def(engine, 9)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="manual", fuel_record_id=5)
    _odo(engine, 2, notes="[AUTO-SYNC from def #9]", source="manual", fuel_record_id=6)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("fuel", None, fuel_record_id=6)
    assert "keeps" not in caplog.text


@_BOTH
def test_a_dangling_owner_column_yields_to_the_markers_owner(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _fuel(engine, 6, vin=OTHER_VIN)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="fuel", fuel_record_id=6)
    _odo(engine, 2, notes="[AUTO-SYNC from fuel #5]", source="fuel", fuel_record_id=99)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("fuel", None, fuel_record_id=5)


@_BOTH
def test_a_manual_rows_marker_links_only_on_its_records_date(engine_for_migration, caplog) -> None:
    # Old synced rows sat on their record's day, so a marker on another day was typed.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5, day=NEXT_DAY)
    _visit(engine, 6, day=NEXT_DAY)
    _fuel(engine, 7)
    _fuel(engine, 8, day=NEXT_DAY)
    _fuel(engine, 9, day=NEXT_DAY)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="manual")
    _odo(engine, 2, notes="[AUTO-SYNC from service #6]", source=None)
    _odo(engine, 3, notes="[AUTO-SYNC from fuel #7]", source="manual")
    # Its kind wrote it, so the date doesn't matter.
    _odo(engine, 4, notes="[AUTO-SYNC from fuel #8]", source="fuel")
    # Its own column backs the marker, so the date doesn't matter either.
    _odo(engine, 5, notes="[AUTO-SYNC from fuel #9]", source="manual", fuel_record_id=9)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "[AUTO-SYNC from fuel #5]")
    assert _row(engine, "odometer_records", 2) == _expect(None, "[AUTO-SYNC from service #6]")
    assert _row(engine, "odometer_records", 3) == _expect("fuel", None, fuel_record_id=7)
    assert _row(engine, "odometer_records", 4) == _expect("fuel", None, fuel_record_id=8)
    assert _row(engine, "odometer_records", 5) == _expect("fuel", None, fuel_record_id=9)
    assert "hand-typed markers left alone 2;" in caplog.text
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_a_manual_row_with_one_live_owner_column_links_to_it(engine_for_migration) -> None:
    # The old app found these by the column alone, whatever the source said.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3)
    _visit(engine, 4)
    _fuel(engine, 6, day=NEXT_DAY)
    _fuel(engine, 7)
    _odo(engine, 1, notes="topped off", source="manual", fuel_record_id=3)
    _odo(engine, 2, notes=None, source=None, service_visit_id=4)
    # The column is the proof here, not a note, so the day isn't checked.
    _odo(engine, 3, notes=None, source="manual", fuel_record_id=6)
    _odo(engine, 4, notes="receipt [AUTO-SYNC from fuel #7]", source="manual", fuel_record_id=7)
    _hours(engine, 1, notes="checked", source="manual", fuel_record_id=3)
    # Two live owners: no way to tell which, so it stays as it is.
    _hours(engine, 2, notes=None, source="manual", fuel_record_id=3, service_visit_id=4)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", "topped off", fuel_record_id=3)
    assert _row(engine, "odometer_records", 2) == _expect("service_visit", None, service_visit_id=4)
    assert _row(engine, "odometer_records", 3) == _expect("fuel", None, fuel_record_id=6)
    assert _row(engine, "odometer_records", 4) == _expect("fuel", "receipt", fuel_record_id=7)
    assert _row(engine, "hours_records", 1) == _expect(
        "fuel", "checked", "hours_records", fuel_record_id=3
    )
    assert _row(engine, "hours_records", 2) == _expect(
        "manual", None, "hours_records", fuel_record_id=3, service_visit_id=4
    )
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_a_linked_rows_note_loses_its_marker_text(engine_for_migration, caplog) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _tire(engine, 4)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5] top off", source="fuel", fuel_record_id=5)
    _odo(engine, 2, notes="[AUTO-SYNC from tire #4", source="tire", day=NEXT_DAY, tire_id=4)
    _hours(engine, 1, notes="Checked [AUTO-SYNC from fuel #5]", source="fuel", fuel_record_id=5)
    # Nothing owns these, so what's typed stays as typed.
    _odo(engine, 3, notes="x [AUTO-SYNC from def #9] y", source="manual", day=THIRD_DAY)
    _odo(engine, 4, notes="[AUTO-SYNC from fuel #5] z", source="livelink", day=THIRD_DAY)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", "top off", fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("tire", None, tire_id=4)
    assert _row(engine, "hours_records", 1) == _expect(
        "fuel", "Checked", "hours_records", fuel_record_id=5
    )
    assert _row(engine, "odometer_records", 3) == _expect("manual", "x [AUTO-SYNC from def #9] y")
    assert _row(engine, "odometer_records", 4) == _expect("livelink", "[AUTO-SYNC from fuel #5] z")
    assert "167: odometer_records: marker text cut from 2 synced notes [1, 2]" in caplog.text
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


#: (source, table, owner column, owner id) for a row a sync wrote. A live owner
#: is made for id 7, and 99 names nothing. One case per source the import cuts,
#: plus the owner-less shapes, which the cut used to skip.
_SYNC_CUTS = [
    pytest.param("fuel", "odometer_records", "fuel_record_id", 7, id="fuel"),
    pytest.param("service_visit", "odometer_records", "service_visit_id", 7, id="service_visit"),
    pytest.param("service", "odometer_records", "service_visit_id", 7, id="service"),
    pytest.param("def", "odometer_records", "def_record_id", 7, id="def"),
    pytest.param("tire", "odometer_records", "tire_id", 7, id="tire"),
    pytest.param("tire_retire", "odometer_records", "tire_id", 7, id="tire_retire"),
    pytest.param("tire_lone_dismount", "odometer_records", "tire_id", 7, id="tire_lone_dismount"),
    pytest.param("tire_mount", "odometer_records", "tire_mount_period_id", 7, id="tire_mount"),
    pytest.param(
        "tire_dismount", "odometer_records", "tire_mount_period_id", 7, id="tire_dismount"
    ),
    pytest.param("tire_set", "odometer_records", "tire_set_id", 7, id="tire_set"),
    pytest.param("tire_set", "odometer_records", None, None, id="tire_set-no-set"),
    pytest.param("tire_set", "odometer_records", "tire_set_id", 99, id="tire_set-dead-set"),
    pytest.param("tire_rotation", "odometer_records", None, None, id="tire_rotation"),
    pytest.param("tire_rotation", "hours_records", None, None, id="tire_rotation-hours"),
    pytest.param("tire_set", "hours_records", None, None, id="tire_set-hours-no-set"),
    pytest.param("def", "hours_records", None, None, id="def-hours"),
]


def test_the_cut_cases_cover_every_sync_source() -> None:
    assert {case.values[0] for case in _SYNC_CUTS} == _SYNC_SOURCES


@_BOTH
@pytest.mark.parametrize(("source", "table", "column", "owner_id"), _SYNC_CUTS)
def test_a_synced_rows_note_is_cut_the_way_an_import_cuts_it(
    engine_for_migration,
    caplog,
    source: str,
    table: str,
    column: str | None,
    owner_id: int | None,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    note = f"oil [AUTO-SYNC from {source} #7] filter"
    if table == "odometer_records":
        _odo(engine, 1, notes=note, source=source)
    else:
        _hours(engine, 1, notes=note, source=source)
    kept: dict[str, int] = {}
    if column is not None and owner_id is not None:
        _run(engine, f"UPDATE {table} SET {column} = :o WHERE id = 1", o=owner_id)
        if owner_id == 7:
            _owner_for(engine, column, 7)
            kept[column] = 7
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    # A dead set goes, the way a set delete leaves it; every other column stays.
    assert _row(engine, table, 1) == _expect(source, "oil filter", table, **kept)
    assert _without_sync_marker(note, source=source) == "oil filter"
    if owner_id != 99:
        assert f"167: {table}: marker text cut from 1 synced notes [1]" in caplog.text
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


# --- markers that link nothing -------------------------------------------------


@_BOTH
def test_a_rotation_row_loses_only_its_marker(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="[AUTO-SYNC from tire_rotation #3]", source="tire_rotation")
    _hours(engine, 1, notes="[AUTO-SYNC from tire_rotation #3]", source="tire_rotation")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("tire_rotation", None)
    assert _row(engine, "hours_records", 1) == _expect("tire_rotation", None, "hours_records")


@_BOTH
def test_a_hand_typed_def_marker_on_a_manual_row_is_left_alone(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _def(engine, 9)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="manual")
    _odo(engine, 2, notes="[AUTO-SYNC from tire #9]", source="livelink")
    _tire(engine, 9)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "[AUTO-SYNC from def #9]")
    assert _row(engine, "odometer_records", 2) == _expect("livelink", "[AUTO-SYNC from tire #9]")


@_BOTH
def test_a_gone_sets_fit_row_keeps_its_source(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 4)  # same day and figure: a set row is never an orphan to place
    _odo(engine, 1, notes="[AUTO-SYNC from tire_set #4]", source="tire_set")
    _hours(engine, 1, notes="[AUTO-SYNC from tire_set #4]", source="tire_set")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("tire_set", None)
    assert _row(engine, "hours_records", 1) == _expect("tire_set", None, "hours_records")


@_BOTH
def test_a_marker_on_another_vins_record_is_an_orphan(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _visit(engine, 5, vin=OTHER_VIN)
    _odo(engine, 1, notes="[AUTO-SYNC from service_visit #5]", source="service_visit")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)


@_BOTH
def test_a_legacy_service_marker_whose_visit_is_gone_is_cleared(engine_for_migration) -> None:
    # Prod has two of these.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="[AUTO-SYNC from service #12]", source="service")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)


@_BOTH
def test_a_def_marker_on_an_hours_row_links_nothing(engine_for_migration) -> None:
    # Hours have no DEF column. A def row still loses its marker, as an import cuts it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _def(engine, 9)
    _hours(engine, 1, notes="[AUTO-SYNC from def #9]", source="def")
    _hours(engine, 2, notes="[AUTO-SYNC from def #9]", source="manual")
    _upgrade(engine)
    assert _row(engine, "hours_records", 1) == _expect("def", None, "hours_records")
    assert _row(engine, "hours_records", 2) == _expect(
        "manual", "[AUTO-SYNC from def #9]", "hours_records"
    )


@_BOTH
def test_a_claimed_rows_marker_yields_to_its_owner_column(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3)
    _def(engine, 9)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="fuel", fuel_record_id=3)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=3)


@_BOTH
def test_a_claimed_row_whose_column_fails_is_an_orphan(engine_for_migration) -> None:
    # Row 1's column names another vin's fill-up, row 2's source isn't fuel.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3, vin=OTHER_VIN)
    _fuel(engine, 4, day=NEXT_DAY)
    _def(engine, 9, day=NEXT_DAY)  # the marker's own owner doesn't rescue it
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="def", fuel_record_id=3)
    _odo(engine, 2, notes="[AUTO-SYNC from def #9]", source="def", fuel_record_id=4)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)
    assert _row(engine, "odometer_records", 2) == _expect("manual", None)


@_BOTH
def test_a_fill_up_row_with_a_dead_column_and_a_def_marker_is_an_orphan(
    engine_for_migration,
) -> None:
    # Its source says a fill-up wrote it, so a typed-looking marker doesn't save it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _def(engine, 9, day=NEXT_DAY)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="fuel", fuel_record_id=99)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)


@_BOTH
def test_a_marker_on_a_manual_row_with_a_live_column_links_to_the_column(
    engine_for_migration, caplog
) -> None:
    # The column beats the note on these. Fill-up 3 is rowless on the same day and
    # figure, so an orphan would land on it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3)
    _fuel(engine, 5, day=NEXT_DAY)
    _fuel(engine, 6, day=NEXT_DAY)
    _fuel(engine, 7, day=NEXT_DAY)
    _visit(engine, 4)
    _def(engine, 9)
    _tire(engine, 4)
    _set(engine, 2)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="manual", fuel_record_id=5)
    _odo(engine, 2, notes="[AUTO-SYNC from tire #4]", source=None, fuel_record_id=6)
    # A visit marker with a fill-up's column used to make it an orphan.
    _odo(engine, 3, notes="[AUTO-SYNC from service_visit #4]", source="manual", fuel_record_id=7)
    # A fill-up marker with a visit's column was an orphan too, and on a figure
    # nothing else has it would have lost the column.
    _odo(
        engine,
        4,
        notes="[AUTO-SYNC from fuel #5]",
        source="manual",
        km="80000.00",
        service_visit_id=4,
    )
    _odo(engine, 5, notes="[AUTO-SYNC from tire_set #2]", source="manual", tire_set_id=2)
    # Pin: held before this change too. A tire column names three kinds, so it
    # can't say which: still typed. Linking by any tire kind fails it.
    _odo(engine, 6, notes="[AUTO-SYNC from def #9]", source="manual", tire_id=4)
    # Hours need the kind as source for their own marker, but the column wins here.
    _hours(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="manual", fuel_record_id=5)
    _hours(engine, 2, notes="[AUTO-SYNC from tire #4]", source="manual", service_visit_id=4)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("fuel", None, fuel_record_id=6)
    assert _row(engine, "odometer_records", 3) == _expect("fuel", None, fuel_record_id=7)
    assert _row(engine, "odometer_records", 4) == _expect("service_visit", None, service_visit_id=4)
    assert _row(engine, "odometer_records", 5) == _expect("tire_set", None, tire_set_id=2)
    assert _row(engine, "odometer_records", 6) == _expect(
        "manual", "[AUTO-SYNC from def #9]", tire_id=4
    )
    assert _row(engine, "hours_records", 1) == _expect(
        "fuel", None, "hours_records", fuel_record_id=5
    )
    assert _row(engine, "hours_records", 2) == _expect(
        "service_visit", None, "hours_records", service_visit_id=4
    )
    assert (
        "167: odometer_records: linked fuel 3, service_visit 1, tire_set 1; unowned none; "
        "reassigned 0 []; cleared 0 []; hand-typed markers left alone 1;"
    ) in caplog.text
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_a_manual_rows_one_live_column_wins_over_dead_ones(engine_for_migration) -> None:
    # Dead columns name nothing here, so they don't count against the live one. The
    # figure matches no record, so an orphan would end with no owner at all.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _fuel(engine, 6, day=NEXT_DAY)
    _fuel(engine, 7, day=NEXT_DAY)
    _visit(engine, 4)
    _visit(engine, 8, day=NEXT_DAY)
    far = "80000.00"
    _odo(
        engine,
        1,
        notes="[AUTO-SYNC from fuel #5]",
        source="manual",
        km=far,
        fuel_record_id=5,
        service_visit_id=99,
    )
    _odo(
        engine,
        2,
        notes="receipt [AUTO-SYNC from fuel #6]",
        source="manual",
        km=far,
        fuel_record_id=6,
        tire_id=99,
    )
    _odo(engine, 3, notes="topped off", source=None, km=far, service_visit_id=4, def_record_id=99)
    # Two live columns: no way to tell which, so it stays as it is.
    _odo(
        engine,
        4,
        notes="[AUTO-SYNC from def #9]",
        source="manual",
        km=far,
        fuel_record_id=7,
        service_visit_id=8,
    )
    _hours(
        engine,
        1,
        notes="[AUTO-SYNC from fuel #5]",
        source="manual",
        fuel_record_id=5,
        service_visit_id=99,
    )
    _hours(
        engine,
        2,
        notes="checked [AUTO-SYNC from fuel #6]",
        source="manual",
        fuel_record_id=6,
        tire_id=99,
    )
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("fuel", "receipt", fuel_record_id=6)
    assert _row(engine, "odometer_records", 3) == _expect(
        "service_visit", "topped off", service_visit_id=4
    )
    assert _row(engine, "odometer_records", 4) == _expect(
        "manual", "[AUTO-SYNC from def #9]", fuel_record_id=7, service_visit_id=8
    )
    assert _row(engine, "hours_records", 1) == _expect(
        "fuel", None, "hours_records", fuel_record_id=5
    )
    assert _row(engine, "hours_records", 2) == _expect(
        "fuel", "checked", "hours_records", fuel_record_id=6
    )
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_a_hand_typed_marker_row_drops_a_dead_owner_column(engine_for_migration, caplog) -> None:
    # Source and note stay as typed; only a column naming nothing on this vin goes.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3, vin=OTHER_VIN)
    _fuel(engine, 5, day=NEXT_DAY)
    typed = "[AUTO-SYNC from def #9]"
    _odo(engine, 1, notes=typed, source="manual", fuel_record_id=99)
    _odo(engine, 2, notes=typed, source="manual", fuel_record_id=3)
    _odo(engine, 3, notes=typed, source="manual", fuel_record_id=5)
    _odo(engine, 4, notes=typed, source="manual", def_record_id=99)
    # Once its dead column goes it has one live one, so it links now, not on a rerun.
    _fuel(engine, 6, day=NEXT_DAY)
    _odo(engine, 5, notes=typed, source="manual", fuel_record_id=6, service_visit_id=99)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert "167: odometer_records #1 keeps its typed note, cleared fuel_record_id 99" in caplog.text
    assert "167: odometer_records #2 keeps its typed note, cleared fuel_record_id 3" in caplog.text
    assert "167: odometer_records #4 keeps its typed note, cleared def_record_id 99" in caplog.text
    # Pin: held before its fix too; logging every typed row, pruned or not, fails it.
    assert "#3 keeps its typed note" not in caplog.text
    assert _row(engine, "odometer_records", 1) == _expect("manual", typed)
    assert _row(engine, "odometer_records", 2) == _expect("manual", typed)
    # A live column on a manual row owns it, whatever the note says.
    assert _row(engine, "odometer_records", 3) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 4) == _expect("manual", typed)
    assert _row(engine, "odometer_records", 5) == _expect("fuel", None, fuel_record_id=6)
    first = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_a_dead_column_on_a_typed_row_doesnt_hold_its_fill_up(engine_for_migration) -> None:
    # Row 1 names the other vin's fill-up 3; once that column goes, the fill-up is
    # rowless, so the other vin's orphan on its day and figure lands on it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3, vin=OTHER_VIN)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="manual", fuel_record_id=3)
    _odo(engine, 2, notes="[AUTO-SYNC from def #8]", source="def", vin=OTHER_VIN)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "[AUTO-SYNC from def #9]")
    assert _row(engine, "odometer_records", 2) == _expect("fuel", None, fuel_record_id=3)


@_BOTH
def test_a_pruned_column_doesnt_count_toward_a_duplicate_owner(
    engine_for_migration, caplog
) -> None:
    # Fill-up 3 has its own row; the typed row on the other vin only named it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3, vin=OTHER_VIN)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #3]", source="fuel", vin=OTHER_VIN)
    _odo(engine, 2, notes="[AUTO-SYNC from def #9]", source="manual", fuel_record_id=3)
    caplog.set_level(logging.WARNING)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=3)
    assert _row(engine, "odometer_records", 2) == _expect("manual", "[AUTO-SYNC from def #9]")
    assert "owns" not in caplog.text


@_BOTH
def test_a_null_source_reads_as_manual(engine_for_migration) -> None:
    # Installs that skipped 035's default: fuel and service markers still link.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _visit(engine, 6)
    _def(engine, 7)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source=None)
    _odo(engine, 2, notes="[AUTO-SYNC from service #6]", source=None)
    _odo(engine, 3, notes="[AUTO-SYNC from def #7]", source=None)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=5)
    assert _row(engine, "odometer_records", 2) == _expect("service_visit", None, service_visit_id=6)
    assert _row(engine, "odometer_records", 3) == _expect(None, "[AUTO-SYNC from def #7]")


@_BOTH
def test_an_owner_with_a_linked_and_an_untouched_row_is_logged(
    engine_for_migration, caplog
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="fuel", fuel_record_id=5)
    _odo(engine, 2, notes="topped off", source="fuel", fuel_record_id=5)
    caplog.set_level(logging.WARNING)
    _upgrade(engine)
    assert "167: odometer_records fuel_record_id 5 owns 2 rows" in caplog.text


@_BOTH
def test_unknown_kinds_livelink_webhook_and_manual_rows_are_left_alone(
    engine_for_migration,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 5)
    _odo(engine, 1, notes="[AUTO-SYNC from bogus #5]", source="manual")
    _odo(engine, 2, notes=None, source="livelink")
    _odo(engine, 3, notes="from the dash", source="webhook")
    _odo(engine, 4, notes="before the trip", source="manual")
    _odo(engine, 5, notes="[AUTO-SYNC from fuel #5", source="livelink")
    _hours(engine, 1, notes="[AUTO-SYNC from bogus #5]", source="manual")
    _hours(engine, 2, notes=None, source="manual")
    before = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == before


# --- orphans without a marker ---------------------------------------------------


@_BOTH
def test_a_note_edited_orphan_keeps_its_note(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="new tires at Bob's", source="service_visit")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "new tires at Bob's")


@_BOTH
def test_a_legacy_service_row_without_a_marker_is_an_orphan(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _visit(engine, 8)
    _odo(engine, 1, notes=None, source="service")
    _hours(engine, 1, notes=None, source="tire")
    _upgrade(engine)
    # The visit owns no row, so it takes this one back.
    assert _row(engine, "odometer_records", 1) == _expect("service_visit", None, service_visit_id=8)
    assert _row(engine, "hours_records", 1) == _expect("manual", None, "hours_records")


@_BOTH
def test_a_note_edited_set_row_is_left_alone(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 4)
    _odo(engine, 1, notes="winter set on", source="tire_set")
    _odo(engine, 2, notes=None, source="tire_set")
    _hours(engine, 1, notes=None, source="tire_set")
    before = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == before


@_BOTH
def test_a_stale_fk_to_another_vins_record_is_an_orphan(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3, vin=OTHER_VIN)
    _tire(engine, 4)
    _odo(engine, 1, notes="topped off", source="fuel", fuel_record_id=3)
    # Its own kind's column is empty, so a live column of another kind doesn't save it.
    _odo(engine, 2, notes=None, source="fuel", day=NEXT_DAY, tire_id=4)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "topped off")
    assert _row(engine, "odometer_records", 2) == _expect("manual", None)


@_BOTH
def test_a_dangling_owner_column_is_an_orphan(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes=None, source="tire", tire_id=44)
    _hours(engine, 1, notes=None, source="fuel", fuel_record_id=44)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)
    assert _row(engine, "hours_records", 1) == _expect("manual", None, "hours_records")


@_BOTH
def test_a_dangling_set_column_keeps_the_sets_source(engine_for_migration) -> None:
    # The same thing a set delete does to it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="winter set on", source="tire_set", tire_set_id=44)
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("tire_set", "winter set on")


@_BOTH
def test_a_live_owner_column_without_a_marker_is_left_alone(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 3)
    _odo(engine, 1, notes="topped off", source="fuel", fuel_record_id=3)
    _hours(engine, 1, notes=None, source="fuel", fuel_record_id=3)
    before = _snapshot(engine)
    _upgrade(engine)
    assert _snapshot(engine) == before


# --- orphans: reassigned or cleared ---------------------------------------------


@_BOTH
def test_a_def_orphan_on_a_fill_up_day_goes_to_the_rowless_fill_up(engine_for_migration) -> None:
    # The DEF row claimed the fill-up's reading, then its DEF record went.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 2)
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="def")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=2)


@_BOTH
def test_an_orphan_never_goes_to_a_source_that_has_a_row(engine_for_migration) -> None:
    # One pass in id order would hand visit 5 row 10 before its own row 12 linked.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _visit(engine, 5)
    _odo(engine, 10, notes="[AUTO-SYNC from def #9]", source="def")
    _odo(engine, 12, notes="[AUTO-SYNC from service_visit #5]", source="service_visit")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 12) == _expect(
        "service_visit", None, service_visit_id=5
    )
    assert _row(engine, "odometer_records", 10) == _expect("manual", None)


@_BOTH
def test_two_orphans_never_share_one_rowless_fill_up(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 2)
    _odo(engine, 7, notes="[AUTO-SYNC from def #9]", source="def")
    _odo(engine, 4, notes="[AUTO-SYNC from def #8]", source="def")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 4) == _expect("fuel", None, fuel_record_id=2)
    assert _row(engine, "odometer_records", 7) == _expect("manual", None)


@_BOTH
def test_a_fill_up_beats_a_visit_and_a_visit_beats_a_def_purchase(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _def(engine, 1)
    _visit(engine, 2)
    _visit(engine, 3)
    _fuel(engine, 4)
    for rid in (1, 2, 3, 4):
        _odo(engine, rid, notes=f"[AUTO-SYNC from fuel #{90 + rid}]", source="fuel")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("fuel", None, fuel_record_id=4)
    assert _row(engine, "odometer_records", 2) == _expect("service_visit", None, service_visit_id=2)
    assert _row(engine, "odometer_records", 3) == _expect("service_visit", None, service_visit_id=3)
    assert _row(engine, "odometer_records", 4) == _expect("def", None, def_record_id=1)


@_BOTH
def test_an_orphan_needs_the_same_day_figure_and_vin(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 1, day=NEXT_DAY)
    _fuel(engine, 2, km="80467.30")
    _fuel(engine, 3, vin=OTHER_VIN)
    _fuel(engine, 4, km=None)
    _def(engine, 5, origin=2)  # a fill-up's own DEF record is no candidate
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="def")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)


@_BOTH
def test_a_reassigned_orphan_keeps_its_note(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _def(engine, 6)
    _odo(engine, 1, notes="jug from the truck stop", source="def")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect(
        "def", "jug from the truck stop", def_record_id=6
    )


@_BOTH
def test_an_hours_orphan_is_cleared_not_reassigned(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _fuel(engine, 2)
    _hours(engine, 1, notes="[AUTO-SYNC from fuel #9]", source="fuel")
    _upgrade(engine)
    assert _row(engine, "hours_records", 1) == _expect("manual", None, "hours_records")


@_BOTH
def test_an_orphan_with_nothing_to_go_to_becomes_a_manual_reading(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #5]", source="fuel")
    _odo(engine, 2, notes="[AUTO-SYNC from tire #5]", source="tire")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)
    assert _row(engine, "odometer_records", 2) == _expect("manual", None)


@_BOTH
def test_a_partial_marker_on_a_cleared_row_is_stripped(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _odo(engine, 1, notes="oil change [AUTO-SYNC from service_visit #4", source="service_visit")
    _odo(engine, 2, notes="[AUTO-SYNC from fuel #3] top off", source="fuel")
    _odo(engine, 3, notes="oil [AUTO-SYNC from fuel #3] filter", source="fuel")
    _odo(engine, 4, notes="receipt[AUTO-SYNC from fuel #3]\n  kept  as typed", source="fuel")
    _odo(engine, 5, notes="a\n[AUTO-SYNC from fuel #3]\nb", source="fuel")
    _odo(engine, 6, notes="oil [AUTO-SYNC from fuel #3]\n\nSecond para", source="fuel")
    _odo(engine, 7, notes="oil [AUTO-SYNC from fuel #3] \nnext  line", source="fuel")
    _odo(engine, 8, notes="oil change [AUTO-SYNC from fuel #3\nSecond line", source="fuel")
    _odo(engine, 9, notes="[AUTO-SYNC from fuel #3\nkeep me", source="fuel")
    _odo(engine, 10, notes="a\n\n[AUTO-SYNC from fuel #3]\n\nb", source="fuel")
    _odo(engine, 11, notes="a\r[AUTO-SYNC from fuel #3]\rb", source="fuel")
    _odo(engine, 12, notes="a\n\n[AUTO-SYNC from fuel #3]\nb", source="fuel")
    _odo(engine, 13, notes="oil[AUTO-SYNC from fuel #3]filter", source="fuel")
    m = "[AUTO-SYNC from fuel #3]"
    _odo(engine, 14, notes=f"a\n\n{m}\n{m}\n\nb", source="fuel")
    _odo(engine, 15, notes=f"a\n{m} {m}\nb", source="fuel")
    _odo(engine, 16, notes=f"foo{m}{m}bar", source="fuel")
    _odo(engine, 17, notes=f"x {m}\n\n{m} y", source="fuel")
    _odo(engine, 18, notes=f"日本{m}語", source="fuel")
    _odo(engine, 19, notes=f"ไทย{m}word", source="fuel")
    _odo(engine, 20, notes=f"x{m}\n\n{m} y", source="fuel")
    _odo(engine, 21, notes="oil [AUTO-SYNC from fuel #3 [kept]", source="fuel")
    _odo(engine, 22, notes=f"[AUTO-SYNC{m} from", source="fuel")
    _odo(engine, 23, notes=f"keep [AUTO-SYNC{m} from fuel #4]", source="fuel")
    _odo(engine, 24, notes=f"한국{m}어", source="fuel")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", "oil change")
    assert _row(engine, "odometer_records", 2) == _expect("manual", "top off")
    # Only the gap the cut leaves closes; the user's own spacing stays.
    assert _row(engine, "odometer_records", 3) == _expect("manual", "oil filter")
    assert _row(engine, "odometer_records", 4) == _expect("manual", "receipt\n  kept  as typed")
    assert _row(engine, "odometer_records", 5) == _expect("manual", "a\nb")
    # A line break after the marker stays put.
    assert _row(engine, "odometer_records", 6) == _expect("manual", "oil\n\nSecond para")
    assert _row(engine, "odometer_records", 7) == _expect("manual", "oil\nnext  line")
    # An unclosed marker ends at its line.
    assert _row(engine, "odometer_records", 8) == _expect("manual", "oil change\nSecond line")
    assert _row(engine, "odometer_records", 9) == _expect("manual", "keep me")
    # A marker on its own line leaves the break run around it as it was.
    assert _row(engine, "odometer_records", 10) == _expect("manual", "a\n\nb")
    assert _row(engine, "odometer_records", 11) == _expect("manual", "a\rb")
    # Pin: held before its fix too; a cut that keeps an own-line marker's whole
    # leading break run fails it.
    assert _row(engine, "odometer_records", 12) == _expect("manual", "a\n\nb")
    # Cutting it never glues two words together.
    assert _row(engine, "odometer_records", 13) == _expect("manual", "oil filter")
    # Markers side by side are one cut.
    assert _row(engine, "odometer_records", 14) == _expect("manual", "a\n\nb")
    assert _row(engine, "odometer_records", 15) == _expect("manual", "a\nb")
    assert _row(engine, "odometer_records", 16) == _expect("manual", "foo bar")
    # Pins, held before their fix too: two markers on text lines don't merge those
    # lines. A one-line run that crosses line breaks fails both.
    assert _row(engine, "odometer_records", 17) == _expect("manual", "x\n\ny")
    assert _row(engine, "odometer_records", 20) == _expect("manual", "x\n\ny")
    # An unclosed marker stops at the next bracket, so text in brackets after it stays.
    assert _row(engine, "odometer_records", 21) == _expect("manual", "oil [kept]")
    # Scripts written without spaces get none.
    assert _row(engine, "odometer_records", 18) == _expect("manual", "日本語")
    assert _row(engine, "odometer_records", 19) == _expect("manual", "ไทยword")
    # Korean spaces its words, so it gets one.
    assert _row(engine, "odometer_records", 24) == _expect("manual", "한국 어")
    # Leftovers that join into a new opening get cut too, so a second cut changes nothing.
    assert _row(engine, "odometer_records", 22) == _expect("manual", None)
    assert _row(engine, "odometer_records", 23) == _expect("manual", "keep")


_OPEN = "[AUTO-SYNC from "
_CLOSED = "[AUTO-SYNC from fuel #3]"
#: Notes built to make a backtracking cut blow up: unclosed markers that could
#: split many ways, long space and break runs, with a tail that fails the
#: own-line and line-end rules so every way gets tried.
_HOSTILE = {
    # Hung or ran for seconds on 7f359f50: it split runs of openings many ways and
    # retried CRLF, break and space runs from every character.
    "unclosed then a bracket": _OPEN * 5000 + "] x",
    "unclosed mid-line then a bracket": "y " + _OPEN * 5000 + "]z",
    "unclosed spaced then a bracket": (_OPEN + " ") * 5000 + "]x",
    "crlf run": _CLOSED + "\r\n" * 20000 + "x",
    "lone space run": "x" + " " * 200000 + "y" + _CLOSED,
    "break run": "x" + "\n" * 20000 + _CLOSED + "y",
    # Ran for seconds on 27c25710: each opening a cut re-forms right after one long
    # space or break run read and rebuilt that whole run. Reading the gap before
    # every opening fails the space ones, and reading every break before a line
    # ending one fails the line ones.
    "spaces then units": "x" + " " * 65536 + ("[AUTO-SYNC" + _CLOSED + " from]") * 2000 + " y",
    "breaks then units": "x" + "\n" * 65536 + ("[AUTO-SYNC" + _CLOSED + " from]") * 2000 + " y",
    "breaks then unit lines": "x"
    + "\n" * 65536
    + ("[AUTO-SYNC" + _CLOSED + " from]\n") * 2000
    + "y",
    # The same gap before units nested deeper and deeper, so each unit's last
    # opening re-forms after the gap in a later pass than the one before it. Also
    # red on 27c25710, and failed by the same two mutants.
    "spaces then nested units": "x"
    + " " * 131072
    + "".join("[AUTO-SYNC" * k + _CLOSED + " from]" * k for k in range(1, 151))
    + " y",
    "breaks then nested unit lines": "x"
    + "\n" * 131072
    + "".join("[AUTO-SYNC" * k + _CLOSED + " from]" * k + "\n" for k in range(1, 151))
    + "y",
    # Pin, held on 7f359f50 too (it had no re-cut): re-cutting the whole note once
    # per pass instead of only at the joins takes seconds here.
    "nested openings": "[AUTO-SYNC" * 8000 + _CLOSED + " from]" * 8000,
    # Pins, held on 7f359f50 too: a marker that isn't atomic and whose body
    # crosses lines, with an own-line cut that needs a break after it, hangs here.
    "unclosed": _OPEN * 5000,
    "unclosed then text": _OPEN * 5000 + "x",
    "unclosed with spaces": (_OPEN + "  ") * 5000 + "x",
    "unclosed with tabs": (_OPEN + "\t ") * 5000 + "x",
    # Pin, held on 7f359f50 too: a mid-line cut that leaves its spaces behind,
    # with space runs tried from every character, takes seconds here.
    "space run": _CLOSED + " " * 200000 + "x",
}


#: Cuts one note read from stdin in a child and prints how long the cut took.
#: Bytes in, so CRLFs reach it as they are.
_TIMED_CUT = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("m167", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
note = sys.stdin.buffer.read().decode()
started = time.perf_counter()
module._strip(note)
print(time.perf_counter() - started)
"""


@pytest.mark.parametrize("note", list(_HOSTILE.values()), ids=list(_HOSTILE))
def test_a_hostile_note_is_cut_fast(note: str) -> None:
    # A typed note runs through a FATAL migration, so it must never stall startup.
    # In a child we can kill: a regex holds the GIL, so a hang here would hang CI.
    path = MIGRATIONS_DIR / f"{_NAME}.py"
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", _TIMED_CUT, str(path)],
            input=note.encode(),
            capture_output=True,
            timeout=20,
            check=True,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the cut was still running after 20s")
    assert float(done.stdout) < 1.0


# --- the run as a whole ---------------------------------------------------------


def _mixed(engine: Engine) -> None:
    """One of nearly everything: links, a gone set, a rotation, an orphan for each fate."""
    _fuel(engine, 1)
    _fuel(engine, 2, day=NEXT_DAY)
    _visit(engine, 3)
    _tire(engine, 4)
    _period(engine, 5, 4)
    _odo(engine, 1, notes="[AUTO-SYNC from fuel #1]", source="fuel", fuel_record_id=1)
    _odo(engine, 2, notes="[AUTO-SYNC from service #3]", source="manual")
    _odo(engine, 3, notes="[AUTO-SYNC from tire_mount #5]", source="tire_mount")
    _odo(engine, 4, notes="[AUTO-SYNC from tire_set #6]", source="tire_set")
    _odo(engine, 5, notes="[AUTO-SYNC from tire_rotation #4]", source="tire_rotation")
    _odo(engine, 6, notes="[AUTO-SYNC from def #9]", source="def", day=NEXT_DAY)
    _odo(engine, 7, notes="[AUTO-SYNC from def #8] jug", source="def")
    _odo(engine, 8, notes="[AUTO-SYNC from def #8]", source="manual")
    _odo(engine, 9, notes=None, source="livelink")
    # A column that beats its marker, and a claimed row, on a day with no orphans.
    _fuel(engine, 10, day=THIRD_DAY)
    _fuel(engine, 11, day=THIRD_DAY)
    _fuel(engine, 12, day=THIRD_DAY)
    _odo(
        engine,
        10,
        notes="[AUTO-SYNC from fuel #10]",
        source="fuel",
        day=THIRD_DAY,
        fuel_record_id=11,
    )
    _odo(
        engine, 11, notes="[AUTO-SYNC from def #9]", source="fuel", day=THIRD_DAY, fuel_record_id=12
    )
    _odo(
        engine,
        12,
        notes="[AUTO-SYNC from def #8]",
        source="manual",
        day=THIRD_DAY,
        fuel_record_id=99,
    )
    # A live column on a manual row beats its marker, and once a dead one goes too.
    _fuel(engine, 13, day=THIRD_DAY)
    _odo(
        engine,
        13,
        notes="[AUTO-SYNC from def #9]",
        source="manual",
        day=THIRD_DAY,
        fuel_record_id=10,
    )
    _odo(
        engine,
        15,
        notes="[AUTO-SYNC from def #9]",
        source="manual",
        day=THIRD_DAY,
        fuel_record_id=13,
        service_visit_id=99,
    )
    # A sync's row with no owner still loses its marker text.
    _odo(engine, 14, notes="rotated [AUTO-SYNC from tire_rotation #4]", source="tire_rotation")
    _hours(engine, 1, notes="[AUTO-SYNC from tire #4]", source="tire")
    _hours(engine, 2, notes="[AUTO-SYNC from tire_set #6]", source="tire_set")
    _hours(engine, 3, notes="[AUTO-SYNC from tire #77]", source="tire")
    _hours(engine, 4, notes="[AUTO-SYNC from fuel #1]", source="manual", fuel_record_id=1)


@_BOTH
def test_a_second_run_changes_nothing(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _mixed(engine)
    before = _snapshot(engine)
    _upgrade(engine)
    first = _snapshot(engine)
    assert first != before
    # The reassigned orphan and the gone set's row are in there.
    assert _row(engine, "odometer_records", 6) == _expect("fuel", None, fuel_record_id=2)
    assert _row(engine, "odometer_records", 4) == _expect("tire_set", None)
    assert _row(engine, "odometer_records", 10) == _expect("fuel", None, fuel_record_id=11)
    assert _row(engine, "odometer_records", 11) == _expect("fuel", None, fuel_record_id=12)
    assert _row(engine, "odometer_records", 13) == _expect("fuel", None, fuel_record_id=10)
    assert _row(engine, "odometer_records", 14) == _expect("tire_rotation", "rotated")
    assert _row(engine, "odometer_records", 15) == _expect("fuel", None, fuel_record_id=13)
    assert _row(engine, "hours_records", 4) == _expect(
        "fuel", None, "hours_records", fuel_record_id=1
    )
    _upgrade(engine)
    assert _snapshot(engine) == first


@_BOTH
def test_the_log_counts_each_table(engine_for_migration, caplog) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _mixed(engine)
    caplog.set_level(logging.INFO)
    _upgrade(engine)
    assert (
        "167: odometer_records: linked fuel 5, service_visit 1, tire_mount 1; unowned "
        "tire_rotation 1, tire_set 1; reassigned 1 [6]; cleared 1 [7]; hand-typed markers "
        "left alone 1; hand-typed, dead owner columns cleared 1"
    ) in caplog.text
    assert (
        "167: hours_records: linked fuel 1, tire 1; unowned tire_set 1; reassigned 0 []; "
        "cleared 1 [3]; hand-typed markers left alone 0; hand-typed, dead owner columns "
        "cleared 0"
    ) in caplog.text


@_BOTH
def test_missing_owner_columns_stop_the_run(engine_for_migration) -> None:
    # 166 is FATAL and runs first, so only a hand run out of order gets here.
    _dialect, engine, _url = engine_for_migration
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE odometer_records (id INTEGER PRIMARY KEY, vin VARCHAR(17), "
                "date DATE, odometer_km NUMERIC(10, 2), notes TEXT, source VARCHAR(20), "
                "fuel_record_id INTEGER)"
            )
        )
    with pytest.raises(RuntimeError, match="run 166 first"):
        _upgrade(engine)


@_BOTH
def test_a_missing_reading_or_parent_table_is_skipped(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    with engine.begin() as conn:
        for ddl in _DDL:
            if "hours_records" not in ddl and "def_records" not in ddl:
                conn.execute(text(ddl))
    _odo(engine, 1, notes="[AUTO-SYNC from def #9]", source="def")
    _upgrade(engine)
    assert _row(engine, "odometer_records", 1) == _expect("manual", None)

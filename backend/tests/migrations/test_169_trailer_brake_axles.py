"""Migration 169: the brake tables take trailer axles, no brakes and the trailer corners.

Runs on SQLite and PostgreSQL via `engine_for_migration`, against both shapes
the brake tables can be in before it: the one 131 wrote by hand (widened by
154) and the one create_all wrote before 169 (table-level CHECKs). The SQLite
side is a table rebuild, so most of this is about what has to survive it.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable

import pytest
from sqlalchemy import Engine, Table, create_engine, event, inspect, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable

from tests.migrations._loader import load_migration

_NAME = "169_trailer_brake_axles"
_VIN = "1HGCM82633A004352"
_TABLES = ("brake_axles", "brake_jobs", "brake_measurements", "brake_reminder_marks")
_POSITION_TABLES = _TABLES[1:]
_NEW_POSITIONS = ("SL", "SR", "ML", "MR")
_OLD_POSITION_LIST = "('FL', 'FR', 'RL', 'RR', 'F', 'R')"
_NEW_POSITION_LIST = "('FL', 'FR', 'RL', 'RR', 'F', 'R', 'SL', 'SR', 'ML', 'MR')"

# One insert per position table, with the corner left as a parameter.
_INSERTS = {
    "brake_jobs": (
        "INSERT INTO brake_jobs (vin, position, brake_type, performed_on) "
        "VALUES (:vin, :pos, 'disc', '2026-01-01')"
    ),
    "brake_measurements": (
        "INSERT INTO brake_measurements (vin, position, recorded_at) "
        "VALUES (:vin, :pos, '2026-01-01')"
    ),
    "brake_reminder_marks": (
        "INSERT INTO brake_reminder_marks (vin, position, seen_through_id) VALUES (:vin, :pos, 1)"
    ),
}
_AXLE_INSERT = (
    "INSERT INTO brake_axles (vin, axle, brake_type, min_thickness_mm, new_thickness_mm) "
    "VALUES (:vin, :axle, :type, 3.0, 10.0)"
)

# What the model's DDL said before 169, as (what it says now, what it said then).
_NARROWED = {
    "brake_axles": (
        ("axle VARCHAR(6)", "axle VARCHAR(5)"),
        ("('front', 'middle', 'rear', 'single')", "('front', 'rear')"),
        ("('disc', 'drum', 'none')", "('disc', 'drum')"),
    ),
    **{table: ((_NEW_POSITION_LIST, _OLD_POSITION_LIST),) for table in _POSITION_TABLES},
}


def _upgrade(engine: Engine) -> None:
    load_migration(_NAME).upgrade(engine)


def _vehicles(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE vehicles (vin VARCHAR(17) PRIMARY KEY)"))
        conn.execute(text("INSERT INTO vehicles (vin) VALUES (:vin)"), {"vin": _VIN})


def _build_131_154(engine: Engine) -> None:
    """The tables 131 wrote by hand, with 154's F and R."""
    load_migration("131_add_brake_tracking").upgrade(engine)
    load_migration("154_widen_brake_position_check").upgrade(engine)


def _build_old_create_all(engine: Engine) -> None:
    """The brake tables as create_all wrote them before 169: the model's DDL, narrowed back."""
    from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark

    with engine.begin() as conn:
        for model in (BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark):
            table = model.__table__
            assert isinstance(table, Table)
            ddl = str(CreateTable(table).compile(dialect=engine.dialect))
            for now, then in _NARROWED[table.name]:
                assert ddl.count(now) == 1, (table.name, now)
                ddl = ddl.replace(now, then)
            conn.exec_driver_sql(ddl)
            for index in table.indexes:
                conn.execute(CreateIndex(index))


_BUILDERS: dict[str, Callable[[Engine], None]] = {
    "migration_131_154": _build_131_154,
    "old_create_all": _build_old_create_all,
}


@pytest.fixture(params=sorted(_BUILDERS))
def brake_db(request, engine_for_migration) -> tuple[str, Engine]:
    """Vehicles plus the brake tables as they were before 169, in each shape."""
    dialect, engine, _url = engine_for_migration
    _vehicles(engine)
    _BUILDERS[request.param](engine)
    return dialect, engine


def _insert(engine: Engine, table: str, pos: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(_INSERTS[table]), {"vin": _VIN, "pos": pos})


def _insert_axle(engine: Engine, axle: str, brake_type: str) -> None:
    with engine.begin() as conn:
        conn.execute(text(_AXLE_INSERT), {"vin": _VIN, "axle": axle, "type": brake_type})


def _dump(engine: Engine, table: str) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(f"SELECT * FROM {table} ORDER BY id"))]


def _checks(engine: Engine, table: str) -> dict[str | None, str]:
    """Each CHECK on the table, name to its text with the whitespace squeezed."""
    return {
        ck["name"]: re.sub(r"\s+", " ", ck["sqltext"]).strip()
        for ck in inspect(engine).get_check_constraints(table)
    }


def _fingerprint(engine: Engine) -> dict:
    """Something that changes whenever a table, one of its CHECKs or the axle width is rebuilt.

    SQLite: the DDL and the table's root page (a rebuild builds the new table
    before dropping the old one, so it lands on another page). PostgreSQL: the
    oid of each CHECK on the brake tables, and the axle column's width.
    """
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            rows = conn.execute(
                text("SELECT name, sql, rootpage FROM sqlite_master WHERE type = 'table'")
            )
            return {r[0]: (r[1], r[2]) for r in rows}
        rows = conn.execute(
            text(
                "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid), oid "
                "FROM pg_constraint WHERE contype = 'c' "
                "AND conrelid::regclass::text LIKE 'brake%'"
            )
        )
        out: dict = {(r[0], r[1]): (r[2], r[3]) for r in rows}
        out["axle_width"] = _pg_axle_width(engine)
        return out


def _pg_axle_width(engine: Engine) -> int | None:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_name = 'brake_axles' AND column_name = 'axle'"
            )
        ).scalar()


def test_169_is_fatal():
    # The API takes trailer axles and corners, so a failed widen would 500 those writes.
    assert load_migration(_NAME).FATAL is True


_TRAILER_ROWS = [
    pytest.param("brake_axles", ("middle", "none"), id="axle-middle-no-brakes"),
    pytest.param("brake_axles", ("single", "drum"), id="axle-single"),
    *(
        pytest.param(table, pos, id=f"{table}-{pos}")
        for table in _POSITION_TABLES
        for pos in _NEW_POSITIONS
    ),
]


def _insert_trailer_row(engine: Engine, table: str, value: str | tuple[str, str]) -> None:
    if isinstance(value, tuple):
        _insert_axle(engine, *value)
    else:
        _insert(engine, table, value)


@pytest.mark.parametrize(("table", "value"), _TRAILER_ROWS)
def test_widened_checks_accept_trailer_values(brake_db, table, value):
    _dialect, engine = brake_db
    # Before: refused, or this proves nothing. PostgreSQL turns a six-letter
    # axle away at VARCHAR(5) before the CHECK ever sees it.
    with pytest.raises((IntegrityError, DataError)):
        _insert_trailer_row(engine, table, value)

    _upgrade(engine)

    _insert_trailer_row(engine, table, value)
    if table != "brake_axles":
        with pytest.raises(IntegrityError):
            _insert(engine, table, "XX")


def test_jobs_still_refuse_none(brake_db):
    # No brakes is an axle's setup. A brake job always lands on braked corners.
    _dialect, engine = brake_db
    _upgrade(engine)

    _insert_axle(engine, "rear", "none")
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO brake_jobs (vin, position, brake_type, performed_on) "
                    "VALUES (:vin, 'SL', 'none', '2026-01-01')"
                ),
                {"vin": _VIN},
            )


def test_axles_refuse_a_made_up_axle(brake_db):
    _dialect, engine = brake_db
    _upgrade(engine)

    _insert_axle(engine, "single", "disc")
    with pytest.raises(IntegrityError):
        _insert_axle(engine, "side", "disc")
    with pytest.raises(IntegrityError):
        _insert_axle(engine, "front", "band")


def test_rows_and_indexes_survive(brake_db):
    _dialect, engine = brake_db
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO brake_axles (vin, axle, brake_type, min_thickness_mm, "
                "new_thickness_mm, rotor_min_mm, drum_max_mm) VALUES "
                "(:vin, 'front', 'disc', 3.0, 10.5, 26.2, NULL), "
                "(:vin, 'rear', 'drum', 1.5, 5.0, NULL, 230.5)"
            ),
            {"vin": _VIN},
        )
        conn.execute(
            text(
                "INSERT INTO brake_jobs (vin, position, brake_type, performed_on, odometer_km, "
                "engine_hours, friction_replaced, surface, notes) VALUES "
                "(:vin, 'FL', 'disc', '2026-01-01', 12345.67, 12.5, TRUE, 'replaced', 'pads'), "
                "(:vin, 'R', 'drum', '2026-02-01', NULL, NULL, FALSE, NULL, NULL)"
            ),
            {"vin": _VIN},
        )
        conn.execute(
            text(
                "INSERT INTO brake_measurements (vin, position, recorded_at, odometer_km, "
                "inner_pad_mm, outer_pad_mm, rotor_mm, shoe_mm, drum_mm, brake_job_id, notes) "
                "VALUES (:vin, 'FL', '2026-01-01', 12345.67, 9.5, 9.25, 27.1, NULL, NULL, 1, 'new'), "
                "(:vin, 'RR', '2026-02-01', NULL, NULL, NULL, NULL, 4.5, 228.6, NULL, NULL)"
            ),
            {"vin": _VIN},
        )
        conn.execute(
            text(
                "INSERT INTO brake_reminder_marks (vin, position, seen_through_id, "
                "covered_replace_now) VALUES (:vin, 'FL', 2, TRUE), (:vin, 'F', 1, FALSE)"
            ),
            {"vin": _VIN},
        )
    before = {table: _dump(engine, table) for table in _TABLES}
    assert all(len(rows) == 2 for rows in before.values())

    _upgrade(engine)

    assert {table: _dump(engine, table) for table in _TABLES} == before
    insp = inspect(engine)
    assert {ix["name"] for ix in insp.get_indexes("brake_jobs")} >= {"idx_brake_jobs_vin_position"}
    assert {ix["name"] for ix in insp.get_indexes("brake_measurements")} >= {
        "idx_brake_measurements_vin_position",
        "idx_brake_measurements_brake_job",
    }
    assert "uq_brake_axles_vin_axle" in {
        uc["name"] for uc in insp.get_unique_constraints("brake_axles")
    }
    assert "uq_brake_reminder_marks_vin_position" in {
        uc["name"] for uc in insp.get_unique_constraints("brake_reminder_marks")
    }
    # Both UNIQUEs still bite.
    with pytest.raises(IntegrityError):
        _insert_axle(engine, "front", "disc")
    with pytest.raises(IntegrityError):
        _insert(engine, "brake_reminder_marks", "FL")
    # And every CHECK keeps its name.
    assert set(_checks(engine, "brake_axles")) == {
        "check_brake_axles_axle",
        "check_brake_axles_brake_type",
    }
    assert set(_checks(engine, "brake_jobs")) == {
        "check_brake_jobs_position",
        "check_brake_jobs_brake_type",
        "check_brake_jobs_surface",
    }
    assert set(_checks(engine, "brake_measurements")) == {"check_brake_measurements_position"}
    assert set(_checks(engine, "brake_reminder_marks")) == {"check_brake_reminder_marks_position"}


def test_create_all_matches_the_migrated_shape(brake_db):
    # The model's CHECKs and axle width are what 169 writes, so a fresh install
    # and a migrated one agree.
    from app.models.brake import BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark

    _dialect, engine = brake_db
    _upgrade(engine)

    def shape() -> dict:
        axle = next(c for c in inspect(engine).get_columns("brake_axles") if c["name"] == "axle")
        return {"axle": str(axle["type"]), **{table: _checks(engine, table) for table in _TABLES}}

    migrated = shape()
    with engine.begin() as conn:
        for table in reversed(_TABLES):
            conn.execute(text(f"DROP TABLE {table}"))
    models = (BrakeAxle, BrakeJob, BrakeMeasurement, BrakeReminderMark)
    BrakeAxle.metadata.create_all(
        engine, tables=[m.metadata.tables[m.__tablename__] for m in models]
    )

    assert migrated["axle"] == "VARCHAR(6)"
    assert shape() == migrated


@pytest.mark.parametrize("keep", [2, 0], ids=["newest-deleted", "all-deleted"])
def test_measurement_ids_never_reused(brake_db, keep):
    # A reminder mark tells new from old by id, so a reused id hides a new check.
    _dialect, engine = brake_db
    for _ in range(3):
        _insert(engine, "brake_measurements", "FL")
    assert [r[0] for r in _dump(engine, "brake_measurements")] == [1, 2, 3]
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM brake_measurements WHERE id > :keep"), {"keep": keep})

    _upgrade(engine)

    _insert(engine, "brake_measurements", "SL")
    assert _dump(engine, "brake_measurements")[-1][0] == 4


@pytest.mark.parametrize("keep", [1, 0], ids=["newest-deleted", "all-deleted"])
def test_sqlite_sequence_keeps_one_row_per_table(brake_db, keep):
    dialect, engine = brake_db
    if dialect != "sqlite":
        pytest.skip("sqlite_sequence is SQLite's")
    for _ in range(3):
        _insert(engine, "brake_measurements", "FL")
    _insert_axle(engine, "front", "disc")
    _insert_axle(engine, "rear", "disc")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM brake_measurements WHERE id > :keep"), {"keep": keep})
        conn.execute(text("DELETE FROM brake_axles WHERE id > :keep"), {"keep": keep})

    def sequence() -> list[tuple]:
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT name, seq FROM sqlite_sequence WHERE name LIKE 'brake%' ORDER BY name")
            ).all()
        return [tuple(r) for r in rows]

    before = sequence()
    assert ("brake_measurements", 3) in before

    _upgrade(engine)

    assert sequence() == before


def test_job_delete_still_cascades(brake_db):
    dialect, engine = brake_db
    if dialect == "sqlite":
        # FKs on at connect, like the app's engine. That's what makes dropping
        # brake_jobs mid-rebuild dangerous: it would cascade into its measurements.
        engine.dispose()
        event.listen(engine, "connect", lambda dbapi, _rec: dbapi.execute("PRAGMA foreign_keys=ON"))
    _insert(engine, "brake_jobs", "FL")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO brake_measurements (vin, position, recorded_at, brake_job_id) "
                "VALUES (:vin, 'FL', '2026-01-01', 1)"
            ),
            {"vin": _VIN},
        )

    _upgrade(engine)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM brake_measurements")).scalar() == 1
        if dialect == "sqlite":
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        conn.execute(text("DELETE FROM brake_jobs WHERE id = 1"))
        left = conn.execute(text("SELECT COUNT(*) FROM brake_measurements")).scalar()
        conn.commit()
    assert left == 0


def test_rerun_is_noop(brake_db):
    _dialect, engine = brake_db
    mod = load_migration(_NAME)
    before = _fingerprint(engine)
    mod.upgrade(engine)
    once = _fingerprint(engine)
    assert once != before  # the first run did rebuild something
    mod.upgrade(engine)
    assert _fingerprint(engine) == once


def test_pg_widens_axle_and_checks(engine_for_migration):
    dialect, engine, _url = engine_for_migration
    if dialect != "pg":
        pytest.skip("VARCHAR width and constraint names are a PostgreSQL lookup")
    _vehicles(engine)
    _build_131_154(engine)
    with engine.begin() as conn:
        for table, old, new in (
            ("brake_axles", "check_brake_axles_axle", "brake_axles_axle_check"),
            ("brake_axles", "check_brake_axles_brake_type", "brake_axles_brake_type_check"),
            ("brake_jobs", "check_brake_jobs_position", "brake_jobs_position_check"),
        ):
            conn.execute(text(f"ALTER TABLE {table} RENAME CONSTRAINT {old} TO {new}"))
        # Mentions axle but isn't the axle list, so it stays.
        conn.execute(
            text(
                "ALTER TABLE brake_axles ADD CONSTRAINT brake_axles_axle_not_blank "
                "CHECK (axle <> '')"
            )
        )
    assert _pg_axle_width(engine) == 5

    _upgrade(engine)

    assert _pg_axle_width(engine) == 6
    _insert_axle(engine, "single", "disc")
    _insert_axle(engine, "middle", "none")
    _insert(engine, "brake_jobs", "MR")
    assert set(_checks(engine, "brake_axles")) == {
        "check_brake_axles_axle",
        "check_brake_axles_brake_type",
        "brake_axles_axle_not_blank",
    }
    assert set(_checks(engine, "brake_jobs")) == {
        "check_brake_jobs_position",
        "check_brake_jobs_brake_type",
        "check_brake_jobs_surface",
    }


def test_sqlite_refuses_a_check_it_cannot_read(tmp_path):
    # FATAL: an axle list it can't find must stop the boot, not skip quietly.
    engine = create_engine(f"sqlite:///{tmp_path / 'm169.db'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE brake_axles (id INTEGER PRIMARY KEY, axle VARCHAR(5) NOT NULL "
                "CHECK (axle = 'front' OR axle = 'rear'))"
            )
        with pytest.raises(RuntimeError, match="brake_axles"):
            _upgrade(engine)
    finally:
        engine.dispose()


def test_sqlite_widens_every_check(tmp_path):
    # Two position CHECKs on one table: leaving either narrow still refuses SL.
    engine = create_engine(f"sqlite:///{tmp_path / 'm169.db'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE brake_jobs (id INTEGER PRIMARY KEY, position VARCHAR(2) NOT NULL "
                f"CHECK (position IN {_OLD_POSITION_LIST}), CONSTRAINT check_brake_jobs_position "
                f"CHECK (position IN {_OLD_POSITION_LIST}))"
            )

        _upgrade(engine)

        with engine.begin() as conn:
            conn.exec_driver_sql("INSERT INTO brake_jobs (position) VALUES ('SL')")
            ddl = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE name = 'brake_jobs'"
            ).scalar()
        assert ddl is not None and ddl.count(_NEW_POSITION_LIST) == 2
    finally:
        engine.dispose()


def test_pg_widens_every_axle_check(engine_for_migration):
    # Two narrow axle CHECKs: leaving either one would still refuse single.
    dialect, engine, _url = engine_for_migration
    if dialect != "pg":
        pytest.skip("constraint names are a PostgreSQL lookup")
    _vehicles(engine)
    _build_131_154(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "ALTER TABLE brake_axles ADD CONSTRAINT brake_axles_axle_check "
                "CHECK (axle IN ('front', 'rear'))"
            )
        )

    _upgrade(engine)

    _insert_axle(engine, "single", "disc")
    assert set(_checks(engine, "brake_axles")) == {
        "check_brake_axles_axle",
        "check_brake_axles_brake_type",
    }


def test_sqlite_a_rebuild_that_orphans_rows_rolls_back(brake_db, monkeypatch):
    # The FK net: a rebuild that ever lost a parent row stops the boot and
    # leaves everything as it was.
    dialect, engine = brake_db
    if dialect != "sqlite":
        pytest.skip("the FK net is the SQLite rebuild's")
    _insert_axle(engine, "front", "disc")

    def axle_ddl() -> str | None:
        with engine.connect() as conn:
            return conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE name = 'brake_axles'"
            ).scalar()

    before = axle_ddl()
    mod = load_migration(_NAME)
    real_rebuild = mod._rebuild

    def rebuild_and_lose_the_vehicle(cur: sqlite3.Cursor, plan: object) -> None:
        real_rebuild(cur, plan)
        cur.execute("DELETE FROM vehicles WHERE vin = ?", (_VIN,))

    monkeypatch.setattr(mod, "_rebuild", rebuild_and_lose_the_vehicle)
    with pytest.raises(RuntimeError, match="FK violations"):
        mod.upgrade(engine)

    with engine.connect() as conn:
        assert conn.execute(text("SELECT vin FROM vehicles")).scalars().all() == [_VIN]
    assert len(_dump(engine, "brake_axles")) == 1
    assert axle_ddl() == before


def test_sqlite_an_orphan_from_before_does_not_stop_it(brake_db):
    # Only orphans the rebuild made fail the boot. One that was already there
    # (FKs off at some point) has to ride through, row and all.
    dialect, engine = brake_db
    if dialect != "sqlite":
        pytest.skip("PostgreSQL never lets the orphan in")
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        conn.execute(
            text(_AXLE_INSERT), {"vin": "NOSUCHVIN00000000", "axle": "front", "type": "disc"}
        )
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA foreign_key_check(brake_axles)").all()

    _upgrade(engine)

    assert [r[1] for r in _dump(engine, "brake_axles")] == ["NOSUCHVIN00000000"]
    _insert_axle(engine, "single", "none")


def test_missing_tables_skip(engine_for_migration):
    _dialect, engine, _url = engine_for_migration
    _upgrade(engine)
    assert not any(inspect(engine).has_table(t) for t in _TABLES)

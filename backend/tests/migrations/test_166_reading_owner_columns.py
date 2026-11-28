"""Migration 166: odometer and hours rows get a FK column per owner table.

Every new column is nullable with a foreign key to its parent: ON DELETE
CASCADE, except ``tire_set_id`` (SET NULL, a set delete keeps its reading).
The tables are hand-built as they stand before 166.
"""

import logging
from types import ModuleType

import pytest
from sqlalchemy import Connection, Engine, inspect, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "166_reading_owner_columns"
_BOTH = pytest.mark.parametrize("engine_for_migration", ["sqlite", "pg"], indirect=True)

#: (table, column, parent table, delete rule, index name)
_NEW = [
    ("odometer_records", "service_visit_id", "service_visits", "CASCADE", "idx_odometer_service_visit_id"),
    ("odometer_records", "def_record_id", "def_records", "CASCADE", "idx_odometer_def_record_id"),
    ("odometer_records", "tire_id", "tires", "CASCADE", "idx_odometer_tire_id"),
    ("odometer_records", "tire_mount_period_id", "tire_mount_periods", "CASCADE", "idx_odometer_tire_mount_period_id"),
    ("odometer_records", "tire_set_id", "tire_sets", "SET NULL", "idx_odometer_tire_set_id"),
    ("hours_records", "tire_id", "tires", "CASCADE", "idx_hours_tire_id"),
    ("hours_records", "tire_mount_period_id", "tire_mount_periods", "CASCADE", "idx_hours_tire_mount_period_id"),
    ("hours_records", "tire_set_id", "tire_sets", "SET NULL", "idx_hours_tire_set_id"),
]  # fmt: skip

_PARENTS = {
    "fuel_records": "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY)",
    "service_visits": "CREATE TABLE service_visits (id INTEGER PRIMARY KEY)",
    "def_records": "CREATE TABLE def_records (id INTEGER PRIMARY KEY)",
    "tire_sets": "CREATE TABLE tire_sets (id INTEGER PRIMARY KEY)",
    "tires": "CREATE TABLE tires (id INTEGER PRIMARY KEY)",
    "tire_mount_periods": "CREATE TABLE tire_mount_periods (id INTEGER PRIMARY KEY)",
}

#: The two reading tables as they stand before 166.
_CHILDREN = {
    "odometer_records": "CREATE TABLE odometer_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) "
    "NOT NULL, date DATE NOT NULL, odometer_km NUMERIC(10, 2) NOT NULL, notes TEXT, "
    "source VARCHAR(20), fuel_record_id INTEGER REFERENCES fuel_records(id) ON DELETE CASCADE)",
    "hours_records": "CREATE TABLE hours_records (id INTEGER PRIMARY KEY, vin VARCHAR(17) "
    "NOT NULL, date DATE NOT NULL, engine_hours NUMERIC(10, 1) NOT NULL, notes TEXT, "
    "source VARCHAR(20), fuel_record_id INTEGER REFERENCES fuel_records(id) ON DELETE CASCADE, "
    "service_visit_id INTEGER REFERENCES service_visits(id) ON DELETE CASCADE)",
}


def _load() -> ModuleType:
    return load_migration(_NAME)


def _tables(engine: Engine, skip: str | None = None) -> None:
    with engine.begin() as conn:
        for name, ddl in (_PARENTS | _CHILDREN).items():
            if name != skip:
                conn.execute(text(ddl))


def _foreign_keys(engine: Engine, table: str) -> dict[str, tuple[str, str, str]]:
    """Each foreign key by column, as (parent table, parent column, delete rule)."""
    if engine.dialect.name == "sqlite":
        # The inspector reads a delete rule from a table-level FOREIGN KEY clause
        # only, and ALTER TABLE ADD COLUMN writes it inline, so ask SQLite itself.
        with engine.connect() as conn:
            rows = conn.execute(text(f"PRAGMA foreign_key_list({table})")).all()
        return {row[3]: (row[2], row[4], row[6]) for row in rows}
    return {
        fk["constrained_columns"][0]: (
            fk["referred_table"],
            fk["referred_columns"][0],
            (fk.get("options") or {}).get("ondelete") or "NO ACTION",
        )
        for fk in inspect(engine).get_foreign_keys(table)
    }


def _pg_fk_count(engine: Engine, table: str, column: str) -> int:
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.table_constraints tc "
                "JOIN information_schema.key_column_usage kcu "
                "  ON tc.constraint_name = kcu.constraint_name "
                "  AND tc.table_schema = kcu.table_schema "
                "WHERE tc.constraint_type = 'FOREIGN KEY' "
                "  AND tc.table_name = :t AND kcu.column_name = :c"
            ),
            {"t": table, "c": column},
        ).scalar_one()


def _connect_with_fks(engine: Engine) -> Connection:
    """A connection that enforces foreign keys, as the app's does on SQLite."""
    conn = engine.connect()
    if engine.dialect.name == "sqlite":
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    return conn


def _seed(engine: Engine) -> None:
    """Parent 1 and 2 of every owner table, and a row per child column on each."""
    with engine.begin() as conn:
        for parent in _PARENTS:
            conn.execute(text(f"INSERT INTO {parent} (id) VALUES (1), (2)"))
        row_id = 0
        for table, column, *_ in _NEW:
            value = "odometer_km" if table == "odometer_records" else "engine_hours"
            for parent_id in (1, 2):
                row_id += 1
                conn.execute(
                    text(
                        f"INSERT INTO {table} (id, vin, date, {value}, source, {column}) "
                        f"VALUES (:id, 'VIN', '2026-01-01', 100, 'x', :p)"
                    ),
                    {"id": row_id, "p": parent_id},
                )


def test_the_migration_is_fatal() -> None:
    assert _load().FATAL is True


@_BOTH
def test_every_column_is_added_nullable_with_its_foreign_key_and_index(
    engine_for_migration,
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)

    insp = inspect(engine)
    for table, column, parent, rule, index in _NEW:
        columns = {c["name"]: c for c in insp.get_columns(table)}
        assert column in columns, f"{table}.{column} missing"
        assert columns[column]["nullable"] is True
        assert _foreign_keys(engine, table)[column] == (parent, "id", rule)
        indexes = {ix["name"]: ix["column_names"] for ix in insp.get_indexes(table)}
        assert indexes.get(index) == [column]


@_BOTH
def test_a_second_run_changes_nothing(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)
    before = {t: _foreign_keys(engine, t) for t in _CHILDREN}
    indexes = {t: inspect(engine).get_indexes(t) for t in _CHILDREN}
    _load().upgrade(engine)
    assert {t: _foreign_keys(engine, t) for t in _CHILDREN} == before
    assert {t: inspect(engine).get_indexes(t) for t in _CHILDREN} == indexes
    if engine.dialect.name == "postgresql":
        for table, column, *_ in _NEW:
            assert _pg_fk_count(engine, table, column) == 1


def _row_id(table: str, column: str, parent_id: int) -> int:
    """The id `_seed` gave the row of `table.column` pointing at `parent_id`."""
    index = next(i for i, (t, c, *_) in enumerate(_NEW) if (t, c) == (table, column))
    return index * 2 + parent_id


def _owner(engine: Engine, table: str, column: str, row_id: int) -> tuple[bool, int | None]:
    """(whether the row is still there, its owner column)."""
    with engine.connect() as conn:
        row = conn.execute(
            text(f"SELECT {column} FROM {table} WHERE id = :id"), {"id": row_id}
        ).one_or_none()
    return (False, None) if row is None else (True, row[0])


@_BOTH
@pytest.mark.parametrize(("table", "column", "parent", "rule", "_index"), _NEW)
def test_deleting_the_parent_follows_the_delete_rule(
    engine_for_migration, table: str, column: str, parent: str, rule: str, _index: str
) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)
    _seed(engine)

    with _connect_with_fks(engine) as conn:
        conn.execute(text(f"DELETE FROM {parent} WHERE id = 1"))
        conn.commit()

    expected = (True, None) if rule == "SET NULL" else (False, None)
    assert _owner(engine, table, column, _row_id(table, column, 1)) == expected
    # Parent 2's row is untouched either way.
    assert _owner(engine, table, column, _row_id(table, column, 2)) == (True, 2)


@_BOTH
def test_deleting_a_visit_removes_its_odometer_row(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)
    _seed(engine)
    with _connect_with_fks(engine) as conn:
        conn.execute(text("DELETE FROM service_visits WHERE id = 1"))
        conn.commit()
    # The row is gone, not just unlinked.
    row = _row_id("odometer_records", "service_visit_id", 1)
    assert _owner(engine, "odometer_records", "service_visit_id", row) == (False, None)


@_BOTH
def test_deleting_tire_sets_keeps_the_readings(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)
    _seed(engine)
    with engine.connect() as conn:
        before = {
            t: conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar_one() for t in _CHILDREN
        }
    with _connect_with_fks(engine) as conn:
        conn.execute(text("DELETE FROM tire_sets"))
        conn.commit()
    with engine.connect() as conn:
        for table in _CHILDREN:
            assert conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one() == before[table]
            assert (
                conn.execute(
                    text(f"SELECT COUNT(*) FROM {table} WHERE tire_set_id IS NOT NULL")
                ).scalar_one()
                == 0
            )


@_BOTH
def test_deleting_a_tire_removes_both_tables_rows(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    _load().upgrade(engine)
    _seed(engine)
    with _connect_with_fks(engine) as conn:
        conn.execute(text("DELETE FROM tires WHERE id = 1"))
        conn.commit()
    with engine.connect() as conn:
        for table in _CHILDREN:
            assert (
                conn.execute(text(f"SELECT COUNT(*) FROM {table} WHERE tire_id = 1")).scalar_one()
                == 0
            )
            assert (
                conn.execute(text(f"SELECT COUNT(*) FROM {table} WHERE tire_id = 2")).scalar_one()
                == 1
            )


@_BOTH
def test_a_missing_parent_table_adds_the_column_without_its_key(
    engine_for_migration, caplog
) -> None:
    # On SQLite a key to a missing table would fail every later insert.
    _dialect, engine, _url = engine_for_migration
    _tables(engine, skip="def_records")
    caplog.set_level(logging.WARNING)
    _load().upgrade(engine)

    columns = {c["name"] for c in inspect(engine).get_columns("odometer_records")}
    assert "def_record_id" in columns
    assert "def_record_id" not in _foreign_keys(engine, "odometer_records")
    assert "def_record_id without its key, def_records is missing" in caplog.text
    # A rerun adds nothing, so it says nothing about adding.
    caplog.clear()
    _load().upgrade(engine)
    assert "without its key" not in caplog.text
    with _connect_with_fks(engine) as conn:
        conn.execute(
            text(
                "INSERT INTO odometer_records (id, vin, date, odometer_km, def_record_id) "
                "VALUES (1, 'VIN', '2026-01-01', 1, 7)"
            )
        )
        conn.commit()


@_BOTH
def test_a_missing_reading_table_is_skipped(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _tables(engine, skip="hours_records")
    _load().upgrade(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("odometer_records")}
    assert {"service_visit_id", "def_record_id", "tire_id"} <= columns
    assert not inspect(engine).has_table("hours_records")


@pytest.mark.parametrize("engine_for_migration", ["pg"], indirect=True)
def test_a_key_in_another_schema_doesnt_count(engine_for_migration) -> None:
    # The same table in another schema already has the key; this one still needs it.
    _dialect, engine, _url = engine_for_migration
    _tables(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS elsewhere CASCADE"))
        conn.execute(text("CREATE SCHEMA elsewhere"))
        conn.execute(text("CREATE TABLE elsewhere.tires (id INTEGER PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE elsewhere.odometer_records (id INTEGER PRIMARY KEY, "
                "tire_id INTEGER REFERENCES elsewhere.tires(id))"
            )
        )
    try:
        _load().upgrade(engine)
        assert _foreign_keys(engine, "odometer_records").get("tire_id") == (
            "tires",
            "id",
            "CASCADE",
        )
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA IF EXISTS elsewhere CASCADE"))

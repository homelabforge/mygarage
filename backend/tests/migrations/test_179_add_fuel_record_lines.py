"""Migration 179: fuel_record_lines, the fuels pumped at one fill-up (#344).

A raw-SQL fuel_records stands in for the table as 178 leaves it, so the
migration is tested alone, without create_all. Parameterised over SQLite and
PostgreSQL via `engine_for_migration`.
"""

import importlib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Engine, MetaData, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.migrations._loader import load_migration
from tests.migrations.test_schema_parity import _schema_snapshot

pytestmark = pytest.mark.migrations

_NAME = "179_add_fuel_record_lines"
_TABLE = "fuel_record_lines"
_INDEX = "uq_fuel_record_lines_record_position"

#: R1's columns in table order, with the type each reflects as.
_COLUMNS = {
    "id": "INTEGER",
    "fuel_record_id": "INTEGER",
    "position": "INTEGER",
    "fuel_type": "VARCHAR(20)",
    "ethanol_pct": "INTEGER",
    "liters": "NUMERIC(9, 3)",
    "price_per_unit": "NUMERIC(13, 4)",
    "cost": "NUMERIC(12, 2)",
}

_LINE_INSERT = (
    f"INSERT INTO {_TABLE} "
    "(fuel_record_id, position, fuel_type, ethanol_pct, liters, price_per_unit, cost) "
    "VALUES (:record, :position, 'e85', 85, 30.000, 1.2000, 36.00)"
)


def _load() -> ModuleType:
    return load_migration(_NAME)


def _metadata() -> MetaData:
    """Every model registered, so create_all builds the whole schema the FKs need."""
    import app.models as models_pkg

    for py in sorted(Path(models_pkg.__file__).parent.glob("*.py")):
        if py.stem != "__init__":
            importlib.import_module(f"app.models.{py.stem}")
    from app.database import Base

    return Base.metadata


def _make_178_fuel_records(engine: Engine) -> None:
    """fuel_records as 178 leaves it (the columns that matter here), with one fill."""
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE fuel_records (id INTEGER PRIMARY KEY, "
                "vin VARCHAR(17) NOT NULL, date DATE NOT NULL)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO fuel_records (id, vin, date) "
                "VALUES (1, 'MNSP0000000000001', '2026-12-20')"
            )
        )


def _shape(engine: Engine) -> dict[str, Any]:
    """The lines table as test_schema_parity sees it, so a sole INTEGER key reads NOT NULL."""
    return _schema_snapshot(engine)[_TABLE]


def _indexes(engine: Engine) -> list[tuple[str | None, list[str | None], bool]]:
    return [
        (ix["name"], list(ix["column_names"]), bool(ix["unique"]))
        for ix in inspect(engine).get_indexes(_TABLE)
    ]


def _line_count(engine: Engine) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT COUNT(*) FROM {_TABLE}")).scalar_one()


def test_179_builds_the_lines_table(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_178_fuel_records(engine)
    _load().upgrade(engine)

    columns = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert columns == list(_COLUMNS)
    shape = _shape(engine)
    assert {name: col["type"] for name, col in shape["columns"].items()} == _COLUMNS
    assert {name for name, col in shape["columns"].items() if col["nullable"]} == {"ethanol_pct"}
    assert shape["pk"] == ["id"]
    assert shape["fks"] == [(("fuel_record_id",), "fuel_records", ("id",), "CASCADE", None)]
    assert _indexes(engine) == [(_INDEX, ["fuel_record_id", "position"], True)]
    # No backfill: the old fill is still there and has no lines.
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM fuel_records")).scalar_one() == 1
    assert _line_count(engine) == 0


def test_179_is_idempotent(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_178_fuel_records(engine)
    mod = _load()
    mod.upgrade(engine)
    mod.upgrade(engine)  # must not raise "table already exists"
    assert _indexes(engine) == [(_INDEX, ["fuel_record_id", "position"], True)]


def test_179_missing_table_skips(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)


def test_179_is_fatal() -> None:
    assert _load().FATAL is True


def test_179_refuses_a_second_line_at_the_same_position(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_178_fuel_records(engine)
    _load().upgrade(engine)
    with engine.begin() as conn:
        conn.execute(text(_LINE_INSERT), {"record": 1, "position": 0})
        conn.execute(text(_LINE_INSERT), {"record": 1, "position": 1})

    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(text(_LINE_INSERT), {"record": 1, "position": 1})
    assert _line_count(engine) == 2


def test_179_deleting_the_fill_takes_its_lines(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    dialect, engine, _url = engine_for_migration
    _make_178_fuel_records(engine)
    _load().upgrade(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO fuel_records (id, vin, date) "
                "VALUES (2, 'MNSP0000000000001', '2026-12-21')"
            )
        )
        conn.execute(text(_LINE_INSERT), {"record": 1, "position": 0})
        conn.execute(text(_LINE_INSERT), {"record": 1, "position": 1})
        conn.execute(text(_LINE_INSERT), {"record": 2, "position": 0})

    with engine.connect() as conn:
        if dialect == "sqlite":
            # The app's engine turns FKs on for every connection; this one doesn't.
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
        conn.execute(text("DELETE FROM fuel_records WHERE id = 1"))
        conn.commit()

    with engine.connect() as conn:
        left = conn.execute(text(f"SELECT fuel_record_id FROM {_TABLE}")).scalars().all()
    assert left == [2]


def test_create_all_matches_the_migration(engine_for_migration: tuple[str, Engine, str]) -> None:
    """The model's table and 179's agree on columns, key, FK and the unique index.

    test_schema_parity can't see this: its migrated database runs create_all
    first, so 179 finds the table there and builds nothing.
    """
    _dialect, engine, _url = engine_for_migration
    _make_178_fuel_records(engine)
    _load().upgrade(engine)
    migrated = (_shape(engine), _indexes(engine))

    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {_TABLE}"))
        conn.execute(text("DROP TABLE fuel_records"))
    _metadata().create_all(engine)
    built = (_shape(engine), _indexes(engine))

    assert migrated == built
    assert built[1] == [(_INDEX, ["fuel_record_id", "position"], True)]


def test_179_after_create_all_leaves_one_unique_index(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """Production order: init_db runs create_all, then the runner reaches 179."""
    _dialect, engine, _url = engine_for_migration
    _metadata().create_all(engine)
    _load().upgrade(engine)

    assert _indexes(engine) == [(_INDEX, ["fuel_record_id", "position"], True)]
    assert inspect(engine).get_unique_constraints(_TABLE) == []

"""Migration 178: fuel_records.tank_ethanol_pct, a nullable INTEGER.

The tank's ethanol blend after a fill, 0 to 100, which economy by blend reads
off the fill that starts a tank. No backfill: an old fill's blend is unknown.
FATAL, because the model maps it and every fuel read selects it.
Parameterised over SQLite and PostgreSQL via `engine_for_migration`.
"""

import importlib
from pathlib import Path

import pytest
from sqlalchemy import Engine, MetaData, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "178_add_tank_ethanol"
_TABLE = "fuel_records"
_COLUMN = "tank_ethanol_pct"


def _load():
    return load_migration(_NAME)


def _metadata() -> MetaData:
    """Every model registered, so create_all builds the whole schema the FKs need."""
    import app.models as models_pkg

    for py in sorted(Path(models_pkg.__file__).parent.glob("*.py")):
        if py.stem != "__init__":
            importlib.import_module(f"app.models.{py.stem}")
    from app.database import Base

    return Base.metadata


def _make_177_fuel_records(engine: Engine) -> None:
    """fuel_records as 177 leaves it (the columns that matter here), with one fill."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_TABLE} (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
                "date DATE NOT NULL, odometer_km NUMERIC(10, 2), liters NUMERIC(9, 3), "
                "is_full_tank BOOLEAN NOT NULL, octane INTEGER)"
            )
        )
        conn.execute(
            text(
                f"INSERT INTO {_TABLE} (id, vin, date, odometer_km, liters, is_full_tank, octane) "
                "VALUES (1, 'MNSP0000000000001', '2026-12-20', 41000.50, 52.125, TRUE, 87)"
            )
        )


def _columns(engine: Engine) -> dict[str, ReflectedColumn]:
    return {c["name"]: c for c in inspect(engine).get_columns(_TABLE)}


def _default(column: ReflectedColumn) -> str | None:
    """A reflected server default, normalised the way test_schema_parity does."""
    value = column.get("default")
    return None if value is None else str(value).upper().strip()


def test_178_adds_a_nullable_integer_and_leaves_the_fill_null(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_177_fuel_records(engine)
    _load().upgrade(engine)

    column = _columns(engine)[_COLUMN]
    assert str(column["type"]).upper() == "INTEGER"
    assert column["nullable"] is True
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT id, octane, {_COLUMN} FROM {_TABLE} ORDER BY id")).all()
    # No backfill: the fill survives with its blend unknown.
    assert [tuple(r) for r in rows] == [(1, 87, None)]


def test_create_all_matches_the_migration(engine_for_migration: tuple[str, Engine, str]) -> None:
    """The model's column and 178's agree on type, nullability and server default.

    test_schema_parity can't see this: its migrated database runs create_all
    first, so 178 finds the column there and adds nothing.
    """
    _dialect, engine, _url = engine_for_migration
    _make_177_fuel_records(engine)
    _load().upgrade(engine)
    migrated = _columns(engine)[_COLUMN]

    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {_TABLE}"))
    _metadata().create_all(engine)
    built = _columns(engine)[_COLUMN]

    assert str(migrated["type"]).upper() == str(built["type"]).upper() == "INTEGER"
    assert migrated["nullable"] is built["nullable"] is True
    assert _default(migrated) is _default(built) is None


def test_178_is_idempotent(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_177_fuel_records(engine)
    mod = _load()
    mod.upgrade(engine)
    mod.upgrade(engine)  # must not raise "duplicate column"
    names = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert names.count(_COLUMN) == 1
    with engine.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {_TABLE}")).scalar_one() == 1


def test_178_on_a_fresh_create_all_schema_is_a_no_op(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _metadata().create_all(engine)
    before = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert _COLUMN in before
    _load().upgrade(engine)
    assert [c["name"] for c in inspect(engine).get_columns(_TABLE)] == before


def test_178_missing_table_skips(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)


def test_178_is_fatal() -> None:
    assert _load().FATAL is True

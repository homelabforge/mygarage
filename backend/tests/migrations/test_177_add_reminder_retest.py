"""Migration 177: vehicle_reminders.retest, NOT NULL default false (#211).

The engine sets it on its re-test reminder, so a re-test ticked off without a
service record still reads as the pass it was. FATAL, because the model maps
it NOT NULL and every reminder SELECT reads it. Parameterised over SQLite and
PostgreSQL via `engine_for_migration`.
"""

import importlib
from pathlib import Path

import pytest
from sqlalchemy import Engine, MetaData, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "177_add_reminder_retest"
_TABLE = "vehicle_reminders"
_COLUMN = "retest"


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


def _make_176_reminders(engine: Engine) -> None:
    """vehicle_reminders as 176 leaves it (the columns 177 cares about), with two rows."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_TABLE} (id INTEGER PRIMARY KEY, vin VARCHAR(17) NOT NULL, "
                "title VARCHAR(200) NOT NULL, reminder_type VARCHAR(20) NOT NULL, "
                "status VARCHAR(20) NOT NULL, due_date DATE)"
            )
        )
        conn.execute(
            text(
                f"INSERT INTO {_TABLE} (id, vin, title, reminder_type, status, due_date) VALUES "
                "(1, 'MNSP0000000000001', 'APK', 'date', 'pending', '2027-05-01'), "
                "(2, 'MNSP0000000000001', 'APK', 'date', 'done', '2026-05-01')"
            )
        )


def _columns(engine: Engine) -> dict[str, ReflectedColumn]:
    return {c["name"]: c for c in inspect(engine).get_columns(_TABLE)}


def _default(column: ReflectedColumn) -> str | None:
    """A reflected server default, normalised the way test_schema_parity does."""
    value = column.get("default")
    return None if value is None else str(value).upper().strip()


def test_177_adds_a_not_null_boolean_defaulting_false(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    dialect, engine, _url = engine_for_migration
    _make_176_reminders(engine)
    _load().upgrade(engine)

    column = _columns(engine)[_COLUMN]
    assert column["nullable"] is False
    # The literal 162 writes on each dialect, which is what false() renders.
    assert _default(column) == ("FALSE" if dialect == "pg" else "0")
    with engine.begin() as conn:
        rows = conn.execute(text(f"SELECT {_COLUMN} FROM {_TABLE} ORDER BY id")).scalars().all()
        conn.execute(
            text(
                f"INSERT INTO {_TABLE} (id, vin, title, reminder_type, status) "
                "VALUES (3, 'MNSP0000000000001', 'APK', 'date', 'pending')"
            )
        )
        raw = conn.execute(text(f"SELECT {_COLUMN} FROM {_TABLE} WHERE id = 3")).scalar_one()
    assert rows == [False, False]
    # SQLite hands back 0 to a raw SELECT, PG False; both equal False.
    assert [raw] == [False]


def test_create_all_matches_the_migration(engine_for_migration: tuple[str, Engine, str]) -> None:
    """The model's column and 177's agree on type, nullability and server default.

    test_schema_parity can't see this: its migrated database runs create_all
    first, so 177 finds the column there and adds nothing.
    """
    _dialect, engine, _url = engine_for_migration
    _make_176_reminders(engine)
    _load().upgrade(engine)
    migrated = _columns(engine)[_COLUMN]

    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {_TABLE}"))
    _metadata().create_all(engine)
    built = _columns(engine)[_COLUMN]

    assert _default(migrated) == _default(built)
    assert _default(built) is not None
    assert str(migrated["type"]).upper() == str(built["type"]).upper()
    assert migrated["nullable"] is built["nullable"] is False


def test_177_is_idempotent(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_176_reminders(engine)
    mod = _load()
    mod.upgrade(engine)
    mod.upgrade(engine)  # must not raise "duplicate column"
    names = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert names.count(_COLUMN) == 1


def test_177_on_a_fresh_create_all_schema_is_a_no_op(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    _metadata().create_all(engine)
    before = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert _COLUMN in before
    _load().upgrade(engine)
    assert [c["name"] for c in inspect(engine).get_columns(_TABLE)] == before


def test_177_missing_table_skips(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)


def test_177_is_fatal() -> None:
    assert _load().FATAL is True

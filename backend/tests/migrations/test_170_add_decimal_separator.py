"""Migration 170: users.decimal_separator, the decimal mark a person types and
reads (#332). Nullable: NULL means the language's own mark, so nobody's
numbers change on upgrade.

Parameterized over SQLite and PostgreSQL via ``engine_for_migration`` (PG runs
skip when ``TEST_DATABASE_URL`` is unset).
"""

from __future__ import annotations

from sqlalchemy import Engine, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn

from tests.migrations._loader import load_migration


def _setup(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50) NOT NULL)")
        )
        conn.execute(text("INSERT INTO users (id, username) VALUES (1, 'existing')"))


def _column(engine: Engine) -> ReflectedColumn:
    cols = [c for c in inspect(engine).get_columns("users") if c["name"] == "decimal_separator"]
    assert len(cols) == 1
    return cols[0]


def _stored(engine: Engine) -> object:
    with engine.connect() as conn:
        return conn.execute(text("SELECT decimal_separator FROM users WHERE id = 1")).scalar_one()


def test_adds_a_nullable_column_and_existing_users_read_null(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _setup(engine)
    load_migration("170_add_decimal_separator").upgrade(engine)

    col = _column(engine)
    assert str(col["type"]).upper() == "VARCHAR(10)"
    assert col["nullable"] is True
    assert col["default"] is None
    assert _stored(engine) is None


def test_is_idempotent(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    _setup(engine)
    module = load_migration("170_add_decimal_separator")
    module.upgrade(engine)
    module.upgrade(engine)  # must not raise "duplicate column"

    assert _column(engine)["nullable"] is True
    assert _stored(engine) is None


def test_missing_users_table_is_a_no_op(engine_for_migration) -> None:
    _dialect, engine, _url = engine_for_migration
    load_migration("170_add_decimal_separator").upgrade(engine)
    assert not inspect(engine).has_table("users")


def test_is_fatal() -> None:
    assert load_migration("170_add_decimal_separator").FATAL is True

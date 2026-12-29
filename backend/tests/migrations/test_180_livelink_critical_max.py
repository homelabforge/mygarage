"""Migration 180: an urgent high line, and room in alert_state for its band.

`critical_max` is a nullable FLOAT. `alert_state` widens from 117's
VARCHAR(10) to VARCHAR(20), since `critical_high` is 13 characters and
PostgreSQL enforces the width. SQLite doesn't, so the width checks only bite
on PG; the pre-180 table is built by hand, as create_all would start wide.
Parameterised over SQLite and PostgreSQL via `engine_for_migration`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, String, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn
from sqlalchemy.exc import DBAPIError

from tests.migrations._loader import load_migration, metadata

pytestmark = pytest.mark.migrations

_NAME = "180_livelink_critical_max"
_TABLE = "livelink_parameters"

#: (id, param_key, alert_state) as 117 left them: every band it knew, and none.
_ROWS = (
    (1, "TANK_LOW", "low"),
    (2, "TANK_CRIT", "critical"),
    (3, "COOLANT", "high"),
    (4, "OFF", None),
)


def _load():
    return load_migration(_NAME)


def _make_179_table(engine: Engine, state_type: str = "VARCHAR(10)") -> None:
    """livelink_parameters as 179 leaves it (the columns that matter), a row per state.

    `state_type` is alert_state's type: 117's VARCHAR(10) unless a test says otherwise.
    """
    ts = "TIMESTAMP" if engine.dialect.name == "postgresql" else "DATETIME"
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_TABLE} (id INTEGER PRIMARY KEY, "
                "param_key VARCHAR(100) NOT NULL UNIQUE, warning_min FLOAT, warning_max FLOAT, "
                f"critical_min FLOAT, alert_state {state_type}, alert_retry_at {ts})"
            )
        )
        for row_id, key, state in _ROWS:
            conn.execute(
                text(
                    f"INSERT INTO {_TABLE} (id, param_key, alert_state) VALUES (:id, :key, :state)"
                ),
                {"id": row_id, "key": key, "state": state},
            )


def _columns(engine: Engine) -> dict[str, ReflectedColumn]:
    return {c["name"]: c for c in inspect(engine).get_columns(_TABLE)}


def _state_width(engine: Engine) -> int | None:
    """alert_state's declared width as the database reports it."""
    column_type = _columns(engine)["alert_state"]["type"]
    return column_type.length if isinstance(column_type, String) else None


def _states(engine: Engine) -> dict[int, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT id, alert_state FROM {_TABLE}")).all()
    return {row_id: state for row_id, state in rows}


def _set_critical_high(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE {_TABLE} SET alert_state = 'critical_high' WHERE id = 3"))


def test_180_is_fatal() -> None:
    """The ORM selects critical_max: skipped, every parameter read fails."""
    assert _load().FATAL is True


def test_180_adds_critical_max_and_widens_alert_state_keeping_the_states(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    dialect, engine, _url = engine_for_migration
    _make_179_table(engine)
    if dialect == "pg":
        assert _state_width(engine) == 10, "fixture must start narrow"

    _load().upgrade(engine)

    columns = _columns(engine)
    assert columns["critical_max"]["nullable"] is True
    assert str(columns["critical_max"]["type"]).upper() in {"FLOAT", "DOUBLE PRECISION"}
    if dialect == "pg":
        assert _state_width(engine) == 20
    assert _states(engine) == {row_id: state for row_id, _key, state in _ROWS}
    with engine.connect() as conn:
        lines = conn.execute(text(f"SELECT critical_max FROM {_TABLE}")).scalars().all()
    assert lines == [None] * len(_ROWS)


def test_180_lets_a_critical_high_state_commit(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """The user-visible symptom: PG refused the new band until the widening."""
    dialect, engine, _url = engine_for_migration
    _make_179_table(engine)
    if dialect == "pg":
        with pytest.raises(DBAPIError):
            _set_critical_high(engine)

    _load().upgrade(engine)
    _set_critical_high(engine)

    assert _states(engine)[3] == "critical_high"


def test_180_rerun_is_a_no_op(engine_for_migration: tuple[str, Engine, str]) -> None:
    dialect, engine, _url = engine_for_migration
    _make_179_table(engine)
    mod = _load()
    mod.upgrade(engine)
    _set_critical_high(engine)

    mod.upgrade(engine)  # must not raise "duplicate column"

    names = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert names.count("critical_max") == 1
    if dialect == "pg":
        assert _state_width(engine) == 20
    assert _states(engine)[3] == "critical_high"


@pytest.mark.parametrize("state_type", ["TEXT", "VARCHAR"])
def test_180_leaves_an_unbounded_alert_state_unbounded(
    engine_for_migration: tuple[str, Engine, str], state_type: str
) -> None:
    """A PG column with no width at all (TEXT, or a bare VARCHAR) is already
    wide enough, so 180 leaves it alone rather than narrowing it to 20. It has
    no width to compare, so a guard that forgot that would compare None with
    20 and fail the FATAL migration."""
    dialect, engine, _url = engine_for_migration
    if dialect != "pg":
        pytest.skip("SQLite doesn't enforce a VARCHAR width, so 180 never widens there")
    _make_179_table(engine, state_type)
    assert _state_width(engine) is None, "fixture must start unbounded"

    _load().upgrade(engine)

    assert _state_width(engine) is None
    assert str(_columns(engine)["alert_state"]["type"]).upper() == state_type
    # Longer than the 20 a narrowing would have left.
    long_state = "x" * (_load()._STATE_WIDTH + 5)
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {_TABLE} SET alert_state = :state WHERE id = 3"), {"state": long_state}
        )
    assert _states(engine)[3] == long_state


def test_180_on_a_fresh_create_all_schema_is_a_no_op(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    dialect, engine, _url = engine_for_migration
    metadata().create_all(engine)
    before = _columns(engine)
    assert "critical_max" in before

    _load().upgrade(engine)

    after = _columns(engine)
    assert list(after) == list(before)
    if dialect == "pg":
        assert _state_width(engine) == 20


def test_create_all_matches_the_migration(engine_for_migration: tuple[str, Engine, str]) -> None:
    """The model's columns and 180's agree. test_schema_parity can't see this:
    its migrated database runs create_all first, so 180 finds them there."""
    dialect, engine, _url = engine_for_migration
    _make_179_table(engine)
    _load().upgrade(engine)
    migrated = _columns(engine)

    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {_TABLE}"))
    metadata().create_all(engine)
    built = _columns(engine)

    # SQLite keeps the declared VARCHAR(10): it never enforced it, so 180 leaves it.
    names = ("critical_max", "alert_state") if dialect == "pg" else ("critical_max",)
    for name in names:
        assert str(migrated[name]["type"]).upper() == str(built[name]["type"]).upper()
        assert migrated[name]["nullable"] is built[name]["nullable"] is True
        assert migrated[name].get("default") is built[name].get("default") is None


def test_180_missing_table_skips(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)

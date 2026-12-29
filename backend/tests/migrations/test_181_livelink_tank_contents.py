"""Migration 181: what a tank sensor's tank holds, ``livelink_devices.tank_contents``.

A nullable VARCHAR(20). Every Mopeka sensor made before it held propane, so
those get 'propane'; every other device stays NULL. The backfill only fills a
NULL, so a rerun never undoes a sensor someone has since switched to grey water
(R1-F5). A propane level then loses any high line it carried from before: a
supply tank takes low lines only (F-4). Parameterised over SQLite and
PostgreSQL via `engine_for_migration`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import Connection, Engine, inspect, text
from sqlalchemy.engine.interfaces import ReflectedColumn

from tests.migrations._loader import load_migration, metadata

pytestmark = pytest.mark.migrations

_NAME = "181_livelink_tank_contents"
_TABLE = "livelink_devices"

#: (device_id, kind, preset_key) as 180 leaves them.
_ROWS = (
    ("mopeka-t1", "generic_mqtt", "mopeka"),
    ("mopeka-t2", "generic_mqtt", "mopeka"),
    ("aabbccddeeff", "wican", None),
    ("rvgateway", "generic_mqtt", "mopeka_two_tank"),
    ("handmade1", "generic_mqtt", None),
)


def _load():
    return load_migration(_NAME)


def _make_180_table(engine: Engine) -> None:
    """livelink_devices as 180 leaves it (the columns that matter), one row per kind of device."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_TABLE} (id INTEGER PRIMARY KEY, "
                "device_id VARCHAR(20) NOT NULL UNIQUE, kind VARCHAR(20) NOT NULL, "
                "preset_key VARCHAR(50))"
            )
        )
        for row_id, (device_id, kind, preset_key) in enumerate(_ROWS, start=1):
            _insert(conn, row_id, device_id, kind, preset_key)


def _insert(
    conn: Connection, row_id: int, device_id: str, kind: str, preset_key: str | None
) -> None:
    conn.execute(
        text(
            f"INSERT INTO {_TABLE} (id, device_id, kind, preset_key) "
            "VALUES (:id, :device_id, :kind, :preset_key)"
        ),
        {"id": row_id, "device_id": device_id, "kind": kind, "preset_key": preset_key},
    )


def _columns(engine: Engine) -> dict[str, ReflectedColumn]:
    return {c["name"]: c for c in inspect(engine).get_columns(_TABLE)}


def _contents(engine: Engine) -> dict[str, str | None]:
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT device_id, tank_contents FROM {_TABLE}")).all()
    return {device_id: contents for device_id, contents in rows}


def test_181_is_fatal() -> None:
    """The ORM selects tank_contents: skipped, every device read fails."""
    assert _load().FATAL is True


def test_181_adds_a_nullable_varchar_20(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)

    _load().upgrade(engine)

    column = _columns(engine)["tank_contents"]
    assert column["nullable"] is True
    assert str(column["type"]).upper() == "VARCHAR(20)"


def test_181_backfills_propane_on_mopeka_sensors_only(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """A WiCAN, a hand-made device and the old two-tank preset hold no tank."""
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)

    _load().upgrade(engine)

    assert _contents(engine) == {
        "mopeka-t1": "propane",
        "mopeka-t2": "propane",
        "aabbccddeeff": None,
        "rvgateway": None,
        "handmade1": None,
    }


def test_181_rerun_keeps_a_sensor_switched_since(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """Grey water picked after the first run survives a second; a mopeka row
    that arrived NULL in between (an old app racing the upgrade) is filled."""
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)
    mod = _load()
    mod.upgrade(engine)
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {_TABLE} SET tank_contents = 'grey_water' WHERE device_id = 'mopeka-t2'")
        )
        _insert(conn, 99, "mopeka-t3", "generic_mqtt", "mopeka")

    mod.upgrade(engine)  # must not raise "duplicate column"

    names = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    assert names.count("tank_contents") == 1
    contents = _contents(engine)
    assert (contents["mopeka-t1"], contents["mopeka-t2"], contents["mopeka-t3"]) == (
        "propane",
        "grey_water",
        "propane",
    )
    assert contents["aabbccddeeff"] is None


_PARAMS = "livelink_parameters"

#: (param_key, warning_min, warning_max, critical_min, critical_max) as 180 leaves them.
_LINES = (
    ("PROPANE_T1_LEVEL_PCT", 25.0, 90.0, 10.0, 95.0),  # a fill key: its high pair goes
    ("PROPANE_T1_SENSOR_BATT_PCT", 20.0, 80.0, None, None),  # not a fill key: untouched
    ("PROPANE_T2_LEVEL_PCT", 25.0, 90.0, 10.0, 95.0),  # grey water on the rerun test
    ("PROPANE_T01_LEVEL_PCT", 25.0, 90.0, None, None),  # no sensor makes this key
    ("PROPANE_T4_LEVEL_PCT", 25.0, 90.0, None, None),  # no sensor t4: someone's own key
)


def _make_180_parameters(engine: Engine) -> None:
    """livelink_parameters as 180 leaves it (the line columns), one row per `_LINES`."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_PARAMS} (id INTEGER PRIMARY KEY, "
                "param_key VARCHAR(100) NOT NULL UNIQUE, warning_min FLOAT, warning_max FLOAT, "
                "critical_min FLOAT, critical_max FLOAT)"
            )
        )
        for row_id, (key, w_min, w_max, c_min, c_max) in enumerate(_LINES, start=1):
            conn.execute(
                text(
                    f"INSERT INTO {_PARAMS} (id, param_key, warning_min, warning_max, "
                    "critical_min, critical_max) VALUES (:id, :key, :w_min, :w_max, :c_min, :c_max)"
                ),
                {
                    "id": row_id,
                    "key": key,
                    "w_min": w_min,
                    "w_max": w_max,
                    "c_min": c_min,
                    "c_max": c_max,
                },
            )


def _lines(engine: Engine) -> dict[str, tuple[float | None, ...]]:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                f"SELECT param_key, warning_min, warning_max, critical_min, critical_max FROM {_PARAMS}"
            )
        ).all()
    return {key: tuple(lines) for key, *lines in rows}


def test_181_drops_the_high_lines_a_propane_level_carried(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """Before tank contents a level could carry a High line. Every Mopeka
    sensor comes out propane, a supply tank, whose lines are low ones only, so
    a High left on its level would alert on a full bottle. Only the level of a
    sensor the preset made: its battery keeps its lines, and so does a key no
    sensor makes."""
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)
    _make_180_parameters(engine)

    _load().upgrade(engine)

    lines = _lines(engine)
    assert lines["PROPANE_T1_LEVEL_PCT"] == (25.0, None, 10.0, None)
    assert lines["PROPANE_T2_LEVEL_PCT"] == (25.0, None, 10.0, None)
    assert lines["PROPANE_T1_SENSOR_BATT_PCT"] == (20.0, 80.0, None, None)
    assert lines["PROPANE_T01_LEVEL_PCT"] == (25.0, 90.0, None, None)
    assert lines["PROPANE_T4_LEVEL_PCT"] == (25.0, 90.0, None, None)


def test_181_rerun_keeps_a_waste_tank_s_high_lines(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    """A sensor switched to grey water since the first run took High lines
    for it; a second run leaves them."""
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)
    _make_180_parameters(engine)
    mod = _load()
    mod.upgrade(engine)
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {_TABLE} SET tank_contents = 'grey_water' WHERE device_id = 'mopeka-t2'")
        )
        conn.execute(
            text(
                f"UPDATE {_PARAMS} SET warning_min = NULL, critical_min = NULL, "
                "warning_max = 75, critical_max = 90 WHERE param_key = 'PROPANE_T2_LEVEL_PCT'"
            )
        )

    mod.upgrade(engine)

    lines = _lines(engine)
    assert lines["PROPANE_T2_LEVEL_PCT"] == (None, 75.0, None, 90.0)
    assert lines["PROPANE_T1_LEVEL_PCT"] == (25.0, None, 10.0, None)


def test_181_on_a_fresh_create_all_schema_is_a_no_op(
    engine_for_migration: tuple[str, Engine, str],
) -> None:
    _dialect, engine, _url = engine_for_migration
    metadata().create_all(engine)
    before = _columns(engine)
    assert "tank_contents" in before

    _load().upgrade(engine)

    assert list(_columns(engine)) == list(before)


def test_create_all_matches_the_migration(engine_for_migration: tuple[str, Engine, str]) -> None:
    """The model's column and 181's agree. test_schema_parity can't see this:
    its migrated database runs create_all first, so 181 finds it there."""
    _dialect, engine, _url = engine_for_migration
    _make_180_table(engine)
    _load().upgrade(engine)
    migrated = _columns(engine)["tank_contents"]

    with engine.begin() as conn:
        conn.execute(text(f"DROP TABLE {_TABLE}"))
    # Its FK to vehicles needs the rest of the schema; only this table is compared.
    metadata().create_all(engine)
    built = _columns(engine)["tank_contents"]

    assert str(migrated["type"]).upper() == str(built["type"]).upper()
    assert migrated["nullable"] is built["nullable"] is True
    assert migrated.get("default") is built.get("default") is None


def test_181_missing_table_skips(engine_for_migration: tuple[str, Engine, str]) -> None:
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)

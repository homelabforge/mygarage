"""Migration 176: the inspection engine's state on vehicle_maintenance_rules (#211).

Three nullable columns, no backfill, no CHECK: `due_offset_days`,
`due_offset_anchor_date` and `inspection_pause_reason`. FATAL, because the
model declares them and every reminder read embeds its rule. Parameterised
over SQLite and PostgreSQL via `engine_for_migration`.
"""

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import inspect, text

from tests.migrations._loader import load_migration

pytestmark = pytest.mark.migrations

_NAME = "176_add_rule_inspection_state"
_TABLE = "vehicle_maintenance_rules"
_COLUMNS = ("due_offset_days", "due_offset_anchor_date", "inspection_pause_reason")


def _load():
    return load_migration(_NAME)


def _make_rules(engine) -> None:
    """The rules table as 175 leaves it (the columns that matter here), with one rule."""
    with engine.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {_TABLE} (id INTEGER PRIMARY KEY, "
                "vin VARCHAR(17) NOT NULL, title VARCHAR(200) NOT NULL, "
                "interval_months INTEGER, lead_days INTEGER, source VARCHAR(20) NOT NULL)"
            )
        )
        conn.execute(
            text(
                f"INSERT INTO {_TABLE} (id, vin, title, interval_months, lead_days, source) "
                "VALUES (1, 'MNSP0000000000001', 'APK', 24, 61, 'inspection')"
            )
        )


def test_176_adds_three_nullable_columns(engine_for_migration):
    _dialect, engine, _url = engine_for_migration
    _make_rules(engine)
    _load().upgrade(engine)
    cols = {c["name"]: c for c in inspect(engine).get_columns(_TABLE)}
    for name in _COLUMNS:
        assert name in cols, name
        assert cols[name]["nullable"] is True, name
    with engine.connect() as conn:
        # No backfill: no rule has a kept offset or a pause reason yet.
        row = conn.execute(
            text(
                "SELECT due_offset_days, due_offset_anchor_date, inspection_pause_reason, "
                f"interval_months FROM {_TABLE} WHERE id = 1"
            )
        ).one()
        assert tuple(row) == (None, None, None, 24)


def test_176_is_idempotent(engine_for_migration):
    _dialect, engine, _url = engine_for_migration
    _make_rules(engine)
    mod = _load()
    mod.upgrade(engine)
    mod.upgrade(engine)
    names = [c["name"] for c in inspect(engine).get_columns(_TABLE)]
    for name in _COLUMNS:
        assert names.count(name) == 1, name


def test_176_missing_table_skips(engine_for_migration):
    _dialect, engine, _url = engine_for_migration
    _load().upgrade(engine)
    assert not inspect(engine).has_table(_TABLE)


def test_176_is_fatal():
    assert _load().FATAL is True


def test_176_sqlite_declares_the_types(tmp_path: Path, sync_engine) -> None:
    db_file = tmp_path / "m176.db"
    engine = sync_engine(f"sqlite:///{db_file}")
    _make_rules(engine)
    _load().upgrade(engine)

    conn = sqlite3.connect(str(db_file))
    cols = {r[1]: r for r in conn.execute(f"PRAGMA table_info({_TABLE})")}
    conn.close()
    assert cols["due_offset_days"][2].upper() == "INTEGER"
    assert cols["due_offset_anchor_date"][2].upper() == "DATE"
    assert cols["inspection_pause_reason"][2].upper() == "VARCHAR(32)"
    for name in _COLUMNS:
        assert cols[name][3] == 0, name  # nullable

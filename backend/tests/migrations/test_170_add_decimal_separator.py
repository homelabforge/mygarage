"""Migration 170: users.decimal_separator, the decimal mark a person types and
reads (#332). Nullable: NULL means the language's own mark, so nobody's
numbers change on upgrade."""

from __future__ import annotations

import importlib.util
import sqlite3
import types
from pathlib import Path


def _load() -> types.ModuleType:
    path = (
        Path(__file__).parent.parent.parent / "app" / "migrations" / "170_add_decimal_separator.py"
    )
    spec = importlib.util.spec_from_file_location("m170", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _setup(db_file: Path) -> None:
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50) NOT NULL);
        INSERT INTO users (id, username) VALUES (1, 'existing');
        """
    )
    conn.commit()
    conn.close()


def test_adds_a_nullable_column_and_existing_users_read_null(tmp_path: Path, sync_engine) -> None:
    db_file = tmp_path / "m170.db"
    _setup(db_file)
    _load().upgrade(sync_engine(f"sqlite:///{db_file}"))

    conn = sqlite3.connect(str(db_file))
    cols = {r[1]: r for r in conn.execute("PRAGMA table_info(users)")}
    assert "decimal_separator" in cols
    assert cols["decimal_separator"][2].upper() == "VARCHAR(10)"
    assert cols["decimal_separator"][3] == 0  # nullable
    assert cols["decimal_separator"][4] is None  # no default
    assert conn.execute("SELECT decimal_separator FROM users WHERE id = 1").fetchone()[0] is None
    conn.close()


def test_is_idempotent(tmp_path: Path, sync_engine) -> None:
    db_file = tmp_path / "m170.db"
    _setup(db_file)
    engine = sync_engine(f"sqlite:///{db_file}")
    module = _load()
    module.upgrade(engine)
    module.upgrade(engine)  # must not raise "duplicate column"


def test_missing_users_table_is_a_no_op(tmp_path: Path, sync_engine) -> None:
    db_file = tmp_path / "m170.db"
    sqlite3.connect(str(db_file)).close()
    _load().upgrade(sync_engine(f"sqlite:///{db_file}"))


def test_is_fatal() -> None:
    assert _load().FATAL is True

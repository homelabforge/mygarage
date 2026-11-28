"""Give odometer and hours rows a FK column per owner table.

A synced reading was tied to its record by a ``[AUTO-SYNC from <kind> #<id>]``
note. This adds the columns that replace it, all nullable:

- ``odometer_records``: ``service_visit_id``, ``def_record_id``, ``tire_id``,
  ``tire_mount_period_id``, ``tire_set_id`` (``fuel_record_id`` is 055's).
- ``hours_records``: ``tire_id``, ``tire_mount_period_id``, ``tire_set_id``
  (its fuel and visit columns are 083's).

Each gets a foreign key, ON DELETE CASCADE except ``tire_set_id`` (SET NULL: a
set delete keeps its fit reading), and a named index. On SQLite the key goes in
the same ADD COLUMN, so the column can't land without it; on PostgreSQL it's
added after the column unless one already covers that column (create_all names
its keys differently). A parent table that doesn't exist gets the column
without its key, logged: on SQLite a key to a missing table fails every insert.

167 fills the columns from the notes. FATAL: the app writes these columns.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

#: (table, column, parent table, delete rule, index name)
_COLUMNS: tuple[tuple[str, str, str, str, str], ...] = (
    ("odometer_records", "service_visit_id", "service_visits", "CASCADE", "idx_odometer_service_visit_id"),
    ("odometer_records", "def_record_id", "def_records", "CASCADE", "idx_odometer_def_record_id"),
    ("odometer_records", "tire_id", "tires", "CASCADE", "idx_odometer_tire_id"),
    ("odometer_records", "tire_mount_period_id", "tire_mount_periods", "CASCADE", "idx_odometer_tire_mount_period_id"),
    ("odometer_records", "tire_set_id", "tire_sets", "SET NULL", "idx_odometer_tire_set_id"),
    ("hours_records", "tire_id", "tires", "CASCADE", "idx_hours_tire_id"),
    ("hours_records", "tire_mount_period_id", "tire_mount_periods", "CASCADE", "idx_hours_tire_mount_period_id"),
    ("hours_records", "tire_set_id", "tire_sets", "SET NULL", "idx_hours_tire_set_id"),
)  # fmt: skip


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def _pg_column_has_fk(conn: Connection, table: str, column: str) -> bool:
    """True if any FOREIGN KEY already covers ``table.column`` on PostgreSQL.

    By column, not by name, so a key create_all declared as
    ``<table>_<column>_fkey`` counts and isn't doubled. The table is found the
    way the ALTER below finds it, so a same-named table in another schema
    doesn't count.
    """
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM pg_constraint c "
                "JOIN pg_attribute a "
                "  ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) "
                "WHERE c.contype = 'f' "
                "  AND c.conrelid = to_regclass(CAST(:table AS text)) "
                "  AND a.attname = :column"
            ),
            {"table": table, "column": column},
        ).scalar()
    )


def _add(
    conn: Connection, table: str, column: str, parent: str, rule: str, *, is_postgres: bool
) -> None:
    """Add one owner column with its key, or without it when `parent` is missing."""
    inspector = inspect(conn)
    has_parent = inspector.has_table(parent)
    present = column in {c["name"] for c in inspector.get_columns(table)}

    if not present:
        references = (
            f" REFERENCES {parent}(id) ON DELETE {rule}" if has_parent and not is_postgres else ""
        )
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} INTEGER{references}"))
        if has_parent:
            logger.info("166: added %s.%s", table, column)
        else:
            logger.warning("166: added %s.%s without its key, %s is missing", table, column, parent)

    # SQLite can't add a key to an existing column, so there it rides on the ADD.
    if is_postgres and has_parent and not _pg_column_has_fk(conn, table, column):
        conn.execute(
            text(
                f"ALTER TABLE {table} ADD CONSTRAINT fk_{table}_{column} "
                f"FOREIGN KEY ({column}) REFERENCES {parent}(id) ON DELETE {rule}"
            )
        )
        logger.info("166: added the %s key on %s.%s", rule, table, column)


def upgrade(engine: Engine | None = None) -> None:
    """Add the owner columns, their keys and their indexes."""
    if engine is None:
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    is_postgres = engine.dialect.name == "postgresql"
    with engine.begin() as conn:
        tables = set(inspect(conn).get_table_names())
        for table, column, parent, rule, index in _COLUMNS:
            if table not in tables:
                logger.info("166: %s is missing, nothing to add %s to", table, column)
                continue
            _add(conn, table, column, parent, rule, is_postgres=is_postgres)
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {index} ON {table} ({column})"))
    logger.info("166: owner columns in place")

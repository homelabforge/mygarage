"""Add fuel_record_lines: two or three fuels on one fill-up, for flex fuel vehicles (#344).

Each line keeps one fuel pumped at the stop: its type, the pump's ethanol blend,
litres, price per litre and gross cost, in pump order. The fill-up keeps the
totals, so economy and every other reader of fuel_records never look here. One
unique index on (fuel_record_id, position), and the FK cascades, so deleting a
fill-up takes its lines. No backfill: every existing fill-up is a single fuel.

FATAL: the model maps this table, so a failed CREATE stops the runner instead of
booting the app without it. Idempotent: IF NOT EXISTS on the table and the
index. init_db's create_all builds both before the runner, so on a normal start
this finds them there and does nothing.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_PARENT = "fuel_records"
_TABLE = "fuel_record_lines"
_INDEX = "uq_fuel_record_lines_record_position"


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Create fuel_record_lines and its unique index (no backfill)."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    if not inspect(engine).has_table(_PARENT):
        logger.info("179: %s missing; nothing to add", _PARENT)
        return

    pk = (
        "SERIAL PRIMARY KEY"
        if engine.dialect.name == "postgresql"
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    with engine.begin() as conn:
        conn.execute(
            text(f"""
                CREATE TABLE IF NOT EXISTS {_TABLE} (
                    id {pk},
                    fuel_record_id INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    fuel_type VARCHAR(20) NOT NULL,
                    ethanol_pct INTEGER,
                    liters NUMERIC(9,3) NOT NULL,
                    price_per_unit NUMERIC(13,4) NOT NULL,
                    cost NUMERIC(12,2) NOT NULL,
                    FOREIGN KEY (fuel_record_id) REFERENCES {_PARENT}(id) ON DELETE CASCADE
                )
            """)
        )
        conn.execute(
            text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {_INDEX} ON {_TABLE}(fuel_record_id, position)"
            )
        )
    logger.info("179: %s and %s in place", _TABLE, _INDEX)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 179 is forward-only.")


if __name__ == "__main__":
    upgrade()

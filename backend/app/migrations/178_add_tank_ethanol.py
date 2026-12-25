"""Add fuel_records.tank_ethanol_pct: the tank's ethanol blend after a fill-up.

A nullable INTEGER, 0 to 100, validated by the API. Economy by blend reads it
off the fill that starts a tank, and LiveLink can suggest it from the car's
ethanol readings. NULL on every existing row: an old fill's blend is unknown,
so there's no backfill.

FATAL: the model maps the column and every fuel read selects it, so a silent
failure would boot the app against a missing column. Idempotent: added only
when absent. INTEGER is the same on SQLite and PostgreSQL (151's precedent).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy import Engine, create_engine, inspect, text

logger = logging.getLogger(__name__)

FATAL = True

_TABLE = "fuel_records"
_COLUMN = "tank_ethanol_pct"


def _get_fallback_engine() -> Engine:
    """Build a SQLite engine from environment for standalone execution."""
    # hide_parameters: a failed statement's message leaves out its bound values.
    db_path = os.environ.get("DATABASE_PATH")
    if db_path:
        return create_engine(f"sqlite:///{db_path}", hide_parameters=True)
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    return create_engine(f"sqlite:///{data_dir / 'mygarage.db'}", hide_parameters=True)


def upgrade(engine: Engine | None = None) -> None:
    """Add fuel_records.tank_ethanol_pct (nullable INTEGER, no backfill)."""
    if engine is None:
        # Run standalone: it builds its own engine, so it closes it too.
        engine = _get_fallback_engine()
        try:
            return upgrade(engine)
        finally:
            engine.dispose()

    inspector = inspect(engine)
    if not inspector.has_table(_TABLE):
        logger.info("178: %s missing; nothing to add", _TABLE)
        return
    if _COLUMN in {c["name"] for c in inspector.get_columns(_TABLE)}:
        logger.info("178: %s.%s already there", _TABLE, _COLUMN)
        return

    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} INTEGER"))
    logger.info("178: added %s.%s", _TABLE, _COLUMN)


def downgrade() -> None:  # pragma: no cover
    raise NotImplementedError("Migration 178 is forward-only.")


if __name__ == "__main__":
    upgrade()
